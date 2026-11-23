"""Phase 53 T248：SQLite append-only EventStore。"""

from __future__ import annotations

import inspect
import json
import sqlite3
from pathlib import Path

import pytest

from auto_engineering.engine.state import EngineState
from auto_engineering.loop import event_store as event_store_module
from auto_engineering.loop import event_store_codec, event_store_schema
from auto_engineering.loop.event_store import (
    SQLiteEventStore,
    StateProjectionMismatchError,
)
from auto_engineering.loop.events import LoopEvent, LoopEventType
from auto_engineering.loop.projector import EngineStateProjector, ProjectionError


def _event(
    sequence: int,
    *,
    thread_id: str = "thread-1",
    event_type: LoopEventType = LoopEventType.LOOP_INITIALIZED,
    causation_id: str | None = None,
    event_id: str | None = None,
    created_at: str | None = None,
) -> LoopEvent:
    return LoopEvent.create(
        thread_id=thread_id,
        sequence=sequence,
        event_type=event_type,
        payload={"sequence": sequence},
        causation_id=causation_id,
        correlation_id=thread_id,
        event_id=event_id,
        created_at=created_at,
    )


def test_append_batch_and_query_preserve_stream_order() -> None:
    with SQLiteEventStore(":memory:") as store:
        store.append([_event(0), _event(1, event_type=LoopEventType.ACTION_ISSUED)])

        assert [event.sequence for event in store.load_stream("thread-1")] == [0, 1]
        assert store.next_sequence("thread-1") == 2


def test_append_rejects_cross_thread_batch() -> None:
    with SQLiteEventStore(":memory:") as store:
        with pytest.raises(ValueError, match="一个 thread"):
            store.append([
                _event(0, thread_id="thread-1"),
                _event(0, thread_id="thread-2"),
            ])


def test_latest_thread_uses_latest_event_without_checkpoint() -> None:
    with SQLiteEventStore(":memory:") as store:
        store.append(
            [_event(0, thread_id="older-thread", created_at="2026-01-01T00:00:00+00:00")]
        )
        store.append(
            [
                _event(
                    0,
                    thread_id="newer-thread",
                    created_at="2026-01-02T00:00:00+00:00",
                )
            ]
        )

        assert store.latest_thread() == "newer-thread"


def test_unfinished_threads_finds_older_thread_after_newer_terminal_thread() -> None:
    with SQLiteEventStore(":memory:") as store:
        store.append([_event(0, thread_id="unfinished-thread")])
        store.append([_event(0, thread_id="finished-thread")])
        store.append([
            _event(
                1,
                thread_id="finished-thread",
                event_type=LoopEventType.LOOP_COMPLETED,
            )
        ])

        assert store.unfinished_threads() == ["unfinished-thread"]


def test_current_thread_prefers_older_unfinished_thread_over_newer_terminal_thread() -> None:
    with SQLiteEventStore(":memory:") as store:
        store.append([_event(0, thread_id="unfinished-thread")])
        store.append([_event(0, thread_id="finished-thread")])
        store.append([
            _event(
                1,
                thread_id="finished-thread",
                event_type=LoopEventType.LOOP_COMPLETED,
            )
        ])

        assert store.current_thread() == "unfinished-thread"


def test_current_thread_is_empty_after_all_threads_are_terminal() -> None:
    with SQLiteEventStore(":memory:") as store:
        store.append([_event(0, thread_id="finished-thread")])
        store.append([_event(
            1,
            thread_id="finished-thread",
            event_type=LoopEventType.LOOP_COMPLETED,
        )])

        assert store.current_thread() is None


