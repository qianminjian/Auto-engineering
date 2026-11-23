"""Phase 80 T406：机器化执行处置与宿主连续驱动。"""

from __future__ import annotations

import hashlib
import json
import threading

import pytest

from auto_engineering.host import HostPlatform
from auto_engineering.host.runtime_driver import (
    HostRunLease,
    HostRunLeaseStore,
    StopGuardDecision,
    evaluate_stop,
    fencing_token_for,
    host_session_id_from_environ,
)
from auto_engineering.loop.design_authority import DesignChangeRequest
from auto_engineering.loop.execution_control import (
    ExecutionControl,
    ExecutionControlError,
    ExecutionDisposition,
    control_for_action,
    project_execution_control,
)
from auto_engineering.loop.protocol import (
    ProtocolValidationError,
    action_envelope,
)

pytestmark = pytest.mark.usefixtures("codex_host_context")


def test_continue_control_forbids_yield() -> None:
    control = control_for_action({"action": "developer"})

    assert control == ExecutionControl(
        schema_version="1.0",
        disposition=ExecutionDisposition.CONTINUE,
        continuation_required=True,
        yield_allowed=False,
        allowed_stop_reasons=(),
        reason_code=None,
    )


def test_invalid_continue_combination_is_rejected() -> None:
    with pytest.raises(ExecutionControlError, match="CONTINUE"):
        ExecutionControl.from_dict({
            "schema_version": "1.0",
            "disposition": "CONTINUE",
            "continuation_required": True,
            "yield_allowed": True,
            "allowed_stop_reasons": [],
        })


def test_gap_review_waits_for_real_user_decision() -> None:
    control = control_for_action({"action": "gap_review"})

    assert control.disposition is ExecutionDisposition.WAIT_USER
    assert control.reason_code == "gap_decisions_required"


def test_gap_review_with_core_auto_decision_continues() -> None:
    control = control_for_action({
        "action": "gap_review",
        "auto_decision": {
            "gap_id": "gap-2",
            "resolution": "Fill",
            "decision_source": "thread_policy",
        },
    })

    assert control.disposition is ExecutionDisposition.CONTINUE


@pytest.mark.parametrize("gate_id,gate_type", [
    ("gate-1", "decision"),
    ("gate-1", "agent_escalation"),
    ("state_reconciliation", "decision"),
    ("gate-1", "stage_checkpoint"),
    ("gate-1", "manual"),
    ("gate-1", "user"),
])
def test_all_user_interactive_gate_types_wait_for_user(
    gate_id: str,
    gate_type: str,
) -> None:
    """任何真实用户 Gate 都不能被宿主误当作可自动执行 Action。"""
    action = {"action": "gate", "gate": {"id": gate_id, "type": gate_type}}

    control = control_for_action(action)

    assert control.disposition is ExecutionDisposition.WAIT_USER
    assert control.reason_code


def test_design_change_gate_envelope_waits_before_host_compilation() -> None:
    request = DesignChangeRequest.from_dict({
        "source": "research",
        "source_ref": "gap-001",
        "requested_authority": "binding",
        "change_summary": "补充一项需要用户批准的设计约束",
        "affected_design_refs": ["§10.1"],
    })

    action = action_envelope(
        {
            "action": "gate",
            "thread_id": "thread-1",
            "tick": 1,
            "stage": "architect",
            "gate": request.to_gate(),
        }
    )

    control = action["extensions"]["ae"]["execution_control"]
    assert control["disposition"] == "WAIT_USER"
    assert control["reason_code"] == "DESIGN_CHANGE_APPROVAL_REQUIRED"


def test_legacy_gate_snapshot_is_safely_projected_as_wait_user() -> None:
    legacy = {
        "action": "gate",
        "gate": {
            "id": "design_change:change-1",
            "type": "decision",
            "reason_code": "DESIGN_CHANGE_APPROVAL_REQUIRED",
        },
        "extensions": {
            "ae": {
                "execution_control": {
                    "schema_version": "1.0",
                    "disposition": "CONTINUE",
                    "continuation_required": True,
                    "yield_allowed": False,
                    "allowed_stop_reasons": [],
                }
            }
        },
    }

    projected = project_execution_control(legacy)

    assert (
        projected["extensions"]["ae"]["execution_control"]["disposition"]
        == "WAIT_USER"
    )
    assert projected["extensions"]["ae"]["execution_control"]["reason_code"] == (
        "DESIGN_CHANGE_APPROVAL_REQUIRED"
    )
    # Safety projection must not mutate the persisted legacy object.
    assert legacy["extensions"]["ae"]["execution_control"]["disposition"] == (
        "CONTINUE"
    )


def test_new_action_rejects_execution_control_semantic_drift() -> None:
    with pytest.raises(ProtocolValidationError, match="execution_control"):
        action_envelope({
            "action": "gate",
            "thread_id": "thread-1",
            "tick": 1,
            "stage": "architect",
            "gate": {"id": "gate-1", "type": "decision"},
            "extensions": {
                "ae": {
                    "execution_control": {
                        "schema_version": "1.0",
                        "disposition": "CONTINUE",
                        "continuation_required": True,
                        "yield_allowed": False,
                        "allowed_stop_reasons": [],
                    }
                }
            },
        })


def test_unknown_gate_type_fails_closed_instead_of_continuing() -> None:
    control = control_for_action({
        "action": "gate",
        "gate": {"id": "future-gate", "type": "future_interaction"},
    })

    assert control.disposition is ExecutionDisposition.ERROR
    assert control.reason_code == "UNKNOWN_GATE_TYPE"


def test_environment_failure_waits_for_resource_instead_of_user_or_code_repair() -> None:
    control = control_for_action({
        "action": "developer",
        "gate_summary": {
            "task_evidence": {"status": "environment_failure", "passed": False}
        },
    })

    assert control.disposition is ExecutionDisposition.WAIT_RESOURCE
    assert control.reason_code == "environment_failure"


def test_agent_capacity_waits_for_resource_without_user_decision() -> None:
    control = control_for_action({
        "action": "resource_wait",
        "reason_code": "HOST_AGENT_CAPACITY",
    })

    assert control.disposition is ExecutionDisposition.WAIT_RESOURCE
    assert control.continuation_required is False
    assert control.yield_allowed is True
    assert control.reason_code == "HOST_AGENT_CAPACITY"


def test_host_action_exposes_post_return_continuation_contract(tmp_path) -> None:
    """宿主返回不能被误报为成功；必须先回查 Core 的处置状态。"""

    from auto_engineering.cli.dev_loop import _prepare_action_for_host

    action = {
        "action": "developer",
        "stage": "developer",
        "message_id": "action-continuation-contract",
        "thread_id": "thread-continuation-contract",
        "tick": 1,
        "project_root": str(tmp_path),
        "extensions": {
            "ae": {
                "execution_control": control_for_action(
                    {"action": "developer"}
                ).to_dict(),
                "runtime": {"build_id": "build-1"},
            }
        },
    }

    mapped = _prepare_action_for_host(action, tmp_path, compact_view=False)
    continuation = mapped["host_execution"]["continuation"]

    assert continuation["after_host_return"] == "recheck_core_status"
    assert continuation["must_resume_when"] == ["CONTINUE"]
    assert continuation["forbidden_success_when"] == ["CONTINUE"]
    assert continuation["resume_operation"] == "resume_active_action"
    assert continuation["same_action_rule"] == "thread_id_and_message_id_equal"
    assert continuation["action_identity"] == {
        "message_id": "action-continuation-contract",
        "thread_id": "thread-continuation-contract",
        "tick": 1,
        "stage": "developer",
    }


