"""Local management CLI for clfeishu."""

from __future__ import annotations

import argparse
import json
import os
import pathlib
import subprocess
import sys


APP_NAME = "clfeishu"
BASH_COMPLETION_MARKER_START = "# >>> clfeishu bash completion >>>"
BASH_COMPLETION_MARKER_END = "# <<< clfeishu bash completion <<<"
ZSH_COMPLETION_MARKER_START = "# >>> clfeishu zsh completion >>>"
ZSH_COMPLETION_MARKER_END = "# <<< clfeishu zsh completion <<<"


class _HelpFormatter(argparse.RawTextHelpFormatter, argparse.ArgumentDefaultsHelpFormatter):
    pass


def _service_name() -> str:
    return os.environ.get("CLFEISHU_SERVICE_NAME", APP_NAME).strip() or APP_NAME


def _install_dir() -> pathlib.Path:
    raw = os.environ.get("CLFEISHU_INSTALL_DIR", "").strip()
    if raw:
        return pathlib.Path(raw).expanduser()
    return pathlib.Path(__file__).resolve().parents[1]


def _config_dir() -> pathlib.Path:
    raw = os.environ.get("CLFEISHU_CONFIG_DIR", "").strip()
    if raw:
        return pathlib.Path(raw).expanduser()
    return pathlib.Path.home() / ".config" / APP_NAME


def _data_dir() -> pathlib.Path:
    raw = os.environ.get("CLFEISHU_DATA_DIR", "").strip()
    if raw:
        return pathlib.Path(raw).expanduser()
    return pathlib.Path.home() / ".local" / "share" / APP_NAME


def _venv_dir() -> pathlib.Path:
    raw = os.environ.get("CLFEISHU_VENV_DIR", "").strip()
    if raw:
        return pathlib.Path(raw).expanduser()
    return _data_dir() / ".venv"


def _completion_dir() -> pathlib.Path:
    raw = os.environ.get("CLFEISHU_COMPLETION_DIR", "").strip()
    if raw:
        return pathlib.Path(raw).expanduser()
    return _config_dir() / "shell-completion"


def _wrapper_path() -> pathlib.Path:
    return pathlib.Path.home() / ".local" / "bin" / APP_NAME


def _systemd_unit_path() -> pathlib.Path:
    return pathlib.Path.home() / ".config" / "systemd" / "user" / f"{_service_name()}.service"


def _run(*args: str, check: bool = True) -> subprocess.CompletedProcess[str]:
    return subprocess.run(args, check=check, text=True)


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog=APP_NAME,
        description="clfeishu 本地管理命令。",
        formatter_class=_HelpFormatter,
    )
    subparsers = parser.add_subparsers(dest="command", required=True, title="commands", metavar="command")

    subparsers.add_parser("start", help="启动 systemd 用户服务。")
    subparsers.add_parser("stop", help="停止 systemd 用户服务。")
    subparsers.add_parser("restart", help="重启 systemd 用户服务。")
    status = subparsers.add_parser("status", help="查看 systemd 用户服务状态。")
    status.add_argument("--no-pager", action="store_true", help="传给 systemctl status --no-pager。")
    log = subparsers.add_parser("log", help="查看服务日志。")
    log.add_argument("-n", "--lines", type=int, default=100, help="初始显示日志行数。")
    log.add_argument("--no-follow", action="store_true", help="只显示当前日志，不持续跟随。")
    subparsers.add_parser("run", help="前台运行机器人，不经过 systemd。")
    config = subparsers.add_parser("config", help="打开配置文件。")
    config.add_argument(
        "target",
        nargs="?",
        choices=("system", "claude"),
        help="要打开的配置文件；省略时交互选择。",
    )
    uninstall = subparsers.add_parser("uninstall", help="卸载服务、管理命令和 shell completion，保留配置和数据。")
    uninstall.add_argument("-y", "--yes", action="store_true", help="跳过确认提示。")
    purge = subparsers.add_parser("purge", help="彻底清除服务、管理命令、completion、配置和数据。")
    purge.add_argument("-y", "--yes", action="store_true", help="跳过确认提示。")

    return parser


def _subcommand_names(parser: argparse.ArgumentParser) -> list[str]:
    for action in parser._actions:
        if isinstance(action, argparse._SubParsersAction):
            return [name for name in action.choices if not name.startswith("__")]
    return []


