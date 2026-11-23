"""宿主会话异常结束与 Stop Report 的回归测试。"""

from __future__ import annotations

import json
from io import StringIO
from pathlib import Path

import pytest

from auto_engineering.host.claude_hooks import main
from auto_engineering.host.runtime_driver import (
    HostRunLease,
    HostRunLeaseStore,
    fencing_token_for,
)


def _save_lease(
    root: Path,
    *,
    session_id: str = "session-1",
    disposition: str = "CONTINUE",
    continuation_required: bool = True,
    yield_allowed: bool = False,
) -> HostRunLease:
    lease = HostRunLease(
        schema_version="1.0",
        thread_id="thread-1",
        action_message_id="action-1",
        platform="claude-code",
        host_session_id=session_id,
        build_id="build-1",
        disposition=disposition,
        continuation_required=continuation_required,
        yield_allowed=yield_allowed,
    )
    HostRunLeaseStore(root).save(lease)
    return lease


def test_session_end_records_report_without_clearing_continue_lease(
    tmp_path: Path,
) -> None:
    _save_lease(tmp_path)
    output = StringIO()

    assert main(
        StringIO(json.dumps({
            "hook_event_name": "SessionEnd",
            "cwd": str(tmp_path),
            "session_id": "session-1",
            "reason": "budget_exceeded",
            "transcript_path": "/private/sensitive/transcript.jsonl",
        })),
        output,
    ) == 0

    response = json.loads(output.getvalue())
    assert response["reason_code"] == "HOST_RUNTIME_PROTOCOL_ERROR"
    assert response["lease_cleared"] is False
    assert HostRunLeaseStore(tmp_path).load() is not None

    report_path = tmp_path / response["stop_report_path"]
    report = json.loads(report_path.read_text(encoding="utf-8"))
    assert report == {
        "action_message_id": "action-1",
        "build_id": "build-1",
        "disposition": "CONTINUE",
        "host_session_id": "session-1",
        "last_host_observation": {
            "event": "SessionEnd",
            "reason": "budget_exceeded",
        },
        "lease_cleared": False,
        "next_operation": {
            "argv": ["dev-loop", "--resume", "thread-1"],
            "operation": "resume_active_action",
            "thread_id": "thread-1",
        },
        "continuation": {
            "action_identity": {
                "execution_generation": 1,
                "fencing_token": fencing_token_for("action-1", "session-1", 1),
                "build_id": "build-1",
                "message_id": "action-1",
                "thread_id": "thread-1",
            },
            "after_host_return": "recheck_core_status",
            "forbidden_success_when": ["CONTINUE", "active_action_present"],
            "resume_only_when": [
                "status.active_action.extensions.ae.execution_control.disposition=CONTINUE",
                "status.next_operation.operation=resume_active_action",
                "status.thread_id=action_identity.thread_id",
                "status.next_operation.thread_id=action_identity.thread_id",
                "status.active_action.message_id=action_identity.message_id",
                "status.active_action.execution_generation=action_identity.execution_generation",
                "status.runtime_identity.status=match",
                "status.runtime_identity.action_build_id=action_identity.build_id",
                "status.runtime_identity.current_build_id=action_identity.build_id",
            ],
            "resume_operation": {
                "argv": ["dev-loop", "--resume", "thread-1"],
                "operation": "resume_active_action",
            },
            "schema_version": "1.0",
            "status_operation": {
                "argv": ["dev-loop", "--status", "--format", "json"],
                "operation": "recheck_core_status",
            },
        },
        "platform": "claude-code",
        "reason_code": "HOST_RUNTIME_PROTOCOL_ERROR",
        "schema_version": "1.0",
        "termination_category": "session_ended_with_continue",
        "thread_id": "thread-1",
    }
    assert "transcript" not in report_path.read_text(encoding="utf-8")


@pytest.mark.loop_scenario(id="R09", level="L1")
@pytest.mark.parametrize(
    ("field", "replacement"),
    [("host_session_id", "forged-session"), ("build_id", "wrong-build")],
    ids=("session-mismatch", "build-mismatch"),
)
def test_owner_termination_proof_rejects_session_fence_mismatch(
    tmp_path: Path, field: str, replacement: str,
) -> None:
    from auto_engineering.host.stop_report import HostStopReportStore

    _save_lease(tmp_path)
    output = StringIO()
    assert main(
        StringIO(json.dumps({
            "hook_event_name": "SessionEnd",
            "cwd": str(tmp_path),
            "session_id": "session-1",
        })),
        output,
    ) == 0

    reports = HostStopReportStore(tmp_path)
    report_path = next(reports.root.glob("*.json"))
    report = json.loads(report_path.read_text(encoding="utf-8"))
    report[field] = replacement
    report_path.write_text(json.dumps(report), encoding="utf-8")

    assert not reports.owner_termination_proven_for_action(
        thread_id="thread-1",
        action_message_id="action-1",
        execution_generation=1,
        current_session_id="session-2",
        expected_build_id="build-1",
    )