def test_same_stage_next_action_is_new_identity_and_must_be_executed(tmp_path) -> None:
    """developer B1→B2 保持 stage 不变，但 message_id 变化即为新 Action。"""

    from auto_engineering.cli.dev_loop import _prepare_action_for_host

    common = {
        "action": "developer",
        "stage": "developer",
        "thread_id": "same-stage-thread",
        "tick": 5,
        "project_root": str(tmp_path),
        "extensions": {
            "ae": {
                "execution_control": ExecutionControl(
                    schema_version="1.0",
                    disposition=ExecutionDisposition.CONTINUE,
                    continuation_required=True,
                    yield_allowed=False,
                    allowed_stop_reasons=(),
                ).to_dict(),
                "runtime": {"build_id": "build-1"},
            }
        },
    }
    first = _prepare_action_for_host(
        {**common, "message_id": "developer-b1"}, tmp_path,
        compact_view=False,
    )
    second = _prepare_action_for_host(
        {**common, "message_id": "developer-b2"}, tmp_path,
        compact_view=False,
    )

    first_identity = first["host_execution"]["continuation"]["action_identity"]
    second_identity = second["host_execution"]["continuation"]["action_identity"]
    assert first_identity["stage"] == second_identity["stage"] == "developer"
    assert first_identity["message_id"] != second_identity["message_id"]
    assert first["host_execution"]["action_message_id"] != (
        second["host_execution"]["action_message_id"]
    )


def test_host_action_provisions_only_action_scoped_work_file_parents(tmp_path) -> None:
    """宿主可直接按合同写入结果，且不会把路径解析到项目根之外。"""

    from auto_engineering.cli.dev_loop import _prepare_action_for_host

    action = {
        "action": "project_setup_required",
        "stage": "project_setup",
        "message_id": "action-work-file-parent",
        "thread_id": "thread-work-file-parent",
        "tick": 1,
        "project_root": str(tmp_path),
        "extensions": {
            "ae": {
                "execution_control": control_for_action(
                    {"action": "project_setup_required"}
                ).to_dict(),
                "runtime": {"build_id": "build-1"},
            }
        },
    }

    mapped = _prepare_action_for_host(action, tmp_path, compact_view=False)
    work_files = mapped["host_execution"]["work_files"]

    assert all(
        (tmp_path / path).parent.is_dir()
        for path in work_files.values()
    )




def test_active_continue_lease_blocks_same_session_stop(tmp_path) -> None:
    action = {
        "message_id": "action-1",
        "thread_id": "thread-1",
        "extensions": {
            "ae": {
                "execution_control": ExecutionControl(
                    schema_version="1.0",
                    disposition=ExecutionDisposition.CONTINUE,
                    continuation_required=True,
                    yield_allowed=False,
                    allowed_stop_reasons=(),
                ).to_dict(),
                "runtime": {"build_id": "build-1"},
            }
        },
    }
    lease = HostRunLease.from_action(
        action,
        platform="codex",
        host_session_id="session-1",
    )
    store = HostRunLeaseStore(tmp_path)
    store.save(lease)

    restored = store.load()
    assert restored == lease
    decision = evaluate_stop(restored, host_session_id="session-1")
    assert decision is StopGuardDecision.BLOCK


def test_finished_supervision_clears_active_continue_lease(tmp_path) -> None:
    action = {
        "message_id": "action-clear",
        "thread_id": "thread-clear",
        "extensions": {
            "ae": {
                "execution_control": ExecutionControl(
                    schema_version="1.0",
                    disposition=ExecutionDisposition.CONTINUE,
                    continuation_required=True,
                    yield_allowed=False,
                    allowed_stop_reasons=(),
                ).to_dict(),
                "runtime": {"build_id": "build-clear"},
            }
        },
    }
    store = HostRunLeaseStore(tmp_path)
    store.save(HostRunLease.from_action(
        action,
        platform="codex",
        host_session_id="session-clear",
    ))

    store.clear()

    assert store.load() is None


def test_conditional_lease_clear_cannot_delete_a_concurrent_new_lease(
    tmp_path, monkeypatch,
) -> None:
    """旧会话清理与新会话续租并发时，新 lease 必须保留。"""

    store = HostRunLeaseStore(tmp_path)
    old_lease = HostRunLease(
        schema_version="1.0",
        thread_id="thread-race",
        action_message_id="action-race",
        platform="codex",
        host_session_id="session-old",
        build_id="build-race",
        disposition="CONTINUE",
        continuation_required=True,
        yield_allowed=False,
        fencing_token=fencing_token_for("action-race", "session-old", 1),
    )
    new_lease = HostRunLease(
        schema_version="1.0",
        thread_id="thread-race",
        action_message_id="action-race",
        platform="codex",
        host_session_id="session-new",
        build_id="build-race",
        disposition="CONTINUE",
        continuation_required=True,
        yield_allowed=False,
        execution_generation=2,
        fencing_token=fencing_token_for("action-race", "session-new", 2),
    )
    store.save(old_lease)

    original_load = store.load
    old_lease_read = threading.Event()
    allow_clear_to_continue = threading.Event()
    writer_finished = threading.Event()
    clear_result: list[bool] = []

    def pause_after_old_lease_read():
        current = original_load()
        if threading.current_thread().name == "old-session-clear":
            old_lease_read.set()
            assert allow_clear_to_continue.wait(timeout=2)
        return current

    monkeypatch.setattr(store, "load", pause_after_old_lease_read)

    def clear_old_lease() -> None:
        clear_result.append(store.clear_if_matches(old_lease))

    def write_new_lease() -> None:
        store.save(new_lease)
        writer_finished.set()

    clearer = threading.Thread(target=clear_old_lease, name="old-session-clear")
    clearer.start()
    assert old_lease_read.wait(timeout=2)

    writer = threading.Thread(target=write_new_lease, name="new-session-save")
    writer.start()
    writer_finished.wait(timeout=0.2)
    allow_clear_to_continue.set()
    clearer.join(timeout=2)
    writer.join(timeout=2)

    assert not clearer.is_alive()
    assert not writer.is_alive()
    assert clear_result == [True]
    assert store.load() == new_lease


def test_lease_store_persists_canonical_fencing_token_for_legacy_lease(
    tmp_path,
) -> None:
    """legacy 空 token 落盘时也必须让外层 watchdog 看到完整身份。"""

    lease = HostRunLease(
        schema_version="1.0",
        thread_id="thread-legacy-store",
        action_message_id="action-legacy-store",
        platform="claude-code",
        host_session_id="session-legacy-store",
        build_id="build-legacy-store",
        disposition="CONTINUE",
        continuation_required=True,
        yield_allowed=False,
    )

    store = HostRunLeaseStore(tmp_path)
    store.save(lease)

    persisted = json.loads(store.path.read_text(encoding="utf-8"))
    assert persisted["fencing_token"] == fencing_token_for(
        "action-legacy-store", "session-legacy-store", 1,
    )
    assert store.load() is not None


def test_run_lease_binds_engine_build_from_current_runtime_revision() -> None:
    action = {
        "message_id": "action-current",
        "thread_id": "thread-current",
        "extensions": {
            "ae": {
                "execution_control": ExecutionControl(
                    schema_version="1.0",
                    disposition=ExecutionDisposition.CONTINUE,
                    continuation_required=True,
                    yield_allowed=False,
                    allowed_stop_reasons=(),
                ).to_dict(),
                "runtime_revision": {
                    "engine_build_id": "5.8.0-rc.5+sha256.current",
                },
            }
        },
    }

    lease = HostRunLease.from_action(
        action,
        platform="claude-code",
        host_session_id="session-current",
    )

    assert lease.build_id == "5.8.0-rc.5+sha256.current"


def test_run_lease_issues_stable_execution_fence() -> None:
    action = {
        "message_id": "action-fenced",
        "thread_id": "thread-fenced",
        "execution_generation": 2,
        "extensions": {
            "ae": {
                "execution_control": control_for_action({"action": "developer"}).to_dict(),
                "runtime": {"build_id": "build-fenced"},
            }
        },
    }

    lease = HostRunLease.from_action(
        action,
        platform="codex",
        host_session_id="session-fenced",
    )

    assert lease.execution_generation == 2
    assert len(lease.fencing_token) == 64
    assert lease.fencing_token == HostRunLease.from_action(
        action,
        platform="codex",
        host_session_id="session-fenced",
    ).fencing_token