def _completion_candidates(words: list[str], cword: int) -> list[str]:
    parser = _build_parser()
    cword = max(cword, 0)
    current = words[cword] if cword < len(words) else ""
    positionals = [word for word in words[1:cword] if not word.startswith("-")]
    command = positionals[0] if positionals else ""

    if not command:
        return _filter_candidates(current, _subcommand_names(parser))
    if command == "config" and len(positionals) == 1 and not current.startswith("-"):
        return _filter_candidates(current, ["system", "claude"])
    if command == "status" and current.startswith("-"):
        return _filter_candidates(current, ["--no-pager", "--help"])
    if command == "log" and current.startswith("-"):
        return _filter_candidates(current, ["--lines", "--no-follow", "--help"])
    if command in {"uninstall", "purge"} and current.startswith("-"):
        return _filter_candidates(current, ["--yes", "--help"])
    return []


def _filter_candidates(current: str, candidates: list[str]) -> list[str]:
    return [candidate for candidate in candidates if candidate.startswith(current)]


def _print_completions(args: argparse.Namespace) -> int:
    for candidate in _completion_candidates(list(args.words), int(args.cword)):
        print(candidate)
    return 0


def _confirm(message: str, *, yes: bool) -> bool:
    if yes:
        return True
    answer = input(f"{message} [y/N] ").strip()
    return answer in {"y", "Y"}


def _remove_hook() -> None:
    settings_path = pathlib.Path.home() / ".claude" / "settings.json"
    if not settings_path.exists():
        return
    try:
        settings = json.loads(settings_path.read_text(encoding="utf-8"))
    except Exception as exc:
        print(f"  [警告] 清理 Claude hook 失败: {exc}", file=sys.stderr)
        return
    hooks = settings.get("hooks", {})
    pre_hooks = hooks.get("PreToolUse", [])
    new_pre_hooks = [
        rule for rule in pre_hooks
        if not any("permission_hook.sh" in hook.get("command", "") for hook in rule.get("hooks", []))
    ]
    if len(new_pre_hooks) == len(pre_hooks):
        return
    hooks["PreToolUse"] = new_pre_hooks
    if not hooks["PreToolUse"]:
        del hooks["PreToolUse"]
    settings["hooks"] = hooks
    settings_path.write_text(json.dumps(settings, indent=2, ensure_ascii=False), encoding="utf-8")
    print("  ✓ 已从 ~/.claude/settings.json 移除 clfeishu hook")


def _remove_marked_block(text: str, start_marker: str, end_marker: str) -> str:
    while True:
        start = text.find(start_marker)
        if start < 0:
            return text
        end = text.find(end_marker, start)
        if end < 0:
            return text[:start]
        end += len(end_marker)
        if end < len(text) and text[end] == "\n":
            end += 1
        text = text[:start] + text[end:]


def _remove_shell_completions() -> None:
    completion_dir = _completion_dir()
    for path in (
        completion_dir / "clfeishu.bash",
        completion_dir / "clfeishu.zsh",
    ):
        path.unlink(missing_ok=True)
    try:
        completion_dir.rmdir()
    except OSError:
        pass

    for path, start_marker, end_marker in (
        (pathlib.Path.home() / ".bashrc", BASH_COMPLETION_MARKER_START, BASH_COMPLETION_MARKER_END),
        (pathlib.Path.home() / ".zshrc", ZSH_COMPLETION_MARKER_START, ZSH_COMPLETION_MARKER_END),
    ):
        if not path.exists():
            continue
        original = path.read_text(encoding="utf-8")
        updated = _remove_marked_block(original, start_marker, end_marker)
        if updated != original:
            path.write_text(updated, encoding="utf-8")


def _config_file_for_target(target: str) -> pathlib.Path:
    if target == "system":
        return _config_dir() / "system.yaml"
    if target == "claude":
        return _config_dir() / "claude_code.yaml"
    raise ValueError(f"未知配置目标: {target}")


def _handle_config(target: str | None) -> int:
    selected = target
    if not selected:
        print(f"配置目录: {_config_dir()}")
        print("  system       飞书应用凭证（app_id / app_secret）")
        print("  claude       Claude Code 插件参数")
        print("")
        choice = input("打开哪个文件？[1] system  [2] claude  (Enter 取消) ").strip()
        selected = {"1": "system", "2": "claude"}.get(choice, "")
        if not selected:
            print("已取消。")
            return 0

    editor = os.environ.get("VISUAL") or os.environ.get("EDITOR") or "nano"
    os.execvp(editor, [editor, str(_config_file_for_target(selected))])
    return 0


