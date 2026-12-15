"""宿主进程退出后的事实桥接，不负责发起或推进任何 Loop 工作。"""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import TextIO

from auto_engineering.host.process_identity import (
    process_is_running,
    process_start_identity,
)
from auto_engineering.host.runtime_driver import HostRunLeaseStore
from auto_engineering.host.stop_report import (
    HOST_PROVIDER_USAGE_LIMIT,
    classify_host_observation,
    handle_host_session_end,
)


def _last_json_object(path: Path) -> dict[str, object] | None:
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except (OSError, UnicodeDecodeError):
        return None
    for line in reversed(lines):
        try:
            value = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(value, dict):
            return value
    return None


def _termination_reason_from_value(value: object) -> str | None:
    """从宿主流中识别有限的结构化终止原因，不信任自由文本。"""

    if not isinstance(value, Mapping):
        return None
    for key in ("result", "text"):
        classified = classify_host_observation(value.get(key))
        if classified is not None:
            return classified
    content = value.get("content")
    if isinstance(content, Sequence) and not isinstance(content, (str, bytes, bytearray)):
        for item in reversed(content):
            nested = _termination_reason_from_value(item)
            if nested is not None:
                return nested
    for key in ("terminal_reason", "stop_reason"):
        candidate = value.get(key)
        if isinstance(candidate, str) and candidate:
            return candidate
    error_code = value.get("error_code")
    if isinstance(error_code, str) and error_code:
        return error_code
    item = value.get("item")
    if isinstance(item, Mapping):
        nested = _termination_reason_from_value(item)
        if nested is not None:
            return nested
    text = value.get("text")
    if isinstance(text, str) and text.startswith("{"):
        try:
            nested = json.loads(text)
        except json.JSONDecodeError:
            return None
        return _termination_reason_from_value(nested)
    return None


def _stream_termination_reason(path: Path) -> str | None:
    """按宿主输出的时间逆序读取最近终止信号。"""

    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except (OSError, UnicodeDecodeError):
        return None
    codex_turn_failed = False
    for line in reversed(lines):
        try:
            value = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(value, Mapping) and value.get("type") == "turn.failed":
            codex_turn_failed = True
            continue
        if (
            codex_turn_failed
            and isinstance(value, Mapping)
            and value.get("type") == "error"
            and isinstance(value.get("message"), str)
            and "you've hit your usage limit" in value["message"].lower()
        ):
            return HOST_PROVIDER_USAGE_LIMIT
        codex_turn_failed = False
        reason = _termination_reason_from_value(value)
        if reason is not None:
            return reason
    return None


def _stderr_termination_reason(path: Path | None) -> str | None:
    """从独立 stderr 证据中归一化已知上游错误，不混入 JSON 主流。"""

    if path is None:
        return None
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return None
    return classify_host_observation(text)


def _termination_reason(result: Mapping[str, object] | None) -> str:
    if result is not None:
        reason = _termination_reason_from_value(result)
        if reason is not None:
            return reason
    return "process_exit"


def _adapter_observed_host_exit(project_root: Path) -> bool:
    """只接受仍持有项目适配器锁、且其记录的宿主 PID 已退出的报告。"""

    lock_dir = project_root.resolve() / ".ae-state/host-runtime/.adapter-lock"
    try:
        adapter_pid = int((lock_dir / "owner.pid").read_text(encoding="ascii").strip())
        adapter_identity = (lock_dir / "owner.identity").read_text(
            encoding="ascii",
        ).strip()
        host_pid = int((lock_dir / "host.pid").read_text(encoding="ascii").strip())
    except (OSError, UnicodeError, ValueError):
        return False
    if adapter_pid <= 0 or host_pid <= 0 or not adapter_identity:
        return False
    if process_start_identity(adapter_pid) != adapter_identity:
        return False
    if process_is_running(adapter_pid) is not True:
        return False
    if process_is_running(host_pid) is not False:
        return False
    return (
        process_start_identity(adapter_pid) == adapter_identity
        and process_is_running(adapter_pid) is True
    )