def test_run_lease_rejects_fencing_token_not_derived_from_action_identity() -> None:
    action = {
        "message_id": "action-fence-invalid",
        "thread_id": "thread-fence-invalid",
        "execution_generation": 2,
        "fencing_token": "f" * 64,
        "extensions": {
            "ae": {
                "execution_control": control_for_action({"action": "developer"}).to_dict(),
                "runtime": {"build_id": "build-fence-invalid"},
            }
        },
    }

    with pytest.raises(ValueError, match="HOST_RUN_LEASE_FENCE_INVALID"):
        HostRunLease.from_action(
            action,
            platform="codex",
            host_session_id="session-fence-invalid",
        )


def test_run_lease_reads_legacy_payload_without_execution_fence() -> None:
    action = {
        "message_id": "action-legacy",
        "thread_id": "thread-legacy",
        "extensions": {
            "ae": {
                "execution_control": control_for_action({"action": "developer"}).to_dict(),
                "runtime": {"build_id": "build-legacy"},
            }
        },
    }
    legacy = HostRunLease.from_action(
        action,
        platform="codex",
        host_session_id="session-legacy",
    ).to_dict()
    legacy.pop("execution_generation")
    legacy.pop("fencing_token")

    restored = HostRunLease.from_dict(legacy)

    assert restored.execution_generation == 1
    assert len(restored.fencing_token) == 64


def test_run_lease_rejects_forged_persisted_fence() -> None:
    action = {
        "message_id": "action-persisted-fence-invalid",
        "thread_id": "thread-persisted-fence-invalid",
        "extensions": {
            "ae": {
                "execution_control": control_for_action({"action": "developer"}).to_dict(),
                "runtime": {"build_id": "build-persisted-fence-invalid"},
            }
        },
    }
    persisted = HostRunLease.from_action(
        action,
        platform="codex",
        host_session_id="session-persisted-fence-invalid",
    ).to_dict()
    persisted["fencing_token"] = "e" * 64

    with pytest.raises(ValueError, match="HOST_RUN_LEASE_FENCE_INVALID"):
        HostRunLease.from_dict(persisted)


def test_run_lease_rejects_action_without_engine_build() -> None:
    action = {
        "message_id": "action-missing-build",
        "thread_id": "thread-missing-build",
        "extensions": {
            "ae": {
                "execution_control": control_for_action({"action": "developer"}).to_dict(),
            }
        },
    }

    with pytest.raises(ValueError, match="HOST_RUN_LEASE_BUILD_ID_MISSING"):
        HostRunLease.from_action(
            action, platform="codex", host_session_id="session-missing-build"
        )


def test_stop_guard_does_not_block_other_session_or_terminal_action() -> None:
    continue_lease = HostRunLease(
        schema_version="1.0",
        thread_id="thread-1",
        action_message_id="action-1",
        platform="codex",
        host_session_id="session-1",
        build_id="build-1",
        disposition="CONTINUE",
        continuation_required=True,
        yield_allowed=False,
    )
    terminal_lease = HostRunLease(
        schema_version="1.0",
        thread_id="thread-1",
        action_message_id="action-2",
        platform="codex",
        host_session_id="session-1",
        build_id="build-1",
        disposition="TERMINAL",
        continuation_required=False,
        yield_allowed=True,
    )

    assert evaluate_stop(
        continue_lease,
        host_session_id="another-session",
    ) is StopGuardDecision.ALLOW
    assert evaluate_stop(
        terminal_lease,
        host_session_id="session-1",
    ) is StopGuardDecision.ALLOW


def test_host_session_id_uses_detected_platform_not_outer_host() -> None:
    environ = {
        "CODEX_THREAD_ID": "outer-codex",
        "CODEX_SESSION_ID": "current-codex-session",
        "CLAUDE_CODE_SESSION_ID": "current-claude",
    }

    assert host_session_id_from_environ(
        HostPlatform.CLAUDE_CODE,
        environ,
    ) == "current-claude"
    assert host_session_id_from_environ(
        HostPlatform.CODEX,
        environ,
    ) == "current-codex-session"
    assert host_session_id_from_environ(
        HostPlatform.CODEX,
        {"CODEX_THREAD_ID": "thread-only"},
    ) is None


def test_cli_host_mapping_persists_lease_for_current_session(
    tmp_path,
    monkeypatch,
) -> None:
    from auto_engineering.cli.dev_loop import _prepare_action_for_host

    monkeypatch.setenv("CODEX_THREAD_ID", "thread-1")
    monkeypatch.setenv("CODEX_SESSION_ID", "session-1")
    action = {
        "action": "developer",
        "message_id": "action-1",
        "thread_id": "thread-1",
        "extensions": {
            "ae": {
                "execution_control": ExecutionControl(
                    schema_version="1.0",
                    disposition=ExecutionDisposition.CONTINUE,
                    continuation_required=True,
                    yield_allowed=False,
                    allowed_stop_reasons=(),
                ).to_dict(),
                "runtime": {"build_id": "test-build"},
            }
        },
    }

    mapped = _prepare_action_for_host(action, tmp_path)

    assert mapped["message_id"] == "action-1"
    lease = HostRunLeaseStore(tmp_path).load()
    assert lease is not None
    assert lease.action_message_id == "action-1"
    assert lease.host_session_id == "session-1"


def test_cli_host_mapping_preserves_wait_resource_lease_until_session_exit(
    tmp_path,
    monkeypatch,
) -> None:
    from auto_engineering.cli.dev_loop import _prepare_action_for_host

    monkeypatch.setenv("CODEX_THREAD_ID", "thread-resource")
    monkeypatch.setenv("CODEX_SESSION_ID", "session-resource")
    action = {
        "action": "resource_wait",
        "message_id": "action-resource-wait",
        "thread_id": "thread-resource",
        "extensions": {
            "ae": {
                "execution_control": ExecutionControl(
                    schema_version="1.0",
                    disposition=ExecutionDisposition.WAIT_RESOURCE,
                    continuation_required=False,
                    yield_allowed=True,
                    allowed_stop_reasons=("resource_wait",),
                    reason_code="OWNER_SESSION_OWNERSHIP_UNCERTAIN",
                ).to_dict(),
                "runtime": {"build_id": "test-build"},
            }
        },
    }

    _prepare_action_for_host(action, tmp_path)

    lease = HostRunLeaseStore(tmp_path).load()
    assert lease is not None
    assert lease.action_message_id == "action-resource-wait"
    assert lease.host_session_id == "session-resource"
    assert lease.disposition == "WAIT_RESOURCE"
    assert evaluate_stop(lease, host_session_id="session-resource") is StopGuardDecision.ALLOW


def test_cli_host_mapping_clears_lease_when_action_allows_yield(
    tmp_path,
    monkeypatch,
) -> None:
    from auto_engineering.cli.dev_loop import _prepare_action_for_host

    monkeypatch.setenv("CODEX_THREAD_ID", "session-1")
    monkeypatch.setenv("CODEX_SESSION_ID", "session-1")
    continue_action = {
        "action": "developer",
        "message_id": "action-continue",
        "thread_id": "thread-1",
        "extensions": {
            "ae": {
                "execution_control": ExecutionControl(
                    schema_version="1.0",
                    disposition=ExecutionDisposition.CONTINUE,
                    continuation_required=True,
                    yield_allowed=False,
                    allowed_stop_reasons=(),
                ).to_dict(),
                "runtime": {"build_id": "test-build"},
            }
        },
    }
    _prepare_action_for_host(continue_action, tmp_path)
    assert HostRunLeaseStore(tmp_path).load() is not None

    waiting_action = {
        "action": "gap_review",
        "message_id": "action-wait-user",
        "thread_id": "thread-1",
        "extensions": {
            "ae": {
                "execution_control": ExecutionControl(
                    schema_version="1.0",
                    disposition=ExecutionDisposition.WAIT_USER,
                    continuation_required=False,
                    yield_allowed=True,
                    allowed_stop_reasons=(),
                    reason_code="gap_decisions_required",
                ).to_dict(),
                "runtime": {"build_id": "test-build"},
            }
        },
    }

    _prepare_action_for_host(waiting_action, tmp_path)

    assert HostRunLeaseStore(tmp_path).load() is None


