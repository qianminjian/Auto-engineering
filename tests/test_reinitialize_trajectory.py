from __future__ import annotations

import json
from pathlib import Path

import pytest

from auto_engineering.cli.dev_loop import _process_state_reconciliation_result
from auto_engineering.engine.state import EngineState
from auto_engineering.loop.event_store import SQLiteEventStore
from auto_engineering.loop.events import LoopEvent, LoopEventType
from auto_engineering.loop.protocol import (
    action_envelope,
    payload_digest,
    validate_action_envelope,
)
from auto_engineering.loop.state_reconciliation import (
    StateReconciliationError,
    StateReconciliationService,
)


def _seed(
    root: Path, event_db_path: Path | None = None,
) -> tuple[SQLiteEventStore, EngineState, dict]:
    events = SQLiteEventStore(event_db_path or root / "events.db")
    state = EngineState(
        requirement="按当前设计开发",
        thread_id="thread-old",
        current_stage="developer",
        tick=4,
        state_reconciliation={
            "status": "waiting_user",
            "gate_message_id": "gate-message",
            "intent": {
                "mode": "design_doc",
                "design_doc_path": "design/current.md",
                "design_doc_digest": "sha256:abc",
                "scope": None,
            },
        },
    )
    gate = action_envelope(
        {
            "action": "gate",
            "gate": {
                "id": "state_reconciliation",
                "type": "decision",
                "options": [
                    {"id": "reinitialize", "label": "重新初始化"},
                    {"id": "reconcile", "label": "修复状态并继续"},
                ],
            },
        },
        thread_id=state.thread_id,
        tick=5,
        stage=state.current_stage,
        message_id="gate-message",
    )
    events.commit_tick(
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
                payload={"action": gate},
                correlation_id=state.thread_id,
            ),
        ],
        state=state,
        action=gate,
    )
    return events, state, gate


def _result(gate: dict, resolution: str = "reinitialize") -> dict:
    return {
        "schema_version": "1.1",
        "message_type": "result",
        "message_id": "result-choice",
        "thread_id": gate["thread_id"],
        "tick": gate["tick"],
        "stage": gate["stage"],
        "causation_id": gate["message_id"],
        "correlation_id": gate["correlation_id"],
        "extensions": {},
        "gate_resolution": {
            "gate_id": "state_reconciliation",
            "resolution": resolution,
        },
    }


def test_reinitialize_selection_supersedes_old_thread_and_keeps_audit(tmp_path: Path) -> None:
    events, _, gate = _seed(tmp_path)

    outcome = StateReconciliationService(events).select(_result(gate))

    projection = events.load_projection("thread-old")
    assert projection is not None
    assert projection.thread_status == "superseded"
    assert projection.state_reconciliation is not None
    assert projection.state_reconciliation["choice"] == "reinitialize"
    assert outcome.choice == "reinitialize"
    assert outcome.intent["design_doc_path"] == "design/current.md"
    assert outcome.new_thread_id == projection.state_reconciliation["new_thread_id"]
    assert outcome.response["action"] == "done"
    assert outcome.response["verdict"] == "SUPERSEDED"
    validate_action_envelope(outcome.response)
    _, recovered_action = events.load_recovery_bundle("thread-old")
    assert recovered_action == outcome.response
    assert [event.event_type.value for event in events.load_stream("thread-old")][-3:] == [
        "StateReconciliationSelected",
        "ThreadSuperseded",
        "ActionIssued",
    ]


def test_reinitialize_selection_is_idempotent(tmp_path: Path) -> None:
    events, _, gate = _seed(tmp_path)
    service = StateReconciliationService(events)
    result = _result(gate)

    first = service.select(result)
    repeated = service.select(result)

    assert repeated == first
    stream = events.load_stream("thread-old")
    assert len(stream) == 6
    accepted = [
        event for event in stream
        if event.event_type is LoopEventType.RESULT_ACCEPTED
    ]
    assert len(accepted) == 1
    assert accepted[0].payload["result_hash"] == payload_digest(result)


def test_reinitialize_result_validation_is_read_only(tmp_path: Path) -> None:
    events, _, gate = _seed(tmp_path)
    before = events.load_stream("thread-old")

    StateReconciliationService(events).validate(_result(gate))

    assert events.load_stream("thread-old") == before


