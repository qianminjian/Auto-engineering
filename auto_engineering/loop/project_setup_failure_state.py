"""Project Setup 最近失败类别的 EventStore 持久化。"""

from __future__ import annotations

from typing import TYPE_CHECKING

from auto_engineering.loop.events import LoopEventType

if TYPE_CHECKING:
    from auto_engineering.loop.tick_orchestrator import TickOrchestrator


def update_setup_failure_code(
    owner: TickOrchestrator, failure_code: str
) -> None:
    """同步内存投影并记录错误类别；不保存原始诊断文本。"""
    state = owner._state
    if state is None:
        raise RuntimeError("PROJECT_SETUP_STATE_UNAVAILABLE")
    state.project_setup_last_failure_code = failure_code
    owner._queue_domain_event(
        LoopEventType.PROJECT_STATE_UPDATED,
        {"changes": {"project_setup_last_failure_code": failure_code}},
    )
