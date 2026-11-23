"""宿主返回边界自动续驱动的纯决策测试。"""

from __future__ import annotations

import pytest

from auto_engineering.cli.action_status import status_action_summary
from auto_engineering.host.continuation_driver import (
    continuation_decision,
    main,
    should_resume_host,
)
from auto_engineering.host.host_run_lease import fencing_token_for


def _status(*, active: bool = True, operation: str = "resume_active_action") -> dict:
    payload: dict[str, object] = {
        "thread_id": "thread-1",
        "current_stage": "critic",
        "expected_stage": "critic",
        "tick": 1,
        "next_operation": {
            "operation": operation,
            "thread_id": "thread-1",
        },
        "runtime_identity": {
            "action_build_id": "build-1",
            "current_build_id": "build-1",
            "status": "match",
        },
    }
    if active:
        payload["active_action"] = {
            "message_id": "action-1",
            "stage": "critic",
            "execution_generation": 1,
            "extensions": {
                "ae": {"execution_control": {"disposition": "CONTINUE"}}
            },
        }
    return payload


def _lease(
    *,
    disposition: str = "CONTINUE",
    continuation_required: bool = True,
    yield_allowed: bool = False,
) -> dict[str, object]:
    return {
        "thread_id": "thread-1",
        "action_message_id": "action-1",
        "schema_version": "1.0",
        "platform": "claude-code",
        "host_session_id": "session-1",
        "build_id": "build-1",
        "disposition": disposition,
        "continuation_required": continuation_required,
        "yield_allowed": yield_allowed,
        "execution_generation": 1,
        "fencing_token": fencing_token_for("action-1", "session-1", 1),
    }


def test_resumes_only_when_core_has_active_continue_action() -> None:
    assert should_resume_host(_status(), _lease()) is True


def test_does_not_resume_without_active_action_or_resume_operation() -> None:
    assert should_resume_host(_status(active=False), _lease()) is False
    assert should_resume_host(_status(operation="stop"), _lease()) is False


def test_does_not_resume_when_core_execution_control_is_not_continue() -> None:
    status = _status()
    status["active_action"]["extensions"] = {
        "ae": {"execution_control": {"disposition": "WAIT_RESOURCE"}}
    }

    assert should_resume_host(status, _lease()) is False


@pytest.mark.parametrize(
    "extensions",
    [
        None,
        {},
        {"other": {"execution_control": {"disposition": "CONTINUE"}}},
        {"ae": None},
        {"ae": {}},
        {"ae": {"execution_control": None}},
        {"ae": {"execution_control": {}}},
    ],
)
def test_does_not_resume_when_core_execution_control_is_missing_or_malformed(
    extensions: object,
) -> None:
    status = _status()
    status["active_action"]["extensions"] = extensions

    assert should_resume_host(status, _lease()) is False


def test_does_not_resume_user_wait_terminal_or_yieldable_lease() -> None:
    assert should_resume_host(_status(), _lease(disposition="WAIT_USER")) is False
    assert should_resume_host(_status(), _lease(disposition="TERMINAL")) is False
    assert should_resume_host(_status(), _lease(yield_allowed=True)) is False


def test_does_not_resume_when_active_action_generation_differs_from_lease() -> None:
    status = _status()
    status["active_action"]["execution_generation"] = 2

    assert should_resume_host(status, _lease()) is False


def test_does_not_resume_when_active_action_generation_is_missing() -> None:
    status = _status()
    del status["active_action"]["execution_generation"]

    assert should_resume_host(status, _lease()) is False


def test_does_not_resume_when_action_build_does_not_match_lease() -> None:
    status = _status()
    status["runtime_identity"]["status"] = "mismatch"
    status["runtime_identity"]["current_build_id"] = "build-2"

    assert should_resume_host(status, _lease()) is False


def test_does_not_resume_when_persisted_lease_fencing_token_is_invalid() -> None:
    lease = _lease()
    lease["fencing_token"] = "0" * 64

    assert should_resume_host(_status(), lease) is False


