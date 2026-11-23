"""Phase 53 T252：投影删除后的端到端重放验收。"""

from __future__ import annotations

import sqlite3
from contextlib import closing
from pathlib import Path

import pytest

from auto_engineering.engine.state import EngineState
from auto_engineering.loop.event_store import SQLiteEventStore
from auto_engineering.loop.events import LoopEvent, LoopEventType, LoopEventValidationError
from auto_engineering.loop.projector import EngineStateProjector, ProjectionError


def _action(message_id: str, tick: int, stage: str) -> dict[str, object]:
    return {
        "schema_version": "1.1",
        "message_type": "action",
        "message_id": message_id,
        "thread_id": "thread-1",
        "tick": tick,
        "stage": stage,
        "correlation_id": "thread-1",
        "extensions": {},
        "action": stage,
    }




def test_payload_tampering_is_detected_before_replay(tmp_path: Path) -> None:
    db_path = tmp_path / "events.db"
    state = EngineState(thread_id="thread-1")
    with SQLiteEventStore(db_path) as store:
        events = [
            LoopEvent.create(
                thread_id="thread-1",
                sequence=0,
                event_type=LoopEventType.LOOP_INITIALIZED,
                payload={"state": state.to_dict()},
                correlation_id="thread-1",
            ),
            LoopEvent.create(
                thread_id="thread-1",
                sequence=1,
                event_type=LoopEventType.ACTION_ISSUED,
                payload={"action": _action("seed-action", 1, "architect")},
                correlation_id="thread-1",
            ),
        ]
        store.commit_tick(
            events=events,
            state=state,
            action=_action("seed-action", 1, "architect"),
        )

    with closing(sqlite3.connect(db_path)) as conn:
        conn.execute(
            "UPDATE loop_events SET payload_json = ? WHERE thread_id = ?",
            ('{"state":{"thread_id":"tampered"}}', "thread-1"),
        )
        conn.commit()

    with SQLiteEventStore(db_path) as store:
        with pytest.raises(LoopEventValidationError, match="payload_sha256"):
            store.rebuild_projection("thread-1")


def test_rebuild_projection_rejects_empty_event_stream(tmp_path: Path) -> None:
    db_path = tmp_path / "events.db"
    with SQLiteEventStore(db_path) as store:
        with pytest.raises(ValueError, match="PROJECTION_STREAM_EMPTY"):
            store.rebuild_projection("missing-thread")


def test_projector_rejects_non_seed_or_empty_stream() -> None:
    projector = EngineStateProjector()
    with pytest.raises(ProjectionError, match="初始化事件"):
        projector.replay([])
    event = LoopEvent.create(
        thread_id="thread-1",
        sequence=0,
        event_type=LoopEventType.ACTION_ISSUED,
        payload={"action": _action("action-1", 0, "architect")},
        correlation_id="thread-1",
    )
    with pytest.raises(ProjectionError, match="初始化事件"):
        projector.replay([event])


def test_projector_rejects_thread_or_sequence_drift() -> None:
    state = EngineState(thread_id="thread-1")
    seed = LoopEvent.create(
        thread_id="thread-1",
        sequence=0,
        event_type=LoopEventType.LOOP_INITIALIZED,
        payload={"state": state.to_dict()},
        correlation_id="thread-1",
    )
    foreign = LoopEvent.create(
        thread_id="thread-2",
        sequence=1,
        event_type=LoopEventType.ACTION_ISSUED,
        payload={"action": _action("action-1", 0, "architect")},
        correlation_id="thread-2",
    )
    with pytest.raises(ProjectionError, match="同一 thread"):
        EngineStateProjector().replay([seed, foreign])
    gap = LoopEvent.create(
        thread_id="thread-1",
        sequence=2,
        event_type=LoopEventType.ACTION_ISSUED,
        payload={"action": _action("action-1", 0, "architect")},
        correlation_id="thread-1",
    )
    with pytest.raises(ProjectionError, match="sequence"):
        EngineStateProjector().replay([seed, gap])


def test_projector_rejects_invalid_seed_state() -> None:
    invalid_seed = LoopEvent.create(
        thread_id="thread-1",
        sequence=0,
        event_type=LoopEventType.LOOP_INITIALIZED,
        payload={"state": "not-an-object"},
        correlation_id="thread-1",
    )
    with pytest.raises(ProjectionError, match=r"payload\.state"):
        EngineStateProjector().replay([invalid_seed])


def test_projector_rejects_seed_thread_mismatch() -> None:
    state = EngineState(thread_id="different-thread")
    seed = LoopEvent.create(
        thread_id="thread-1",
        sequence=0,
        event_type=LoopEventType.LOOP_INITIALIZED,
        payload={"state": state.to_dict()},
        correlation_id="thread-1",
    )
    with pytest.raises(ProjectionError, match="thread_id"):
        EngineStateProjector().replay([seed])


def test_projector_wraps_reducer_channel_violation() -> None:
    state = EngineState(thread_id="thread-1")
    seed = LoopEvent.create(
        thread_id="thread-1",
        sequence=0,
        event_type=LoopEventType.LOOP_INITIALIZED,
        payload={"state": state.to_dict()},
        correlation_id="thread-1",
    )
    invalid = LoopEvent.create(
        thread_id="thread-1",
        sequence=1,
        event_type=LoopEventType.LIFECYCLE_STATE_UPDATED,
        payload={"changes": {"current_stage": "developer"}},
        correlation_id="thread-1",
    )
    with pytest.raises(ProjectionError, match="越权修改"):
        EngineStateProjector().replay([seed, invalid])