def test_session_end_is_not_owner_proof_even_with_exact_owner_and_platform(
    tmp_path: Path,
) -> None:
    from auto_engineering.host.stop_report import HostStopReportStore

    _save_lease(tmp_path)
    output = StringIO()
    assert main(
        StringIO(json.dumps({
            "hook_event_name": "SessionEnd",
            "cwd": str(tmp_path),
            "session_id": "session-1",
        })),
        output,
    ) == 0
    reports = HostStopReportStore(tmp_path)

    kwargs = {
        "thread_id": "thread-1",
        "action_message_id": "action-1",
        "execution_generation": 1,
        "current_session_id": None,
        "expected_build_id": "build-1",
        "expected_owner_session_id": "session-1",
        "expected_platform": "claude-code",
    }
    assert not reports.owner_termination_proven_for_action(**kwargs)
    assert not reports.owner_termination_proven_for_action(
        **{**kwargs, "current_session_id": "session-1"}
    )
    assert not reports.owner_termination_proven_for_action(
        **{**kwargs, "expected_owner_session_id": "other-session"}
    )
    assert not reports.owner_termination_proven_for_action(
        **{**kwargs, "expected_platform": "codex"}
    )
    assert not reports.owner_termination_proven_for_action(
        **{**kwargs, "expected_owner_session_id": None}
    )


def test_host_process_exit_proves_same_session_after_adapter_restart(
    tmp_path: Path,
) -> None:
    from auto_engineering.host.stop_report import HostStopReport, HostStopReportStore

    _save_lease(tmp_path)
    lease = HostRunLeaseStore(tmp_path).load()
    assert lease is not None
    report = HostStopReport.from_lease(
        lease,
        event_name="HostProcessExit",
        termination_category="host_process_exited_with_continue",
        reason="adapter observed the previous host process exit",
        lease_cleared=True,
    )
    assert HostRunLeaseStore(tmp_path).clear_if_matches(lease)
    reports = HostStopReportStore(tmp_path)
    reports.save(report)

    assert reports.owner_termination_proven_for_action(
        thread_id="thread-1",
        action_message_id="action-1",
        execution_generation=1,
        current_session_id="session-1",
        expected_build_id="build-1",
        expected_owner_session_id="session-1",
        expected_platform="claude-code",
    )