def test_projector_rejects_retired_state_patch_events_with_stable_error() -> None:
    state = EngineState(
        thread_id="legacy-thread",
        current_stage="gap_review",
    )
    events = [
        LoopEvent.create(
            thread_id=state.thread_id,
            sequence=0,
            event_type=LoopEventType.LOOP_INITIALIZED,
            payload={"state": state.to_dict()},
            correlation_id=state.thread_id,
        ),
        LoopEvent.create(
            thread_id=state.thread_id,
            sequence=1,
            event_type=LoopEventType.STAGE_ADVANCED,
            payload={
                "from": "gap_review",
                "to": "research",
                "state_patch": {"pending_research_ids": ["gap-1"]},
            },
            correlation_id=state.thread_id,
        ),
    ]

    with pytest.raises(ProjectionError, match="STATE_PATCH_FORBIDDEN"):
        EngineStateProjector().replay(events)


def test_current_thread_rejects_multiple_unfinished_threads() -> None:
    with SQLiteEventStore(":memory:") as store:
        store.append([_event(0, thread_id="thread-a")])
        store.append([_event(0, thread_id="thread-b")])

        with pytest.raises(ValueError, match="PROJECT_THREAD_AMBIGUOUS"):
            store.current_thread()


def test_recovery_bundle_rejects_projection_drift_after_event_commit() -> None:
    state = EngineState(
        thread_id="thread-recovery",
        requirement="恢复一致性",
        current_stage="architect",
    )
    action = {
        "schema_version": "1.1",
        "message_type": "action",
        "message_id": "action-recovery",
        "thread_id": state.thread_id,
        "tick": 0,
        "stage": "architect",
        "correlation_id": state.thread_id,
        "extensions": {},
        "action": "architect",
    }
    events = [
        LoopEvent.create(
            thread_id=state.thread_id,
            sequence=0,
            event_type=LoopEventType.LOOP_INITIALIZED,
            payload={"state": state.to_dict()},
            correlation_id=state.thread_id,
        ),
        LoopEvent.create(
            thread_id=state.thread_id,
            sequence=1,
            event_type=LoopEventType.ACTION_ISSUED,
            payload={"action": action},
            correlation_id=state.thread_id,
        ),
    ]
    with SQLiteEventStore(":memory:") as store:
        store.commit_tick(
            events=events,
            state=state,
            action=action,
        )
        drifted = state.to_dict()
        drifted["requirement"] = "投影漂移"
        store._conn.execute(
            "UPDATE engine_state_projections SET state_json = ? WHERE thread_id = ?",
            (json.dumps(drifted), state.thread_id),
        )
        with pytest.raises(StateProjectionMismatchError):
            store.load_recovery_bundle(state.thread_id)


def test_commit_tick_rolls_back_if_state_changes_after_projection_check() -> None:
    state = EngineState(
        thread_id="thread-commit-state-race",
        requirement="事务内状态一致性",
        current_stage="architect",
    )
    action = {
        "schema_version": "1.1",
        "message_type": "action",
        "message_id": "action-commit-state-race",
        "thread_id": state.thread_id,
        "tick": 1,
        "stage": "architect",
        "correlation_id": state.thread_id,
        "extensions": {},
        "action": "architect",
    }
    events = [
        LoopEvent.create(
            thread_id=state.thread_id,
            sequence=0,
            event_type=LoopEventType.LOOP_INITIALIZED,
            payload={"state": state.to_dict()},
            correlation_id=state.thread_id,
        ),
        LoopEvent.create(
            thread_id=state.thread_id,
            sequence=1,
            event_type=LoopEventType.ACTION_ISSUED,
            payload={"action": action},
            correlation_id=state.thread_id,
        ),
    ]

    def mutate_after_event_insert(point: str) -> None:
        if point == "after_events":
            state.tick = 1

    with SQLiteEventStore(
        ":memory:", fault_injector=mutate_after_event_insert,
    ) as store:
        with pytest.raises(StateProjectionMismatchError, match="tick"):
            store.commit_tick(events=events, state=state, action=action)

        assert store.load_stream(state.thread_id) == []
        assert store.load_projection(state.thread_id) is None


