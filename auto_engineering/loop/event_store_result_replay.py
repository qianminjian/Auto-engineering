"""Result 幂等回放索引与 canonical Event 的绑定。"""

from __future__ import annotations

import hashlib
import sqlite3
from collections.abc import Mapping, Sequence
from typing import Any

from auto_engineering.loop import event_store_codec
from auto_engineering.loop.event_batch_validation import validate_event_batch
from auto_engineering.loop.events import LoopEvent, LoopEventType


def _response_digest(response: Mapping[str, Any]) -> str:
    normalized = {key: value for key, value in response.items() if key != "message_id"}
    encoded = event_store_codec.dumps(normalized, default_str=True).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def validate_result_replay_batch(
    events: Sequence[LoopEvent],
    causation_id: str | None,
    result_hash: str | None,
) -> None:
    """Require a new replay index to match one accepted Result in its Tick."""

    if causation_id is None or result_hash is None:
        return
    if len(result_hash) != 64 or any(
        character not in "0123456789abcdef" for character in result_hash
    ):
        raise ValueError("PROTOCOL_RESULT_HASH_INVALID")
    matches = [
        event for event in events
        if event.event_type is LoopEventType.RESULT_ACCEPTED
        and event.causation_id == causation_id
    ]
    if (
        len(matches) != 1
        or matches[0].payload.get("result_hash") != result_hash
    ):
        raise ValueError("PROTOCOL_RESULT_REPLAY_EVENT_MISMATCH")


def validate_result_replay_record(
    connection: sqlite3.Connection,
    *,
    thread_id: str,
    causation_id: str,
    result_hash: str,
) -> None:
    """Recheck a replay row against its canonical accepted-result event.

    Older accepted events did not persist ``result_hash``; they remain readable
    when their causation binding is intact. All new writes require the hash.
    """

    rows = connection.execute(
        "SELECT payload_json FROM loop_events "
        "WHERE thread_id = ? AND causation_id = ? AND event_type = ? "
        "ORDER BY sequence",
        (thread_id, causation_id, LoopEventType.RESULT_ACCEPTED.value),
    ).fetchall()
    if not rows:
        rows = connection.execute(
            "SELECT payload_json FROM loop_events "
            "WHERE thread_id = ? AND causation_id = ? AND event_type = ? "
            "ORDER BY sequence",
            (
                thread_id,
                causation_id,
                LoopEventType.STATE_RECONCILIATION_SELECTED.value,
            ),
        ).fetchall()
    if len(rows) != 1:
        raise ValueError("PROTOCOL_RESULT_REPLAY_EVENT_MISMATCH")
    payload = event_store_codec.loads(rows[0]["payload_json"])
    event_hash = payload.get("result_hash") if isinstance(payload, Mapping) else None
    if event_hash is not None and event_hash != result_hash:
        raise ValueError("PROTOCOL_RESULT_REPLAY_EVENT_MISMATCH")


def find_action_issued_event(
    connection: sqlite3.Connection,
    response: Mapping[str, Any],
) -> str:
    """Return the unique canonical ActionIssued event for a replay response."""

    thread_id = response.get("thread_id")
    message_id = response.get("message_id")
    if (
        not isinstance(thread_id, str)
        or not thread_id
        or not isinstance(message_id, str)
        or not message_id
    ):
        raise ValueError("PROTOCOL_RESULT_REPLAY_RESPONSE_MISMATCH")
    rows = connection.execute(
        "SELECT event_id, payload_json FROM loop_events "
        "WHERE thread_id = ? AND event_type = ? ORDER BY sequence",
        (thread_id, LoopEventType.ACTION_ISSUED.value),
    ).fetchall()
    matches = []
    for row in rows:
        payload = event_store_codec.loads(row["payload_json"])
        action = payload.get("action") if isinstance(payload, Mapping) else None
        if isinstance(action, Mapping) and action.get("message_id") == message_id:
            matches.append((str(row["event_id"]), dict(action)))
    if len(matches) != 1 or matches[0][1] != dict(response):
        raise ValueError("PROTOCOL_RESULT_REPLAY_RESPONSE_MISMATCH")
    return matches[0][0]


def validate_result_replay_response(
    connection: sqlite3.Connection,
    *,
    thread_id: str,
    causation_id: str,
    result_hash: str,
    response: Mapping[str, Any],
) -> None:
    """Require a replay response to be bound to its canonical Action event."""

    response_event_id = find_action_issued_event(connection, response)
    response_thread_id = response.get("thread_id")
    if response_thread_id == thread_id:
        rebound_rows = connection.execute(
            "SELECT 1 FROM loop_events "
            "WHERE thread_id = ? AND causation_id = ? AND event_type = ?",
            (
                thread_id,
                causation_id,
                LoopEventType.PROTOCOL_RESULT_RESPONSE_REBOUND.value,
            ),
        ).fetchall()
        if rebound_rows:
            raise ValueError("PROTOCOL_RESULT_REPLAY_RESPONSE_MISMATCH")
        return

    rows = connection.execute(
        "SELECT payload_json FROM loop_events "
        "WHERE thread_id = ? AND causation_id = ? AND event_type = ?",
        (
            thread_id,
            causation_id,
            LoopEventType.PROTOCOL_RESULT_RESPONSE_REBOUND.value,
        ),
    ).fetchall()
    expected_payload = {
        "result_hash": result_hash,
        "response_event_id": response_event_id,
        "response_thread_id": response_thread_id,
        "response_message_id": response["message_id"],
        "response_sha256": _response_digest(response),
    }
    if (
        len(rows) != 1
        or event_store_codec.loads(rows[0]["payload_json"]) != expected_payload
    ):
        raise ValueError("PROTOCOL_RESULT_REPLAY_RESPONSE_MISMATCH")


