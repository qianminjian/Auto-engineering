"""Worker evidence 与跨会话 generation 恢复的合同回归。"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from auto_engineering.host.path_contract import worker_outcome_path
from auto_engineering.host.runtime_driver import HostRunLease, HostRunLeaseStore
from auto_engineering.host.worker_evidence import (
    HostEvidenceValidationError,
    _canonical_worker_business_status,
    _native_business_artifact,
    native_outcomes_are_ready,
    parse_private_worker_artifact,
)


def test_native_result_parsing_has_one_dedicated_canonical_module() -> None:
    assert _canonical_worker_business_status.__module__ == ("auto_engineering.host.worker_native_result_parser")
    assert _native_business_artifact.__module__ == ("auto_engineering.host.worker_native_result_parser")


def test_native_result_accepts_one_wrapped_nested_business_object() -> None:
    artifact = _native_business_artifact(
        {
            "result": {
                "content": [
                    {
                        "type": "text",
                        "text": '前缀 {"plan":{"steps":["保留嵌套"]}} 后缀',
                    }
                ]
            }
        },
        worker_id="architect-0",
        status="completed",
    )

    assert artifact == {
        "worker_id": "architect-0",
        "status": "completed",
        "payload": {"plan": {"steps": ["保留嵌套"]}},
        "summary": "native_worker_result",
    }


def test_native_result_ignores_inline_json_example_before_single_fenced_object() -> None:
    text = (
        "设计上下文中的 canonical_design_item_refs 为空 `{}`。\n"
        "```json\n"
        '{"batch_plan": [{"batch_id": "B1"}], "file_list": ["src/a.py"]}\n'
        "```"
    )

    artifact = _native_business_artifact(
        {"content": [{"type": "text", "text": text}]},
        worker_id="architect-0",
        status="completed",
    )

    assert artifact["payload"] == {
        "batch_plan": [{"batch_id": "B1"}],
        "file_list": ["src/a.py"],
    }


def test_native_result_preserves_inline_code_in_json_string() -> None:
    business = {"assessment": "运行 `pytest` 后再运行 `ruff`", "findings": []}

    artifact = _native_business_artifact(
        {"content": [{"type": "text", "text": json.dumps(business, ensure_ascii=False)}]},
        worker_id="critic-0",
        status="completed",
    )

    assert artifact["payload"] == business


def test_native_result_accepts_text_block_list_and_normalizes_alias_status() -> None:
    artifact = _native_business_artifact(
        [{"type": "text", "text": '{"files_changed":[]}'}],
        worker_id="developer-0",
        status="success",
    )

    assert artifact["status"] == "success"
    assert artifact["payload"] == {"files_changed": []}


def test_native_result_accepts_exact_claude_result_annotation() -> None:
    business = {"plan": "implement range window"}
    host_annotation = {"status": "completed", "summary": "Architect finished"}
    text = f"{json.dumps(business)}\n<result>\n{json.dumps(host_annotation)}\n</result>"

    artifact = _native_business_artifact(
        {"content": [{"type": "text", "text": text}]},
        worker_id="architect-0",
        status="completed",
    )

    assert artifact["payload"] == business


def test_native_result_rejects_claude_result_annotation_status_mismatch() -> None:
    text = '{"plan":"implement range window"}\n<result>{"status":"failed","summary":"not completed"}</result>'

    with pytest.raises(HostEvidenceValidationError, match="WORKER_NATIVE_RESULT_INVALID"):
        _native_business_artifact(
            {"content": [{"type": "text", "text": text}]},
            worker_id="architect-0",
            status="completed",
        )


def test_native_result_rejects_duplicate_keys_in_claude_result_annotation() -> None:
    text = (
        '{"plan":"implement range window"}\n'
        '<result>{"status":"failed","status":"completed",'
        '"summary":"finished"}</result>'
    )

    with pytest.raises(HostEvidenceValidationError, match="WORKER_NATIVE_RESULT_INVALID"):
        _native_business_artifact(
            {"content": [{"type": "text", "text": text}]},
            worker_id="architect-0",
            status="completed",
        )


@pytest.mark.parametrize(
    "raw",
    [
        {},
        {"result": []},
        {"content": [{"type": "image", "data": "ignored"}]},
        {"content": [{"type": "text", "text": "{not-json"}]},
        [{"type": "image", "data": "ignored"}],
        [{"type": "text", "text": "{not-json"}],
        {"result": {"result": {"plan": "nested-wrapper"}}},
    ],
)
def test_native_result_rejects_missing_or_ambiguous_business_object(raw: object) -> None:
    with pytest.raises(HostEvidenceValidationError, match="WORKER_NATIVE_RESULT_INVALID"):
        _native_business_artifact(
            raw,
            worker_id="worker-0",
            status="completed",
        )


@pytest.mark.parametrize(
    "raw",
    [
        {"plan": "ok", "native_worker_handle": "forbidden"},
        {"worker_id": "worker-0", "status": "completed"},
        {
            "worker_id": "other-worker",
            "status": "completed",
            "payload": {},
            "summary": "wrong identity",
        },
    ],
)
def test_native_result_rejects_host_fields_and_partial_worker_envelopes(raw: object) -> None:
    with pytest.raises(HostEvidenceValidationError, match="WORKER_NATIVE_RESULT"):
        _native_business_artifact(raw, worker_id="worker-0", status="completed")


def test_native_result_rejects_non_mapping_result_wrapper() -> None:
    with pytest.raises(HostEvidenceValidationError, match="WORKER_NATIVE_RESULT_INVALID"):
        _native_business_artifact(
            {"result": "not-an-object"},
            worker_id="worker-0",
            status="completed",
        )


def test_native_result_rejects_duplicate_json_object_keys() -> None:
    text = '{"plan":"first","plan":"second"}'
    with pytest.raises(HostEvidenceValidationError, match="WORKER_NATIVE_RESULT_INVALID"):
        _native_business_artifact(
            {"content": [{"type": "text", "text": text}]},
            worker_id="worker-0",
            status="completed",
        )


@pytest.mark.parametrize("constant", ["NaN", "Infinity", "-Infinity"])
def test_native_result_rejects_non_standard_json_numbers_in_text(
    constant: str,
) -> None:
    text = f'{{"amount":{constant}}}'

    with pytest.raises(HostEvidenceValidationError, match="WORKER_NATIVE_RESULT_INVALID"):
        _native_business_artifact(
            {"content": [{"type": "text", "text": text}]},
            worker_id="worker-0",
            status="completed",
        )


def test_private_worker_artifact_accepts_one_outcome_wrapper() -> None:
    raw = {
        "outcome": {
            "worker_id": "worker-0",
            "status": "completed",
            "payload": {"plan": "done"},
            "summary": "业务完成",
        }
    }

    assert parse_private_worker_artifact(raw, worker_id="worker-0") == raw["outcome"]


@pytest.mark.parametrize(
    "raw",
    [
        None,
        {
            "worker_id": "other-worker",
            "status": "completed",
            "payload": {},
            "summary": "业务完成",
        },
        {
            "worker_id": "worker-0",
            "status": "completed",
            "payload": [],
            "summary": "业务完成",
        },
    ],
)
def test_private_worker_artifact_rejects_invalid_envelope(raw: object) -> None:
    with pytest.raises(
        HostEvidenceValidationError,
        match="WORKER_PRIVATE_ARTIFACT_INVALID:worker-0",
    ):
        parse_private_worker_artifact(raw, worker_id="worker-0")


def test_private_worker_artifact_normalizes_missing_summary_once() -> None:
    raw = {"worker_id": "worker-0", "status": "completed", "payload": {}}

    assert parse_private_worker_artifact(raw, worker_id="worker-0") == {
        **raw,
        "summary": "native_worker_result",
    }


def test_completed_worker_envelope_requires_action_business_payload() -> None:
    raw = {
        "worker_id": "architect-0",
        "status": "completed",
        "payload": {},
        "summary": "native_worker_result",
    }
    expected_format = {
        "plan": "string",
        "batch_plan": "array",
        "design_change_requests": "alternative branch",
    }

    with pytest.raises(
        HostEvidenceValidationError,
        match="WORKER_PRIVATE_ARTIFACT_INVALID:architect-0",
    ):
        parse_private_worker_artifact(
            raw,
            worker_id="architect-0",
            status="completed",
            expected_format=expected_format,
        )


def test_private_architect_plan_payload_omits_mutually_exclusive_change_branch() -> None:
    expected_format = {
        "design_change_requests": "alternative branch",
        "plan": "string",
        "batch_plan": "array",
        "file_list": "array",
        "contracts": "object",
        "obligations": "array",
        "decision_impacts": "array",
    }
    payload = {
        "plan": "A sufficiently detailed implementation plan.",
        "batch_plan": [{"batch_id": "B1"}],
        "file_list": ["src/example.py"],
        "contracts": {},
        "obligations": [],
        "decision_impacts": [],
    }

    assert parse_private_worker_artifact(
        payload,
        worker_id="architect-0",
        status="completed",
        expected_format=expected_format,
    ) == {
        "worker_id": "architect-0",
        "status": "completed",
        "payload": payload,
        "summary": "native_worker_result",
    }


def test_business_status_normalization_is_fail_closed_for_non_string() -> None:
    assert _canonical_worker_business_status(None) is None
    assert _canonical_worker_business_status("timeout") == "timed_out"


@pytest.mark.loop_scenario(id="R04", level="L1")
def test_native_ready_rejects_stale_generation_or_fence() -> None:
    action = {
        "message_id": "action-ready",
        "execution_generation": 2,
        "fencing_token": "f" * 64,
        "spawn": {"invocations": [{"worker_id": "worker-0"}]},
        "host_execution": {
            "workers": [
                {
                    "worker_id": "worker-0",
                    "execution_generation": 2,
                    "fencing_token": "f" * 64,
                }
            ],
        },
    }
    outcome = {
        "worker_id": "worker-0",
        "native_worker_handle": "native-0",
        "status": "completed",
        "payload": {"done": True},
        "summary": "完成",
        "actual_model": "test-model",
        "isolation_evidence": "fresh_context",
        "execution_generation": 2,
        "fencing_token": "f" * 64,
    }
    assert native_outcomes_are_ready(action=action, outcome_items=[outcome])
    stale_generation = {**outcome, "execution_generation": 1}
    stale_fence = {**outcome, "fencing_token": "e" * 64}
    assert not native_outcomes_are_ready(action=action, outcome_items=[stale_generation])
    assert not native_outcomes_are_ready(action=action, outcome_items=[stale_fence])


def _action_with_worker(message_id: str = "action-private-recovery") -> dict:
    return {
        "message_id": message_id,
        "thread_id": "thread-private-recovery",
        "spawn": {"invocations": [{"worker_id": "worker-0"}]},
        "extensions": {"ae": {"runtime": {"build_id": "build-private-recovery"}}},
    }


def _save_lease(root: Path, action: dict, *, session: str) -> None:
    HostRunLeaseStore(root).save(
        HostRunLease.from_action(
            {
                **action,
                "extensions": {
                    "ae": {
                        "execution_control": {
                            "schema_version": "1.0",
                            "disposition": "CONTINUE",
                            "continuation_required": True,
                            "yield_allowed": False,
                            "allowed_stop_reasons": [],
                        },
                        "runtime": {"build_id": "build-private-recovery"},
                    }
                },
            },
            platform="codex",
            host_session_id=session,
        )
    )


def test_worker_execution_generation_waits_after_stop_report_without_terminal_evidence(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from auto_engineering.cli.dev_loop import _bind_worker_execution_identity
    from auto_engineering.cli.host_action_identity import ExecutionOwnershipUncertainError
    from auto_engineering.host.stop_report import handle_host_session_end

    monkeypatch.setenv("AE_HOST_PLATFORM", "codex")
    monkeypatch.setenv("CODEX_THREAD_ID", "session-a-thread")
    monkeypatch.setenv("CODEX_SESSION_ID", "session-a")
    action = _action_with_worker("action-stop-report-generation")
    first = _bind_worker_execution_identity(action, tmp_path)
    _save_lease(tmp_path, first, session="session-a")
    assert (
        handle_host_session_end(
            tmp_path,
            {"hook_event_name": "HostProcessExit", "session_id": "session-a"},
        )["lease_cleared"]
        is True
    )

    monkeypatch.setenv("CODEX_THREAD_ID", "session-b-thread")
    monkeypatch.setenv("CODEX_SESSION_ID", "session-b")
    assert first["execution_generation"] == 1
    with pytest.raises(
        ExecutionOwnershipUncertainError,
        match="WORKER_OWNERSHIP_UNCERTAIN:worker-0",
    ):
        _bind_worker_execution_identity(action, tmp_path)


def test_partial_recovery_artifact_does_not_hide_another_unknown_worker_owner(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """多 Worker 恢复逐个核验；一个 Worker 的 artifact 不能授权其他 Worker 重跑。"""
    from auto_engineering.cli.dev_loop import _bind_worker_execution_identity
    from auto_engineering.cli.host_action_identity import ExecutionOwnershipUncertainError
    from auto_engineering.host.stop_report import handle_host_session_end

    monkeypatch.setenv("AE_HOST_PLATFORM", "codex")
    monkeypatch.setenv("CODEX_THREAD_ID", "partial-owner-session-a")
    monkeypatch.setenv("CODEX_SESSION_ID", "partial-owner-session-a")
    action = {
        "message_id": "action-partial-worker-owner",
        "thread_id": "thread-partial-worker-owner",
        "spawn": {
            "invocations": [
                {"worker_id": "worker-0"},
                {"worker_id": "worker-1"},
            ],
        },
        "extensions": {"ae": {"runtime": {"build_id": "build-private-recovery"}}},
    }
    first = _bind_worker_execution_identity(action, tmp_path)
    _save_lease(tmp_path, first, session="partial-owner-session-a")
    assert (
        handle_host_session_end(
            tmp_path,
            {
                "hook_event_name": "HostProcessExit",
                "session_id": "partial-owner-session-a",
            },
        )["lease_cleared"]
        is True
    )
    outcome_path = tmp_path / worker_outcome_path(action["message_id"], "worker-0", 1)
    outcome_path.parent.mkdir(parents=True, exist_ok=True)
    outcome_path.write_text(
        json.dumps(
            {
                "worker_id": "worker-0",
                "status": "completed",
                "payload": {"plan": "已持久化"},
                "summary": "完成",
            }
        ),
        encoding="utf-8",
    )

    monkeypatch.setenv("CODEX_THREAD_ID", "partial-owner-session-b")
    monkeypatch.setenv("CODEX_SESSION_ID", "partial-owner-session-b")
    with pytest.raises(
        ExecutionOwnershipUncertainError,
        match="WORKER_OWNERSHIP_UNCERTAIN:worker-1",
    ):
        _bind_worker_execution_identity(action, tmp_path)


def test_stop_report_generation_recovery_rejects_mismatched_nested_action_identity(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from click import ClickException

    from auto_engineering.cli.dev_loop import _bind_worker_execution_identity
    from auto_engineering.cli.host_action_runtime import prepare_action_for_host
    from auto_engineering.host.stop_report import (
        HostStopReportError,
        HostStopReportStore,
        handle_host_session_end,
    )

    monkeypatch.setenv("AE_HOST_PLATFORM", "codex")
    monkeypatch.setenv("CODEX_THREAD_ID", "thread-stop-report-identity")
    monkeypatch.setenv("CODEX_SESSION_ID", "session-stop-report-identity")
    action = _action_with_worker("action-stop-report-identity")
    bound = _bind_worker_execution_identity(action, tmp_path)
    _save_lease(tmp_path, bound, session="session-stop-report-identity")
    result = handle_host_session_end(
        tmp_path,
        {
            "hook_event_name": "HostProcessExit",
            "session_id": "session-stop-report-identity",
        },
    )
    assert result["lease_cleared"] is True

    report_store = HostStopReportStore(tmp_path)
    report_path = next(report_store.root.glob("*.json"))
    report = json.loads(report_path.read_text(encoding="utf-8"))
    report["continuation"]["action_identity"]["message_id"] = "another-action"
    report_path.write_text(json.dumps(report), encoding="utf-8")

    with pytest.raises(
        HostStopReportError,
        match="HOST_STOP_REPORT_INDEXED_REPORT_INVALID",
    ):
        report_store.latest_generation_for_action(
            thread_id=action["thread_id"],
            action_message_id=action["message_id"],
        )

    with pytest.raises(
        ClickException,
        match="HOST_STOP_REPORT_INDEXED_REPORT_INVALID",
    ):
        prepare_action_for_host(
            action,
            tmp_path,
            map_action_fn=lambda value: value,
            project_host_attestation_repair_action=lambda value, **_kwargs: value,
            compact_action=lambda value, _root: dict(value),
        )


def test_valid_private_outcome_reuses_generation_after_host_takeover(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from auto_engineering.cli.dev_loop import _bind_worker_execution_identity
    from auto_engineering.host.stop_report import handle_host_session_end

    monkeypatch.setenv("AE_HOST_PLATFORM", "codex")
    monkeypatch.setenv("CODEX_THREAD_ID", "session-a")
    monkeypatch.setenv("CODEX_SESSION_ID", "session-a")
    action = _action_with_worker()
    first = _bind_worker_execution_identity(action, tmp_path)
    _save_lease(tmp_path, first, session="session-a")
    assert (
        handle_host_session_end(
            tmp_path,
            {"hook_event_name": "HostProcessExit", "session_id": "session-a"},
        )["lease_cleared"]
        is True
    )
    outcome_path = tmp_path / worker_outcome_path(action["message_id"], "worker-0", 1)
    outcome_path.parent.mkdir(parents=True, exist_ok=True)
    outcome_path.write_text(
        json.dumps(
            {
                "worker_id": "worker-0",
                "status": "completed",
                "payload": {"plan": "已落盘"},
                "summary": "业务完成",
            }
        ),
        encoding="utf-8",
    )

    monkeypatch.setenv("CODEX_THREAD_ID", "session-b")
    monkeypatch.setenv("CODEX_SESSION_ID", "session-b")
    resumed = _bind_worker_execution_identity(action, tmp_path)

    assert first["execution_generation"] == 1
    assert resumed["execution_generation"] == 1
    assert resumed["fencing_token"] != first["fencing_token"]


def test_valid_private_outcome_keeps_generation_after_same_session_protocol_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from auto_engineering.cli.dev_loop import _bind_worker_execution_identity

    monkeypatch.setenv("AE_HOST_PLATFORM", "codex")
    monkeypatch.setenv("CODEX_THREAD_ID", "session-same-action")
    monkeypatch.setenv("CODEX_SESSION_ID", "session-same-action")
    action = _action_with_worker("action-same-session-protocol-failure")
    first = _bind_worker_execution_identity(action, tmp_path)
    _save_lease(tmp_path, first, session="session-same-action")

    private_path = tmp_path / worker_outcome_path(action["message_id"], "worker-0", 1)
    private_path.parent.mkdir(parents=True, exist_ok=True)
    private_path.write_text(
        json.dumps(
            {
                "worker_id": "worker-0",
                "status": "completed",
                "payload": {"plan": "already-recorded"},
                "summary": "completed once",
            }
        ),
        encoding="utf-8",
    )
    journal_path = tmp_path / ".ae-state/host-runtime/outcomes" / f"{action['message_id']}.json"
    journal_path.parent.mkdir(parents=True, exist_ok=True)
    journal_path.write_text(
        json.dumps({"status": "protocol_failed", "failure_attempt": 1}),
        encoding="utf-8",
    )

    resumed = _bind_worker_execution_identity(action, tmp_path)

    assert first["execution_generation"] == 1
    assert resumed["execution_generation"] == 1


def test_worker_execution_binding_rewrites_core_invocation_to_current_generation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from auto_engineering.cli.dev_loop import _bind_worker_execution_identity

    monkeypatch.setenv("AE_HOST_PLATFORM", "codex")
    monkeypatch.setenv("CODEX_THREAD_ID", "session-bound-path")
    monkeypatch.setenv("CODEX_SESSION_ID", "session-bound-path")
    action = _action_with_worker("action-bound-path")
    bound = _bind_worker_execution_identity(action, tmp_path)
    invocation = bound["spawn"]["invocations"][0]
    assert invocation["outcome_path"] == worker_outcome_path(
        "action-bound-path", "worker-0", bound["execution_generation"]
    )


def test_private_outcome_without_owner_report_cannot_authorize_recovery(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from auto_engineering.cli.dev_loop import _bind_worker_execution_identity
    from auto_engineering.cli.host_worker_ownership import ExecutionOwnershipUncertainError

    monkeypatch.setenv("AE_HOST_PLATFORM", "codex")
    monkeypatch.setenv("CODEX_THREAD_ID", "session-after-stop")
    monkeypatch.setenv("CODEX_SESSION_ID", "session-after-stop")
    action = _action_with_worker("action-private-no-lease")
    outcome_path = tmp_path / worker_outcome_path(action["message_id"], "worker-0", 3)
    outcome_path.parent.mkdir(parents=True, exist_ok=True)
    outcome_path.write_text(
        json.dumps(
            {
                "worker_id": "worker-0",
                "status": "completed",
                "payload": {"plan": "可恢复"},
                "summary": "业务完成",
            }
        ),
        encoding="utf-8",
    )

    with pytest.raises(ExecutionOwnershipUncertainError) as error:
        _bind_worker_execution_identity(action, tmp_path)

    assert error.value.owner_uncertain is True
    assert error.value.generation == 3
