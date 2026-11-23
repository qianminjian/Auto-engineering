"""写入 EventStore 前的事件批次校验。"""

from auto_engineering.loop.events import LoopEvent, LoopEventType
from auto_engineering.loop.result_rejection_contract import (
    is_valid_result_rejection_payload,
)


def validate_event_batch(batch: list[LoopEvent]) -> None:
    for event in batch:
        if (
            event.event_type is LoopEventType.RESULT_ACCEPTED
            and event.causation_id is None
        ):
            raise ValueError("ResultAccepted 必须包含 causation_id")
        payload = event.to_dict()["payload"]
        if (
            event.event_type is LoopEventType.RESULT_REJECTION_RECORDED
            and not is_valid_result_rejection_payload(payload, event.causation_id)
        ):
            raise ValueError("RESULT_REJECTION_EVENT_INVALID")
        if "state_patch" in payload:
            raise ValueError(f"STATE_PATCH_FORBIDDEN: {event.event_type.value}")
