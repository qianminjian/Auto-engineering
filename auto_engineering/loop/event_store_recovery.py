"""EventStore recovery snapshot validation helpers."""

from __future__ import annotations

import sqlite3
from collections.abc import Callable, Mapping, Sequence
from typing import Any

from auto_engineering.engine.state import EngineState
from auto_engineering.loop import event_store_codec
from auto_engineering.loop.events import LoopEvent, LoopEventType
from auto_engineering.loop.projector import EngineStateProjector


class StateProjectionMismatchError(ValueError):
    """待提交 EngineState 与事件重放不一致；只暴露 channel 名。"""

    def __init__(self, channels: list[str]) -> None:
        self.channels = tuple(channels)
        super().__init__(
            "待提交 EngineState 与事件重放投影不一致; channels="
            + ",".join(channels[:10])
        )


def recovery_record_without_event_stream(
    connection: sqlite3.Connection,
    thread_id: str | None = None,
) -> str | None:
    """Find derived EventStore records whose canonical event stream is missing."""

    query = """
        WITH derived_threads(thread_id) AS (
            SELECT thread_id FROM engine_state_projections
            UNION SELECT thread_id FROM action_snapshots
            UNION SELECT thread_id FROM protocol_result_replays
            UNION SELECT thread_id FROM effect_receipts
        )
        SELECT derived_threads.thread_id
        FROM derived_threads
        WHERE NOT EXISTS (
            SELECT 1 FROM loop_events
            WHERE loop_events.thread_id = derived_threads.thread_id
        )
    """
    parameters: tuple[str, ...] = ()
    if thread_id is not None:
        query += " AND derived_threads.thread_id = ?"
        parameters = (thread_id,)
    query += " ORDER BY derived_threads.thread_id LIMIT 1"
    row = connection.execute(query, parameters).fetchone()
    return str(row[0]) if row is not None else None


def ensure_no_orphan_recovery_records(
    connection: sqlite3.Connection,
    thread_id: str | None = None,
) -> None:
    """Reject derived recovery records that lack their canonical event stream."""

    if recovery_record_without_event_stream(connection, thread_id) is not None:
        raise ValueError("RECOVERY_RECORD_WITHOUT_EVENT_STREAM")


def load_verified_projection(
    connection: sqlite3.Connection,
    thread_id: str,
) -> EngineState | None:
    """只返回与同一快照内 canonical event stream 一致的状态投影。"""

    owns_transaction = not connection.in_transaction
    if owns_transaction:
        connection.execute("BEGIN")
    try:
        ensure_no_orphan_recovery_records(connection, thread_id)
        rows = connection.execute(
            "SELECT * FROM loop_events WHERE thread_id = ? ORDER BY sequence",
            (thread_id,),
        ).fetchall()
        projection = connection.execute(
            "SELECT thread_id, sequence, state_json FROM engine_state_projections "
            "WHERE thread_id = ?", (thread_id,),
        ).fetchone()
        if not rows:
            return None
        if projection is None:
            raise ValueError("STATE_PROJECTION_MISSING")
        stream = [event_store_codec.event_from_row(row) for row in rows]
        current_state = EngineStateProjector().replay(stream)
        state = EngineState.from_dict(event_store_codec.loads(projection["state_json"]))
        if projection["thread_id"] != thread_id or state.thread_id != thread_id:
            raise ValueError("RECOVERY_THREAD_ID_MISMATCH")
        projection_sequence = int(projection["sequence"])
        if (
            projection_sequence < 0
            or projection_sequence >= len(stream)
            or stream[projection_sequence].sequence != projection_sequence
        ):
            raise ValueError("STATE_PROJECTION_SEQUENCE_MISMATCH")
        checkpoint = EngineStateProjector().replay(
            stream[: projection_sequence + 1]
        )
        channels = projection_mismatch_channels(checkpoint.to_dict(), state.to_dict())
        if channels:
            raise StateProjectionMismatchError(channels)
        return current_state
    finally:
        if owns_transaction and connection.in_transaction:
            connection.rollback()


def unfinished_event_threads(connection: sqlite3.Connection) -> list[str]:
    """Return unfinished event threads after rejecting orphan recovery data."""

    if recovery_record_without_event_stream(connection) is not None:
        raise ValueError("RECOVERY_RECORD_WITHOUT_EVENT_STREAM")
    terminal_types = (
        LoopEventType.LOOP_COMPLETED.value,
        LoopEventType.LOOP_FAILED.value,
        LoopEventType.THREAD_SUPERSEDED.value,
    )
    rows = connection.execute(
        """
        SELECT DISTINCT candidate.thread_id
        FROM loop_events AS candidate
        WHERE NOT EXISTS (
            SELECT 1 FROM loop_events AS terminal
            WHERE terminal.thread_id = candidate.thread_id
              AND terminal.event_type IN (?, ?, ?)
        )
        ORDER BY candidate.thread_id
        """,
        terminal_types,
    ).fetchall()
    return [str(row[0]) for row in rows]


def projection_mismatch_channels(
    expected: Mapping[str, Any],
    actual: Mapping[str, Any],
) -> list[str]:
    """Return differing state channel names without exposing state values."""
    return sorted(
        key
        for key in set(expected) | set(actual)
        if expected.get(key) != actual.get(key)
    )


