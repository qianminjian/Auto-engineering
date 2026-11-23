"""Claude Code Hook 事件分发与生命周期守卫。"""

from __future__ import annotations

import json
import os
import sys
from collections.abc import Mapping
from pathlib import Path
from typing import TextIO

from auto_engineering.host.claude_hooks import (
    _capture_claude_post_tool,
    _pre_tool_worker,
    _record_native_observation,
    _resolve_task_output_worker,
)
from auto_engineering.host.process_identity import process_start_identity
from auto_engineering.host.runtime_driver import (
    HostRunLeaseError,
    HostRunLeaseStore,
    StopGuardDecision,
    continuation_recovery_contract,
    evaluate_stop,
)
from auto_engineering.host.stop_report import handle_host_session_end


def _adapter_controls_live_host(project_root: Path) -> bool:
    """仅在适配器与其登记的宿主进程身份都仍匹配时延后退出清理。"""

    lock_dir = project_root.resolve() / ".ae-state/host-runtime/.adapter-lock"
    try:
        owner_pid = int((lock_dir / "owner.pid").read_text(encoding="ascii").strip())
        owner_identity = (lock_dir / "owner.identity").read_text(
            encoding="ascii",
        ).strip()
        host_pid = int((lock_dir / "host.pid").read_text(encoding="ascii").strip())
        host_identity = (lock_dir / "host.identity").read_text(
            encoding="ascii",
        ).strip()
    except (OSError, UnicodeError, ValueError):
        return False
    if min(owner_pid, host_pid) <= 0 or not owner_identity or not host_identity:
        return False
    return (
        process_start_identity(owner_pid) == owner_identity
        and process_start_identity(host_pid) == host_identity
    )


