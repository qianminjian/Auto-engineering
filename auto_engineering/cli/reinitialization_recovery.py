"""重新初始化在进程中断后的目标线程恢复。"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from pathlib import Path
from typing import TYPE_CHECKING, Any

from auto_engineering.loop.events import LoopEventType
from auto_engineering.loop.protocol import validate_action_envelope
from auto_engineering.loop.state_reconciliation import StateReconciliationService

if TYPE_CHECKING:
    from auto_engineering.engine.state import EngineState
    from auto_engineering.loop.event_store import SQLiteEventStore
    from auto_engineering.loop.state_reconciliation import StateReconciliationOutcome


def load_initial_reinitialized_action(
    events: SQLiteEventStore,
    *,
    new_thread_id: str,
    requirement: str,
    design_doc_path: str,
) -> dict[str, Any] | None:
    """仅复用与已登记目标身份和初始化输入一致的首个 Action。"""

    stream = events.load_stream(new_thread_id)
    if not stream:
        return None
    state = events.load_projection(new_thread_id)
    snapshot = events.load_action_snapshot(new_thread_id)
    if (
        state is None
        or snapshot is None
        or stream[0].event_type is not LoopEventType.LOOP_INITIALIZED
        or state.thread_id != new_thread_id
        or state.requirement != requirement
        or state.design_doc_path != design_doc_path
    ):
        raise ValueError("STATE_REINITIALIZATION_TARGET_CONFLICT")
    action_events = [
        event for event in stream
        if event.event_type is LoopEventType.ACTION_ISSUED
    ]
    if not action_events:
        raise ValueError("STATE_REINITIALIZATION_TARGET_INCOMPLETE")
    action = action_events[0].to_dict()["payload"].get("action")
    if not isinstance(action, dict) or action.get("thread_id") != new_thread_id:
        raise ValueError("STATE_REINITIALIZATION_TARGET_CONFLICT")
    validate_action_envelope(action)
    return action


def complete_selected_reinitialization(
    *,
    root: Path,
    events: SQLiteEventStore,
    old_state: EngineState,
    new_thread_id: str,
    causation_id: str,
    design_doc_path: str,
    build_injectables_fn: Callable[..., Mapping[str, Any]],
    tick_orchestrator_cls: type,
    debug: bool = False,
    debug_dir: str | None = None,
) -> dict[str, Any]:
    """复用或创建已选定的新线程，并完成旧 Result 的原子重绑。"""

    if any(
        thread_id != new_thread_id for thread_id in events.unfinished_threads()
    ):
        raise ValueError("STATE_REINITIALIZATION_ACTIVE_THREAD_CONFLICT")
    action = load_initial_reinitialized_action(
        events,
        new_thread_id=new_thread_id,
        requirement=old_state.requirement,
        design_doc_path=design_doc_path,
    )
    if action is None:
        from auto_engineering.loop.design_ledger_reinitialization import (
            reinitialize_design_intake,
        )

        injectables = build_injectables_fn(root)
        orchestrator = tick_orchestrator_cls(
            root,
            event_store=events,
            context_offloader=injectables["context_offloader"],
            session_summarizer=injectables.get("session_summarizer"),
            tracer=injectables["tracer"],
            audit_logger=injectables["audit_logger"],
            debug=debug,
            debug_dir=debug_dir,
        )
        design_path = Path(design_doc_path)
        if not design_path.is_absolute():
            design_path = root / design_path
        reinitialize_design_intake(root, design_path)
        action = orchestrator.init(
            old_state.requirement,
            design_doc_path=design_doc_path,
            thread_id=new_thread_id,
        )
    events.replace_protocol_result_response(
        old_state.thread_id, causation_id, action,
    )
    return action


def pending_selected_reinitialization(
    events: SQLiteEventStore, old_thread_id: str,
) -> tuple[EngineState, StateReconciliationOutcome, str] | None:
    """只读识别已选定但尚未完成回放重绑的旧线程。"""

    old_state = events.load_projection(old_thread_id)
    if old_state is None or old_state.thread_status != "superseded":
        return None
    selected = old_state.state_reconciliation
    if (
        not isinstance(selected, Mapping)
        or selected.get("status") != "selected"
        or selected.get("choice") != "reinitialize"
    ):
        return None
    causation_id = selected.get("gate_message_id")
    if not isinstance(causation_id, str) or not causation_id:
        raise ValueError("STATE_REINITIALIZATION_CAUSATION_INVALID")
    replay = events.load_protocol_result(old_thread_id, causation_id)
    if replay is None:
        raise ValueError("STATE_REINITIALIZATION_REPLAY_MISSING")
    outcome = StateReconciliationService(events).outcome_from_replay(
        old_thread_id, replay[1],
    )
    if outcome.response.get("thread_id") != old_thread_id:
        return None
    return old_state, outcome, causation_id


def find_pending_reinitialization_for_status(
    events: SQLiteEventStore, active_thread_id: str | None,
) -> tuple[str, EngineState, StateReconciliationOutcome] | None:
    """在少量协调选择来源中找到当前项目尚未完成的切换。"""

    matches = []
    for source_id in events.reinitialization_source_threads():
        pending = pending_selected_reinitialization(events, source_id)
        if pending is None:
            continue
        state, outcome, _ = pending
        if active_thread_id is not None and outcome.new_thread_id != active_thread_id:
            raise ValueError("STATE_REINITIALIZATION_ACTIVE_THREAD_CONFLICT")
        matches.append((source_id, state, outcome))
    if len(matches) > 1:
        raise ValueError("STATE_REINITIALIZATION_PENDING_AMBIGUOUS")
    return matches[0] if matches else None


def resume_selected_reinitialization(
    *,
    root: Path,
    events: SQLiteEventStore,
    old_thread_id: str,
    build_injectables_fn: Callable[..., Mapping[str, Any]],
    tick_orchestrator_cls: type,
) -> dict[str, Any] | None:
    """仅在旧线程已选定重新初始化且回放尚未重绑时续作。"""

    pending = pending_selected_reinitialization(events, old_thread_id)
    if pending is None:
        return None
    old_state, outcome, causation_id = pending
    new_thread_id = outcome.new_thread_id
    if not isinstance(new_thread_id, str) or not new_thread_id:
        raise ValueError("STATE_REINITIALIZATION_TARGET_UNRECOVERABLE")
    design_doc_path = outcome.intent.get("design_doc_path")
    if not isinstance(design_doc_path, str) or not design_doc_path:
        raise ValueError("STATE_RECONCILIATION_INTENT_INVALID")
    return complete_selected_reinitialization(
        root=root,
        events=events,
        old_state=old_state,
        new_thread_id=new_thread_id,
        causation_id=causation_id,
        design_doc_path=design_doc_path,
        build_injectables_fn=build_injectables_fn,
        tick_orchestrator_cls=tick_orchestrator_cls,
    )


__all__ = [
    "complete_selected_reinitialization",
    "find_pending_reinitialization_for_status",
    "load_initial_reinitialized_action",
    "pending_selected_reinitialization",
    "resume_selected_reinitialization",
]