def test_session_end_preserves_continue_lease_for_auto_resume(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _save_lease(tmp_path)
    monkeypatch.setenv("AE_HOST_ADAPTER_AUTO_RESUME", "1")
    output = StringIO()

    assert main(
        StringIO(json.dumps({
            "hook_event_name": "SessionEnd",
            "cwd": str(tmp_path),
            "session_id": "session-1",
            "reason": "budget_exceeded",
        })),
        output,
    ) == 0

    response = json.loads(output.getvalue())
    assert response["lease_cleared"] is False
    assert HostRunLeaseStore(tmp_path).load() is not None
    report_path = tmp_path / response["stop_report_path"]
    assert json.loads(report_path.read_text(encoding="utf-8"))["lease_cleared"] is False


def test_codex_session_end_defers_to_active_host_adapter(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from auto_engineering.host.codex_hook_dispatch import main as codex_hook_main
    from auto_engineering.host.stop_report import HostStopReportStore

    lease = _save_lease(tmp_path, session_id="codex-session")
    monkeypatch.setenv("AE_HOST_ADAPTER_ACTIVE", "1")
    output = StringIO()

    assert codex_hook_main(
        StringIO(json.dumps({
            "hook_event_name": "SessionEnd",
            "cwd": str(tmp_path),
            "session_id": "codex-session",
        })),
        output,
    ) == 0

    response = json.loads(output.getvalue())
    assert response["systemMessage"] == "Auto-Engineering 退出事实交由外层宿主边界记录"
    remaining_lease = HostRunLeaseStore(tmp_path).load()
    assert remaining_lease is not None
    assert remaining_lease.action_message_id == lease.action_message_id
    assert remaining_lease.host_session_id == lease.host_session_id
    assert list(HostStopReportStore(tmp_path).root.glob("*.json")) == []


def test_session_end_clears_terminal_lease_without_protocol_error(
    tmp_path: Path,
) -> None:
    _save_lease(
        tmp_path,
        disposition="TERMINAL",
        continuation_required=False,
        yield_allowed=True,
    )
    output = StringIO()

    assert main(
        StringIO(json.dumps({
            "hook_event_name": "SessionEnd",
            "cwd": str(tmp_path),
            "session_id": "session-1",
            "reason": "completed",
        })),
        output,
    ) == 0

    response = json.loads(output.getvalue())
    assert response["systemMessage"] == "Auto-Engineering 宿主会话已结束"
    assert "reason_code" not in response
    assert HostRunLeaseStore(tmp_path).load() is None
    reports = list((tmp_path / ".ae-state/host-runtime/stop-reports").glob("*.json"))
    assert reports == []


def test_session_end_records_wait_resource_without_clearing_or_proving_owner(
    tmp_path: Path,
) -> None:
    from auto_engineering.host.stop_report import HostStopReportStore

    _save_lease(
        tmp_path,
        disposition="WAIT_RESOURCE",
        continuation_required=False,
        yield_allowed=True,
    )
    output = StringIO()

    assert main(
        StringIO(json.dumps({
            "hook_event_name": "SessionEnd",
            "cwd": str(tmp_path),
            "session_id": "session-1",
            "reason": "worker_result_unavailable",
        })),
        output,
    ) == 0

    response = json.loads(output.getvalue())
    assert response["lease_cleared"] is False
    assert HostRunLeaseStore(tmp_path).load() is not None
    report = json.loads(
        (tmp_path / response["stop_report_path"]).read_text(encoding="utf-8")
    )
    assert report["disposition"] == "WAIT_RESOURCE"
    assert report["termination_category"] == "session_ended"
    assert not HostStopReportStore(tmp_path).owner_termination_proven_for_action(
        thread_id="thread-1",
        action_message_id="action-1",
        execution_generation=1,
        current_session_id=None,
        expected_build_id="build-1",
        expected_owner_session_id="session-1",
        expected_platform="claude-code",
    )
    assert report["continuation"]["resume_only_when"] == [
        "status.active_action.extensions.ae.execution_control.disposition=CONTINUE",
        "status.next_operation.operation=resume_active_action",
        "status.thread_id=action_identity.thread_id",
        "status.next_operation.thread_id=action_identity.thread_id",
        "status.active_action.message_id=action_identity.message_id",
        "status.active_action.execution_generation=action_identity.execution_generation",
        "status.runtime_identity.status=match",
        "status.runtime_identity.action_build_id=action_identity.build_id",
        "status.runtime_identity.current_build_id=action_identity.build_id",
    ]


def test_session_end_alone_does_not_prove_owner_process_termination(
    tmp_path: Path,
) -> None:
    from auto_engineering.host.stop_report import HostStopReportStore

    _save_lease(
        tmp_path,
        disposition="WAIT_RESOURCE",
        continuation_required=False,
        yield_allowed=True,
    )
    output = StringIO()

    assert main(
        StringIO(json.dumps({
            "hook_event_name": "SessionEnd",
            "cwd": str(tmp_path),
            "session_id": "session-1",
            "reason": "worker_result_unavailable",
        })),
        output,
    ) == 0

    response = json.loads(output.getvalue())
    assert response["lease_cleared"] is False
    assert HostRunLeaseStore(tmp_path).load() is not None
    assert not HostStopReportStore(tmp_path).owner_termination_proven_for_action(
        thread_id="thread-1",
        action_message_id="action-1",
        execution_generation=1,
        current_session_id=None,
        expected_build_id="build-1",
        expected_owner_session_id="session-1",
        expected_platform="claude-code",
    )


def test_session_end_does_not_touch_lease_owned_by_another_session(
    tmp_path: Path,
) -> None:
    _save_lease(tmp_path, session_id="session-owner")
    lease = HostRunLeaseStore(tmp_path).load()
    assert lease is not None
    output = StringIO()

    assert main(
        StringIO(json.dumps({
            "hook_event_name": "SessionEnd",
            "cwd": str(tmp_path),
            "session_id": "session-other",
            "reason": "interrupted",
        })),
        output,
    ) == 0

    response = json.loads(output.getvalue())
    assert response["systemMessage"] == "Auto-Engineering 宿主会话已结束"
    assert HostRunLeaseStore(tmp_path).load() == lease


def test_session_end_observation_is_bounded_and_allowlisted(tmp_path: Path) -> None:
    _save_lease(tmp_path)
    output = StringIO()
    long_reason = "x" * 500

    assert main(
        StringIO(json.dumps({
            "hook_event_name": "SessionEnd",
            "cwd": str(tmp_path),
            "session_id": "session-1",
            "reason": long_reason,
            "secret": "must-not-be-recorded",
            "last_host_receipt": {"raw": "must-not-be-recorded"},
        })),
        output,
    ) == 0

    response = json.loads(output.getvalue())
    report_path = tmp_path / response["stop_report_path"]
    report_text = report_path.read_text(encoding="utf-8")
    report = json.loads(report_text)
    assert len(report["last_host_observation"]["reason"]) == 128
    assert "must-not-be-recorded" not in report_text


def test_stop_failure_records_protocol_report_for_continue_lease(tmp_path: Path) -> None:
    _save_lease(tmp_path)
    output = StringIO()

    assert main(
        StringIO(json.dumps({
            "hook_event_name": "StopFailure",
            "cwd": str(tmp_path),
            "session_id": "session-1",
            "reason": "budget_exhausted",
        })),
        output,
    ) == 0

    response = json.loads(output.getvalue())
    assert response["reason_code"] == "HOST_RUNTIME_PROTOCOL_ERROR"
    assert HostRunLeaseStore(tmp_path).load() is not None
    report_path = tmp_path / response["stop_report_path"]
    report = json.loads(report_path.read_text(encoding="utf-8"))
    assert report["termination_category"] == "host_action_failed_with_continue"
    assert report["last_host_observation"]["event"] == "StopFailure"