def _handle_run() -> int:
    env = os.environ.copy()
    env["CLFEISHU_CONFIG_DIR"] = str(_config_dir())
    env["CLFEISHU_DATA_DIR"] = str(_data_dir())
    os.chdir(_data_dir())
    os.execve(str(_venv_dir() / "bin" / "python"), [str(_venv_dir() / "bin" / "python"), "-m", "bot"], env)
    return 0


def _handle_uninstall(*, purge: bool, yes: bool) -> int:
    if purge:
        print("即将彻底清除 clfeishu 所有数据，将删除以下内容：")
    else:
        print("即将卸载 clfeishu，将删除以下内容：")
    print(f"  systemd 服务:  {_systemd_unit_path()}")
    print(f"  管理命令:      {_wrapper_path()}")
    print(f"  shell completion: {_completion_dir()}")
    if purge:
        print(f"  配置目录:      {_config_dir()}  （含飞书凭证）")
        print(f"  数据目录:      {_data_dir()}  （含 venv、会话历史）")
    else:
        print("")
        print("以下内容不会删除（使用 purge 可一并清除）：")
        print(f"  配置目录:      {_config_dir()}")
        print(f"  数据目录:      {_data_dir()}  （含 venv、会话历史）")
    print(f"  项目源码保留:  {_install_dir()}")
    print("")
    if not _confirm("确认继续？", yes=yes):
        print("已取消。")
        return 0

    service_name = _service_name()
    _run("systemctl", "--user", "stop", service_name, check=False)
    _run("systemctl", "--user", "disable", service_name, check=False)
    _systemd_unit_path().unlink(missing_ok=True)
    _run("systemctl", "--user", "daemon-reload", check=False)
    _remove_hook()
    _remove_shell_completions()
    _wrapper_path().unlink(missing_ok=True)
    if purge:
        import shutil

        shutil.rmtree(_config_dir(), ignore_errors=True)
        shutil.rmtree(_data_dir(), ignore_errors=True)
        print("已彻底清除。")
    else:
        print("卸载完成。配置和数据已保留，重新安装只需运行：")
        print(f"  bash {_install_dir() / 'install.sh'}")
    return 0


def main(argv: list[str] | None = None) -> None:
    raw_argv = list(sys.argv[1:] if argv is None else argv)
    if raw_argv and raw_argv[0] == "__complete":
        complete_parser = argparse.ArgumentParser(prog=f"{APP_NAME} __complete", add_help=False)
        complete_parser.add_argument("--cword", type=int, required=True)
        complete_parser.add_argument("words", nargs=argparse.REMAINDER)
        raise SystemExit(_print_completions(complete_parser.parse_args(raw_argv[1:])))

    parser = _build_parser()
    args = parser.parse_args(raw_argv)

    if args.command == "start":
        raise SystemExit(_run("systemctl", "--user", "start", _service_name()).returncode)
    if args.command == "stop":
        raise SystemExit(_run("systemctl", "--user", "stop", _service_name()).returncode)
    if args.command == "restart":
        raise SystemExit(_run("systemctl", "--user", "restart", _service_name()).returncode)
    if args.command == "status":
        command = ["systemctl", "--user", "status", _service_name()]
        if args.no_pager:
            command.append("--no-pager")
        raise SystemExit(_run(*command, check=False).returncode)
    if args.command == "log":
        command = ["journalctl", "--user", "-u", _service_name(), "-n", str(args.lines), "--output=cat"]
        if not args.no_follow:
            command.append("-f")
        raise SystemExit(_run(*command, check=False).returncode)
    if args.command == "run":
        raise SystemExit(_handle_run())
    if args.command == "config":
        raise SystemExit(_handle_config(args.target))
    if args.command == "uninstall":
        raise SystemExit(_handle_uninstall(purge=False, yes=args.yes))
    if args.command == "purge":
        raise SystemExit(_handle_uninstall(purge=True, yes=args.yes))

    parser.print_usage(sys.stderr)
    raise SystemExit(2)


if __name__ == "__main__":
    main()