def test_cli_state_reconciliation_projection_accepts_current_valid_result(
    tmp_path: Path,
) -> None:
    from auto_engineering.cli.state_reconciliation_projection import (
        validate_state_reconciliation_result_file,
    )

    events, _, gate = _seed(tmp_path)
    result_file = tmp_path / "state-reconciliation-result.json"
    result_file.write_text(json.dumps(_result(gate)), encoding="utf-8")

    projected = validate_state_reconciliation_result_file(
        result_file=result_file,
        active_thread="thread-old",
        events=events,
    )

    assert projected == {
        "action": "validation_passed",
        "stage": "developer",
        "thread_id": "thread-old",
        "causation_id": "gate-message",
    }


def test_cli_state_reconciliation_projection_rejects_invalid_protocol_result(
    tmp_path: Path,
) -> None:
    from auto_engineering.cli.state_reconciliation_projection import (
        validate_state_reconciliation_result_file,
    )

    events, _, gate = _seed(tmp_path)
    invalid = _result(gate)
    invalid["schema_version"] = "1.0"
    result_file = tmp_path / "invalid-result.json"
    result_file.write_text(json.dumps(invalid), encoding="utf-8")

    projected = validate_state_reconciliation_result_file(
        result_file=result_file,
        active_thread="thread-old",
        events=events,
    )

    assert projected is not None
    assert projected["error_code"] == "SCHEMA_VERSION_UNSUPPORTED"


def test_cli_state_reconciliation_projection_rejects_missing_state(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from auto_engineering.cli import state_reconciliation_projection as projection
    from auto_engineering.loop.state_reconciliation import StateReconciliationService

    events, _, gate = _seed(tmp_path)
    monkeypatch.setattr(StateReconciliationService, "validate", lambda self, result: None)
    monkeypatch.setattr(events, "load_projection", lambda thread_id: None)
    result_file = tmp_path / "missing-state-result.json"
    result_file.write_text(json.dumps(_result(gate)), encoding="utf-8")

    projected = projection.validate_state_reconciliation_result_file(
        result_file=result_file,
        active_thread="thread-old",
        events=events,
    )

    assert projected is not None
    assert projected["error_code"] == "STATE_RECONCILIATION_RESULT_INVALID"


def test_selection_must_bind_active_gate_message(tmp_path: Path) -> None:
    events, _, gate = _seed(tmp_path)
    result = _result(gate)
    result["causation_id"] = "wrong-gate"

    with pytest.raises(StateReconciliationError, match="causation"):
        StateReconciliationService(events).select(result)


def test_unknown_selection_fails_closed(tmp_path: Path) -> None:
    events, _, gate = _seed(tmp_path)

    with pytest.raises(StateReconciliationError, match="resolution"):
        StateReconciliationService(events).select(_result(gate, "discard-everything"))


def test_cli_reinitialize_creates_new_thread_and_replays_new_action(tmp_path: Path) -> None:
    design = tmp_path / "design" / "current.md"
    design.parent.mkdir()
    design.write_text(
        "## B1. 页面\n### B1.1 容器\n#### 初始化页面\n",
        encoding="utf-8",
    )
    events, _, gate = _seed(tmp_path)
    result = _result(gate)
    result_file = tmp_path / "result.json"
    result_file.write_text(json.dumps(result), encoding="utf-8")

    action = _process_state_reconciliation_result(
        result_file=result_file,
        root=tmp_path,
        events=events,
    )

    assert action is not None
    assert action["thread_id"] != "thread-old"
    assert action["action"] == "project_setup_required"
    old_projection = events.load_projection("thread-old")
    assert old_projection is not None
    assert old_projection.thread_status == "superseded"
    assert events.load_projection(action["thread_id"]) is not None

    repeated = _process_state_reconciliation_result(
        result_file=result_file,
        root=tmp_path,
        events=events,
    )
    assert repeated == action
    StateReconciliationService(events).validate(result)
    assert StateReconciliationService(events).select(result).response == action


@pytest.mark.parametrize("recovery_entry", ["result", "resume"])
def test_reinitialize_recovers_after_new_action_before_replay_binding(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str], recovery_entry: str,
) -> None:
    design = tmp_path / "design" / "current.md"
    design.parent.mkdir()
    design.write_text("## B1. 页面\n### B1.1 容器\n#### 初始化页面\n", encoding="utf-8")
    event_db = tmp_path / ".ae-state" / "events.db"
    event_db.parent.mkdir()
    events, _, gate = _seed(tmp_path, event_db)
    result = _result(gate)
    result_file = tmp_path / "result.json"
    result_file.write_text(json.dumps(result), encoding="utf-8")

    def interrupt_binding(*args: object, **kwargs: object) -> None:
        raise RuntimeError("CRASH_AFTER_NEW_ACTION")

    monkeypatch.setattr(events, "replace_protocol_result_response", interrupt_binding)
    with pytest.raises(RuntimeError, match="CRASH_AFTER_NEW_ACTION"):
        _process_state_reconciliation_result(result_file=result_file, root=tmp_path, events=events)
    old_state = events.load_projection("thread-old")
    assert old_state is not None and old_state.state_reconciliation is not None
    target_id = old_state.state_reconciliation["new_thread_id"]
    first_action = events.load_action_snapshot(target_id)
    assert first_action is not None
    events.close()

    reopened = SQLiteEventStore(event_db)
    import importlib

    dev_loop = importlib.import_module("auto_engineering.cli.dev_loop")
    from auto_engineering.cli.status import _collect_status_json

    monkeypatch.setattr(
        dev_loop._dev_loop_paths, "ensure_event_db_path", lambda root: event_db,
    )
    dev_loop.run_tick_status(tmp_path)
    pending_status = json.loads(capsys.readouterr().out)
    assert pending_status["next_operation"]["argv"] == [
        "dev-loop", "--resume", "thread-old",
    ]
    assert _collect_status_json(tmp_path)["next_operation"] == pending_status["next_operation"]
    if recovery_entry == "resume":
        dev_loop.run_tick_resume("thread-old", tmp_path)
        assert json.loads(capsys.readouterr().out)["thread_id"] == target_id
    else:
        recovered = _process_state_reconciliation_result(
            result_file=result_file, root=tmp_path, events=reopened,
        )
        assert recovered == first_action
    assert set(reopened.thread_ids()) == {"thread-old", target_id}
    assert reopened.load_protocol_result("thread-old", gate["message_id"]) == (
        payload_digest(result), first_action,
    )
    assert sum(
        event.event_type is LoopEventType.PROTOCOL_RESULT_RESPONSE_REBOUND
        for event in reopened.load_stream("thread-old")
    ) == 1


