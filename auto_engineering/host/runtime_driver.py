"""宿主连续驱动租约与停止门禁。

本模块只固化宿主执行义务，不调用 LLM、不推进 Tick，也不修改业务状态。
"""

from __future__ import annotations

import os
from collections.abc import Mapping
from enum import StrEnum
from pathlib import Path
from typing import Any

from auto_engineering.host import HostPlatform, lease_lock
from auto_engineering.host.host_run_lease import (
    HostRunLease,
    HostRunLeaseError,
    HostRunLeaseStore,
    fencing_token_for,
    host_build_id_from_action,
)


class StopGuardDecision(StrEnum):
    ALLOW = "allow"
    BLOCK = "block"


def evaluate_stop(
    lease: HostRunLease | None,
    *,
    host_session_id: str | None,
) -> StopGuardDecision:
    """只阻止同一宿主会话放弃明确要求连续执行的 Action。"""

    if lease is None or not host_session_id or lease.host_session_id != host_session_id:
        return StopGuardDecision.ALLOW
    if (
        lease.disposition == "CONTINUE"
        and lease.continuation_required
        and not lease.yield_allowed
    ):
        return StopGuardDecision.BLOCK
    return StopGuardDecision.ALLOW


def continuation_recovery_contract(lease: HostRunLease) -> dict[str, Any]:
    """返回 Stop 边界必须消费的同一 Action 恢复合同。

    该函数只生成机器可读的边界事实，不执行 status、resume 或 Tick；实际
    驱动仍由当前宿主 Agent 完成，避免把 Python 变成第二个 Coordinator。
    """

    return {
        "schema_version": "1.0",
        "after_host_return": "recheck_core_status",
        "status_operation": {
            "operation": "recheck_core_status",
            "argv": ["dev-loop", "--status", "--format", "json"],
        },
        "resume_operation": {
            "operation": "resume_active_action",
            "argv": ["dev-loop", "--resume", lease.thread_id],
        },
        "action_identity": {
            "thread_id": lease.thread_id,
            "message_id": lease.action_message_id,
            "execution_generation": lease.execution_generation,
            "build_id": lease.build_id,
            "fencing_token": lease.fencing_token,
        },
        "resume_only_when": [
            "status.active_action.extensions.ae.execution_control.disposition=CONTINUE",
            "status.next_operation.operation=resume_active_action",
            "status.thread_id=action_identity.thread_id",
            "status.next_operation.thread_id=action_identity.thread_id",
            "status.active_action.message_id=action_identity.message_id",
            "status.active_action.execution_generation=action_identity.execution_generation",
            "status.runtime_identity.status=match",
            "status.runtime_identity.action_build_id=action_identity.build_id",
            "status.runtime_identity.current_build_id=action_identity.build_id",
        ],
        "forbidden_success_when": ["CONTINUE", "active_action_present"],
    }


def host_session_id_from_environ(
    platform: HostPlatform | Mapping[str, str] | None = None,
    environ: Mapping[str, str] | None = None,
    *,
    project_root: Path | None = None,
) -> str | None:
    """按已识别宿主选择会话 ID，避免嵌套 CLI 继承外层身份。"""

    # Preserve the former ``host_session_id_from_environ(environ)`` call form.
    if isinstance(platform, Mapping):
        environ = platform
        platform = None
    env = os.environ if environ is None else environ
    names: tuple[str, ...]
    if platform is HostPlatform.CLAUDE_CODE:
        names = (
            "CLAUDE_CODE_SESSION_ID",
            "CLAUDE_SESSION_ID",
        )
    elif platform is HostPlatform.CODEX:
        names = ("CODEX_SESSION_ID",)
    elif platform is HostPlatform.UNKNOWN:
        names = ()
    elif platform is None:
        names = (
            "CODEX_SESSION_ID",
            "CLAUDE_CODE_SESSION_ID",
            "CLAUDE_SESSION_ID",
        )
    else:
        names = ()
    for name in names:
        value = env.get(name)
        if value:
            return value
    if (
        platform is HostPlatform.CODEX
        and env.get("AE_HOST_ADAPTER_ACTIVE") == "1"
        and project_root is not None
    ):
        from auto_engineering.host.codex_session_binding import (
            CodexAdapterSessionBindingStore,
            CodexSessionBindingError,
        )

        run_id = env.get("AE_HOST_ADAPTER_SESSION_RUN_ID", "")
        try:
            return CodexAdapterSessionBindingStore(project_root, run_id).load()
        except CodexSessionBindingError:
            return None
    return None


__all__ = [
    "HostRunLease",
    "HostRunLeaseError",
    "HostRunLeaseStore",
    "StopGuardDecision",
    "continuation_recovery_contract",
    "evaluate_stop",
    "fencing_token_for",
    "host_build_id_from_action",
    "host_session_id_from_environ",
    "lease_lock",
]
