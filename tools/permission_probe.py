#!/usr/bin/env python3
"""
权限放行探针脚本

用途：
1. 直接调用 bot/permission_hook.sh
2. 使用伪造的权限服务端口区分：
   - rc=0: hook 在本地直接自动放行
   - rc=2: hook 未自动放行，尝试走权限服务后被故意阻断
3. 内置一组典型案例，也支持用户追加自定义命令

示例：
    python3 tools/permission_probe.py
    python3 tools/permission_probe.py --cmd "grep foo README.md >/dev/null 2>&1"
    python3 tools/permission_probe.py --case bash_write_redirect
    python3 tools/permission_probe.py --tool Write --input-json '{"file_path":"a.txt"}'
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any


FAKE_PORT = 65534
FAKE_TIMEOUT = 1


@dataclass(frozen=True)
class ProbeCase:
    case_id: str
    title: str
    tool_name: str
    tool_input: dict[str, Any]
    note: str = ""


def repo_root() -> Path:
    return Path(__file__).resolve().parents[1]


def hook_path() -> Path:
    return repo_root() / "bot" / "permission_hook.sh"


def builtin_cases() -> list[ProbeCase]:
    return [
        ProbeCase(
            "read_tool",
            "Read 工具自动放行",
            "Read",
            {"file_path": "README.md"},
            "只读工具白名单。",
        ),
        ProbeCase(
            "glob_tool",
            "Glob 工具自动放行",
            "Glob",
            {"pattern": "bot/*.py"},
            "只读工具白名单。",
        ),
        ProbeCase(
            "grep_tool",
            "Grep 工具自动放行",
            "Grep",
            {"pattern": "Claude", "path": "README.md"},
            "只读工具白名单。",
        ),
        ProbeCase(
            "todowrite_tool",
            "TodoWrite 自动放行",
            "TodoWrite",
            {"todos": [{"content": "demo", "status": "pending"}]},
            "内部工具白名单。",
        ),
        ProbeCase(
            "bash_ls",
            "Bash 只读命令",
            "Bash",
            {"command": "ls -la"},
            "白名单只读 Bash。",
        ),
        ProbeCase(
            "bash_chain_and",
            "Bash 只读链式命令 &&",
            "Bash",
            {"command": "cat README.md && grep feishu README.md"},
            "只要每段都是白名单只读命令，就自动放行。",
        ),
        ProbeCase(
            "bash_chain_or",
            "Bash 只读链式命令 ||",
            "Bash",
            {"command": "which rg || type rg"},
            "只要每段都是白名单只读命令，就自动放行。",
        ),
        ProbeCase(
            "bash_stdout_devnull",
            "stdout 重定向到 /dev/null",
            "Bash",
            {"command": "grep foo README.md >/dev/null"},
            "输出丢弃到 /dev/null 不算持久写入。",
        ),
        ProbeCase(
            "bash_stderr_devnull",
            "stderr 重定向到 /dev/null",
            "Bash",
            {"command": "grep foo README.md 2>/dev/null"},
            "stderr 丢弃到 /dev/null 不算持久写入。",
        ),
        ProbeCase(
            "bash_silent_both",
            "stdout/stderr 静默到 /dev/null",
            "Bash",
            {"command": "grep foo README.md >/dev/null 2>&1"},
            "常见静默写法，仍自动放行。",
        ),
        ProbeCase(
            "bash_find_pipe",
            "find + pipe + /dev/null",
            "Bash",
            {"command": "find . -name '*.py' | grep handler >/dev/null"},
            "find 无危险 flag 时视为只读。",
        ),
        ProbeCase(
            "bash_write_redirect",
            "输出重定向到普通文件",
            "Bash",
            {"command": "cat README.md > out.txt"},
            "应被拦截，因为会写文件。",
        ),
        ProbeCase(
            "bash_append_redirect",
            "追加重定向到普通文件",
            "Bash",
            {"command": "echo hi >> out.txt"},
            "应被拦截，因为会写文件。",
        ),
        ProbeCase(
            "bash_sed_i",
            "非白名单命令即使 >/dev/null 也不放行",
            "Bash",
            {"command": "sed -i 's/a/b/' README.md >/dev/null"},
            "命令本体会改文件，因此不能因为 /dev/null 放宽。",
        ),
        ProbeCase(
            "bash_python_write",
            "脚本写文件即使 >/dev/null 也不放行",
            "Bash",
            {"command": "python3 -c 'open(\"x\",\"w\").write(\"1\")' >/dev/null"},
            "命令本体未知且可能写文件，应走权限流程。",
        ),
        ProbeCase(
            "bash_command_subst",
            "命令替换阻断自动放行",
            "Bash",
            {"command": "ls $(pwd)"},
            "命令替换属于高风险 shell 语法，不自动放行。",
        ),
        ProbeCase(
            "write_tool",
            "Write 工具不自动放行",
            "Write",
            {"file_path": "demo.txt", "content": "hello"},
            "应走权限流程。",
        ),
        ProbeCase(
            "edit_tool",
            "Edit 工具不自动放行",
            "Edit",
            {"file_path": "README.md", "old_string": "feishu-cc", "new_string": "feishu-cc"},
            "应走权限流程。",
        ),
    ]


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="探测 permission_hook 的自动放行边界")
    parser.add_argument(
        "--list",
        action="store_true",
        help="只列出内置案例，不执行",
    )
    parser.add_argument(
        "--case",
        action="append",
        default=[],
        help="只运行指定案例 ID，可重复传入",
    )
    parser.add_argument(
        "--no-builtin",
        action="store_true",
        help="不运行内置案例，只执行 --cmd / --tool 指定的自定义探测",
    )
    parser.add_argument(
        "--cmd",
        action="append",
        default=[],
        help="追加一条自定义 Bash 命令进行探测，可重复传入",
    )
    parser.add_argument(
        "--tool",
        help="运行一条自定义工具请求，例如 Read / Write / Bash",
    )
    parser.add_argument(
        "--input-json",
        default="{}",
        help="与 --tool 配套使用的 tool_input JSON 字符串",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        help="以 JSON 输出结果",
    )
    return parser.parse_args()


def selected_cases(args: argparse.Namespace) -> list[ProbeCase]:
    cases = [] if args.no_builtin else builtin_cases()
    if args.case:
        if args.no_builtin:
            raise SystemExit("--no-builtin 与 --case 不能同时使用")
        wanted = set(args.case)
        cases = [case for case in cases if case.case_id in wanted]
        missing = sorted(wanted - {case.case_id for case in cases})
        if missing:
            raise SystemExit(f"未找到案例: {', '.join(missing)}")

    for index, cmd in enumerate(args.cmd, 1):
        cases.append(
            ProbeCase(
                f"custom_bash_{index}",
                f"自定义 Bash {index}",
                "Bash",
                {"command": cmd},
                "来自 --cmd。",
            )
        )

    if args.tool:
        try:
            tool_input = json.loads(args.input_json)
        except json.JSONDecodeError as exc:
            raise SystemExit(f"--input-json 不是合法 JSON: {exc}") from exc
        if not isinstance(tool_input, dict):
            raise SystemExit("--input-json 必须是 JSON object")
        cases.append(
            ProbeCase(
                "custom_tool",
                f"自定义工具 {args.tool}",
                args.tool,
                tool_input,
                "来自 --tool/--input-json。",
            )
        )

    if not cases:
        raise SystemExit("没有可执行的探测案例；可直接运行内置案例，或使用 --no-builtin 配合 --cmd/--tool")

    return cases


def classify_result(returncode: int) -> str:
    if returncode == 0:
        return "AUTO_ALLOW"
    if returncode == 2:
        return "INTERCEPTED"
    return "UNEXPECTED"


def run_case(case: ProbeCase, fake_data_dir: Path) -> dict[str, Any]:
    payload = {
        "session_id": "probe-session",
        "tool_name": case.tool_name,
        "tool_input": case.tool_input,
    }
    proc = subprocess.run(
        ["bash", str(hook_path())],
        input=json.dumps(payload, ensure_ascii=False),
        text=True,
        capture_output=True,
        cwd=repo_root(),
        env={**os.environ, "FEISHU_CC_DATA_DIR": str(fake_data_dir)},
    )
    stderr_lines = [line for line in proc.stderr.splitlines() if line.strip()]
    stdout_lines = [line for line in proc.stdout.splitlines() if line.strip()]
    return {
        "case_id": case.case_id,
        "title": case.title,
        "tool_name": case.tool_name,
        "tool_input": case.tool_input,
        "note": case.note,
        "returncode": proc.returncode,
        "classification": classify_result(proc.returncode),
        "stdout_last": stdout_lines[-1] if stdout_lines else "",
        "stderr_last": stderr_lines[-1] if stderr_lines else "",
    }


def print_list(cases: list[ProbeCase]) -> None:
    for case in cases:
        print(f"{case.case_id:24} {case.title}")


def print_human(results: list[dict[str, Any]]) -> None:
    print("permission_hook 探针")
    print(f"仓库: {repo_root()}")
    print(f"Hook: {hook_path()}")
    print(f"伪造权限服务端口: {FAKE_PORT} (用于区分自动放行与权限拦截)")
    print("")

    for result in results:
        title = result["title"]
        case_id = result["case_id"]
        classification = result["classification"]
        returncode = result["returncode"]
        tool_name = result["tool_name"]
        print(f"[{classification}] rc={returncode}  {case_id}  {title}")
        print(f"  tool: {tool_name}")
        print(f"  input: {json.dumps(result['tool_input'], ensure_ascii=False)}")
        if result["note"]:
            print(f"  note: {result['note']}")
        if result["stdout_last"]:
            print(f"  stdout: {result['stdout_last']}")
        if result["stderr_last"]:
            print(f"  stderr: {result['stderr_last']}")
        print("")

    allow_count = sum(1 for item in results if item["classification"] == "AUTO_ALLOW")
    intercept_count = sum(1 for item in results if item["classification"] == "INTERCEPTED")
    unexpected_count = len(results) - allow_count - intercept_count
    print(
        f"总结: AUTO_ALLOW={allow_count}, "
        f"INTERCEPTED={intercept_count}, UNEXPECTED={unexpected_count}"
    )


def main() -> int:
    args = parse_args()
    cases = selected_cases(args)

    if args.list:
        print_list(cases)
        return 0

    if not hook_path().is_file():
        raise SystemExit(f"未找到 hook 脚本: {hook_path()}")

    with tempfile.TemporaryDirectory(prefix="feishu-cc-probe-") as td:
        fake_data_dir = Path(td)
        (fake_data_dir / ".feishu_perm_port").write_text(str(FAKE_PORT), encoding="utf-8")
        (fake_data_dir / ".feishu_perm_timeout").write_text(str(FAKE_TIMEOUT), encoding="utf-8")
        results = [run_case(case, fake_data_dir) for case in cases]

    if args.json:
        print(json.dumps(results, ensure_ascii=False, indent=2))
    else:
        print_human(results)
    return 0


if __name__ == "__main__":
    sys.exit(main())
