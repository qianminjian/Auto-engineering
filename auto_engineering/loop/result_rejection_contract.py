"""ResultRejectionRecorded 领域事件的单一 payload 契约。"""

from collections.abc import Mapping

RESULT_REJECTION_FIELDS = frozenset({
    "action_message_id",
    "candidate_sha256",
    "candidate_result_message_id",
    "error_code",
    "violations",
    "rejection_source",
})


def is_valid_result_rejection_payload(
    payload: Mapping[str, object], causation_id: str | None,
) -> bool:
    """只接受精确字段、同 Action 因果和可验证拒绝元数据。"""
    digest = payload.get("candidate_sha256")
    violations = payload.get("violations")
    result_message_id = payload.get("candidate_result_message_id")
    action_message_id = payload.get("action_message_id")
    error_code = payload.get("error_code")
    return (
        set(payload) == RESULT_REJECTION_FIELDS
        and causation_id is not None
        and isinstance(action_message_id, str)
        and bool(action_message_id)
        and action_message_id == causation_id
        and isinstance(digest, str)
        and len(digest) == 64
        and all(character in "0123456789abcdef" for character in digest)
        and isinstance(error_code, str)
        and bool(error_code.strip())
        and isinstance(violations, list)
        and all(isinstance(item, str) for item in violations)
        and (
            result_message_id is None
            or (isinstance(result_message_id, str) and bool(result_message_id))
        )
        and payload.get("rejection_source") in {"core_result", "assembly"}
    )


__all__ = ["RESULT_REJECTION_FIELDS", "is_valid_result_rejection_payload"]