@pytest.mark.parametrize(
    ("error_thread_id", "error_code", "lease_mutation", "lease_retained"),
    [
        ("thread-1", "HOST_PROTOCOL_RETRY_EXHAUSTED", None, True),
        ("other-thread", "HOST_PROTOCOL_RETRY_EXHAUSTED", None, False),
        ("thread-1", "OTHER_ERROR", None, True),
        ("thread-1", "HOST_PROTOCOL_RETRY_EXHAUSTED", "action", False),
        ("thread-1", "HOST_PROTOCOL_RETRY_EXHAUSTED", "build", False),
        ("thread-1", "HOST_PROTOCOL_RETRY_EXHAUSTED", "generation", False),
        ("thread-1", "HOST_PROTOCOL_RETRY_EXHAUSTED", "platform", False),
    ],
)
def test_cli_host_mapping_preserves_matching_lease_for_same_continue_action(
    tmp_path,
    monkeypatch,
    error_thread_id: str,
    error_code: str,
    lease_mutation: str | None,
    lease_retained: bool,
) -> None:
    from dataclasses import replace

    from auto_engineering.cli.dev_loop import _prepare_action_for_host
    from auto_engineering.engine.state import EngineState
    from auto_engineering.loop.event_store import SQLiteEventStore
    from auto_engineering.loop.events import LoopEvent, LoopEventType

    monkeypatch.setenv("CODEX_THREAD_ID", "thread-1")
    monkeypatch.setenv("CODEX_SESSION_ID", "session-1")
    control = ExecutionControl(
        schema_version="1.0",
        disposition=ExecutionDisposition.CONTINUE,
        continuation_required=True,
        yield_allowed=False,
        allowed_stop_reasons=(),
    ).to_dict()
    active_action = {
        "schema_version": "1.1",
        "message_type": "action",
        "action": "developer",
        "message_id": "active-action",
        "thread_id": "thread-1",
        "correlation_id": "thread-1",
        "tick": 1,
        "stage": "developer",
        "extensions": {"ae": {
            "execution_control": control,
            "runtime": {"build_id": "test-build"},
        }},
    }
    state = EngineState(
        thread_id="thread-1",
        requirement="协议失败后保留原 Action 租约",
        current_stage="developer",
    )
    (tmp_path / ".ae-state").mkdir()
    with SQLiteEventStore(tmp_path / ".ae-state" / "events.db") as events:
        events.commit_tick(
            events=[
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
                    payload={"action": active_action},
                    correlation_id="thread-1",
                ),
            ],
            state=state,
            action=active_action,
        )
    _prepare_action_for_host(active_action, tmp_path)
    original_lease = HostRunLeaseStore(tmp_path).load()
    assert original_lease is not None
    if lease_mutation is not None:
        updates = {
            "action": {"action_message_id": "other-action"},
            "build": {"build_id": "other-build"},
            "generation": {"execution_generation": 2},
            "platform": {"platform": "claude-code"},
        }[lease_mutation]
        if lease_mutation in {"action", "generation"}:
            action_message_id = str(
                updates.get("action_message_id", original_lease.action_message_id)
            )
            generation = int(
                updates.get("execution_generation", original_lease.execution_generation)
            )
            updates["fencing_token"] = fencing_token_for(
                action_message_id,
                original_lease.host_session_id,
                generation,
            )
        original_lease = replace(original_lease, **updates)
        HostRunLeaseStore(tmp_path).save(original_lease)

    error_view = {
        **active_action,
        "action": "error",
        "message_id": "protocol-error-view",
        "error_code": error_code,
        "thread_id": error_thread_id,
        "extensions": {"ae": {
            "execution_control": ExecutionControl(
                schema_version="1.0",
                disposition=ExecutionDisposition.ERROR,
                continuation_required=False,
                yield_allowed=True,
                allowed_stop_reasons=(),
            ).to_dict(),
            "runtime": {"build_id": "test-build"},
        }},
    }

    _prepare_action_for_host(error_view, tmp_path)

    assert (HostRunLeaseStore(tmp_path).load() == original_lease) is lease_retained
    if lease_retained:
        from io import StringIO

        from auto_engineering.host import process_exit
        from auto_engineering.host.stop_report import HostStopReportStore

        host_output = tmp_path / "host-output.jsonl"
        host_output.write_text(
            json.dumps({"type": "result", "session_id": "session-1"}) + "\n",
            encoding="utf-8",
        )
        monkeypatch.setattr(
            process_exit,
            "_adapter_observed_host_exit",
            lambda _root: True,
        )
        assert process_exit.main([
            "--project-root", str(tmp_path),
            "--host-output", str(host_output),
            "--exit-code", "75",
            "--reason-code", "HOST_PROTOCOL_RETRY_EXHAUSTED",
        ], stdout=StringIO()) == 0
        report_files = list(HostStopReportStore(tmp_path).root.glob("*.json"))
        assert len(report_files) == 1
        report = json.loads(report_files[0].read_text(encoding="utf-8"))
        assert report["action_message_id"] == "active-action"
        assert report["last_host_observation"]["event"] == "HostProcessExit"


def test_cli_host_mapping_preserves_lease_when_event_store_cannot_confirm_clear(
    tmp_path, monkeypatch
) -> None:
    import sqlite3

    from auto_engineering.cli.host_action_lease_recovery import (
        should_preserve_active_continue_lease,
    )

    class UnreadableEventStore:
        def __init__(self, *_args, **_kwargs):
            raise sqlite3.DatabaseError("unreadable test store")

    monkeypatch.setattr(
        "auto_engineering.cli.host_action_lease_recovery.SQLiteEventStore",
        UnreadableEventStore,
    )
    lease = HostRunLease.from_action(
        {
            "thread_id": "thread-1",
            "message_id": "action-1",
            "extensions": {
                "ae": {
                    "execution_control": control_for_action(
                        {"action": "developer"}
                    ).to_dict(),
                    "runtime": {"build_id": "test-build"},
                }
            },
        },
        platform="codex",
        host_session_id="session-1",
    )

    assert should_preserve_active_continue_lease(
        {"action": "error", "thread_id": "thread-1"},
        tmp_path,
        lease,
        session_id="session-1",
        platform="codex",
    ) is True


def test_cli_host_mapping_fails_closed_without_session_identity(
    tmp_path, monkeypatch
) -> None:
    from auto_engineering.cli.dev_loop import _prepare_action_for_host
    from auto_engineering.host import HostDetection

    monkeypatch.delenv("CODEX_THREAD_ID", raising=False)
    monkeypatch.delenv("CODEX_SESSION_ID", raising=False)
    monkeypatch.delenv("CLAUDE_CODE_SESSION_ID", raising=False)
    monkeypatch.delenv("CLAUDE_SESSION_ID", raising=False)
    monkeypatch.setattr(
        "auto_engineering.host.detect_host",
        lambda: HostDetection(HostPlatform.CODEX, "test"),
    )

    action = {
        "action": "developer",
        "message_id": "action-no-session",
        "thread_id": "thread-1",
        "extensions": {
            "ae": {
                "execution_control": control_for_action({"action": "developer"}).to_dict(),
                "runtime": {"build_id": "test-build"},
            }
        },
    }

    with pytest.raises(ValueError, match="HOST_SESSION_ID_UNAVAILABLE"):
        _prepare_action_for_host(action, tmp_path)


