"""EventStore 中拒绝 Result 因果事实的提交边界。"""

from __future__ import annotations

from collections.abc import Mapping
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from auto_engineering.loop.event_store import SQLiteEventStore


def record_result_rejection_fact(
    *,
    event_store: SQLiteEventStore,
    state: Any,
    action: Mapping[str, Any],
    journal_record: Mapping[str, Any],
) -> bool:
    """把真实拒绝写入唯一 EventStore；该事件不改变业务状态投影。"""

    from auto_engineering.loop.events import LoopEvent, LoopEventType

    action_id = action.get("message_id")
    thread_id = action.get("thread_id")
    rejection = journal_record.get("rejection")
    if (
        not isinstance(action_id, str)
        or not action_id
        or not isinstance(thread_id, str)
        or not thread_id
        or state.thread_id != thread_id
        or journal_record.get("action_message_id") != action_id
        or journal_record.get("status") not in {"rejected", "assembly_rejected"}
        or not isinstance(rejection, Mapping)
    ):
        raise ValueError("RESULT_REJECTION_BINDING_INVALID")
    persisted_state = event_store.load_projection(thread_id)
    if persisted_state is None:
        raise ValueError("RESULT_REJECTION_PROJECTION_UNAVAILABLE")
    candidate_sha256 = rejection.get("candidate_sha256")
    error_code = rejection.get("error_code")
    violations = rejection.get("violations")
    result_message_id = rejection.get("candidate_result_message_id")
    rejection_source = rejection.get("rejection_source")
    if (
        not isinstance(candidate_sha256, str)
        or len(candidate_sha256) != 64
        or any(character not in "0123456789abcdef" for character in candidate_sha256)
        or not isinstance(error_code, str)
        or not error_code.strip()
        or not isinstance(violations, list)
        or any(not isinstance(item, str) for item in violations)
        or (
            result_message_id is not None
            and (not isinstance(result_message_id, str) or not result_message_id)
        )
        or rejection_source not in {"core_result", "assembly"}
    ):
        raise ValueError("RESULT_REJECTION_EVIDENCE_INVALID")
    expected_source = (
        "assembly" if journal_record.get("status") == "assembly_rejected"
        else "core_result"
    )
    if rejection_source != expected_source:
        raise ValueError("RESULT_REJECTION_SOURCE_MISMATCH")
    payload = {
        "action_message_id": action_id,
        "candidate_sha256": candidate_sha256,
        "candidate_result_message_id": result_message_id,
        "error_code": error_code,
        "violations": list(violations),
        "rejection_source": rejection_source,
    }
    if any(
        event.event_type is LoopEventType.RESULT_REJECTION_RECORDED
        and event.causation_id == action_id
        and event.to_dict()["payload"] == payload
        for event in event_store.load_stream(thread_id)
    ):
        return False
    canonical_action = event_store.load_action_snapshot(thread_id)
    if (
        not isinstance(canonical_action, Mapping)
        or canonical_action.get("message_id") != action_id
        or canonical_action.get("thread_id") != thread_id
    ):
        raise ValueError("RESULT_REJECTION_ACTIVE_ACTION_MISMATCH")
    event = LoopEvent.create(
        thread_id=thread_id,
        sequence=event_store.next_sequence(thread_id),
        event_type=LoopEventType.RESULT_REJECTION_RECORDED,
        payload=payload,
        causation_id=action_id,
        correlation_id=thread_id,
    )
    event_store.commit_tick(
        events=[event], state=persisted_state, action=canonical_action
    )
    return True


__all__ = ["record_result_rejection_fact"]