def _adapter_owned_before_host_start(project_root: Path) -> bool:
    """验证适配器仍持锁且尚未登记宿主 PID。"""

    lock_dir = project_root.resolve() / ".ae-state/host-runtime/.adapter-lock"
    try:
        adapter_pid = int((lock_dir / "owner.pid").read_text(encoding="ascii").strip())
        adapter_identity = (lock_dir / "owner.identity").read_text(
            encoding="ascii",
        ).strip()
    except (OSError, UnicodeError, ValueError):
        return False
    if (
        adapter_pid <= 0
        or not adapter_identity
        or (lock_dir / "host.pid").exists()
        or process_start_identity(adapter_pid) != adapter_identity
    ):
        return False
    return (
        process_is_running(adapter_pid) is True
        and process_start_identity(adapter_pid) == adapter_identity
    )


def main(
    argv: Sequence[str] | None = None,
    *,
    stdout: TextIO = sys.stdout,
) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--project-root", type=Path, required=True)
    parser.add_argument("--host-output", type=Path, required=True)
    parser.add_argument(
        "--host-stderr",
        type=Path,
        help="宿主独立 stderr 证据文件；不会混入 stdout JSON 流",
    )
    parser.add_argument("--exit-code", type=int, required=True)
    parser.add_argument(
        "--reason-code",
        default="HOST_RUNTIME_PROTOCOL_ERROR",
        help="有限的宿主停止原因码；默认使用通用协议错误",
    )
    parser.add_argument(
        "--preserve-lease",
        action="store_true",
        help="为宿主自动续驱动保留 CONTINUE 租约；不改变 Core 状态",
    )
    parser.add_argument(
        "--before-host-start",
        action="store_true",
        help="由持锁适配器证明中断发生在宿主启动前",
    )
    args = parser.parse_args(argv)
    if args.exit_code < 0:
        parser.error("--exit-code 不能为负数")
    if args.before_host_start and args.reason_code != "HOST_PROCESS_INTERRUPTED":
        parser.error("--before-host-start 仅适用于用户中断回执")

    lease = HostRunLeaseStore(args.project_root).load()
    result = _last_json_object(args.host_output)
    stream_reason = _stream_termination_reason(args.host_output)
    stderr_reason = _stderr_termination_reason(args.host_stderr)
    observed_reason = stream_reason or stderr_reason
    if lease is not None and result is not None:
        result_session = result.get("session_id")
        if (
            isinstance(result_session, str)
            and result_session
            and result_session != lease.host_session_id
        ):
            print("HOST_SESSION_ID_MISMATCH", file=sys.stderr)
            return 2
    if lease is None:
        json.dump(
            {"systemMessage": "Auto-Engineering 未发现活动宿主租约"},
            stdout,
            ensure_ascii=False,
        )
        stdout.write("\n")
        return 0

    host_exit_proven = (
        _adapter_owned_before_host_start(args.project_root)
        if args.before_host_start
        else _adapter_observed_host_exit(args.project_root)
    )
    if not host_exit_proven:
        print("HOST_PROCESS_EXIT_UNPROVEN", file=sys.stderr)
        return 2

    effective_reason_code = (
        observed_reason
        if observed_reason in {"HOST_PROVIDER_STREAM_IDLE_TIMEOUT", HOST_PROVIDER_USAGE_LIMIT}
        else args.reason_code
    )
    response = handle_host_session_end(
        args.project_root,
        {
            "hook_event_name": "HostProcessExit",
            "cwd": str(args.project_root),
            "session_id": lease.host_session_id,
            "reason": observed_reason or _termination_reason(result),
        },
        reason_code=effective_reason_code,
        clear_lease=not (
            args.preserve_lease
            and lease.disposition == "CONTINUE"
            and lease.continuation_required
            and not lease.yield_allowed
        ),
    )
    json.dump(response, stdout, ensure_ascii=False)
    stdout.write("\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