def test_cli_host_mapping_uses_current_codex_adapter_session_binding(
    tmp_path, monkeypatch
) -> None:
    from auto_engineering.cli.dev_loop import _prepare_action_for_host
    from auto_engineering.host import HostDetection
    from auto_engineering.host.codex_session_binding import (
        CodexAdapterSessionBindingStore,
    )
    from auto_engineering.host.runtime_driver import HostRunLeaseStore

    run_id = "7" * 32
    CodexAdapterSessionBindingStore(tmp_path, run_id).bind("real-cli-session")
    monkeypatch.setenv("AE_HOST_ADAPTER_ACTIVE", "1")
    monkeypatch.setenv("AE_HOST_ADAPTER_SESSION_RUN_ID", run_id)
    monkeypatch.delenv("CODEX_SESSION_ID", raising=False)
    monkeypatch.setattr(
        "auto_engineering.host.detect_host",
        lambda: HostDetection(HostPlatform.CODEX, "test"),
    )
    action = {
        "action": "developer",
        "message_id": "action-adapter-session",
        "thread_id": "thread-adapter-session",
        "extensions": {
            "ae": {
                "execution_control": control_for_action(
                    {"action": "developer"}
                ).to_dict(),
                "runtime": {"build_id": "test-build"},
            }
        },
    }

    _prepare_action_for_host(action, tmp_path)

    lease = HostRunLeaseStore(tmp_path).load()
    assert lease is not None
    assert lease.host_session_id == "real-cli-session"


def test_cli_host_mapping_returns_structured_error_without_session_identity(
    tmp_path, monkeypatch
) -> None:
    from auto_engineering.cli.dev_loop import _prepare_action_for_cli
    from auto_engineering.host import HostDetection

    monkeypatch.delenv("CODEX_THREAD_ID", raising=False)
    monkeypatch.delenv("CODEX_SESSION_ID", raising=False)
    monkeypatch.delenv("CLAUDE_CODE_SESSION_ID", raising=False)
    monkeypatch.delenv("CLAUDE_SESSION_ID", raising=False)
    monkeypatch.setattr(
        "auto_engineering.host.detect_host",
        lambda: HostDetection(HostPlatform.CODEX, "test"),
    )

    action = {
        "action": "developer",
        "stage": "developer",
        "message_id": "action-no-session-structured",
        "thread_id": "thread-structured",
        "tick": 2,
        "extensions": {
            "ae": {
                "execution_control": control_for_action(
                    {"action": "developer"}
                ).to_dict(),
                "runtime": {"build_id": "test-build"},
            }
        },
    }

    prepared = _prepare_action_for_cli(action, tmp_path)

    assert prepared["action"] == "error"
    assert prepared["error_code"] == "HOST_SESSION_ID_UNAVAILABLE"
    assert prepared["thread_id"] == "thread-structured"
    assert prepared["tick"] == 2
    assert "Traceback" not in str(prepared)


def test_cli_host_mapping_explains_lock_timeout_without_claiming_lease_corruption(
    tmp_path,
) -> None:
    from auto_engineering.cli.host_action_errors import prepare_action_for_cli
    from auto_engineering.host.runtime_driver import HostRunLeaseError

    action = {
        "thread_id": "thread-lock-timeout",
        "tick": 4,
        "stage": "developer",
    }

    def timeout(*_args, **_kwargs):
        raise HostRunLeaseError("HOST_RUNTIME_LOCK_TIMEOUT")

    prepared = prepare_action_for_cli(
        action,
        tmp_path,
        prepare_action=timeout,
    )

    assert prepared["action"] == "error"
    assert prepared["error_code"] == "HOST_RUNTIME_LOCK_TIMEOUT"
    assert "超时" in prepared["message"]
    assert "保持不变" in prepared["message"]
    assert "Traceback" not in str(prepared)


def test_compact_host_view_uses_prompt_ref_without_inlining_action_context(
    tmp_path,
    monkeypatch,
) -> None:
    from auto_engineering.cli.dev_loop import _prepare_action_for_host

    monkeypatch.setenv("CODEX_THREAD_ID", "compact-session")
    monkeypatch.setenv("CODEX_SESSION_ID", "compact-session")
    monkeypatch.setenv("AE_HOST_ACTION_VIEW", "compact")
    instruction = "developer instruction with bounded current context"
    action = {
        "schema_version": "1.1",
        "message_type": "action",
        "action": "developer",
        "stage": "developer",
        "message_id": "compact-action",
        "thread_id": "compact-thread",
        "tick": 3,
        "project_root": str(tmp_path),
        "instruction": instruction,
        "context": {"large": "context body must not reach stdout"},
        "tasks": [{"id": "T1", "description": "large task body"}],
        "expected_format": {"files_changed": "[string]"},
        "result_contract": {
            "schema_version": "1.0",
            "required": ["files_changed"],
            "properties": {"files_changed": {"type": "array"}},
            "additionalProperties": False,
        },
        "extensions": {
            "ae": {
                "execution_control": ExecutionControl(
                    schema_version="1.0",
                    disposition=ExecutionDisposition.CONTINUE,
                    continuation_required=True,
                    yield_allowed=False,
                    allowed_stop_reasons=(),
                ).to_dict(),
                "runtime_revision": {"engine_build_id": "build-1"},
            }
        },
    }

    compact = _prepare_action_for_host(action, tmp_path)

    assert compact["view"] == "compact"
    assert compact["action"] == "developer"
    assert compact["message_id"] == "compact-action"
    assert compact["extensions"] == action["extensions"]
    assert compact["expected_format"] == action["expected_format"]
    assert compact["result_contract"] == action["result_contract"]
    assert "instruction" not in compact
    assert "subagent_prompt" not in compact
    assert "context" not in compact
    assert "tasks" not in compact
    prompt_ref = compact["coordinator_prompt_ref"]
    prompt_path = tmp_path / prompt_ref["path"]
    assert prompt_path.read_text(encoding="utf-8") == instruction
    assert prompt_ref["sha256"] == hashlib.sha256(
        instruction.encode("utf-8")
    ).hexdigest()
    assert action["instruction"] == instruction
    assert action["context"] == {"large": "context body must not reach stdout"}


def test_compact_host_view_preserves_bounded_action_feedback(
    tmp_path,
) -> None:
    from auto_engineering.cli.dev_loop import _compact_host_action

    feedback = "PROJECT_SETUP_SCOPE_VIOLATION: " + ("x" * 3000)
    compact = _compact_host_action(
        {
            "action": "project_setup_required",
            "message_id": "compact-feedback-action",
            "feedback": feedback,
        },
        tmp_path,
    )

    assert compact["feedback"] == feedback[:2000]


@pytest.mark.parametrize(
    ("action_name", "control_fields"),
    [
        (
            "gap_review",
            {
                "current_gap_index": 1,
                "total_gaps": 2,
                "gap_review_contract": {
                    "display_scope": "current_gap_only",
                    "decision_count": 1,
                    "gap_id_source": "current_gap.id",
                    "forbidden_context": [
                        "historical_gap_scan_gaps",
                        "future_gap_details",
                        "batch_decisions",
                    ],
                },
                "auto_decision": {"gap_id": "gap-2", "resolution": "Fill"},
                "gap_scan_summary": {
                    "design_doc_digest": "sha256:" + "a" * 64,
                    "scanned_sections": 14,
                    "gap_count": 2,
                    "has_blocking": True,
                    "outcome": "user_decision_required",
                },
            },
        ),
        (
            "project_setup_required",
            {
                "reason_code": "PROJECT_SETUP_REQUIRED",
                "missing_capabilities": ["source_roots"],
                "constraints": {"source_roots": ["src"]},
            },
        ),
        (
            "resource_wait",
            {
                "resource": "native_worker",
                "retry_stage": "architect",
                "reason_code": "HOST_AGENT_CAPACITY",
                "retry_attempt": 1,
                "retry_limit": 2,
            },
        ),
        (
            "session_rollover",
            {
                "reason": "context_compaction_failed",
                "current_session_id": "session-old",
                "capsule": {"artifact_id": "capsule-1", "sha256": "a" * 64},
                "claim_token": "claim-1",
                "expires_at": None,
            },
        ),
    ],
)
def test_compact_host_view_preserves_action_specific_control_fields(
    tmp_path,
    action_name,
    control_fields,
) -> None:
    from auto_engineering.cli.dev_loop import _compact_host_action

    action = {
        "action": action_name,
        "message_id": f"{action_name}-action",
        "thread_id": "thread-1",
        **control_fields,
    }

    compact = _compact_host_action(action, tmp_path)

    for key, value in control_fields.items():
        assert compact[key] == value