def test_recovery_bundle_keeps_one_snapshot_during_concurrent_tick(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    state = EngineState(
        thread_id="thread-recovery-race",
        requirement="并发恢复一致性",
        current_stage="architect",
    )
    action = {
        "schema_version": "1.1",
        "message_type": "action",
        "message_id": "action-recovery-race",
        "thread_id": state.thread_id,
        "tick": 0,
        "stage": "architect",
        "correlation_id": state.thread_id,
        "extensions": {},
        "action": "architect",
    }
    database = tmp_path / "events.db"
    reader = SQLiteEventStore(database)
    writer = SQLiteEventStore(database)
    reader.commit_tick(
        events=[
            LoopEvent.create(
                thread_id=state.thread_id,
                sequence=0,
                event_type=LoopEventType.LOOP_INITIALIZED,
                payload={"state": state.to_dict()},
                correlation_id=state.thread_id,
            ),
            LoopEvent.create(
                thread_id=state.thread_id,
                sequence=1,
                event_type=LoopEventType.ACTION_ISSUED,
                payload={"action": action},
                correlation_id=state.thread_id,
            ),
        ],
        state=state,
        action=action,
    )
    original_load_stream = reader._load_stream_unlocked
    writer_committed = False

    def load_stream_then_commit(thread_id: str) -> list[LoopEvent]:
        nonlocal writer_committed
        stream = original_load_stream(thread_id)
        if not writer_committed:
            writer_committed = True
            writer.commit_tick(
                events=[
                    LoopEvent.create(
                        thread_id=thread_id,
                        sequence=len(stream),
                        event_type=LoopEventType.RESULT_REJECTION_RECORDED,
                        payload={
                            "action_message_id": action["message_id"],
                            "candidate_sha256": "a" * 64,
                            "candidate_result_message_id": "rejected-result",
                            "error_code": "ARCHITECT_PLAN_INVALID",
                            "violations": [],
                            "rejection_source": "core_result",
                        },
                        correlation_id=thread_id,
                        causation_id=action["message_id"],
                    )
                ],
                state=state,
                action=action,
            )
        return stream

    monkeypatch.setattr(reader, "_load_stream_unlocked", load_stream_then_commit)
    try:
        recovered_state, recovered_action = reader.load_recovery_bundle(
            state.thread_id
        )

        assert recovered_state.to_dict() == state.to_dict()
        assert recovered_action == action
        assert writer.load_stream(state.thread_id)[-1].sequence == 2
    finally:
        reader.close()
        writer.close()


def test_recovery_bundle_rejects_action_snapshot_sequence_drift() -> None:
    state = EngineState(
        thread_id="thread-recovery",
        requirement="恢复一致性",
        current_stage="architect",
    )
    action = {
        "schema_version": "1.1",
        "message_type": "action",
        "message_id": "action-recovery",
        "thread_id": state.thread_id,
        "tick": 0,
        "stage": "architect",
        "correlation_id": state.thread_id,
        "extensions": {},
        "action": "architect",
    }
    events = [
        LoopEvent.create(
            thread_id=state.thread_id,
            sequence=0,
            event_type=LoopEventType.LOOP_INITIALIZED,
            payload={"state": state.to_dict()},
            correlation_id=state.thread_id,
        ),
        LoopEvent.create(
            thread_id=state.thread_id,
            sequence=1,
            event_type=LoopEventType.ACTION_ISSUED,
            payload={"action": action},
            correlation_id=state.thread_id,
        ),
    ]
    with SQLiteEventStore(":memory:") as store:
        store.commit_tick(
            events=events,
            state=state,
            action=action,
        )
        store._conn.execute(
            "UPDATE action_snapshots SET sequence = ? WHERE thread_id = ?",
            (99, state.thread_id),
        )
        with pytest.raises(ValueError, match="ACTION_SNAPSHOT_SEQUENCE_MISMATCH"):
            store.load_recovery_bundle(state.thread_id)


@pytest.mark.parametrize(
    ("snapshot_action", "error_code"),
    [
        ("unknown_action", "ACTION_SNAPSHOT_SCHEMA_INVALID"),
        ("developer", "ACTION_SNAPSHOT_CONTENT_MISMATCH"),
    ],
)
def test_recovery_bundle_rejects_action_snapshot_not_bound_to_action_event(
    snapshot_action: str,
    error_code: str,
) -> None:
    state = EngineState(
        thread_id="thread-recovery",
        requirement="恢复 Action 快照",
        current_stage="architect",
    )
    action = {
        "schema_version": "1.1",
        "message_type": "action",
        "message_id": "action-recovery",
        "thread_id": state.thread_id,
        "tick": 0,
        "stage": "architect",
        "correlation_id": state.thread_id,
        "extensions": {},
        "action": "architect",
    }
    events = [
        LoopEvent.create(
            thread_id=state.thread_id,
            sequence=0,
            event_type=LoopEventType.LOOP_INITIALIZED,
            payload={"state": state.to_dict()},
            correlation_id=state.thread_id,
        ),
        LoopEvent.create(
            thread_id=state.thread_id,
            sequence=1,
            event_type=LoopEventType.ACTION_ISSUED,
            payload={"action": action},
            correlation_id=state.thread_id,
        ),
    ]
    with SQLiteEventStore(":memory:") as store:
        store.commit_tick(events=events, state=state, action=action)
        corrupted_action = {**action, "action": snapshot_action}
        store._conn.execute(
            "UPDATE action_snapshots SET action_json = ? WHERE thread_id = ?",
            (json.dumps(corrupted_action), state.thread_id),
        )

        with pytest.raises(ValueError, match=error_code):
            store.load_recovery_bundle(state.thread_id)


def test_load_action_snapshot_rejects_content_not_bound_to_action_event() -> None:
    state = EngineState(
        thread_id="thread-snapshot-read",
        requirement="拒绝不可信 Action 快照",
        current_stage="architect",
    )
    action = {
        "schema_version": "1.1",
        "message_type": "action",
        "message_id": "action-snapshot-read",
        "thread_id": state.thread_id,
        "tick": 0,
        "stage": "architect",
        "correlation_id": state.thread_id,
        "extensions": {},
        "action": "architect",
    }
    events = [
        LoopEvent.create(
            thread_id=state.thread_id,
            sequence=0,
            event_type=LoopEventType.LOOP_INITIALIZED,
            payload={"state": state.to_dict()},
            correlation_id=state.thread_id,
        ),
        LoopEvent.create(
            thread_id=state.thread_id,
            sequence=1,
            event_type=LoopEventType.ACTION_ISSUED,
            payload={"action": action},
            correlation_id=state.thread_id,
        ),
    ]

    with SQLiteEventStore(":memory:") as store:
        store.commit_tick(events=events, state=state, action=action)
        store._conn.execute(
            "UPDATE action_snapshots SET action_json = ? WHERE thread_id = ?",
            (json.dumps({**action, "action": "developer"}), state.thread_id),
        )

        with pytest.raises(ValueError, match="ACTION_SNAPSHOT_CONTENT_MISMATCH"):
            store.load_action_snapshot(state.thread_id)


def test_load_action_snapshot_rejects_missing_snapshot_for_existing_event_stream() -> None:
    state = EngineState(
        thread_id="thread-missing-action-snapshot",
        requirement="事件存在但快照丢失时不能误报无状态",
        current_stage="architect",
    )
    action = {
        "schema_version": "1.1",
        "message_type": "action",
        "message_id": "action-missing-snapshot",
        "thread_id": state.thread_id,
        "tick": 0,
        "stage": "architect",
        "correlation_id": state.thread_id,
        "extensions": {},
        "action": "architect",
    }
    events = [
        LoopEvent.create(
            thread_id=state.thread_id,
            sequence=0,
            event_type=LoopEventType.LOOP_INITIALIZED,
            payload={"state": state.to_dict()},
            correlation_id=state.thread_id,
        ),
        LoopEvent.create(
            thread_id=state.thread_id,
            sequence=1,
            event_type=LoopEventType.ACTION_ISSUED,
            payload={"action": action},
            correlation_id=state.thread_id,
        ),
    ]

    with SQLiteEventStore(":memory:") as store:
        store.commit_tick(events=events, state=state, action=action)
        store._conn.execute(
            "DELETE FROM action_snapshots WHERE thread_id = ?", (state.thread_id,),
        )

        with pytest.raises(ValueError, match="ACTION_SNAPSHOT_MISSING"):
            store.load_action_snapshot(state.thread_id)


def test_commit_tick_rejects_action_snapshot_not_bound_to_action_event() -> None:
    state = EngineState(
        thread_id="thread-commit-action",
        requirement="提交前校验 Action 快照",
        current_stage="architect",
    )
    issued_action = {
        "schema_version": "1.1",
        "message_type": "action",
        "message_id": "action-issued",
        "thread_id": state.thread_id,
        "tick": 0,
        "stage": "architect",
        "correlation_id": state.thread_id,
        "extensions": {},
        "action": "architect",
    }
    events = [
        LoopEvent.create(
            thread_id=state.thread_id,
            sequence=0,
            event_type=LoopEventType.LOOP_INITIALIZED,
            payload={"state": state.to_dict()},
            correlation_id=state.thread_id,
        ),
        LoopEvent.create(
            thread_id=state.thread_id,
            sequence=1,
            event_type=LoopEventType.ACTION_ISSUED,
            payload={"action": issued_action},
            correlation_id=state.thread_id,
        ),
    ]
    mismatched_snapshot = {**issued_action, "action": "developer"}

    with SQLiteEventStore(":memory:") as store:
        with pytest.raises(ValueError, match="ACTION_SNAPSHOT_CONTENT_MISMATCH"):
            store.commit_tick(events=events, state=state, action=mismatched_snapshot)

        assert store.load_stream(state.thread_id) == []
        assert store.load_projection(state.thread_id) is None
        assert store.load_action_snapshot(state.thread_id) is None


def test_commit_tick_rejects_action_snapshot_without_action_event() -> None:
    state = EngineState(
        thread_id="thread-commit-action-missing",
        requirement="没有规范 Action 事件时拒绝持久化快照",
        current_stage="architect",
    )
    action = {
        "schema_version": "1.1",
        "message_type": "action",
        "message_id": "action-without-event",
        "thread_id": state.thread_id,
        "tick": 0,
        "stage": "architect",
        "correlation_id": state.thread_id,
        "extensions": {},
        "action": "architect",
    }
    event = LoopEvent.create(
        thread_id=state.thread_id,
        sequence=0,
        event_type=LoopEventType.LOOP_INITIALIZED,
        payload={"state": state.to_dict()},
        correlation_id=state.thread_id,
    )

    with SQLiteEventStore(":memory:") as store:
        with pytest.raises(ValueError, match="ACTION_ISSUED_EVENT_MISSING"):
            store.commit_tick(events=[event], state=state, action=action)

        assert store.load_stream(state.thread_id) == []
        assert store.load_projection(state.thread_id) is None
        assert store.load_action_snapshot(state.thread_id) is None


@pytest.mark.parametrize(
    ("table", "columns", "values"),
    [
        (
            "engine_state_projections",
            "thread_id, sequence, state_json, updated_at",
            ("thread-orphan", 0, "{}", "2026-01-01T00:00:00+00:00"),
        ),
        (
            "action_snapshots",
            "thread_id, message_id, sequence, action_json, updated_at",
            (
                "thread-orphan",
                "action-orphan",
                0,
                "{}",
                "2026-01-01T00:00:00+00:00",
            ),
        ),
        (
            "protocol_result_replays",
            "thread_id, causation_id, result_hash, response_json, created_at",
            (
                "thread-orphan",
                "cause-orphan",
                "a" * 64,
                "{}",
                "2026-01-01T00:00:00+00:00",
            ),
        ),
        (
            "effect_receipts",
            "thread_id, action_message_id, kind, relative_path, sha256, byte_count, created_at",
            (
                "thread-orphan",
                "action-orphan",
                "artifact",
                "artifact.json",
                "a" * 64,
                2,
                "2026-01-01T00:00:00+00:00",
            ),
        ),
    ],
)
def test_event_store_fails_closed_on_orphan_recovery_records_without_events(
    table: str,
    columns: str,
    values: tuple[object, ...],
) -> None:
    """仅无事件且无派生记录才可视为不存在的 thread。"""

    placeholders = ", ".join("?" for _ in values)
    with SQLiteEventStore(":memory:") as store:
        store._conn.execute(
            f"INSERT INTO {table} ({columns}) VALUES ({placeholders})",
            values,
        )

        operations = (
            ("current_thread", lambda: store.current_thread()),
            ("load_projection", lambda: store.load_projection("thread-orphan")),
            ("load_stream", lambda: store.load_stream("thread-orphan")),
            ("load_recovery_bundle", lambda: store.load_recovery_bundle("thread-orphan")),
            (
                "load_protocol_result",
                lambda: store.load_protocol_result("thread-orphan", "cause-orphan"),
            ),
            (
                "load_effect_receipts",
                lambda: store.load_effect_receipts("thread-orphan", "action-orphan"),
            ),
            (
                "replace_protocol_result_response",
                lambda: store.replace_protocol_result_response(
                    "thread-orphan", "cause-orphan", {"action": "done"}
                ),
            ),
            (
                "load_action_snapshot",
                lambda: store.load_action_snapshot("thread-orphan"),
            ),
        )
        missing_rejections = []
        for name, operation in operations:
            try:
                operation()
            except ValueError as exc:
                if "RECOVERY_RECORD_WITHOUT_EVENT_STREAM" not in str(exc):
                    missing_rejections.append(f"{name}: {exc}")
            else:
                missing_rejections.append(name)
        assert missing_rejections == []


def test_recovery_bundle_accepts_state_conflict_gate_bound_to_event() -> None:
    """状态协调 Gate 由 StateConflictDetected 持久化后仍可恢复。"""

    thread_id = "thread-reconciliation"
    state = EngineState(thread_id=thread_id, current_stage="architect")
    initial_action = {
        "schema_version": "1.1",
        "message_type": "action",
        "message_id": "original-action",
        "thread_id": thread_id,
        "tick": 1,
        "stage": "architect",
        "correlation_id": thread_id,
        "extensions": {},
        "action": "architect",
    }
    gate_action = {
        "schema_version": "1.1",
        "message_type": "action",
        "message_id": "reconciliation-gate",
        "thread_id": thread_id,
        "tick": 2,
        "stage": "architect",
        "correlation_id": thread_id,
        "extensions": {},
        "action": "gate",
        "gate": {
            "id": "state_reconciliation",
            "type": "decision",
            "options": [{"id": "reinitialize", "label": "重新初始化"}],
        },
    }
    events = [
        LoopEvent.create(
            thread_id=thread_id,
            sequence=0,
            event_type=LoopEventType.LOOP_INITIALIZED,
            payload={"state": state.to_dict()},
            correlation_id=thread_id,
        ),
        LoopEvent.create(
            thread_id=thread_id,
            sequence=1,
            event_type=LoopEventType.ACTION_ISSUED,
            payload={"action": initial_action},
            correlation_id=thread_id,
        ),
    ]
    active_state = EngineStateProjector().replay(events)
    conflict = LoopEvent.create(
        thread_id=thread_id,
        sequence=2,
        event_type=LoopEventType.STATE_CONFLICT_DETECTED,
        payload={
            "changes": {
                "state_reconciliation": {
                    "status": "waiting_user",
                    "gate_message_id": gate_action["message_id"],
                    "reason_codes": ["design_source_changed"],
                    "missing_anchors": [],
                    "intent": {
                        "mode": "design_reconciliation",
                        "design_doc_path": "design.md",
                        "design_doc_digest": "sha256:new",
                        "scope": None,
                    },
                    "gate_action": gate_action,
                }
            }
        },
        causation_id=gate_action["message_id"],
        correlation_id=thread_id,
    )
    reconciled_state = EngineStateProjector().replay([*events, conflict])

    with SQLiteEventStore(":memory:") as store:
        store.commit_tick(events=events, state=active_state, action=initial_action)
        store.commit_tick(
            events=[conflict],
            state=reconciled_state,
            action=gate_action,
        )

        _, recovered_action = store.load_recovery_bundle(thread_id)

    assert recovered_action == gate_action


def test_duplicate_event_id_rolls_back_entire_batch() -> None:
    with SQLiteEventStore(":memory:") as store:
        duplicate_id = "same-event"

        with pytest.raises(sqlite3.IntegrityError):
            store.append([_event(0, event_id=duplicate_id), _event(1, event_id=duplicate_id)])

        assert store.load_stream("thread-1") == []


def test_duplicate_stream_sequence_is_rejected_without_partial_write() -> None:
    with SQLiteEventStore(":memory:") as store:
        store.append([_event(0)])

        with pytest.raises(ValueError, match="连续"):
            store.append([_event(1), _event(0, event_type=LoopEventType.ACTION_ISSUED)])

        assert [event.sequence for event in store.load_stream("thread-1")] == [0]


def test_append_rejects_state_patch_field_even_when_null() -> None:
    event = LoopEvent.create(
        thread_id="thread-1",
        sequence=0,
        event_type=LoopEventType.STAGE_ADVANCED,
        payload={"from": "architect", "to": "developer", "state_patch": None},
        correlation_id="thread-1",
    )
    with SQLiteEventStore(":memory:") as store:
        with pytest.raises(ValueError, match="STATE_PATCH_FORBIDDEN"):
            store.append([event])


def test_result_accepted_requires_causation_id() -> None:
    with SQLiteEventStore(":memory:") as store:
        with pytest.raises(ValueError, match="causation_id"):
            store.append([_event(0, event_type=LoopEventType.RESULT_ACCEPTED)])


def test_store_rejects_sequence_gap() -> None:
    with SQLiteEventStore(":memory:") as store:
        with pytest.raises(ValueError, match="连续"):
            store.append([_event(1)])


def test_file_store_appends_explicit_sequences(tmp_path: Path) -> None:
    db_path = tmp_path / "events.db"
    with SQLiteEventStore(db_path) as store:
        for index in range(12):
            store.append([_event(index, event_type=LoopEventType.GUARDRAIL_EVALUATED)])
        assert len(store.load_stream("thread-1")) == 12


def test_semantic_signature_is_canonical_thread_scoped_and_read_only(
    tmp_path: Path,
) -> None:
    db_path = tmp_path / "events.db"
    with SQLiteEventStore(db_path) as store:
        store.append([_event(0, thread_id="thread-1")])
        store.append([_event(0, thread_id="thread-2")])
        signature = store.semantic_signature("thread-1")
        assert signature is not None
        assert signature[0] == "thread-1"
        assert signature[1:3] == (0, 1)

    with SQLiteEventStore(db_path, read_only=True) as store:
        assert store.semantic_signature("thread-1") == signature
        with pytest.raises(sqlite3.OperationalError):
            store.append([_event(1, thread_id="thread-1")])


def test_semantic_signature_without_active_thread_is_empty() -> None:
    with SQLiteEventStore(":memory:") as store:
        store.append([_event(0, event_type=LoopEventType.LOOP_COMPLETED)])
        assert store.semantic_signature() is None

    with pytest.raises(ValueError, match="READ_ONLY"):
        SQLiteEventStore(":memory:", read_only=True)


def test_close_is_idempotent_and_rejects_further_use(tmp_path: Path) -> None:
    store = SQLiteEventStore(tmp_path / "events.db")
    store.close()
    store.close()

    with pytest.raises(RuntimeError, match="已关闭"):
        store.load_stream("thread-1")


def test_event_store_has_one_canonical_persistence_codec() -> None:
    """持久化编解码必须集中在单一模块，避免 EventStore 再长出第二套逻辑。"""

    assert event_store_module._json_dumps is event_store_codec.dumps
    assert event_store_module._json_loads is event_store_codec.loads
    assert SQLiteEventStore._row_to_event is event_store_codec.event_from_row


def test_event_store_rebuilds_projection_from_its_event_stream() -> None:
    state = EngineState(thread_id="thread-1", current_stage="architect")
    event = LoopEvent.create(
        thread_id=state.thread_id,
        sequence=0,
        event_type=LoopEventType.LOOP_INITIALIZED,
        payload={"state": state.to_dict()},
        correlation_id=state.thread_id,
    )
    with SQLiteEventStore(":memory:") as store:
        store.append([event])
        store._conn.execute(
            "DELETE FROM engine_state_projections WHERE thread_id = ?",
            (state.thread_id,),
        )
        store._conn.commit()

        rebuilt = store.rebuild_projection(state.thread_id)

        assert rebuilt.thread_id == state.thread_id
        assert store.load_projection(state.thread_id) is not None


def test_load_projection_rejects_projection_sequence_drift() -> None:
    state = EngineState(thread_id="thread-1", current_stage="architect")
    event = LoopEvent.create(
        thread_id=state.thread_id,
        sequence=0,
        event_type=LoopEventType.LOOP_INITIALIZED,
        payload={"state": state.to_dict()},
        correlation_id=state.thread_id,
    )
    with SQLiteEventStore(":memory:") as store:
        store.append([event])
        store.rebuild_projection(state.thread_id)
        store._conn.execute(
            "UPDATE engine_state_projections SET sequence = 4 WHERE thread_id = ?",
            (state.thread_id,),
        )
        store._conn.commit()

        with pytest.raises(ValueError, match="STATE_PROJECTION_SEQUENCE_MISMATCH"):
            store.load_projection(state.thread_id)


def test_load_projection_rejects_state_that_drifted_from_event_replay() -> None:
    state = EngineState(thread_id="thread-1", requirement="canonical")
    event = LoopEvent.create(
        thread_id=state.thread_id,
        sequence=0,
        event_type=LoopEventType.LOOP_INITIALIZED,
        payload={"state": state.to_dict()},
        correlation_id=state.thread_id,
    )
    with SQLiteEventStore(":memory:") as store:
        store.append([event])
        store.rebuild_projection(state.thread_id)
        corrupt = state.to_dict()
        corrupt["requirement"] = "stale projection"
        store._conn.execute(
            "UPDATE engine_state_projections SET state_json = ? WHERE thread_id = ?",
            (json.dumps(corrupt), state.thread_id),
        )
        store._conn.commit()

        with pytest.raises(StateProjectionMismatchError):
            store.load_projection(state.thread_id)


def test_event_store_rejects_replacing_unknown_result_replay() -> None:
    with SQLiteEventStore(":memory:") as store:
        with pytest.raises(ValueError, match="回放记录"):
            store.replace_protocol_result_response(
                "thread-1", "missing-result", {"action": "done"}
            )
    source = inspect.getsource(SQLiteEventStore)
    assert "json.dumps" not in source
    assert "json.loads" not in source


def test_event_store_has_one_canonical_schema_initializer() -> None:
    source = inspect.getsource(SQLiteEventStore)
    assert event_store_module._ensure_schema is event_store_schema.ensure_schema
    assert "CREATE TABLE" not in source
