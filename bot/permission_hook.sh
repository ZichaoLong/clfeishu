#!/bin/bash
# Claude Code PreToolUse Hook 脚本
#
# 由 Claude Code 在工具调用前自动调用（PreToolUse 事件）。
# 从 stdin 读取权限请求 JSON，通过 curl 转发给飞书机器人的本地交互服务器，
# 阻塞等待用户在飞书中确认、回答或审批。
#
# 退出码:
#   0 = 允许工具调用继续
#   2 = 拒绝工具调用（stderr 内容反馈给 Claude）
#
# 是否真正劫持由权限服务器的 session 注册状态决定，而非环境变量：
# - feishu-cc 启动 claude 子进程前注册 session_id，任务结束后注销；
# - 服务器对未注册的 session 直接返回 allow，hook 对本地交互式 CLI 完全透明；
# - FEISHU_CC_DATA_DIR 由 cc_handler.py 注入，仅用于告知 hook 端口文件位置，
#   未注入时使用默认路径，行为不变。

set -euo pipefail

# 读取 stdin（权限请求 JSON）必须最先完成，stdin 只能读取一次
INPUT=$(cat)

# 端口文件位置：FEISHU_CC_DATA_DIR 可覆盖默认路径（用于自定义数据目录场景）
DATA_DIR="${FEISHU_CC_DATA_DIR:-$HOME/.local/share/feishu-cc}"

# 日志文件（数据目录不存在时写入失败会被静默忽略）
LOG_FILE="${DATA_DIR}/feishu_hook.log"

_log() {
    echo "[$(date '+%Y-%m-%d %H:%M:%S')] $*" >> "$LOG_FILE" 2>/dev/null || true
}

_is_safe_auto_allow_bash() {
    python3 - "$1" <<'PYEOF'
import shlex
import sys

cmd = sys.argv[1]
if not cmd.strip():
    sys.exit(1)

# 保守策略：带换行、命令替换、反引号的命令不走自动放行。
if any(ch in cmd for ch in ("\n", "\r", "`")) or "$(" in cmd:
    sys.exit(1)

try:
    lexer = shlex.shlex(cmd, posix=True, punctuation_chars="();<>|&")
    lexer.whitespace_split = True
    tokens = list(lexer)
except ValueError:
    sys.exit(1)

if not tokens:
    sys.exit(1)

segment_separators = {"&&", "||", ";", "|"}
blocked_tokens = {"&", "(", ")"}
input_redirs = {"<", "<<", "<<<"}
null_output_redirs = {">", ">>"}
blocked_find_flags = {"-exec", "-execdir", "-delete", "-ok", "-okdir"}
readonly_cmds = {"ls", "pwd", "cat", "echo", "grep", "which", "type", "command", "true", "false"}


def is_write_redir(tok: str) -> bool:
    return bool(tok) and ">" in tok and set(tok) <= set("><&|")


def segment_is_safe(segment: list[str]) -> bool:
    if not segment:
        return False

    argv: list[str] = []
    i = 0
    while i < len(segment):
        tok = segment[i]
        next_tok = segment[i + 1] if i + 1 < len(segment) else ""
        next2_tok = segment[i + 2] if i + 2 < len(segment) else ""

        if tok in blocked_tokens:
            return False

        # 输出重定向到 /dev/null 不产生持久写入，可视为安全的降噪写法。
        if tok in null_output_redirs and next_tok == "/dev/null":
            i += 2
            continue
        if tok.isdigit() and next_tok in null_output_redirs and next2_tok == "/dev/null":
            i += 3
            continue

        # fd 复制重定向只在现有文件描述符之间转发输出，不产生持久写入。
        if tok == ">&" and next_tok.isdigit():
            i += 2
            continue
        if tok.isdigit() and next_tok == ">&" and next2_tok.isdigit():
            i += 3
            continue

        if is_write_redir(tok):
            return False

        # 显式 fd 输入重定向，如 0< file
        if tok.isdigit() and next_tok in input_redirs:
            if i + 2 >= len(segment):
                return False
            i += 3
            continue

        if tok in input_redirs:
            if i + 1 >= len(segment):
                return False
            i += 2
            continue

        argv.append(tok)
        i += 1

    if not argv:
        return False

    name = argv[0]
    if name in readonly_cmds:
        return True

    if name == "find":
        return not any(tok in blocked_find_flags for tok in argv[1:])

    return False


segments: list[list[str]] = [[]]
for tok in tokens:
    if tok in segment_separators:
        if not segments[-1]:
            sys.exit(1)
        segments.append([])
    else:
        segments[-1].append(tok)

if not segments[-1]:
    sys.exit(1)

if all(segment_is_safe(segment) for segment in segments):
    sys.exit(0)

sys.exit(1)
PYEOF
}

# 提取 tool_name 和 session_id 用于日志（python3 解析，失败则显示原始）
TOOL_NAME=$(echo "$INPUT" | python3 -c "import sys,json; d=json.load(sys.stdin); print(d.get('tool_name','unknown'))" 2>/dev/null) || TOOL_NAME="unknown"
SESSION_ID=$(echo "$INPUT" | python3 -c "import sys,json; d=json.load(sys.stdin); print(d.get('session_id','')[:8])" 2>/dev/null) || SESSION_ID="unknown"

_log "=== 权限请求: tool=${TOOL_NAME}, session=${SESSION_ID} ==="

# 安全工具白名单：只读工具和非交互内部工具无需飞书卡片确认
# 注意：ExitPlanMode / EnterPlanMode 不在此列，需要走权限服务器处理
case "$TOOL_NAME" in
    Read|Glob|Grep|TodoWrite)
        _log "只读/内部工具 (${TOOL_NAME})，自动放行"
        exit 0
        ;;