def test_compact_host_view_projects_only_runtime_control_and_native_launcher(
    tmp_path,
) -> None:
    from auto_engineering.cli.dev_loop import _compact_host_action

    action = {
        "action": "architect",
        "message_id": "compact-spawn-action",
        "thread_id": "thread-1",
        "valid_plate_keys": ["counter"],
        "extensions": {
            "context_manifest": {"blocks": [{"id": "large-context"}]},
            "policy_snapshot": {"max_workers_per_thread": 50},
            "ae": {
                "execution_control": {"disposition": "CONTINUE"},
                "runtime_revision": {"engine_build_id": "build-1"},
                "issued_at": "not-required-by-host",
            },
        },
        "host_execution": {
            "schema_version": "1.0",
            "platform": "codex",
            "action_message_id": "compact-spawn-action",
            "work_files": {"outcomes": "outcomes.json"},
            "operations": {
                "finalize": {"argv": ["runner", "--finalize-result"]},
                "validate": {"argv": ["runner", "--validate-result"]},
                "submit": {"argv": ["runner", "--tick"]},
            },
            "native_worker_tools": {"selection": "first"},
            "workers": [{
                "worker_id": "architect-0",
                "native_launch_prompt": "bounded-launcher",
                "expected_isolation_evidence": "fork_turns=none",
                        "outcome_path": ".ae-state/host-runtime/worker-outcomes/a.json",
                        "native_result_path": ".ae-state/host-runtime/native-results/a.json",
                        "observation_path": ".ae-state/host-runtime/worker-observations/a.json",
                        "execution_generation": 2,
                    "fencing_token": "fence-1",
                    "receipt_path": ".ae-state/spawn-proofs/receipt.json",
                    "host_fact_mapping": {
                        "native_worker_handle": "native_agent_or_thread_id",
                        "actual_model": "native_model_or_unreported",
                        "isolation_evidence": "fork_turns=none",
                    },
                    "record_worker_outcome": {
                        "schema_version": "1.0",
                        "argv_template": ["runner", "--record-worker-outcome"],
                },
                "receipt": {"large": "duplicate"},
                    "attestation": {"large": "duplicate"},
                    "prompt_ref": "prompt.txt",
                    "prompt_sha256": "a" * 64,
            }],
        },
    }

    compact = _compact_host_action(action, tmp_path)

    assert compact["extensions"] == {"ae": {
        "execution_control": {"disposition": "CONTINUE"},
        "runtime_revision": {"engine_build_id": "build-1"},
    }}
    assert compact["host_execution"]["workers"] == [{
            "worker_id": "architect-0",
            "prompt_sha256": "a" * 64,
            "native_launch_prompt": "bounded-launcher",
            "expected_isolation_evidence": "fork_turns=none",
            "outcome_path": ".ae-state/host-runtime/worker-outcomes/a.json",
            "native_result_path": ".ae-state/host-runtime/native-results/a.json",
            "observation_path": ".ae-state/host-runtime/worker-observations/a.json",
            "execution_generation": 2,
        "fencing_token": "fence-1",
        "receipt_path": ".ae-state/spawn-proofs/receipt.json",
        "host_fact_mapping": {
            "native_worker_handle": "native_agent_or_thread_id",
            "actual_model": "native_model_or_unreported",
            "isolation_evidence": "fork_turns=none",
        },
        "record_worker_outcome": {
            "schema_version": "1.0",
            "argv_template": ["runner", "--record-worker-outcome"],
        },
    }]
    assert compact["host_execution"]["work_files"] == {"outcomes": "outcomes.json"}
    assert compact["host_execution"]["operations"] == action["host_execution"]["operations"]
    assert compact["valid_plate_keys"] == ["counter"]


def test_compact_coordinator_view_hides_direct_worker_prompt_refs(tmp_path) -> None:
    from auto_engineering.cli.compact_action_view import compact_host_action

    invocation = {
        "worker_id": "developer-0",
        "prompt_ref": ".ae-state/effects/prompt/developer.txt",
        "prompt_sha256": "a" * 64,
    }
    worker = {
        **invocation,
        "native_launch_prompt": "exact-native-launch-prompt",
        "expected_isolation_evidence": "fork_turns=none",
        "host_fact_mapping": {"native_worker_handle": "agent_id"},
        "outcome_path": ".ae-state/worker-outcomes/developer.json",
        "native_result_path": ".ae-state/native-results/developer.json",
        "observation_path": ".ae-state/worker-observations/developer.json",
        "execution_generation": 1,
        "fencing_token": "fence-1",
        "receipt_path": ".ae-state/receipts/developer.json",
        "record_worker_outcome": {"argv_template": ["runner", "--record"]},
    }
    action = {
        "action": "developer",
        "message_id": "action-hide-worker-prompt-ref",
        "spawn": {"count": 1, "invocations": [invocation]},
        "host_execution": {"workers": [worker]},
    }

    compact = compact_host_action(action, tmp_path)

    assert compact["spawn"]["invocations"] == [{
        "worker_id": "developer-0",
        "prompt_sha256": "a" * 64,
    }]
    assert compact["host_execution"]["workers"][0]["native_launch_prompt"] == (
        "exact-native-launch-prompt"
    )
    assert "prompt_ref" not in compact["host_execution"]["workers"][0]
    assert action["spawn"]["invocations"][0] == invocation
    assert action["host_execution"]["workers"][0] == worker


def test_compact_gap_scan_preserves_canonical_section_refs(tmp_path) -> None:
    from auto_engineering.cli.dev_loop import _compact_host_action

    action = {
        "action": "gap_scan",
        "stage": "gap_scan",
        "message_id": "compact-gap-scan",
        "thread_id": "thread-1",
        "context": {
            "host_design_sections": [
                {"section_ref": "Goal", "title": "Goal"},
                {"section_ref": "Contract", "title": "Contract"},
            ],
        },
    }

    compact = _compact_host_action(action, tmp_path)

    assert compact["gap_scan_section_refs"] == [
        {"section_id": None, "section_ref": "Goal"},
        {"section_id": None, "section_ref": "Contract"},
    ]


def test_compact_host_view_rejects_strict_worker_without_handoff_contract(
    tmp_path,
) -> None:
    from auto_engineering.cli.dev_loop import _compact_host_action

    action = {
        "action": "architect",
        "message_id": "compact-invalid-worker",
        "host_execution": {
            "workers": [{
                "worker_id": "architect-0",
                "native_launch_prompt": "bounded-launcher",
            }],
        },
    }

    with pytest.raises(ValueError, match="HOST_ACTION_WORKER_CONTRACT_INVALID"):
        _compact_host_action(action, tmp_path)


def test_compact_host_view_rejects_coordinator_prompt_symlink_escape(
    tmp_path,
) -> None:
    from auto_engineering.cli.dev_loop import _compact_host_action

    outside = tmp_path.parent / "coordinator-prompt-outside.txt"
    prompt = "coordinator prompt outside project root"
    outside.write_text(prompt, encoding="utf-8")
    prompt_dir = tmp_path / ".ae-state" / "effects" / "prompt"
    prompt_dir.mkdir(parents=True)
    link = prompt_dir / "coordinator-link.txt"
    link.symlink_to(outside)
    relative = link.relative_to(tmp_path).as_posix()
    action = {
        "action": "architect",
        "message_id": "compact-symlink-action",
        "thread_id": "thread-1",
        "coordinator_prompt_ref": {
            "path": relative,
            "sha256": hashlib.sha256(prompt.encode()).hexdigest(),
            "size_bytes": len(prompt.encode()),
            "media_type": "text/plain; charset=utf-8",
        },
    }

    with pytest.raises(ValueError, match="HOST_PROMPT_PATH_ESCAPE"):
        _compact_host_action(action, tmp_path)


