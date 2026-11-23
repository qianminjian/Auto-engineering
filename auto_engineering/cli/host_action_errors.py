"""宿主 Action 输出边界的结构化错误投影。"""

from __future__ import annotations

import re
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

_PROJECT_PROFILE_REVALIDATION_SUGGESTION = (
    "仅补齐 missing_capabilities 列出的工程能力；保持当前项目与 EventStore。"
    "修复后重新查询状态，确认 active Action 的 message_id 未变、Build Identity 匹配，"
    "且 next_operation 为 resume_active_action，再恢复同一 Action。"
    "不得重置 EventStore、重新初始化或重启已完成 Worker。"
)


def prepare_action_for_cli(
    action: dict,
    root: Path,
    *,
    prepare_action: Callable[..., dict[str, Any]],
    compact_view: bool | None = None,
    include_failure_journal: bool = True,
) -> dict[str, Any]:
    """把宿主租约错误转换为结构化 Action，禁止 CLI 冒出 traceback。"""

    try:
        if compact_view is None and include_failure_journal:
            return prepare_action(action, root)
        return prepare_action(action, root, compact_view=compact_view,
                              include_failure_journal=include_failure_journal)
    except ValueError as exc:
        from auto_engineering.host.runtime_driver import HostRunLeaseError

        if not isinstance(exc, HostRunLeaseError):
            raise
        from auto_engineering.loop.action_responses import ActionError
        from auto_engineering.loop.protocol import action_envelope

        thread_id = action.get("thread_id")
        tick = action.get("tick")
        stage = action.get("stage")
        if not isinstance(thread_id, str) or not thread_id:
            raise
        if not isinstance(tick, int) or isinstance(tick, bool):
            raise
        lock_timeout = str(exc) == "HOST_RUNTIME_LOCK_TIMEOUT"
        return action_envelope(
            ActionError(
                error_code=str(exc),
                message=(
                    "宿主租约锁等待超时；当前 Action 和租约文件保持不变。"
                    if lock_timeout
                    else "宿主会话身份不可用，未创建运行租约；当前 Action 保留未执行。"
                ),
                suggestion=(
                    "确认没有仍在运行的宿主写入后，再从原项目重试；"
                    "不要并发启动 Worker 或手工修改租约。"
                    if lock_timeout
                    else "请从真实 Claude Code/Codex 会话重新执行恢复操作；"
                    "不要手工伪造 host_session_id。"
                ),
            ).to_dict(),
            thread_id=thread_id,
            tick=tick,
            stage=stage if isinstance(stage, str) else None,
            causation_id=(
                action.get("causation_id")
                if isinstance(action.get("causation_id"), str) else None
            ),
        )


def state_recovery_invalid_cause(error: RuntimeError) -> str | None:
    """识别 EventStore 恢复错误并只暴露稳定原因码。"""

    prefix = "STATE_RECOVERY_INVALID:"
    message = str(error)
    if not message.startswith(prefix):
        return None
    cause = message[len(prefix):].strip().split(":", 1)[0].strip()
    if re.fullmatch(r"[A-Z][A-Z0-9_]{0,63}", cause):
        return cause
    return "EVENT_PROJECTION_INVALID"


def state_recovery_invalid_action(
    thread_id: str, cause: str,
) -> dict[str, Any]:
    """将无法安全投影的事件流映射为稳定协议错误。"""

    from auto_engineering.loop.action_responses import ActionError
    from auto_engineering.loop.protocol import action_envelope

    return action_envelope(
        ActionError(
            error_code="STATE_RECOVERY_INVALID",
            message=f"EventStore 不能按当前状态模型安全恢复；原因：{cause}。",
            suggestion="原始事件未被改写。请保留 .ae-state；不要手工修补或导入旧状态。",
        ).to_dict(),
        thread_id=thread_id,
        tick=0,
        stage=None,
    )


def project_profile_revalidation_action(
    thread_id: str,
    missing_capabilities: tuple[str, ...],
    active_action: dict[str, Any] | None,
) -> dict[str, Any]:
    """晚出现的能力缺口只报告，不消耗或替换原 Action。"""
    from auto_engineering.loop.protocol import action_envelope

    active = active_action or {}
    return action_envelope(
        {
            "action": "error",
            "error_code": "PROJECT_PROFILE_REVALIDATION_REQUIRED",
            "message": "项目出现新的工程能力缺口；当前任务和 Worker 结果已保留。",
            "missing_capabilities": list(missing_capabilities),
            "active_action_message_id": active.get("message_id", ""),
            "suggestion": _PROJECT_PROFILE_REVALIDATION_SUGGESTION,
            "recovery_required": True,
            "state_preserved": True,
        },
        thread_id=thread_id,
        tick=active.get("tick", 0),
        stage=active.get("stage"),
    )


def runtime_restore_error_action(
    error: RuntimeError,
    thread_id: str,
    active_action: dict[str, Any] | None,
) -> dict[str, Any] | None:
    """将恢复阶段的稳定运行时错误投影为当前 Action。"""

    from auto_engineering.loop.tick_orchestrator import ProjectProfileRevalidationError

    if isinstance(error, ProjectProfileRevalidationError):
        return project_profile_revalidation_action(
            thread_id, error.missing_capabilities, active_action,
        )
    cause = state_recovery_invalid_cause(error)
    return None if cause is None else state_recovery_invalid_action(thread_id, cause)


def runtime_restore_error_status(
    error: RuntimeError,
    thread_id: str,
    active_action: Mapping[str, Any] | None,
    preserved_state: Any,
) -> dict[str, Any] | None:
    """只读 status 使用与恢复相同错误分类，但不构造可执行 Action。"""

    from auto_engineering.loop.tick_orchestrator import ProjectProfileRevalidationError

    if isinstance(error, ProjectProfileRevalidationError):
        return {
            "thread_id": thread_id,
            "current_stage": preserved_state.current_stage,
            "expected_stage": preserved_state.expected_stage,
            "tick": preserved_state.tick,
            "error_code": "PROJECT_PROFILE_REVALIDATION_REQUIRED",
            "missing_capabilities": list(error.missing_capabilities),
            "active_action_message_id": (
                active_action.get("message_id", "")
                if isinstance(active_action, Mapping) else ""
            ),
            "suggestion": _PROJECT_PROFILE_REVALIDATION_SUGGESTION,
            "recovery_required": True,
            "state_preserved": True,
        }
    cause = state_recovery_invalid_cause(error)
    if cause is None:
        return None
    return {
        "thread_id": thread_id,
        "current_stage": "unknown",
        "expected_stage": "unknown",
        "tick": 0,
        "verdict": "",
        "total_majors": 0,
        "plan_refine_count": 0,
        "error_code": "STATE_RECOVERY_INVALID",
        "active_action_error": "STATE_RECOVERY_INVALID",
        "recovery_cause": cause,
        "message": f"EventStore 不能按当前状态模型安全恢复；原因：{cause}。",
        "recovery_required": True,
        "state_preserved": True,
    }
