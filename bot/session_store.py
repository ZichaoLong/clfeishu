"""
Claude Code 会话持久化存储

管理历史会话的 JSON 文件读写、过期清理，
以及 Claude Code JSONL 会话文件的定位与解析。
"""

import datetime
import json
import logging
import os
import pathlib
import threading
from typing import Optional

logger = logging.getLogger(__name__)

# 未收藏会话过期天数（超过此天数未活跃则自动清理）
_SESSION_EXPIRE_DAYS = 7
_SESSION_TITLE_MAX = 80


class SessionStore:
    """会话持久化存储，封装文件读写和锁"""

    def __init__(self, data_dir: pathlib.Path):
        self._data_dir = data_dir
        self._lock = threading.Lock()

    def _file_path(self) -> pathlib.Path:
        """返回历史会话存储文件路径"""
        return self._data_dir / "feishu_sessions.json"

    def load_user_sessions(self, user_id: str) -> list[dict]:
        """读取指定用户的历史会话列表（文件不存在则返回空列表）"""
        path = self._file_path()
        with self._lock:
            try:
                raw_data = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
                data = _normalize_session_index_data(raw_data)
                if data != raw_data:
                    self._write_file(path, data)
                return data.get(user_id, [])
            except Exception as e:
                logger.warning("[CC] 读取历史会话文件失败: %s", e)
        return []

    def import_session_record(
        self, user_id: str, session: dict, *, touch: bool = True
    ) -> None:
        """将已有真实会话导入索引

        默认将本次导入视为一次用户触达并刷新 last_activity。
        若需保留传入的原始活跃时间，可传入 touch=False。
        """
        session_id = session.get("session_id", "")
        if not session_id:
            return

        now = datetime.datetime.utcnow().isoformat(timespec="seconds")
        path = self._file_path()
        with self._lock:
            try:
                raw_data: dict = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
                data = _normalize_session_index_data(raw_data)
            except Exception as e:
                logger.warning("[CC] 读取历史会话文件失败，重置: %s", e)
                data = {}

            sessions: list[dict] = data.get(user_id, [])
            existing = next((s for s in sessions if s["session_id"] == session_id), None)
            if existing:
                existing["working_dir"] = session.get("working_dir") or existing.get("working_dir", "")
                existing["created_at"] = _earlier_time(
                    existing.get("created_at", ""),
                    session.get("created_at", ""),
                )
                if touch:
                    existing["last_activity"] = _later_time(
                        existing.get("last_activity", ""),
                        now,
                    )
                else:
                    existing["last_activity"] = _later_time(
                        existing.get("last_activity", ""),
                        session.get("last_activity", ""),
                    )
                if session.get("starred"):
                    existing["starred"] = True
            else:
                if touch:
                    last_activity = _later_time(session.get("last_activity", ""), now)
                else:
                    last_activity = session.get("last_activity") or now
                created_at = session.get("created_at") or last_activity
                new_record = {
                    "session_id": session_id,
                    "working_dir": session.get("working_dir", ""),
                    "created_at": created_at,
                    "last_activity": last_activity,
                    "starred": bool(session.get("starred", False)),
                }
                sessions.insert(0, new_record)

            data[user_id] = self._prune_sessions(sessions)
            self._write_file(path, data)

    def upsert_session(self, user_id: str, session_id: str, working_dir: str) -> None:
        """新增或更新一条历史会话索引记录，清理过期未收藏会话"""
        now = datetime.datetime.utcnow().isoformat(timespec="seconds")
        path = self._file_path()

        with self._lock:
            # 读取全量数据
            try:
                raw_data: dict = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
                data = _normalize_session_index_data(raw_data)
            except Exception as e:
                logger.warning("[CC] 读取历史会话文件失败，重置: %s", e)
                data = {}

            sessions: list[dict] = data.get(user_id, [])

            # 查找是否已存在该 session_id
            existing = next((s for s in sessions if s["session_id"] == session_id), None)
            if existing:
                existing["working_dir"] = working_dir or existing.get("working_dir", "")
                existing["last_activity"] = now
            else:
                sessions.insert(0, {
                    "session_id": session_id,
                    "working_dir": working_dir,
                    "created_at": now,
                    "last_activity": now,
                    "starred": False,
                })

            # 按最近活跃时间倒序，清理过期会话（超过指定天数未活跃且未收藏）
            sessions.sort(key=lambda s: s["last_activity"], reverse=True)
            cutoff = (
                datetime.datetime.utcnow()
                - datetime.timedelta(days=_SESSION_EXPIRE_DAYS)
            ).isoformat(timespec="seconds")
            data[user_id] = [
                s for s in sessions
                if s.get("starred") or s.get("last_activity", "") >= cutoff
            ]

            # 写回文件（原子操作：先写临时文件，再 rename 替换）
            self._write_file(path, data)

    def toggle_star(self, user_id: str, session_id: str) -> bool | None:
        """切换会话收藏状态，返回新状态；会话不存在时返回 None"""
        path = self._file_path()
        with self._lock:
            try:
                raw_data: dict = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
                data = _normalize_session_index_data(raw_data)
            except Exception:
                return None
            sessions: list[dict] = data.get(user_id, [])
            target = next((s for s in sessions if s["session_id"] == session_id), None)
            if not target:
                return None
            new_starred = not target.get("starred", False)
            target["starred"] = new_starred
            data[user_id] = sessions
            self._write_file(path, data)
            return new_starred

    def _write_file(self, path: pathlib.Path, data: dict) -> None:
        """原子写入会话文件（先写临时文件，再 rename 替换）"""
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            tmp_path = path.with_suffix(".json.tmp")
            tmp_path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
            os.replace(str(tmp_path), str(path))
        except Exception as e:
            logger.error("[CC] 写入历史会话文件失败: %s", e)

    def _prune_sessions(self, sessions: list[dict]) -> list[dict]:
        """按最近活跃时间倒序并清理过期未收藏会话"""
        sessions.sort(key=lambda s: s.get("last_activity", ""), reverse=True)
        cutoff = (
            datetime.datetime.utcnow()
            - datetime.timedelta(days=_SESSION_EXPIRE_DAYS)
        ).isoformat(timespec="seconds")
        return [
            s for s in sessions
            if s.get("starred") or s.get("last_activity", "") >= cutoff
        ]