def test_cli_lease_uses_inner_claude_identity_when_launched_from_codex(
    tmp_path,
    monkeypatch,
) -> None:
    from auto_engineering.cli.dev_loop import _prepare_action_for_host

    monkeypatch.setenv("CODEX_THREAD_ID", "outer-codex")
    monkeypatch.setenv("CODEX_SESSION_ID", "outer-codex-session")
    monkeypatch.setenv("CLAUDE_PLUGIN_ROOT", "/current/claude/plugin")
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "inner-claude")
    action = {
        "action": "developer",
        "message_id": "nested-action",
        "thread_id": "nested-thread",
        "extensions": {
            "ae": {
                "execution_control": ExecutionControl(
                    schema_version="1.0",
                    disposition=ExecutionDisposition.CONTINUE,
                    continuation_required=True,
                    yield_allowed=False,
                    allowed_stop_reasons=(),
                ).to_dict(),
                "runtime": {"build_id": "test-build"},
            }
        },
    }

    _prepare_action_for_host(action, tmp_path)

    lease = HostRunLeaseStore(tmp_path).load()
    assert lease is not None
    assert lease.platform == "claude-code"
    assert lease.host_session_id == "inner-claude"


def test_cli_recovery_projection_forbids_duplicate_worker_spawn(
    tmp_path,
    monkeypatch,
) -> None:
    from auto_engineering.cli.dev_loop import _prepare_action_for_host
    monkeypatch.setenv("CODEX_THREAD_ID", "recovery-session")
    monkeypatch.setenv("CODEX_SESSION_ID", "recovery-session")
    action = {
        "schema_version": "1.1",
        "action": "architect",
        "stage": "architect",
        "message_id": "recovery-action",
        "thread_id": "recovery-thread",
        "tick": 7,
        "project_root": str(tmp_path),
        "extensions": {"ae": {"execution_control": ExecutionControl(
            schema_version="1.0",
            disposition=ExecutionDisposition.CONTINUE,
            continuation_required=True,
            yield_allowed=False,
            allowed_stop_reasons=(),
        ).to_dict(), "runtime": {"build_id": "test-build"}}},
        "spawn": {
            "contract_version": "1.0",
            "count": 1,
            "effort": "xhigh",
            "parallel": False,
            "invocations": [{
                "worker_id": "architect-0",
                "role": "architect",
                "prompt_ref": ".ae-state/effects/architect.txt",
                "prompt_sha256": "a" * 64,
                "requested_effort": "xhigh",
                "isolation": "fresh_context",
                "capabilities": {
                    "may_drive_loop": False,
                    "may_spawn_workers": False,
                    },
                    "receipt_path": ".ae-state/spawn-proofs/architect.json",
                    "outcome_path": ".ae-state/host-runtime/worker-outcomes/architect.json",
                }],
        },
    }
    expected = {
        "schema_version": "1.1",
        "message_type": "result",
        "message_id": "existing-result",
        "causation_id": "recovery-action",
        "thread_id": "recovery-thread",
        "tick": 7,
        "stage": "architect",
        "plan": "existing",
    }
    journal = tmp_path / ".ae-state/host-runtime/outcomes/recovery-action.json"
    journal.parent.mkdir(parents=True)
    outcomes: list[dict[str, object]] = []
    outcomes_fingerprint = hashlib.sha256(
        json.dumps(
            {"action_message_id": "recovery-action", "outcomes": outcomes},
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        ).encode("utf-8")
    ).hexdigest()
    journal.write_text(json.dumps({
        "schema_version": "1.1",
        "status": "committed",
        "action_message_id": "recovery-action",
        "result": expected,
        "outcomes": outcomes,
        "outcomes_fingerprint": outcomes_fingerprint,
    }))

    mapped = _prepare_action_for_host(action, tmp_path)

    recovery = mapped["host_execution"]["recovery"]
    assert recovery["status"] == "worker_outcomes_committed"
    assert recovery["spawn_permitted"] is False
    assert recovery["forbidden_operations"] == [
        "spawn_worker", "record_worker_outcome",
    ]
    assert recovery["required_operation"] == "repair_coordinator_then_finalize"
    assert "spawn" not in mapped
    assert "workers" not in mapped["host_execution"]
    assert "native_worker_tools" not in mapped["host_execution"]
    result_path = tmp_path / recovery["result_ref"]
    assert json.loads(result_path.read_text()) == expected
    outcomes_path = tmp_path / recovery["outcomes_ref"]
    assert json.loads(outcomes_path.read_text()) == {"outcomes": []}


def test_cli_result_repair_restores_rejected_outcomes_and_keeps_repair_mode(
    tmp_path,
    monkeypatch,
) -> None:
    from auto_engineering.cli.dev_loop import _prepare_action_for_host

    monkeypatch.setenv("CODEX_THREAD_ID", "result-repair-session")
    monkeypatch.setenv("CODEX_SESSION_ID", "result-repair-session")
    action = {
        "schema_version": "1.1",
        "action": "architect",
        "stage": "architect",
        "message_id": "result-repair-action",
        "thread_id": "result-repair-thread",
        "tick": 8,
        "project_root": str(tmp_path),
        "result_rejection": {
            "repair_required": True,
            "error_code": "ACTION_EXECUTION_ACTION_INVALID",
            "violations": ["RESULT_FIELD_MISSING"],
        },
        "extensions": {"ae": {"execution_control": ExecutionControl(
            schema_version="1.0",
            disposition=ExecutionDisposition.CONTINUE,
            continuation_required=True,
            yield_allowed=False,
            allowed_stop_reasons=(),
        ).to_dict(), "runtime": {"build_id": "test-build"}}},
        "spawn": {
            "contract_version": "1.0",
            "count": 1,
            "effort": "xhigh",
            "parallel": False,
            "invocations": [{
                "worker_id": "architect-0",
                "role": "architect",
                "prompt_ref": ".ae-state/effects/architect.txt",
                "prompt_sha256": "a" * 64,
                "requested_effort": "xhigh",
                "isolation": "fresh_context",
                "capabilities": {
                    "may_drive_loop": False,
                    "may_spawn_workers": False,
                    },
                    "receipt_path": ".ae-state/spawn-proofs/architect.json",
                    "outcome_path": ".ae-state/host-runtime/worker-outcomes/architect.json",
                }],
        },
    }
    action_key = hashlib.sha256(action["message_id"].encode()).hexdigest()[:24]
    work = tmp_path / ".ae-state/host-runtime/work" / action_key
    work.mkdir(parents=True)
    original = {
        "worker_id": "architect-0",
        "native_worker_handle": "agent-original",
        "status": "completed",
        "payload": {"plan": "original"},
        "summary": "完成",
        "actual_model": "gpt-5.6-sol",
        "isolation_evidence": "fork_context=false",
    }
    (work / "coordinator-result.json").write_text(
        json.dumps({"plan": "stale"}), encoding="utf-8"
    )
    journal = tmp_path / ".ae-state/host-runtime/outcomes" / f"{action['message_id']}.json"
    journal.parent.mkdir(parents=True)
    outcomes = [original]
    outcomes_fingerprint = hashlib.sha256(
        json.dumps(
            {
                "action_message_id": action["message_id"],
                "outcomes": outcomes,
            },
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        ).encode("utf-8")
    ).hexdigest()
    journal.write_text(json.dumps({
        "schema_version": "1.1",
        "status": "rejected",
        "action_message_id": action["message_id"],
        "outcomes": outcomes,
        "outcomes_fingerprint": outcomes_fingerprint,
    }))

    mapped = _prepare_action_for_host(action, tmp_path)

    recovery = mapped["host_execution"]["recovery"]
    assert recovery["status"] == "worker_outcomes_committed"
    assert recovery["forbidden_operations"] == [
        "spawn_worker", "record_worker_outcome",
    ]
    assert "workers" not in mapped["host_execution"]
    assert "只修复 Coordinator" in mapped["instruction"]
    assert json.loads((work / "outcomes.json").read_text()) == {
        "outcomes": [original]
    }


