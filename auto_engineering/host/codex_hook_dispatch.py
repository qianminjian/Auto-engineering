"""Codex Hook 主入口；事件解析和 Worker 证据采集保持在各自模块。"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path
from typing import TextIO

from auto_engineering.host import HostPlatform
from auto_engineering.host.host_run_lease import HostRunLease


def _unattested_desktop_outcome(root: Path, lease: HostRunLease) -> bool:
    """二次停止时只认同一租约、同代际的私有产物，绝不据此补造完成证据。"""
    from auto_engineering.host.host_run_lease import HostRunLeaseError, HostRunLeaseStore
    from auto_engineering.host.native_launch_messages import NativeLaunchGuardError
    from auto_engineering.host.native_launch_runtime import active_native_workers
    from auto_engineering.host.path_contract import worker_outcome_path

    try:
        workers = active_native_workers(project_root=root, platform=HostPlatform.CODEX)
        if not workers or len(workers) != 1:
            return False
        worker = workers[0]
        worker_id = worker.get("worker_id")
        if not isinstance(worker_id, str) or not worker_id or worker.get("native_worker_handle") is not None:
            return False
        ref = worker_outcome_path(lease.action_message_id, worker_id, lease.execution_generation)
        path = root.resolve() / ref
        return (
            worker.get("outcome_path") == ref
            and path.resolve() == path
            and path.is_file()
            and HostRunLeaseStore(root).load() == lease
        )
    except (NativeLaunchGuardError, HostRunLeaseError, OSError, RuntimeError):
        # 不能确认产物归属时保留原有停止保护。
        return False


def main(
    stdin: TextIO = sys.stdin,
    stdout: TextIO = sys.stdout,
    stderr: TextIO = sys.stderr,
) -> int:
    """验证 Hook；同一会话仍有 CONTINUE Action 时拒绝误停。"""

    from auto_engineering.host import codex_hooks

    response_written = False
    payload: object = None
    expected_event = os.environ.get("AE_CODEX_HOOK_EVENT")
    try:
        wire = stdin.read()
        payload = json.loads(wire)
        if not isinstance(payload, dict):
            raise ValueError("Hook 输入必须是 JSON object")
        if expected_event and payload.get("hook_event_name") != expected_event:
            stderr.write("Auto-Engineering Hook 事件类型不匹配，已拒绝执行。\n")
            return 2
        event = codex_hooks.normalize_codex_event(payload)
        if event.event == "session_start":
            binding_message = "Auto-Engineering Hook 已安全跳过"
            if os.environ.get("AE_HOST_ADAPTER_ACTIVE") == "1":
                from auto_engineering.host.codex_session_binding import (
                    CodexAdapterSessionBindingStore,
                    CodexSessionBindingError,
                )

                run_id = os.environ.get("AE_HOST_ADAPTER_SESSION_RUN_ID", "")
                session_id = payload.get("session_id")
                try:
                    if not isinstance(session_id, str):
                        raise CodexSessionBindingError(
                            "SESSION_BINDING_MISSING: SessionStart 缺少会话编号"
                        )
                    CodexAdapterSessionBindingStore(
                        event.project_root, run_id
                    ).bind(session_id)
                except CodexSessionBindingError:
                    binding_message = "Auto-Engineering 无法绑定本次 Codex 会话身份"
                else:
                    binding_message = "Auto-Engineering 已绑定本次 Codex 会话身份"
            json.dump({"systemMessage": binding_message}, stdout, ensure_ascii=False)
            stdout.write("\n")
            return 0
        if event.event == "post_tool":
            from auto_engineering.host.codex_native_result import raw_hook_response

            if isinstance(payload.get("tool_response"), (dict, list)):
                raw = raw_hook_response(wire)
                if raw is not None:
                    payload["tool_response_raw"] = raw
            message = codex_hooks._capture_codex_post_tool(payload)
            if message is not None:
                json.dump({"systemMessage": message}, stdout, ensure_ascii=False)
                stdout.write("\n")
                response_written = True
        if event.event == "subagent_stop":
            message = codex_hooks._capture_codex_subagent_stop(payload)
            json.dump({"systemMessage": message}, stdout, ensure_ascii=False)
            stdout.write("\n")
            return 0
        if event.event == "session_end":
            if os.environ.get("AE_HOST_ADAPTER_ACTIVE") == "1":
                response: dict[str, object] = {
                    "systemMessage": "Auto-Engineering 退出事实交由外层宿主边界记录"
                }
            else:
                from auto_engineering.host.stop_report import handle_host_session_end

                preserve_lease = (
                    os.environ.get("AE_HOST_ADAPTER_AUTO_RESUME") == "1"
                )
                response = handle_host_session_end(
                    event.project_root,
                    payload,
                    clear_lease=not preserve_lease,
                )
            json.dump(response, stdout, ensure_ascii=False)
            stdout.write("\n")
            return 0
        if event.event == "pre_tool":
            from auto_engineering.host.native_launch_guard import (
                NativeLaunchGuardError,
                guard_active_native_tool_call,
                guard_system_message,
            )

            try:
                guard_active_native_tool_call(
                    payload,
                    project_root=event.project_root,
                    platform=HostPlatform.CODEX,
                )
                reserved, reserve_reason = codex_hooks._reserve_codex_pre_wait(
                    payload, event.project_root,
                )
                if not reserved:
                    message = (
                        "已阻止 Codex Worker wait："
                        f"{reserve_reason}；不得继续等待或重新启动 Worker，"
                        "保留当前 Action 并先恢复 Worker 所有权。"
                    )
                    json.dump(
                        {
                            "systemMessage": message,
                            "hookSpecificOutput": {
                                "hookEventName": "PreToolUse",
                                "permissionDecision": "deny",
                                "permissionDecisionReason": message,
                            },
                        }, stdout, ensure_ascii=False,
                    )
                    stdout.write("\n")
                    response_written = True
                    return 0
            except NativeLaunchGuardError as exc:
                message = guard_system_message(exc.code)
                json.dump(
                    {
                        "systemMessage": message,
                        "hookSpecificOutput": {
                            "hookEventName": "PreToolUse",
                            "permissionDecision": "deny",
                            "permissionDecisionReason": message,
                        },
                    },
                    stdout,
                    ensure_ascii=False,
                )
                stdout.write("\n")
                response_written = True
                return 0
        if event.event == "pre_tool" and not response_written:
            json.dump({"systemMessage": "Auto-Engineering Hook 已安全跳过"}, stdout, ensure_ascii=False)
            stdout.write("\n")
            response_written = True
        if event.event == "stop":
            from auto_engineering.host.runtime_driver import (
                HostRunLeaseError,
                HostRunLeaseStore,
                StopGuardDecision,
                evaluate_stop,
            )

            session_id = payload.get("session_id")
            normalized_session = session_id if isinstance(session_id, str) else None
            try:
                lease = HostRunLeaseStore(event.project_root).load()
            except HostRunLeaseError:
                json.dump(
                    {
                        "systemMessage": (
                            "Auto-Engineering 运行租约损坏，无法确认是否仍有未完成任务；"
                            "已停止自动续跑，请检查项目状态。"
                        ),
                    },
                    stdout,
                    ensure_ascii=False,
                )
                stdout.write("\n")
                response_written = True
                return 0
            if evaluate_stop(
                lease,
                host_session_id=normalized_session,
            ) is StopGuardDecision.BLOCK:
                assert lease is not None
                from auto_engineering.host.continuation_driver import (
                    bound_protocol_failure_allows_stop,
                )

                if bound_protocol_failure_allows_stop(event.project_root, lease):
                    json.dump(
                        {
                            "systemMessage": (
                                "Auto-Engineering 宿主协议失败已记录；"
                                "允许正式停止，保留当前任务与原始证据。"
                            ),
                        },
                        stdout,
                        ensure_ascii=False,
                    )
                    stdout.write("\n")
                    return 0
                if (
                    payload.get("stop_hook_active") is True
                    and os.environ.get("AE_HOST_ADAPTER_ACTIVE") != "1"
                    and _unattested_desktop_outcome(event.project_root, lease)
                ):
                    json.dump({
                        "systemMessage": "子任务产物已存在，但缺少宿主完成记录。已停止重复续跑，保留未完成任务。",
                    }, stdout, ensure_ascii=False)
                    stdout.write("\n")
                    return 0
                json.dump(
                    {
                        "decision": "block",
                        "reason": (
                            "Auto-Engineering 仍有必须继续执行的 Action；"
                            "请按当前 Action 继续，不要重新启动已完成的 Worker。"
                        ),
                        "systemMessage": "Auto-Engineering 仍有必须继续执行的 Action",
                    },
                    stdout,
                    ensure_ascii=False,
                )
                stdout.write("\n")
                response_written = True
        if not response_written:
            json.dump(
                {"systemMessage": "Auto-Engineering Hook 已安全跳过"},
                stdout,
                ensure_ascii=False,
            )
            stdout.write("\n")
    except (json.JSONDecodeError, OSError, TypeError, ValueError):
        if expected_event == "PreToolUse" or (
            isinstance(payload, dict)
            and payload.get("hook_event_name") == "PreToolUse"
        ):
            stderr.write(
                "Auto-Engineering Hook 无法验证 PreToolUse 输入，已拒绝执行。\n"
            )
            return 2
        json.dump(
            {"systemMessage": "Auto-Engineering Hook 输入无效，已安全跳过"},
            stdout,
            ensure_ascii=False,
        )
        stdout.write("\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