esac

# Bash 工具：仅对“由只读白名单命令组成”的简单命令链自动放行。
# 允许 && / || / ; / | 连接多个只读段，但输出重定向、后台执行、
# 命令替换、分组等高风险 shell 语法仍会转人工确认。
if [ "$TOOL_NAME" = "Bash" ]; then
    BASH_CMD=$(echo "$INPUT" | python3 -c \
        "import sys,json; d=json.load(sys.stdin); print(d.get('tool_input',{}).get('command',''))" \
        2>/dev/null) || BASH_CMD=""
    if _is_safe_auto_allow_bash "$BASH_CMD"; then
        _log "只读 Bash 命令链，自动放行: ${BASH_CMD}"
        exit 0
    else
        _log "Bash 命令未命中自动放行白名单，转人工确认: ${BASH_CMD}"
    fi
fi

# 读取端口号：文件不存在说明飞书 Bot 未运行，直接允许
PORT_FILE="${DATA_DIR}/.feishu_perm_port"
if [ ! -f "$PORT_FILE" ]; then
    _log "端口文件不存在 (${PORT_FILE})，直接允许"
    exit 0
fi
PORT=$(cat "$PORT_FILE")
_log "端口文件读取成功: port=${PORT}"

# 读取 hook 等待上限：由机器人进程写入，需覆盖最长的交互式权限等待时间
# curl --max-time 需设置为 hook 等待上限 + 10 秒，留余量给服务器返回响应
TIMEOUT_FILE="${DATA_DIR}/.feishu_perm_timeout"
if [ -f "$TIMEOUT_FILE" ]; then
    HOOK_WAIT_LIMIT=$(cat "$TIMEOUT_FILE")
else
    HOOK_WAIT_LIMIT=900  # 覆盖默认的普通权限/AskUserQuestion/ExitPlanMode 最长等待
fi
CURL_MAX_TIME=$((HOOK_WAIT_LIMIT + 10))
_log "超时配置: hook_wait_limit=${HOOK_WAIT_LIMIT}s, curl_max_time=${CURL_MAX_TIME}s"

# curl 错误日志文件（超过 100KB 时自动截断，避免无限增长）
CURL_ERR_FILE="${DATA_DIR}/feishu_hook_curl_err.log"
if [ -f "$CURL_ERR_FILE" ] && [ "$(stat -c%s "$CURL_ERR_FILE" 2>/dev/null || echo 0)" -gt 102400 ]; then
    tail -100 "$CURL_ERR_FILE" > "${CURL_ERR_FILE}.trim" && mv "${CURL_ERR_FILE}.trim" "$CURL_ERR_FILE"
fi

# 转发请求到权限确认服务器（阻塞等待响应）
_log "发送请求到权限服务器 http://127.0.0.1:${PORT}/permission-request ..."
CURL_EXIT=0
RESPONSE=$(echo "$INPUT" | curl -sS --max-time "$CURL_MAX_TIME" \
    -X POST \
    -H "Content-Type: application/json" \
    -d @- \
    "http://127.0.0.1:${PORT}/permission-request" 2>>"$CURL_ERR_FILE") || CURL_EXIT=$?

if [ $CURL_EXIT -ne 0 ]; then
    CURL_ERR=$(tail -1 "$CURL_ERR_FILE" 2>/dev/null || true)
    _log "curl 失败: exit=${CURL_EXIT}, err=${CURL_ERR}"
fi

# curl 失败处理：区分超时（服务器可达但等待过久）与连接失败（服务器未运行）
if [ -z "$RESPONSE" ]; then
    if [ $CURL_EXIT -eq 28 ]; then
        # exit 28 = 超时：服务器可达但在 hook 等待上限内未响应，拒绝操作以保证安全
        _log "curl 超时 (exit=28)，等待交互响应超时，拒绝操作"
        echo "权限服务响应超时（hook 等待上限 ${HOOK_WAIT_LIMIT}s），操作已拒绝" >&2
        exit 2
    fi
    # 端口文件存在但服务器不可达（连接拒绝等）：
    # 说明 bot 声称在管理权限但服务器异常，拒绝操作以保证安全（fail-close）
    _log "端口文件存在但服务器不可达 (exit=${CURL_EXIT})，拒绝操作（fail-close）"
    echo "权限服务器不可达（端口 ${PORT}），操作已拒绝。请检查机器人状态。" >&2
    exit 2
fi

_log "收到响应: ${RESPONSE}"

# 解析决策（使用 Python3 解析 JSON，避免依赖 jq）
DECISION=$(echo "$RESPONSE" | python3 -c "import sys,json; d=json.load(sys.stdin); print(d.get('decision','deny'))" 2>/dev/null) || DECISION="deny"
REASON=$(echo "$RESPONSE" | python3 -c "import sys,json; d=json.load(sys.stdin); print(d.get('reason',''))" 2>/dev/null) || REASON=""

_log "解析结果: decision=${DECISION}, reason=${REASON}"

if [ "$DECISION" = "allow" ]; then
    _log "决策: 允许 (reason=${REASON})"
    # 若未来 allow 决策携带附加说明，则输出到 stdout 供 Claude 读取。
    if [ -n "$REASON" ]; then
        echo "$REASON"
    fi
    exit 0
else
    _log "决策: 拒绝 (reason=${REASON})"
    if [ -n "$REASON" ]; then
        echo "$REASON" >&2
    else
        echo "用户拒绝了此操作" >&2
    fi
    exit 2
fi