def main(stdin: TextIO, stdout: TextIO, stderr: TextIO = sys.stderr) -> int:
    event_name: object = None
    try:
        payload = json.load(stdin)
        if not isinstance(payload, dict):
            raise ValueError("Hook 输入必须是 JSON object")
        raw_event_name = payload.get("hook_event_name")
        event_name = raw_event_name if isinstance(raw_event_name, str) else None
        cwd = payload.get("cwd")
        if event_name == "SubagentStop":
            response = _capture_claude_subagent_stop(payload)
            diagnostic_code = response.pop("_ae_diagnostic_code", None)
            json.dump(response, stdout, ensure_ascii=False)
            stdout.write("\n")
            if isinstance(diagnostic_code, str):
                stderr.write(
                    f"AE_CLAUDE_SUBAGENT_STOP_FAILURE:{diagnostic_code}\n"
                )
            return 0
        if event_name == "PostToolUse":
            response = _capture_claude_post_tool(payload)
            json.dump(response, stdout, ensure_ascii=False)
            stdout.write("\n")
            return 0
        if event_name == "PreToolUse":
            agent_id = payload.get("agent_id")
            if not (isinstance(agent_id, str) and agent_id) and isinstance(cwd, str) and cwd:
                from auto_engineering.host import HostPlatform
                from auto_engineering.host.claude_async_worker_guard import (
                    pending_task_output_decision,
                )
                from auto_engineering.host.native_launch_guard import (
                    active_native_workers,
                )

                root = Path(cwd).resolve()
                active_workers = active_native_workers(
                    project_root=root,
                    platform=HostPlatform.CLAUDE_CODE,
                )
                if active_workers is not None:
                    guard_response = pending_task_output_decision(
                        tool_name=payload.get("tool_name"),
                        tool_input=payload.get("tool_input"),
                        workers=active_workers,
                        project_root=root,
                    )
                    if guard_response is not None:
                        json.dump(guard_response, stdout, ensure_ascii=False)
                        stdout.write("\n")
                        return 0
            worker = _pre_tool_worker(payload)
            if worker is not None:
                if isinstance(cwd, str) and cwd:
                    recorded = _record_native_observation(
                        root=Path(cwd).resolve(),
                        worker=worker,
                        native_status="running",
                        owner_known=False,
                        native_worker_handle=None,
                    )
                else:
                    recorded = False
                if recorded:
                    response = {
                        "systemMessage": "Auto-Engineering 已记录原生 Worker 启动"
                    }
                else:
                    response = {
                        "decision": "block",
                        "reason_code": "AE_CLAUDE_HOOK_OBSERVATION_FAILED",
                        "systemMessage": "Auto-Engineering 未能记录 Worker 启动事实，已阻止调用",
                    }
                json.dump(response, stdout, ensure_ascii=False)
                stdout.write("\n")
                return 0
            return 0
        if event_name not in {"Stop", "SessionEnd", "StopFailure"} or not isinstance(cwd, str) or not cwd:
            return 0
        if event_name in {"SessionEnd", "StopFailure"}:
            # 普通外层适配器也必须延后：它拥有完整的 attempt 输出，Hook
            # 只有有限的事件 payload，不能抢先把真实上游错误降级为 unknown。
            root = Path(cwd).resolve()
            if (
                os.environ.get("AE_HOST_ADAPTER_ACTIVE") == "1"
                or _adapter_controls_live_host(root)
            ):
                response = {"systemMessage": "Auto-Engineering 退出事实交由外层宿主边界记录"}
            else:
                preserve_lease = os.environ.get("AE_HOST_ADAPTER_AUTO_RESUME") == "1"
                response = handle_host_session_end(root, payload, clear_lease=not preserve_lease)
            json.dump(response, stdout, ensure_ascii=False)
            stdout.write("\n")
            return 0
        session_id = payload.get("session_id")
        normalized_session = session_id if isinstance(session_id, str) else None
        try:
            lease = HostRunLeaseStore(Path(cwd)).load()
        except HostRunLeaseError:
            json.dump(
                {
                    "decision": "block",
                    "reason_code": "AE_HOST_RUN_LEASE_CORRUPT",
                    "systemMessage": "Auto-Engineering 运行租约损坏，已阻止不安全停止",
                },
                stdout,
                ensure_ascii=False,
            )
            stdout.write("\n")
            return 0
        if evaluate_stop(
            lease,
            host_session_id=normalized_session,
        ) is StopGuardDecision.BLOCK:
            assert lease is not None
            json.dump(
                {
                    "decision": "block",
                    "reason_code": "AE_CONTINUATION_REQUIRED",
                    "action_message_id": lease.action_message_id,
                    "continuation": continuation_recovery_contract(lease),
                    "systemMessage": "Auto-Engineering 仍有必须继续执行的 Action",
                },
                stdout,
                ensure_ascii=False,
            )
            stdout.write("\n")
    except (json.JSONDecodeError, OSError, TypeError, ValueError):
        if event_name == "PreToolUse":
            json.dump(
                {
                    "decision": "block",
                    "reason_code": "AE_CLAUDE_HOOK_FAILURE",
                    "systemMessage": "Auto-Engineering 安全检查失败，已阻止本次工具调用",
                },
                stdout,
                ensure_ascii=False,
            )
            stdout.write("\n")
            return 0
        if event_name == "Stop":
            json.dump(
                {
                    "decision": "block",
                    "reason_code": "AE_CLAUDE_HOOK_FAILURE",
                    "systemMessage": "Auto-Engineering 无法确认活动任务状态，暂不允许结束",
                },
                stdout,
                ensure_ascii=False,
            )
            stdout.write("\n")
            return 0
        if event_name in {"PostToolUse", "SubagentStop", "SessionEnd", "StopFailure"}:
            stderr.write(
                f"AE_CLAUDE_HOOK_FAILURE:{event_name}:"
                "Auto-Engineering 未能确认 Hook 证据已记录\n"
            )
            return 2 if event_name == "PostToolUse" else 1
        json.dump(
            {"systemMessage": "Auto-Engineering Hook 输入无效，已安全跳过"},
            stdout,
            ensure_ascii=False,
        )
        stdout.write("\n")
    return 0