def test_reinitialize_recovers_after_selection_before_new_thread(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from auto_engineering.loop import design_ledger_reinitialization

    design = tmp_path / "design" / "current.md"
    design.parent.mkdir()
    design.write_text("## B1. 页面\n### B1.1 容器\n#### 初始化页面\n", encoding="utf-8")
    events, _, gate = _seed(tmp_path)
    result_file = tmp_path / "result.json"
    result_file.write_text(json.dumps(_result(gate)), encoding="utf-8")
    real_intake = design_ledger_reinitialization.reinitialize_design_intake

    def interrupt_intake(*args: object, **kwargs: object) -> None:
        raise RuntimeError("CRASH_AFTER_SELECTION")

    monkeypatch.setattr(design_ledger_reinitialization, "reinitialize_design_intake", interrupt_intake)
    with pytest.raises(RuntimeError, match="CRASH_AFTER_SELECTION"):
        _process_state_reconciliation_result(result_file=result_file, root=tmp_path, events=events)
    old_state = events.load_projection("thread-old")
    assert old_state is not None and old_state.state_reconciliation is not None
    target_id = old_state.state_reconciliation["new_thread_id"]
    assert events.load_stream(target_id) == []
    events.close()

    monkeypatch.setattr(design_ledger_reinitialization, "reinitialize_design_intake", real_intake)
    reopened = SQLiteEventStore(tmp_path / "events.db")
    recovered = _process_state_reconciliation_result(
        result_file=result_file, root=tmp_path, events=reopened,
    )
    assert recovered is not None and recovered["thread_id"] == target_id
    assert reopened.load_protocol_result("thread-old", gate["message_id"]) is not None


@pytest.mark.parametrize(
    ("target_collision", "error_code"),
    [
        (True, "STATE_REINITIALIZATION_TARGET_CONFLICT"),
        (False, "STATE_REINITIALIZATION_ACTIVE_THREAD_CONFLICT"),
    ],
)
def test_reinitialize_rejects_unrelated_active_thread(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    target_collision: bool, error_code: str,
) -> None:
    from auto_engineering.loop import design_ledger_reinitialization

    events, _, gate = _seed(tmp_path)
    result_file = tmp_path / "result.json"
    result_file.write_text(json.dumps(_result(gate)), encoding="utf-8")

    def interrupt_intake(*args: object, **kwargs: object) -> None:
        raise RuntimeError("CRASH_AFTER_SELECTION")

    monkeypatch.setattr(design_ledger_reinitialization, "reinitialize_design_intake", interrupt_intake)
    with pytest.raises(RuntimeError, match="CRASH_AFTER_SELECTION"):
        _process_state_reconciliation_result(result_file=result_file, root=tmp_path, events=events)
    old_state = events.load_projection("thread-old")
    assert old_state is not None and old_state.state_reconciliation is not None
    target_id = old_state.state_reconciliation["new_thread_id"]
    unrelated_id = target_id if target_collision else "other-active-thread"
    unrelated = EngineState(requirement="另一项需求", thread_id=unrelated_id)
    unrelated_action = action_envelope(
        {"action": "gate", "gate": {"id": "unrelated", "type": "decision", "options": []}},
        thread_id=unrelated_id, tick=0, stage="architect",
    )
    events.commit_tick(
        events=[
            LoopEvent.create(
                thread_id=unrelated_id, sequence=0,
                event_type=LoopEventType.LOOP_INITIALIZED,
                payload={"state": unrelated.to_dict()}, correlation_id=unrelated_id,
            ),
            LoopEvent.create(
                thread_id=unrelated_id, sequence=1,
                event_type=LoopEventType.ACTION_ISSUED,
                payload={"action": unrelated_action}, correlation_id=unrelated_id,
            ),
        ],
        state=unrelated, action=unrelated_action,
    )

    with pytest.raises(ValueError, match=error_code):
        _process_state_reconciliation_result(result_file=result_file, root=tmp_path, events=events)
    assert not any(
        event.event_type is LoopEventType.PROTOCOL_RESULT_RESPONSE_REBOUND
        for event in events.load_stream("thread-old")
    )


def test_resume_finishes_selected_reinitialization_after_process_exit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
) -> None:
    import importlib

    dev_loop = importlib.import_module("auto_engineering.cli.dev_loop")
    from auto_engineering.cli.status import _collect_status_json
    from auto_engineering.loop import design_ledger_reinitialization

    design = tmp_path / "design" / "current.md"
    design.parent.mkdir()
    design.write_text("## B1. 页面\n### B1.1 容器\n#### 初始化页面\n", encoding="utf-8")
    event_db = tmp_path / ".ae-state" / "events.db"
    event_db.parent.mkdir()
    events, _, gate = _seed(tmp_path, event_db)
    result_file = tmp_path / "result.json"
    result_file.write_text(json.dumps(_result(gate)), encoding="utf-8")
    real_intake = design_ledger_reinitialization.reinitialize_design_intake

    def interrupt_intake(*args: object, **kwargs: object) -> None:
        raise RuntimeError("CRASH_AFTER_SELECTION")

    monkeypatch.setattr(design_ledger_reinitialization, "reinitialize_design_intake", interrupt_intake)
    with pytest.raises(RuntimeError, match="CRASH_AFTER_SELECTION"):
        _process_state_reconciliation_result(result_file=result_file, root=tmp_path, events=events)
    old_state = events.load_projection("thread-old")
    assert old_state is not None and old_state.state_reconciliation is not None
    target_id = old_state.state_reconciliation["new_thread_id"]
    events.close()
    monkeypatch.setattr(design_ledger_reinitialization, "reinitialize_design_intake", real_intake)
    monkeypatch.setattr(
        dev_loop._dev_loop_paths, "ensure_event_db_path", lambda root: event_db,
    )

    dev_loop.run_tick_status(tmp_path)
    pending_status = json.loads(capsys.readouterr().out)
    assert pending_status["current_stage"] == "state_reconciliation"
    assert pending_status["next_operation"]["argv"] == [
        "dev-loop", "--resume", "thread-old",
    ]
    generic_status = _collect_status_json(tmp_path)
    assert generic_status["next_operation"] == pending_status["next_operation"]

    dev_loop.run_tick_resume("thread-old", tmp_path)
    resumed = json.loads(capsys.readouterr().out)
    assert resumed["thread_id"] == target_id
    with SQLiteEventStore(event_db) as reopened:
        assert reopened.load_protocol_result("thread-old", gate["message_id"]) is not None