# ---- 模块级纯函数：不需要 data_dir 和锁 ----


def find_session_jsonl(session_id: str, working_dir: str) -> Optional[pathlib.Path]:
    """定位 Claude Code 会话的 JSONL 文件

    优先按 working_dir 编码路径查找，找不到则全局搜索。
    """
    claude_projects = pathlib.Path.home() / ".claude" / "projects"
    if not claude_projects.exists():
        return None
    # 优先：按 working_dir 构造路径（将 / 全替换为 -）
    if working_dir:
        encoded = working_dir.replace("/", "-")
        candidate = claude_projects / encoded / f"{session_id}.jsonl"
        if candidate.exists():
            return candidate
    # 回退：全局搜索（working_dir 可能已变更或编码规则有差异）
    for path in claude_projects.glob(f"*/{session_id}.jsonl"):
        return path
    return None


def rename_session_on_disk(
    session_id: str,
    working_dir: str,
    new_title: str,
) -> Optional[dict]:
    """向 Claude 会话 JSONL 追加重命名事件，并返回最新元数据"""
    normalized_title = _normalize_session_name(new_title)
    if not session_id or not normalized_title:
        return None

    jsonl_path = find_session_jsonl(session_id, working_dir)
    if not jsonl_path:
        return None

    try:
        with open(jsonl_path, "a", encoding="utf-8") as f:
            for entry in (
                {"type": "custom-title", "customTitle": normalized_title, "sessionId": session_id},
                {"type": "agent-name", "agentName": normalized_title, "sessionId": session_id},
            ):
                f.write(json.dumps(entry, ensure_ascii=False))
                f.write("\n")
    except OSError as e:
        logger.warning("[CC] 写入会话重命名事件失败: %s (%s)", e, jsonl_path)
        return None

    return read_session_metadata(jsonl_path, fallback_working_dir=working_dir)


def scan_working_dir_sessions(working_dir: str) -> list[dict]:
    """扫描指定目录下真实存在的 Claude 会话文件"""
    claude_projects = pathlib.Path.home() / ".claude" / "projects"
    if not claude_projects.exists() or not working_dir:
        return []

    session_dir = claude_projects / working_dir.replace("/", "-")
    if not session_dir.is_dir():
        return []

    sessions: list[dict] = []
    for jsonl_path in session_dir.glob("*.jsonl"):
        metadata = read_session_metadata(jsonl_path, fallback_working_dir=working_dir)
        if metadata:
            sessions.append(metadata)
    sessions.sort(key=lambda s: s.get("last_activity", ""), reverse=True)
    return sessions