def test_status_action_summary_preserves_execution_generation() -> None:
    summary = status_action_summary({
        "message_id": "action-1",
        "execution_generation": 3,
    })

    assert summary["execution_generation"] == 3


def test_status_action_summary_resolves_all_supported_build_identity_shapes() -> None:
    actions = (
        {"runtime_vector": {"engine_build_id": "build-vector"}},
        {"extensions": {"ae": {"runtime_revision": {"engine_build_id": "build-revision"}}}},
        {"extensions": {"ae": {"runtime": {"build_id": "build-runtime"}}}},
    )

    for action, expected in zip(
        actions,
        ("build-vector", "build-revision", "build-runtime"),
        strict=True,
    ):
        assert status_action_summary(action)["runtime_identity"] == {
            "engine_build_id": expected,
        }


def test_does_not_resume_when_action_result_repair_is_exhausted(tmp_path) -> None:
    import json

    journal_dir = tmp_path / "outcomes"
    journal_dir.mkdir()
    (journal_dir / "action-1.json").write_text(
        json.dumps({
            "status": "assembly_rejected",
            "action_message_id": "action-1",
            "repairable": False,
        }),
        encoding="utf-8",
    )

    assert should_resume_host(_status(), _lease(), journal_dir) is False


def test_resumes_when_action_result_repair_is_still_available(tmp_path) -> None:
    import json

    journal_dir = tmp_path / "outcomes"
    journal_dir.mkdir()
    (journal_dir / "action-1.json").write_text(
        json.dumps({
            "status": "assembly_rejected",
            "action_message_id": "action-1",
            "repairable": True,
        }),
        encoding="utf-8",
    )

    assert should_resume_host(_status(), _lease(), journal_dir) is True


@pytest.mark.parametrize(
    ("status", "repair_fields"),
    [
        ("rejected", {}),
        ("assembly_rejected", {}),
        ("rejected", {"repairable": "true"}),
        ("assembly_rejected", {"repairable": 1}),
        ("rejected", {"repairable": None}),
    ],
)
def test_does_not_resume_rejected_journal_without_boolean_repair_permission(
    tmp_path, status: str, repair_fields: dict[str, object]
) -> None:
    import json

    journal_dir = tmp_path / "outcomes"
    journal_dir.mkdir()
    record = {
        "status": status,
        "action_message_id": "action-1",
        **repair_fields,
    }
    (journal_dir / "action-1.json").write_text(
        json.dumps(record),
        encoding="utf-8",
    )

    assert should_resume_host(_status(), _lease(), journal_dir) is False


def test_does_not_resume_after_host_protocol_failure(tmp_path) -> None:
    """协议终态即使暂留 CONTINUE lease，也不得重复喂给同一坏 Action。"""
    import json

    journal_dir = tmp_path / "outcomes"
    journal_dir.mkdir()
    (journal_dir / "action-1.json").write_text(
        json.dumps({
            "status": "protocol_failed",
            "failure_kind": "protocol",
            "action_message_id": "action-1",
            "result": {
                "spawned": False,
                "spawn_error_code": "HOST_PROTOCOL_FAILURE",
            },
        }),
        encoding="utf-8",
    )

    assert should_resume_host(_status(), _lease(), journal_dir) is False
    assert continuation_decision(_status(), _lease(), journal_dir) == "blocked"


def test_does_not_resume_when_journal_is_corrupt_or_identity_is_unsafe(tmp_path) -> None:
    import json

    journal_dir = tmp_path / "outcomes"
    journal_dir.mkdir()
    journal = journal_dir / "action-1.json"
    journal.write_text("not-json", encoding="utf-8")
    assert should_resume_host(_status(), _lease(), journal_dir) is False
    journal.write_text(json.dumps({"status": "worker_failed"}), encoding="utf-8")
    assert should_resume_host(_status(), _lease(), journal_dir) is False
    unsafe_status = _status()
    unsafe_status["active_action"] = {"message_id": "../escape"}
    assert should_resume_host(unsafe_status, _lease(), journal_dir) is False