def action_from_recovery_bundle(
    connection: sqlite3.Connection,
    load_bundle: Callable[[str], tuple[Any, dict[str, Any]]], thread_id: str,
) -> dict[str, Any] | None:
    """读取经事件流校验的 Action；仅不存在的事件流返回 None。"""

    owns_transaction = not connection.in_transaction
    if owns_transaction:
        connection.execute("BEGIN")
    try:
        return load_bundle(thread_id)[1]
    except ValueError as exc:
        if str(exc) != "PROJECTION_STREAM_EMPTY":
            raise
        orphan_thread_id = recovery_record_without_event_stream(
            connection, thread_id
        )
        if orphan_thread_id is not None:
            raise ValueError("RECOVERY_RECORD_WITHOUT_EVENT_STREAM") from exc
        return None
    finally:
        if owns_transaction and connection.in_transaction:
            connection.rollback()


def validate_action_snapshot_matches_stream(
    action: Mapping[str, Any],
    stream: Sequence[LoopEvent],
) -> None:
    """Require a persisted Action to match a canonical stream fact."""

    canonical_action: Any = None
    found_canonical_action = False
    for event in reversed(stream):
        payload = event.to_dict()["payload"]
        if event.event_type is LoopEventType.ACTION_ISSUED:
            canonical_action = payload.get("action")
            if not isinstance(canonical_action, Mapping):
                raise ValueError("ACTION_ISSUED_ACTION_INVALID")
            found_canonical_action = True
            break
        if event.event_type is not LoopEventType.STATE_CONFLICT_DETECTED:
            continue
        changes = payload.get("changes")
        reconciliation = (
            changes.get("state_reconciliation")
            if isinstance(changes, Mapping)
            else None
        )
        if not isinstance(reconciliation, Mapping):
            continue
        candidate = reconciliation.get("gate_action")
        if isinstance(candidate, Mapping):
            canonical_action = candidate
            found_canonical_action = True
            break
    if not found_canonical_action:
        raise ValueError("ACTION_ISSUED_EVENT_MISSING")
    if dict(canonical_action) != dict(action):
        raise ValueError("ACTION_SNAPSHOT_CONTENT_MISMATCH")


def validate_action_snapshot(
    action: Any,
    *,
    thread_id: str,
    message_id: str,
    stream: Sequence[LoopEvent],
) -> dict[str, Any]:
    """Validate the persisted Action against its latest committed event."""

    if not isinstance(action, dict):
        raise ValueError("ACTION_SNAPSHOT_INVALID")
    if action.get("thread_id") != thread_id:
        raise ValueError("ACTION_SNAPSHOT_THREAD_ID_MISMATCH")
    if action.get("message_id") != message_id:
        raise ValueError("ACTION_SNAPSHOT_IDENTITY_MISMATCH")

    # Keep lightweight CLI entry points importable without optional runtime deps.
    from auto_engineering.loop.protocol import (
        ProtocolValidationError,
        validate_action_envelope,
    )

    try:
        validate_action_envelope(action)
    except ProtocolValidationError as exc:
        raise ValueError("ACTION_SNAPSHOT_SCHEMA_INVALID") from exc

    canonical_action: Any = None
    for event in reversed(stream):
        payload = event.to_dict()["payload"]
        if event.event_type is LoopEventType.ACTION_ISSUED:
            canonical_action = payload.get("action")
            if not isinstance(canonical_action, dict):
                raise ValueError("ACTION_ISSUED_ACTION_INVALID")
            try:
                validate_action_envelope(canonical_action)
            except ProtocolValidationError as exc:
                raise ValueError("ACTION_ISSUED_SCHEMA_INVALID") from exc
            break
        if event.event_type is not LoopEventType.STATE_CONFLICT_DETECTED:
            continue
        changes = payload.get("changes")
        reconciliation = (
            changes.get("state_reconciliation")
            if isinstance(changes, dict)
            else None
        )
        if not isinstance(reconciliation, dict) or "gate_action" not in reconciliation:
            continue
        candidate = reconciliation["gate_action"]
        if not isinstance(candidate, dict):
            raise ValueError("STATE_RECONCILIATION_GATE_INVALID")
        try:
            validate_action_envelope(candidate)
        except ProtocolValidationError as exc:
            raise ValueError("STATE_RECONCILIATION_GATE_SCHEMA_INVALID") from exc
        if (
            candidate.get("action") != "gate"
            or not isinstance(candidate.get("gate"), dict)
            or candidate["gate"].get("id") != "state_reconciliation"
            or candidate.get("message_id") != reconciliation.get("gate_message_id")
        ):
            raise ValueError("STATE_RECONCILIATION_GATE_IDENTITY_MISMATCH")
        canonical_action = candidate
        break
    if canonical_action is None:
        raise ValueError("ACTION_ISSUED_EVENT_MISSING")
    if not isinstance(canonical_action, dict):
        raise ValueError("ACTION_ISSUED_ACTION_INVALID")
    try:
        validate_action_envelope(canonical_action)
    except ProtocolValidationError as exc:
        raise ValueError("ACTION_ISSUED_SCHEMA_INVALID") from exc
    if canonical_action != action:
        raise ValueError("ACTION_SNAPSHOT_CONTENT_MISMATCH")
    return action