def read_session_metadata(
    jsonl_path: pathlib.Path,
    *,
    fallback_working_dir: str = "",
) -> Optional[dict]:
    """读取单个 Claude JSONL 会话文件的展示元数据"""
    session_id = jsonl_path.stem
    working_dir = os.path.realpath(fallback_working_dir) if fallback_working_dir else ""
    custom_title = ""
    latest_user_text = ""
    created_at = ""
    last_activity = ""

    try:
        with open(jsonl_path, encoding="utf-8") as f:
            for raw in f:
                raw = raw.strip()
                if not raw:
                    continue
                try:
                    entry = json.loads(raw)
                except json.JSONDecodeError:
                    continue

                cwd = entry.get("cwd", "")
                if isinstance(cwd, str) and cwd:
                    working_dir = os.path.realpath(cwd)

                entry_session_id = entry.get("sessionId", "")
                if isinstance(entry_session_id, str) and entry_session_id:
                    session_id = entry_session_id

                ts = _normalize_timestamp(
                    entry.get("timestamp")
                    or entry.get("snapshot", {}).get("timestamp", "")
                )
                if ts:
                    if not created_at:
                        created_at = ts
                    last_activity = ts

                if entry.get("type") == "custom-title":
                    title = _normalize_session_name(entry.get("customTitle", ""))
                    if title:
                        custom_title = title

                if entry.get("type") == "user":
                    text = _extract_text_content(entry.get("message", {}).get("content", ""))
                    if text:
                        latest_user_text = text
    except Exception as e:
        logger.warning("[CC] 读取会话元数据失败: %s (%s)", e, jsonl_path)
        return None

    if not created_at or not last_activity:
        try:
            mtime = datetime.datetime.utcfromtimestamp(jsonl_path.stat().st_mtime)
            ts = mtime.isoformat(timespec="seconds")
            created_at = created_at or ts
            last_activity = last_activity or ts
        except OSError:
            pass

    title = (
        custom_title
        or latest_user_text
        or f"会话 {session_id[:8]}…"
    ).strip()
    title = " ".join(title.split())
    if len(title) > _SESSION_TITLE_MAX:
        title = title[:_SESSION_TITLE_MAX] + "…"

    return {
        "session_id": session_id,
        "working_dir": working_dir or fallback_working_dir,
        "title": title,
        "session_name": custom_title,
        "created_at": created_at,
        "last_activity": last_activity,
        "starred": False,
    }


def merge_indexed_sessions_with_real(
    indexed_sessions: list[dict],
    real_sessions: list[dict],
) -> list[dict]:
    """将索引元数据合并到真实会话，仅返回真实存在的会话"""
    indexed_by_id = {
        session.get("session_id", ""): session
        for session in indexed_sessions
        if session.get("session_id")
    }

    merged: list[dict] = []
    for real_session in real_sessions:
        indexed = indexed_by_id.get(real_session["session_id"])
        if indexed:
            merged.append(_merge_session_record(indexed, real_session))
        else:
            merged.append(real_session.copy())
    merged.sort(key=lambda s: s.get("last_activity", ""), reverse=True)
    return merged


def load_recoverable_indexed_sessions(indexed_sessions: list[dict]) -> list[dict]:
    """返回仍可恢复的索引会话（存在真实 JSONL）"""
    sessions: list[dict] = []
    for indexed in indexed_sessions:
        session_id = indexed.get("session_id", "")
        if not session_id:
            continue
        jsonl_path = find_session_jsonl(session_id, indexed.get("working_dir", ""))
        if not jsonl_path:
            continue
        real_session = read_session_metadata(
            jsonl_path,
            fallback_working_dir=indexed.get("working_dir", ""),
        )
        if not real_session:
            continue
        sessions.append(_merge_session_record(indexed, real_session))
    sessions.sort(key=lambda s: s.get("last_activity", ""), reverse=True)
    return sessions


def _merge_session_record(indexed: dict, real: dict) -> dict:
    merged = real.copy()
    merged.update(indexed)
    real_session_name = _normalize_session_name(real.get("session_name", ""))

    if real.get("working_dir"):
        merged["working_dir"] = real["working_dir"]
    merged["created_at"] = _earlier_time(
        indexed.get("created_at", ""),
        real.get("created_at", ""),
    )
    merged["last_activity"] = _later_time(
        indexed.get("last_activity", ""),
        real.get("last_activity", ""),
    )
    merged["session_name"] = real_session_name
    merged["title"] = real.get("title", "") or f"会话 {merged['session_id'][:8]}…"
    merged["starred"] = bool(indexed.get("starred", False))
    return merged