def _capture_claude_subagent_stop(payload: Mapping[str, object]) -> dict[str, object]:
    """记录 SubagentStop 生命周期回执，不读取消息正文或写业务 outcome。"""

    cwd = payload.get("cwd")
    session_id = payload.get("session_id")
    agent_id = payload.get("agent_id")
    if (
        not isinstance(cwd, str)
        or not isinstance(session_id, str)
        or not isinstance(agent_id, str)
        or not agent_id
    ):
        return _subagent_stop_failure(
            "Auto-Engineering Worker 终态观察未记录：Hook 身份字段缺失",
            "AE_CLAUDE_SUBAGENT_STOP_IDENTITY_MISSING",
        )
    from auto_engineering.host import HostPlatform
    from auto_engineering.host.native_launch_guard import (
        NativeLaunchGuardError,
        active_native_workers,
    )
    from auto_engineering.host.subagent_stop_observation import (
        record_subagent_stop_observation,
        stopped_owner_worker_context,
    )

    root = Path(cwd).resolve()
    try:
        lease = HostRunLeaseStore(root).load()
        if lease is None:
            context = stopped_owner_worker_context(
                root,
                platform=HostPlatform.CLAUDE_CODE,
                owner_session_id=session_id,
            )
            workers = list(context.workers) if context is not None else None
        else:
            context = None
            workers = active_native_workers(
                project_root=root, platform=HostPlatform.CLAUDE_CODE,
            )
    except (HostRunLeaseError, NativeLaunchGuardError, OSError, TypeError, ValueError):
        return _subagent_stop_failure(
            "Auto-Engineering Worker 终态观察未记录：当前 Action 不可用",
            "AE_CLAUDE_SUBAGENT_STOP_ACTION_UNAVAILABLE",
        )
    if (
        not workers
        or (lease is not None and lease.host_session_id != session_id)
        or (lease is None and context is None)
    ):
        return _subagent_stop_failure(
            "Auto-Engineering Worker 终态观察未记录：owner session 或 Action 不匹配",
            "AE_CLAUDE_SUBAGENT_STOP_BINDING_MISMATCH",
        )
    if context is not None:
        action_message_id = context.action_message_id
    elif lease is not None:
        action_message_id = lease.action_message_id
    else:
        return _subagent_stop_failure(
            "Auto-Engineering Worker 终态观察未记录：Action 身份缺失",
            "AE_CLAUDE_SUBAGENT_STOP_ACTION_IDENTITY_MISSING",
        )
    worker = _resolve_task_output_worker(
        workers=workers,
        task_id=agent_id,
        project_root=root,
        action_message_id=action_message_id,
    )
    if worker is None:
        if lease is not None:
            from auto_engineering.host.claude_subagent_stop import (
                record_pending_subagent_stop,
            )

            if record_pending_subagent_stop(
                root,
                platform=HostPlatform.CLAUDE_CODE.value,
                session_id=session_id,
                action_message_id=lease.action_message_id,
                build_id=lease.build_id,
                execution_generation=lease.execution_generation,
                host_fencing_token=lease.fencing_token,
                native_worker_handle=agent_id,
            ):
                return {
                    "systemMessage":
                        "Auto-Engineering Worker 停止回执已暂存，等待原生 handle 精确关联"
                }
            return _subagent_stop_failure(
                "Auto-Engineering Worker 终态观察未记录：身份校验或持久化失败",
                "AE_CLAUDE_SUBAGENT_STOP_PENDING_RECEIPT_NOT_PERSISTED",
            )
        return _subagent_stop_failure(
            "Auto-Engineering Worker 终态观察未记录：agent id 无法唯一绑定",
            "AE_CLAUDE_SUBAGENT_STOP_HANDLE_UNBOUND",
        )
    if not record_subagent_stop_observation(
        root,
        platform=HostPlatform.CLAUDE_CODE.value,
        session_id=session_id,
        action_message_id=action_message_id,
        worker=worker,
        native_worker_handle=agent_id,
    ):
        return _subagent_stop_failure(
            "Auto-Engineering Worker 终态观察未记录：身份校验或持久化失败",
            "AE_CLAUDE_SUBAGENT_STOP_OBSERVATION_NOT_PERSISTED",
        )
    return {"systemMessage": "Auto-Engineering Worker 终态观察已固化"}


def _subagent_stop_failure(message: str, diagnostic_code: str) -> dict[str, object]:
    return {"systemMessage": message, "_ae_diagnostic_code": diagnostic_code}