def test_cli_recovery_finalizes_complete_native_files_before_respawn(
    tmp_path,
    monkeypatch,
) -> None:
    from auto_engineering.cli.dev_loop import _prepare_action_for_host
    from auto_engineering.host.action_mapper_contracts import worker_fencing_token

    monkeypatch.setenv("CODEX_THREAD_ID", "native-ready-session")
    monkeypatch.setenv("CODEX_SESSION_ID", "native-ready-session")
    action = {
        "schema_version": "1.1",
        "action": "component_verifier",
        "stage": "component_verifier",
        "message_id": "native-ready-action",
        "thread_id": "native-ready-thread",
        "tick": 5,
        "project_root": str(tmp_path),
        "extensions": {"ae": {"execution_control": ExecutionControl(
            schema_version="1.0",
            disposition=ExecutionDisposition.CONTINUE,
            continuation_required=True,
            yield_allowed=False,
            allowed_stop_reasons=(),
        ).to_dict(), "runtime": {"build_id": "test-build"}}},
        "spawn": {
            "contract_version": "1.0",
            "count": 1,
            "effort": "high",
            "parallel": False,
            "invocations": [{
                "worker_id": "component_verifier-0",
                "role": "component_verifier",
                "prompt_ref": ".ae-state/effects/component.txt",
                "prompt_sha256": "b" * 64,
                "requested_effort": "high",
                "isolation": "fresh_context",
                "capabilities": {
                    "may_drive_loop": False,
                    "may_spawn_workers": False,
                    },
                    "receipt_path": ".ae-state/spawn-proofs/component.json",
                    "outcome_path": ".ae-state/host-runtime/worker-outcomes/component.json",
                }],
        },
    }
    action_key = hashlib.sha256(
        action["message_id"].encode("utf-8")
    ).hexdigest()[:24]
    work = tmp_path / ".ae-state/host-runtime/work" / action_key
    work.mkdir(parents=True)
    (work / "outcomes.json").write_text(json.dumps({"outcomes": [{
        "worker_id": "component_verifier-0",
        "native_worker_handle": "agent-complete",
        "status": "completed",
        "payload": {"missing_count": 0, "diverged_count": 0},
        "summary": "核验完成",
        "actual_model": "unknown",
        "isolation_evidence": "fork_turns=none",
        "execution_generation": 1,
        "fencing_token": worker_fencing_token(
            "native-ready-action", "component_verifier-0", 1
        ),
    }]}), encoding="utf-8")
    (work / "coordinator-result.json").write_text(json.dumps({
        "component": "Counter",
        "coverage_map": [],
        "missing_count": 0,
        "diverged_count": 0,
        "recheck_log": [],
    }), encoding="utf-8")

    mapped = _prepare_action_for_host(action, tmp_path)

    assert "spawn" not in mapped
    recovery = mapped["host_execution"]["recovery"]
    assert recovery["status"] == "native_outcomes_ready"
    assert recovery["spawn_permitted"] is False
    assert recovery["required_operation"] == "finalize_current_native_outcomes"


def test_cli_prepare_fail_closes_invalid_private_native_handoff(
    tmp_path,
) -> None:
    from auto_engineering.cli.host_action_runtime import prepare_action_for_host
    from auto_engineering.cli.host_recovery_projection import (
        project_host_attestation_repair_action,
    )
    from auto_engineering.cli.result_recovery_projection import (
        project_result_repair_action,
    )
    from tests.test_host_execution_assembler import _action

    action = _action(tmp_path)
    action["host_execution"]["work_files"] = {
        "outcomes": ".ae-state/host-runtime/work/outcomes.json",
        "coordinator_result": ".ae-state/host-runtime/work/coordinator.json",
        "result": ".ae-state/host-runtime/work/result.json",
    }
    worker = action["host_execution"]["workers"][0]
    native_ref = ".ae-state/host-runtime/native-results/invalid.json"
    worker["native_result_path"] = native_ref
    private = tmp_path / worker["outcome_path"]
    private.parent.mkdir(parents=True, exist_ok=True)
    private.write_text(json.dumps({"status": "completed"}), encoding="utf-8")
    native = tmp_path / native_ref
    native.parent.mkdir(parents=True, exist_ok=True)
    native.write_text("not-json", encoding="utf-8")

    prepared = prepare_action_for_host(
        action,
        tmp_path,
        bind_worker_execution_identity_fn=lambda value, _root, **_kwargs: value,
        map_action_fn=lambda value: value,
        project_host_attestation_repair_action=lambda value, **kwargs: (
            project_host_attestation_repair_action(
                value,
                **kwargs,
                project_result_repair_action_fn=project_result_repair_action,
            )
        ),
        compact_action=lambda value, _root: dict(value),
    )

    assert "spawn" not in prepared
    assert prepared["host_execution"]["recovery"]["status"] == (
        "host_protocol_failure"
    )


def test_cli_recovery_does_not_promote_host_only_outcomes_to_native_ready(
    tmp_path,
    monkeypatch,
) -> None:
    """宿主事实半成品不能绕过 Worker 业务产物校验进入恢复态。"""

    from auto_engineering.cli.dev_loop import _prepare_action_for_host

    monkeypatch.setenv("CODEX_THREAD_ID", "host-only-outcome-session")
    monkeypatch.setenv("CODEX_SESSION_ID", "host-only-outcome-session")
    action = {
        "schema_version": "1.1",
        "action": "component_verifier",
        "stage": "component_verifier",
        "message_id": "host-only-outcome-action",
        "thread_id": "host-only-outcome-thread",
        "tick": 5,
        "project_root": str(tmp_path),
        "extensions": {"ae": {"execution_control": ExecutionControl(
            schema_version="1.0",
            disposition=ExecutionDisposition.CONTINUE,
            continuation_required=True,
            yield_allowed=False,
            allowed_stop_reasons=(),
        ).to_dict(), "runtime": {"build_id": "test-build"}}},
        "spawn": {
            "contract_version": "1.0",
            "count": 1,
            "effort": "high",
            "parallel": False,
            "invocations": [{
                "worker_id": "component_verifier-0",
                "role": "component_verifier",
                "prompt_ref": ".ae-state/effects/component.txt",
                "prompt_sha256": "b" * 64,
                "requested_effort": "high",
                "isolation": "fresh_context",
                "capabilities": {
                    "may_drive_loop": False,
                    "may_spawn_workers": False,
                },
                "receipt_path": ".ae-state/spawn-proofs/component.json",
                "outcome_path": (
                    ".ae-state/host-runtime/worker-outcomes/component.json"
                ),
            }],
        },
    }
    action_key = hashlib.sha256(
        action["message_id"].encode("utf-8")
    ).hexdigest()[:24]
    work = tmp_path / ".ae-state/host-runtime/work" / action_key
    work.mkdir(parents=True)
    # This is the exact failure shape observed in the real Claude run:
    # host facts exist, but Worker business payload and summary do not.
    (work / "outcomes.json").write_text(json.dumps({"outcomes": [{
        "worker_id": "component_verifier-0",
        "native_worker_handle": "agent-complete",
        "status": "completed",
        "actual_model": "unreported",
        "isolation_evidence": "fresh_context",
        "execution_generation": 1,
        "fencing_token": "a" * 64,
    }]}), encoding="utf-8")

    mapped = _prepare_action_for_host(action, tmp_path)

    assert "spawn" in mapped
    assert "recovery" not in mapped["host_execution"]