def _normalize_session_index_data(raw_data: object) -> dict:
    if not isinstance(raw_data, dict):
        return {}

    normalized: dict = {}
    for user_id, sessions in raw_data.items():
        if not isinstance(user_id, str) or not isinstance(sessions, list):
            continue

        normalized_sessions = []
        for session in sessions:
            normalized_session = _normalize_session_index_record(session)
            if normalized_session:
                normalized_sessions.append(normalized_session)
        normalized[user_id] = normalized_sessions
    return normalized


def _normalize_session_index_record(raw_session: object) -> Optional[dict]:
    if not isinstance(raw_session, dict):
        return None

    session_id = raw_session.get("session_id", "")
    if not isinstance(session_id, str) or not session_id:
        return None

    working_dir = raw_session.get("working_dir", "")
    if not isinstance(working_dir, str):
        working_dir = ""
    created_at = raw_session.get("created_at", "")
    if not isinstance(created_at, str):
        created_at = ""
    last_activity = raw_session.get("last_activity", "")
    if not isinstance(last_activity, str):
        last_activity = ""

    if not created_at:
        created_at = last_activity
    if not last_activity:
        last_activity = created_at

    return {
        "session_id": session_id,
        "working_dir": os.path.realpath(working_dir) if working_dir else "",
        "created_at": created_at,
        "last_activity": last_activity,
        "starred": bool(raw_session.get("starred", False)),
    }


def _extract_text_content(content: object) -> str:
    if isinstance(content, str):
        return content.strip()
    if isinstance(content, list):
        parts = [
            item.get("text", "")
            for item in content
            if isinstance(item, dict) and item.get("type") == "text"
        ]
        return "\n".join(parts).strip()
    return ""


def _normalize_session_name(raw: object) -> str:
    if not isinstance(raw, str):
        return ""
    return " ".join(raw.split()).strip()


def _normalize_timestamp(raw: str) -> str:
    if not raw or not isinstance(raw, str):
        return ""
    try:
        dt = datetime.datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError:
        return ""
    if dt.tzinfo is not None:
        dt = dt.astimezone(datetime.timezone.utc).replace(tzinfo=None)
    return dt.isoformat(timespec="seconds")


def _later_time(left: str, right: str) -> str:
    left_dt = _parse_iso(left)
    right_dt = _parse_iso(right)
    if left_dt and right_dt:
        return max(left_dt, right_dt).isoformat(timespec="seconds")
    return left or right


def _earlier_time(left: str, right: str) -> str:
    left_dt = _parse_iso(left)
    right_dt = _parse_iso(right)
    if left_dt and right_dt:
        return min(left_dt, right_dt).isoformat(timespec="seconds")
    return left or right


def _parse_iso(raw: str) -> Optional[datetime.datetime]:
    if not raw or not isinstance(raw, str):
        return None
    try:
        dt = datetime.datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError:
        return None
    if dt.tzinfo is not None:
        dt = dt.astimezone(datetime.timezone.utc).replace(tzinfo=None)
    return dt


def parse_session_rounds(
    jsonl_path: pathlib.Path, n: int
) -> list[tuple[str, str]]:
    """解析 JSONL，返回最后 n 轮 (user_text, assistant_text) 对

    跳过 progress、tool_use、thinking 等非文本条目。
    """
    rounds: list[tuple[str, str]] = []
    pending_user: Optional[str] = None

    try:
        with open(jsonl_path, encoding="utf-8") as f:
            for raw in f:
                raw = raw.strip()
                if not raw:
                    continue
                try:
                    entry = json.loads(raw)
                except json.JSONDecodeError:
                    continue

                msg_type = entry.get("type")
                if msg_type == "user":
                    content = entry.get("message", {}).get("content", "")
                    if isinstance(content, str):
                        text = content.strip()
                        if text:
                            pending_user = text
                    elif isinstance(content, list):
                        parts = [
                            c.get("text", "") for c in content
                            if c.get("type") == "text"
                        ]
                        text = "\n".join(parts).strip()
                        # 过滤工具调用结果（tool_result 类型的 user 消息无文本内容）
                        if text:
                            pending_user = text
                elif msg_type == "assistant" and pending_user is not None:
                    content = entry.get("message", {}).get("content", [])
                    if isinstance(content, list):
                        parts = [
                            c.get("text", "") for c in content
                            if c.get("type") == "text"
                        ]
                        assistant_text = "\n".join(parts).strip()
                        if assistant_text:
                            rounds.append((pending_user, assistant_text))
                            pending_user = None
    except Exception as e:
        logger.warning("[CC] 读取会话历史失败: %s", e)

    return rounds[-n:]