def load_verified_protocol_result(
    connection: sqlite3.Connection,
    *,
    thread_id: str,
    causation_id: str,
) -> tuple[str, dict[str, Any]] | None:
    """Load an idempotency receipt only when its canonical event still matches."""

    owns_transaction = not connection.in_transaction
    if owns_transaction:
        connection.execute("BEGIN")
    try:
        row = connection.execute(
            "SELECT result_hash, response_json FROM protocol_result_replays "
            "WHERE thread_id = ? AND causation_id = ?",
            (thread_id, causation_id),
        ).fetchone()
        if row is None:
            return None
        result_hash = str(row["result_hash"])
        validate_result_replay_record(
            connection,
            thread_id=thread_id,
            causation_id=causation_id,
            result_hash=result_hash,
        )
        response = event_store_codec.loads(row["response_json"])
        if not isinstance(response, dict):
            raise ValueError("PROTOCOL_RESULT_REPLAY_RESPONSE_INVALID")
        validate_result_replay_response(
            connection,
            thread_id=thread_id,
            causation_id=causation_id,
            result_hash=result_hash,
            response=response,
        )
        return result_hash, response
    finally:
        if owns_transaction and connection.in_transaction:
            connection.rollback()


def bind_protocol_result_response(
    connection: sqlite3.Connection,
    *,
    thread_id: str,
    causation_id: str,
    response: Mapping[str, Any],
) -> None:
    """Atomically rebind a replay response to a canonical cross-thread Action."""

    owns_transaction = not connection.in_transaction
    if owns_transaction:
        connection.execute("BEGIN IMMEDIATE")
    try:
        replay = connection.execute(
            "SELECT result_hash, response_json FROM protocol_result_replays "
            "WHERE thread_id = ? AND causation_id = ?",
            (thread_id, causation_id),
        ).fetchone()
        if replay is None:
            raise ValueError("Result causation_id 未指向 EventStore 回放记录")
        result_hash = str(replay["result_hash"])
        validate_result_replay_record(
            connection,
            thread_id=thread_id,
            causation_id=causation_id,
            result_hash=result_hash,
        )
        previous_response = event_store_codec.loads(replay["response_json"])
        if not isinstance(previous_response, dict):
            raise ValueError("PROTOCOL_RESULT_REPLAY_RESPONSE_INVALID")
        validate_result_replay_response(
            connection,
            thread_id=thread_id,
            causation_id=causation_id,
            result_hash=result_hash,
            response=previous_response,
        )
        if previous_response == dict(response):
            if owns_transaction:
                connection.commit()
            return
        if previous_response.get("thread_id") != thread_id:
            raise ValueError("PROTOCOL_RESULT_REPLAY_RESPONSE_CONFLICT")
        if response.get("thread_id") == thread_id:
            raise ValueError("PROTOCOL_RESULT_REPLAY_RESPONSE_MISMATCH")

        response_event_id = find_action_issued_event(connection, response)
        response_thread_id = response["thread_id"]
        event = LoopEvent.create(
            thread_id=thread_id,
            sequence=int(connection.execute(
                "SELECT COALESCE(MAX(sequence) + 1, 0) "
                "FROM loop_events WHERE thread_id = ?",
                (thread_id,),
            ).fetchone()[0]),
            event_type=LoopEventType.PROTOCOL_RESULT_RESPONSE_REBOUND,
            payload={
                "result_hash": result_hash,
                "response_event_id": response_event_id,
                "response_thread_id": response_thread_id,
                "response_message_id": response["message_id"],
                "response_sha256": _response_digest(response),
            },
            correlation_id=thread_id,
            causation_id=causation_id,
        )
        validate_event_batch([event])
        row = event.to_dict()
        connection.execute(
            """
            INSERT INTO loop_events (
                event_id, thread_id, sequence, event_type, causation_id,
                correlation_id, schema_version, payload_json,
                payload_sha256, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                event.event_id,
                event.thread_id,
                event.sequence,
                event.event_type.value,
                event.causation_id,
                event.correlation_id,
                event.schema_version,
                event_store_codec.dumps(row["payload"]),
                event.payload_sha256,
                event.created_at,
            ),
        )
        connection.execute(
            "UPDATE protocol_result_replays SET response_json = ? "
            "WHERE thread_id = ? AND causation_id = ?",
            (
                event_store_codec.dumps(dict(response), default_str=True),
                thread_id,
                causation_id,
            ),
        )
        if owns_transaction:
            connection.commit()
    except BaseException:
        if owns_transaction and connection.in_transaction:
            connection.rollback()
        raise