def test_does_not_resume_for_protocol_failure_kind_or_result_code(tmp_path) -> None:
    import json

    journal_dir = tmp_path / "outcomes"
    journal_dir.mkdir()
    journal = journal_dir / "action-1.json"
    journal.write_text(
        json.dumps({
            "action_message_id": "action-1",
            "failure_kind": "protocol",
            "status": "worker_failed",
        }),
        encoding="utf-8",
    )
    assert should_resume_host(_status(), _lease(), journal_dir) is False
    journal.write_text(
        json.dumps({
            "action_message_id": "action-1",
            "status": "worker_failed",
            "result": {"spawn_error_code": "HOST_PROTOCOL_FAILURE"},
        }),
        encoding="utf-8",
    )
    assert should_resume_host(_status(), _lease(), journal_dir) is False


def test_cli_emits_machine_decision_without_mutating_inputs(tmp_path) -> None:
    import json

    status_path = tmp_path / "status.json"
    lease_path = tmp_path / "lease.json"
    status_path.write_text(json.dumps(_status()), encoding="utf-8")
    lease_path.write_text(json.dumps(_lease()), encoding="utf-8")
    journal_dir = tmp_path / "outcomes"
    journal_dir.mkdir()

    assert main([
        "--status-file", str(status_path),
        "--lease-file", str(lease_path),
        "--outcome-journal-dir", str(journal_dir),
    ]) == 0
    assert status_path.read_text(encoding="utf-8") == json.dumps(_status())
    assert lease_path.read_text(encoding="utf-8") == json.dumps(_lease())


@pytest.mark.parametrize("status_payload", ["", "{invalid json", "[]", "{}"])
def test_cli_blocks_when_core_status_is_missing_or_malformed(
    tmp_path, capsys, status_payload: str
) -> None:
    import json

    status_path = tmp_path / "status.json"
    status_path.write_text(status_payload, encoding="utf-8")
    lease_path = tmp_path / "lease.json"
    lease_path.write_text(json.dumps(_lease()), encoding="utf-8")
    journal_dir = tmp_path / "outcomes"
    journal_dir.mkdir()

    assert main([
        "--status-file", str(status_path),
        "--lease-file", str(lease_path),
        "--outcome-journal-dir", str(journal_dir),
    ]) == 0
    assert capsys.readouterr().out == "blocked\n"


def test_continuation_decision_stops_normally_without_pending_resume() -> None:
    status = _status(operation="wait_user")

    assert continuation_decision(status, _lease()) == "stop"


def test_continuation_decision_blocks_recovery_signal_before_continue_lease() -> None:
    status = _status()
    status["recovery_required"] = True

    assert continuation_decision(status, _lease()) == "blocked"


def test_real_rejected_nonrepairable_action_blocks_continuation(tmp_path) -> None:
    """真实宿主 Outcome Journal 的 rejected 状态不可再次喂回同一 Action。"""
    import json

    journal_dir = tmp_path / "outcomes"
    journal_dir.mkdir()
    (journal_dir / "action-1.json").write_text(
        json.dumps({
            "status": "rejected",
            "action_message_id": "action-1",
            "repairable": False,
        }),
        encoding="utf-8",
    )

    assert should_resume_host(_status(), _lease(), journal_dir) is False
    assert continuation_decision(_status(), _lease(), journal_dir) == "blocked"


def test_corrupt_outcome_journal_blocks_continuation(tmp_path) -> None:
    """无法读取已有恢复事实时必须停下，不能把它当成没有失败记录。"""
    journal_dir = tmp_path / "outcomes"
    journal_dir.mkdir()
    (journal_dir / "action-1.json").write_text("{invalid json", encoding="utf-8")

    assert should_resume_host(_status(), _lease(), journal_dir) is False
    assert continuation_decision(_status(), _lease(), journal_dir) == "blocked"
