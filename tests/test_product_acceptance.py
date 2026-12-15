"""Phase 82 T445：分层真实产品证据门禁。"""

from __future__ import annotations

import hashlib
import json
import math
import subprocess
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from auto_engineering.host.attempt_manifest import (
    attempt_manifest_path,
    finish_attempt,
    start_attempt,
)
from auto_engineering.host.run_chain import (
    finish_resume,
    record_first_interrupt,
    start_resume,
)
from auto_engineering.loop.design_decision_ledger import (
    DecisionScope,
    DesignDecision,
    DesignDecisionLedger,
)
from auto_engineering.loop.event_store import SQLiteEventStore
from auto_engineering.loop.events import LoopEvent, LoopEventType
from auto_engineering.metrics.usage import UsageRecord
from scripts import product_acceptance as product_acceptance_module
from scripts.business_gate_contract import BUSINESS_GATE_COMMANDS
from scripts.collect_product_evidence import _read_project_start_evidence
from scripts.product_acceptance import (
    ProductAcceptanceError,
    _number,
    _parse_project_roots,
    _read_design_decision_evidence,
    _validate_attempt_receipts,
    _validate_build_identity_preflight,
    _validate_business_evidence,
    _validate_declared_cost_policy,
    _validate_host_usage_attestation,
    _validate_machine_claims,
    _validate_native_result_manifest,
    _validate_project_start_evidence,
    _validate_receipts,
    evaluate_host_evidence,
    evaluate_product_evidence,
    evaluate_release_evidence,
)
from tests.release_archive_fixtures import (
    add_archive_member_alias,
    create_candidate_archive,
    rewrite_archive_members,
)
from tests.subprocess_env import build_test_subprocess_env
from tests.test_run_chain import _first_run


def test_acceptance_reloads_two_run_proof_and_rejects_drift(tmp_path: Path) -> None:
    output, _, _ = _first_run(tmp_path)
    started = json.loads(
        (tmp_path / ".ae-state/product-evidence/project-start.json").read_text()
    )["captured_at_epoch"]
    record_first_interrupt(
        tmp_path, output, build_id="build-1", nonce="a" * 32,
        started_at=started,
    )
    second_output = tmp_path / "second.jsonl"
    start_resume(
        tmp_path, second_output, build_id="build-1",
        nonce="b" * 32, started_at=int(time.time()),
    )
    second_output.write_text("second native output\n", encoding="utf-8")
    finish_resume(tmp_path, nonce="b" * 32, exit_code=0)
    proof = _read_project_start_evidence(tmp_path, runtime_preflight={
        "source": {"path": ".ae-state/product-evidence/build-identity.json"},
        "build_id": "build-1",
    })
    artifact = {"project_start_evidence": proof, "build_id": "build-1"}
    evidence = {"project_start_evidence": proof, "build_id": "build-1"}

    _validate_project_start_evidence(artifact, evidence, source_root=tmp_path)
    second_output.write_text("altered native output\n", encoding="utf-8")
    with pytest.raises(ProductAcceptanceError, match="RUN_CHAIN_INVALID"):
        _validate_project_start_evidence(artifact, evidence, source_root=tmp_path)


def test_claude_two_run_cost_requires_both_native_outputs(tmp_path: Path) -> None:
    items = []
    for index, cost in enumerate((0.25, 0.5), start=1):
        path = tmp_path / f"run-{index}.jsonl"
        path.write_bytes(b"")
        start_attempt(path, index=0)
        path.write_text(json.dumps({
            "type": "result", "total_cost_usd": cost,
            "usage": {"input_tokens": 100, "cache_read_input_tokens": 0,
                      "cache_creation_input_tokens": 0, "output_tokens": 10},
        }) + "\n", encoding="utf-8")
        finish_attempt(path, index=0, exit_code=0)
        manifest = attempt_manifest_path(path)
        items.append({
            "path": path.name,
            "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
            "bytes": path.stat().st_size,
            "source": "claude-cli-result",
            "attempt_manifest": {
                "path": manifest.name,
                "sha256": hashlib.sha256(manifest.read_bytes()).hexdigest(),
                "bytes": manifest.stat().st_size,
            },
        })
    artifact = {
        "project_start_evidence": {"run_chain": {
            "host_outputs": ["run-1.jsonl", "run-2.jsonl"],
        }},
        "host_usage_attestations": items,
    }

    _validate_host_usage_attestation(
        artifact, required=True, source_root=tmp_path, declared_cost_usd=0.75,
    )
    without_first_run = {
        **artifact, "host_usage_attestations": None,
        "host_usage_attestation": items[1],
    }
    with pytest.raises(ProductAcceptanceError, match="HOST_USAGE_ATTESTATION_MISSING"):
        _validate_host_usage_attestation(
            without_first_run, required=True, source_root=tmp_path,
            declared_cost_usd=0.5,
        )
    with pytest.raises(ProductAcceptanceError, match="HOST_USAGE_COST_MISMATCH"):
        _validate_host_usage_attestation(
            artifact, required=True, source_root=tmp_path, declared_cost_usd=0.5,
        )


def test_golden_terminal_event_accepts_core_loop_completed_payload() -> None:
    terminal_action = {
        "action": "done",
        "message_id": "done-1",
        "tick": 6,
        "verdict": "GOAL_ACHIEVED",
    }
    issued = [terminal_action]
    completed = [{
        "causation_id": "done-1",
        "payload": {
            "action": "done",
            "tick": 6,
            "verdict": "GOAL_ACHIEVED",
        },
    }]

    assert product_acceptance_module._is_valid_golden_terminal_event(
        terminal_action, issued, completed,
    )


def test_golden_terminal_event_rejects_wrong_verdict_or_causation() -> None:
    terminal_action = {
        "action": "done",
        "message_id": "done-1",
        "tick": 6,
        "verdict": "GOAL_ACHIEVED",
    }
    issued = [terminal_action]
    completed = [{
        "causation_id": "other-action",
        "payload": {"action": "done", "tick": 6, "verdict": "GOAL_ACHIEVED"},
    }]

    assert not product_acceptance_module._is_valid_golden_terminal_event(
        terminal_action, issued, completed,
    )


def test_product_acceptance_script_entrypoint_loads_without_repository_pythonpath(
    tmp_path: Path,
) -> None:
    environment = build_test_subprocess_env()
    result = subprocess.run(
        [
            sys.executable,
            "-S",
            str(Path(__file__).parents[1] / "scripts/product_acceptance.py"),
            "--help",
        ],
        cwd=tmp_path,
        env=environment,
        capture_output=True,
        text=True,
        check=False,
    )

    assert result.returncode == 0, result.stderr
    assert "--archive" in result.stdout
    assert "--max-claude-cost-usd" in result.stdout
    assert "--project-root" in result.stdout


def test_product_acceptance_cli_reports_malformed_evidence_without_traceback(
    tmp_path: Path,
) -> None:
    evidence = tmp_path / "broken-evidence.json"
    evidence.write_text("{not-json", encoding="utf-8")
    result = subprocess.run(
        [
            sys.executable,
            str(Path(__file__).parents[1] / "scripts/product_acceptance.py"),
            "--evidence", str(evidence),
            "--archive", str(tmp_path / "unused.tar.gz"),
            "--project-root", "codex=/tmp/project",
        ],
        env=build_test_subprocess_env(),
        capture_output=True,
        text=True,
        check=False,
    )

    assert result.returncode == 2
    assert "验收证据文件无法读取或不是有效 JSON" in result.stderr
    assert "Traceback" not in result.stderr


@pytest.mark.parametrize(
    "value",
    [
        ["codex=/tmp/codex", "codex=/tmp/duplicate"],
        ["unknown=/tmp/project"],
        ["codex="],
        ["/tmp/project"],
    ],
)
def test_project_root_mapping_rejects_ambiguous_values(value: list[str]) -> None:
    with pytest.raises(ProductAcceptanceError, match="PROJECT_ROOT_INVALID"):
        _parse_project_roots(value)


def test_project_root_mapping_keeps_host_projects_separate() -> None:
    assert _parse_project_roots([
        "codex=/tmp/codex-project",
        "claude-code=/tmp/claude-project",
    ]) == {
        "codex": Path("/tmp/codex-project"),
        "claude-code": Path("/tmp/claude-project"),
    }


def test_machine_claims_reject_outer_usage_declaration_drift() -> None:
    artifact = {
        "trajectory": {
            "manual_protocol_repairs": 0,
            "traceability_complete": True,
        },
        "machine_claims": {
            "usage_status": "complete",
            "unexpected_stops": 0,
            "manual_protocol_repairs": 0,
            "traceability_complete": True,
        },
    }
    with pytest.raises(ProductAcceptanceError, match="EVIDENCE_MACHINE_CLAIMS_MISMATCH"):
        _validate_machine_claims(
            artifact,
            {"usage_status": "incomplete", "unexpected_stops": 0},
        )


def test_machine_claims_reject_manual_repair_drift() -> None:
    artifact = {
        "trajectory": {
            "manual_protocol_repairs": 1,
            "traceability_complete": True,
        },
        "machine_claims": {
            "usage_status": "complete",
            "unexpected_stops": 0,
            "manual_protocol_repairs": 0,
            "traceability_complete": True,
        },
    }

    with pytest.raises(ProductAcceptanceError, match="EVIDENCE_MACHINE_CLAIMS_MISMATCH"):
        _validate_machine_claims(
            artifact,
            {"usage_status": "complete", "unexpected_stops": 0},
        )


def test_machine_claims_reject_unverified_manual_repair_count() -> None:
    artifact = {
        "trajectory": {"manual_protocol_repairs": None},
        "machine_claims": {"manual_protocol_repairs": None},
    }

    with pytest.raises(
        ProductAcceptanceError,
        match="MANUAL_PROTOCOL_REPAIRS_UNVERIFIED",
    ):
        _validate_machine_claims(artifact, {})


def test_native_result_manifest_rejects_duplicate_worker_identity() -> None:
    item = {
        "action_message_id": "action-1",
        "worker_id": "worker-1",
        "path": ".ae-state/host-runtime/native-results/worker.json",
        "sha256": "a" * 64,
        "bytes": 10,
    }
    with pytest.raises(
        ProductAcceptanceError,
        match="NATIVE_RESULT_MANIFEST_INVALID",
    ):
        _validate_native_result_manifest({
            "native_result_manifest": [item, dict(item)],
        })


@pytest.mark.parametrize(
    "manifest_worker_ids",
    [
        {("action-1", "worker-1")},
        {("action-1", "worker-1"), ("action-1", "worker-3")},
    ],
)
def test_native_result_manifest_must_match_event_store_worker_set(
    tmp_path: Path,
    manifest_worker_ids: set[tuple[str, str]],
) -> None:
    """验收清单不能漏掉或额外声明 EventStore 未派发的 Worker。"""

    expected_worker_ids = {
        ("action-1", "worker-1"),
        ("action-1", "worker-2"),
    }
    item_ids = sorted(manifest_worker_ids)
    manifest = []
    for index, (action_id, worker_id) in enumerate(item_ids):
        path = tmp_path / f"native-{index}.json"
        raw = b'{"result":{"ok":true}}'
        path.write_bytes(raw)
        manifest.append({
            "action_message_id": action_id,
            "worker_id": worker_id,
            "path": path.name,
            "sha256": hashlib.sha256(raw).hexdigest(),
            "bytes": len(raw),
        })

    with pytest.raises(
        ProductAcceptanceError,
        match="NATIVE_RESULT_MANIFEST_BINDING_MISMATCH",
    ):
        _validate_native_result_manifest(
            {"native_result_manifest": manifest},
            source_root=tmp_path,
            expected_worker_identities=expected_worker_ids,
        )


def test_host_usage_attestation_rejects_absolute_or_unhashed_source() -> None:
    artifact = {
        "host_usage_attestation": {
            "path": "/tmp/claude.jsonl",
            "sha256": "0" * 64,
            "bytes": 1,
            "source": "claude-cli-result",
        }
    }

    with pytest.raises(
        ProductAcceptanceError,
        match="HOST_USAGE_ATTESTATION_INVALID",
    ):
        _validate_host_usage_attestation(artifact)


def test_business_evidence_rejects_unbound_gate_claims() -> None:
    with pytest.raises(ProductAcceptanceError, match="BUSINESS_GATE_INCOMPLETE"):
        _validate_business_evidence({"business_evidence": {
            "schema_version": "1.0",
            "scenario_id": "auto-engineering-loop-v1",
            "build_id": "5.8.0-rc.5+sha256.aaaaaaaaaaaaaaaa",
            "final_verdict": "pass",
            "gates": {"typecheck": {"status": "pass"}},
        }})


def test_current_artifact_requires_business_evidence() -> None:
    with pytest.raises(ProductAcceptanceError, match="BUSINESS_EVIDENCE_MISSING"):
        _validate_business_evidence({})


def test_business_evidence_rejects_non_loop_scenario() -> None:
    business = _business_evidence_payload("5.8.0-rc.5+sha256.aaaaaaaaaaaaaaaa")
    business["scenario_id"] = "voice-clone-v1"

    with pytest.raises(
        ProductAcceptanceError,
        match="BUSINESS_EVIDENCE_SCENARIO_INVALID",
    ):
        _validate_business_evidence({"business_evidence": business})


def test_current_artifact_requires_machine_derived_evidence() -> None:
    with pytest.raises(ProductAcceptanceError, match="EVIDENCE_MACHINE_CLAIMS_INVALID"):
        _validate_machine_claims({}, {"usage_status": "complete", "unexpected_stops": 0})
    with pytest.raises(ProductAcceptanceError, match="NATIVE_RESULT_MANIFEST_INVALID"):
        _validate_native_result_manifest({})
    with pytest.raises(ProductAcceptanceError, match="ACTION_ATTEMPTS_INVALID"):
        _validate_attempt_receipts({}, {"build_id": "build-1"})


def test_design_decision_evidence_is_rebuilt_from_event_store_and_source(
    tmp_path: Path,
) -> None:
    source = tmp_path / "design.md"
    source.write_text("# Binding design\n", encoding="utf-8")
    digest = hashlib.sha256(source.read_bytes()).hexdigest()
    ledger = DesignDecisionLedger(
        (
            DesignDecision(
                decision_id="D-1",
                source_ref="design.md",
                scope=DecisionScope.CURRENT,
                statement="Keep the core deterministic",
                classification="binding",
                change_policy="explicit_user_approval",
            ),
        ),
        source_sha256=digest,
        source_ref="design.md",
    )
    state = tmp_path / ".ae-state"
    state.mkdir()
    (state / "design-decision-ledger.json").write_text(
        json.dumps(ledger.to_dict()), encoding="utf-8",
    )
    with SQLiteEventStore(state / "events.db") as store:
        store.append([LoopEvent.create(
            thread_id="thread-1",
            sequence=0,
            event_type=LoopEventType.ARCHITECTURE_BASELINE_ACCEPTED,
            payload={"baseline": {
                "baseline_id": "baseline-1",
                "design_decision_evidence": {
                    "semantic_enforcement": "full",
                    "source_ref": "design.md",
                    "source_sha256": digest,
                    "impacts": [{"decision_id": "D-1", "impact": "preserve"}],
                },
            }},
            correlation_id="thread-1",
        )])

    evidence = _read_design_decision_evidence(tmp_path)
    assert evidence["semantic_enforcement"] == "full"
    assert evidence["binding_decision_count"] == 1
    assert evidence["covered_binding_decision_count"] == 1
    assert evidence["unapproved_changes"] == 0
    approval_hash = "c" * 64
    with SQLiteEventStore(state / "events.db") as store:
        store.append([
            LoopEvent.create(
                thread_id="thread-1",
                sequence=1,
                event_type=LoopEventType.GATE_RESOLVED,
                payload={
                    "gate_id": "design_change:D-1",
                    "decision_id": "D-1",
                    "approval_id": "approval-1",
                    "status": "approved",
                    "resolution": "批准变更",
                    "source_ref": "design-change.md",
                    "proposed_change_sha256": approval_hash,
                    "authority_scope_key": "d" * 64,
                },
                correlation_id="thread-1",
                causation_id="change-gate-action",
            ),
            LoopEvent.create(
                thread_id="thread-1",
                sequence=2,
                event_type=LoopEventType.ARCHITECTURE_BASELINE_ACCEPTED,
                payload={"baseline": {
                    "baseline_id": "baseline-2",
                    "design_decision_evidence": {
                        "semantic_enforcement": "full",
                        "source_ref": "design.md",
                        "source_sha256": digest,
                        "impacts": [{
                            "decision_id": "D-1",
                            "impact": "change",
                            "approved_change_id": "approval-1",
                        }],
                    },
                }},
                correlation_id="thread-1",
            ),
        ])
    approved_evidence = _read_design_decision_evidence(tmp_path)
    assert approved_evidence["baseline_id"] == "baseline-2"
    assert approved_evidence["unapproved_changes"] == 0
    source.write_text("# Changed after Architect acceptance\n", encoding="utf-8")
    with pytest.raises(
        ProductAcceptanceError,
        match="DESIGN_DECISION_SOURCE_MISMATCH",
    ):
        _read_design_decision_evidence(tmp_path)


def test_design_decision_evidence_rejects_state_directory_symlink_escape(
    tmp_path: Path,
) -> None:
    external_state = tmp_path / "external-state"
    external_state.mkdir()
    project_root = tmp_path / "project"
    project_root.mkdir()
    (project_root / ".ae-state").symlink_to(external_state, target_is_directory=True)

    with pytest.raises(
        ProductAcceptanceError,
        match="PROJECT_EVENT_STORE_PATH_INVALID",
    ):
        _read_design_decision_evidence(project_root)


def test_design_decision_evidence_rejects_event_store_symlink_escape(
    tmp_path: Path,
) -> None:
    project_root = tmp_path / "project"
    state_dir = project_root / ".ae-state"
    state_dir.mkdir(parents=True)
    external_database = tmp_path / "events.db"
    external_database.touch()
    (state_dir / "events.db").symlink_to(external_database)

    with pytest.raises(
        ProductAcceptanceError,
        match="PROJECT_EVENT_STORE_PATH_INVALID",
    ):
        _read_design_decision_evidence(project_root)


def test_canary_event_store_validator_rejects_state_directory_symlink(
    tmp_path: Path,
) -> None:
    external_state = tmp_path / "external-state"
    external_state.mkdir()
    project_root = tmp_path / "project"
    project_root.mkdir()
    (project_root / ".ae-state").symlink_to(external_state, target_is_directory=True)
    evidence = {"canary": {
        "event_store_source": {
            "root": str(project_root),
            "thread_id": "thread-1",
        },
        "recovery_actions": [{
            "status": "verified",
            "method": "coordinator_repair",
            "action_message_id": "action-1",
            "result_causation_id": "action-1",
            "projection_status": "worker_outcomes_committed",
        }],
    }}

    with pytest.raises(
        ProductAcceptanceError,
        match="PROJECT_EVENT_STORE_PATH_INVALID",
    ):
        product_acceptance_module._validate_canary_event_store(
            evidence, canary_root=project_root,
        )


def test_canary_root_must_be_supplied_by_trusted_caller() -> None:
    with pytest.raises(
        ProductAcceptanceError,
        match="CANARY_ROOT_REQUIRED",
    ):
        product_acceptance_module._resolve_canary_root(None)


def test_canary_worker_validator_rejects_event_store_symlink(
    tmp_path: Path,
) -> None:
    state_dir = tmp_path / ".ae-state"
    state_dir.mkdir()
    external_database = tmp_path / "events.db"
    external_database.touch()
    (state_dir / "events.db").symlink_to(external_database)
    contract = product_acceptance_module.WorkerObservationContract.for_platform(
        "codex",
    )
    evidence = {"host": "codex", "canary": {
        "worker_observations": {
            "mode": contract.mode,
            "wait_verified": True,
            "records": [{}],
        },
    }}

    with pytest.raises(
        ProductAcceptanceError,
        match="PROJECT_EVENT_STORE_PATH_INVALID",
    ):
        product_acceptance_module._validate_canary_worker_observations(
            evidence, canary_root=tmp_path,
        )


def test_golden_event_store_validator_rejects_state_directory_symlink(
    tmp_path: Path,
) -> None:
    external_state = tmp_path / "external-state"
    external_state.mkdir()
    project_root = tmp_path / "project"
    project_root.mkdir()
    (project_root / ".ae-state").symlink_to(external_state, target_is_directory=True)
    artifact = {"event_store_source": {
        "root": str(project_root),
        "thread_id": "thread-1",
        "event_store_path": ".ae-state/events.db",
        "semantic_signature": [],
        "stream_sha256": "a" * 64,
    }}

    with pytest.raises(
        ProductAcceptanceError,
        match="PROJECT_EVENT_STORE_PATH_INVALID",
    ):
        product_acceptance_module._validate_golden_event_store(
            artifact, project_root=project_root,
        )


def test_golden_event_store_rejects_business_event_after_completion(
    tmp_path: Path,
) -> None:
    state_dir = tmp_path / ".ae-state"
    state_dir.mkdir()
    terminal = {
        "action": "done",
        "message_id": "done-1",
        "tick": 6,
        "verdict": "GOAL_ACHIEVED",
    }
    with SQLiteEventStore(state_dir / "events.db") as store:
        store.append([
            LoopEvent.create(
                thread_id="thread-1", sequence=0,
                event_type=LoopEventType.ACTION_ISSUED,
                payload={"action": terminal}, correlation_id="thread-1",
            ),
            LoopEvent.create(
                thread_id="thread-1", sequence=1,
                event_type=LoopEventType.LOOP_COMPLETED,
                payload={"action": "done", "tick": 6, "verdict": "GOAL_ACHIEVED"},
                correlation_id="thread-1", causation_id="done-1",
            ),
            LoopEvent.create(
                thread_id="thread-1", sequence=2,
                event_type=LoopEventType.RESULT_ACCEPTED,
                payload={"result": {}}, correlation_id="thread-1",
                causation_id="done-1",
            ),
        ])
        stream = store.load_stream("thread-1")
        signature = store.semantic_signature("thread-1")
    facts = [
        {
            "sequence": event.sequence,
            "thread_id": event.thread_id,
            "event_type": event.event_type.value,
            "causation_id": event.causation_id,
            "payload": event.to_dict()["payload"],
        }
        for event in stream
    ]
    artifact = {
        "event_store_source": {
            "root": str(tmp_path),
            "thread_id": "thread-1",
            "event_store_path": ".ae-state/events.db",
            "semantic_signature": list(signature),
            "stream_sha256": product_acceptance_module._event_stream_digest(facts),
        },
        "event_types": sorted({fact["event_type"] for fact in facts}),
        "terminal_action": terminal,
        "action_receipts": [],
    }

    with pytest.raises(ProductAcceptanceError, match="GOLDEN_EVENTS_AFTER_TERMINAL"):
        product_acceptance_module._validate_golden_event_store(
            artifact, project_root=tmp_path,
        )


def test_action_attempt_receipts_must_match_action_receipts() -> None:
    evidence = {"build_id": "build-1"}
    receipt = {
        "action_message_id": "action-1",
        "host_context_id": "context-1",
        "build_id": "build-1",
        "status": "completed",
    }
    artifact = {
        "action_receipts": [receipt],
        "attempt_receipts": [dict(receipt)],
    }

    _validate_attempt_receipts(artifact, evidence)

    artifact["attempt_receipts"] = [{**receipt, "status": "failed"}]
    with pytest.raises(ProductAcceptanceError, match="ACTION_ATTEMPTS_INVALID"):
        _validate_attempt_receipts(artifact, evidence)

    artifact["attempt_receipts"] = [{**receipt, "action_message_id": "other-action"}]
    with pytest.raises(ProductAcceptanceError, match="ACTION_ATTEMPTS_INVALID"):
        _validate_attempt_receipts(artifact, evidence)


@pytest.mark.parametrize(
    ("reported_contexts", "reported_round_trips"),
    [(4, 3), (3, 4)],
)
def test_receipts_reject_context_or_round_trip_total_mismatch(
    reported_contexts: int,
    reported_round_trips: int,
) -> None:
    evidence = _evidence()
    evidence["usage"].update({
        "host_context_count": reported_contexts,
        "round_trips": reported_round_trips,
    })
    receipts = []
    for index, stage in enumerate(("architect", "developer", "critic")):
        receipts.append({
            "action_message_id": f"action-{index}",
            "host_context_id": f"context-{index}:action-{index}",
            "provider_context_id": f"context-{index}",
            "stage": stage,
            "build_id": evidence["build_id"],
            "status": "completed",
            "usage": {
                "input_tokens": 300_000,
                "cached_input_tokens": 266_667,
                "output_tokens": 3_333,
                "round_trips": 1,
            },
        })

    with pytest.raises(ProductAcceptanceError, match="ACTION_USAGE_TOTAL_MISMATCH"):
        _validate_receipts({"action_receipts": receipts}, evidence)


def test_receipts_reject_duplicate_action_provider_context_mapping() -> None:
    evidence = _evidence()
    receipts = [
        {
            "action_message_id": "action-shared",
            "host_context_id": "context-without-event",
            "provider_context_id": "provider-shared",
            "stage": "architect",
            "build_id": evidence["build_id"],
            "status": "completed",
            "usage": {
                "input_tokens": 0,
                "cached_input_tokens": 0,
                "output_tokens": 0,
                "round_trips": 0,
            },
        },
        {
            "action_message_id": "action-shared",
            "host_context_id": "provider-shared:action-shared",
            "provider_context_id": "provider-shared",
            "stage": "developer",
            "build_id": evidence["build_id"],
            "status": "completed",
            "usage": {
                "input_tokens": 450_000,
                "cached_input_tokens": 400_000,
                "output_tokens": 5_000,
                "round_trips": 2,
            },
        },
        {
            "action_message_id": "action-critic",
            "host_context_id": "provider-critic:action-critic",
            "provider_context_id": "provider-critic",
            "stage": "critic",
            "build_id": evidence["build_id"],
            "status": "completed",
            "usage": {
                "input_tokens": 450_000,
                "cached_input_tokens": 400_001,
                "output_tokens": 4_999,
                "round_trips": 1,
            },
        },
    ]
    event_usage_records = [
        UsageRecord(
            thread_id="thread-1",
            session_id="session-1",
            tick=1,
            stage="developer",
            worker="main",
            input_units=450_000,
            cache_read_units=400_000,
            cache_write_units=0,
            output_units=5_000,
            provider="openai",
            model="test-model",
            usage_source="codex-rollout",
            estimated=False,
            action_message_id="action-shared",
            host_context_id="provider-shared",
            round_trips=2,
        ),
        UsageRecord(
            thread_id="thread-1",
            session_id="session-1",
            tick=2,
            stage="critic",
            worker="main",
            input_units=450_000,
            cache_read_units=400_001,
            cache_write_units=0,
            output_units=4_999,
            provider="openai",
            model="test-model",
            usage_source="codex-rollout",
            estimated=False,
            action_message_id="action-critic",
            host_context_id="provider-critic",
            round_trips=1,
        ),
    ]

    with pytest.raises(ProductAcceptanceError, match="ACTION_USAGE_EVENT_MISMATCH"):
        _validate_receipts(
            {"action_receipts": receipts},
            evidence,
            event_usage_records=event_usage_records,
        )


def test_product_build_identity_preflight_is_required_and_bound() -> None:
    candidate = {
        "version": "5.8.0-rc.5",
        "build_id": "5.8.0-rc.5+sha256.aaaaaaaaaaaaaaaa",
        "content_sha256": "a" * 64,
    }

    with pytest.raises(
        ProductAcceptanceError,
        match="PRODUCT_BUILD_IDENTITY_PREFLIGHT_MISSING",
    ):
        _validate_build_identity_preflight({}, candidate)

    _validate_build_identity_preflight(
        {
            "build_identity_preflight": {
                "status": "pass",
                "build_id": candidate["build_id"],
                "version": candidate["version"],
                "source_kind": "packaged",
                "content_sha256": candidate["content_sha256"],
            }
        },
        candidate,
    )


def test_l3_canary_engineering_baseline_is_explicit_and_versioned() -> None:
    import tomllib
    from pathlib import Path

    fixture_root = Path(__file__).parent / "fixtures" / "golden"
    design = (fixture_root / "l3_canary_design.md").read_text(encoding="utf-8")
    project = tomllib.loads(
        (fixture_root / "l3_canary_pyproject.toml").read_text(encoding="utf-8")
    )
    config = tomllib.loads(
        (fixture_root / "l3_canary_ae.toml").read_text(encoding="utf-8")
    )
    normalized_design = " ".join(design.split())

    assert "hatchling.build" in design
    assert project["build-system"] == {
        "requires": ["hatchling>=1.27,<2"],
        "build-backend": "hatchling.build",
    }
    assert project["tool"]["hatch"]["build"]["targets"]["wheel"]["packages"] == [
        "src/canary_math"
    ]
    assert project["tool"]["hatch"]["build"]["targets"]["sdist"]["include"] == [
        "src/",
        "tests/",
        "pyproject.toml",
    ]
    assert "source distribution" in design
    assert (
        '[tool.hatch.build.targets.wheel] packages = ["src/canary_math"]'
    ) in normalized_design
    assert (
        '[tool.hatch.build.targets.sdist] include = '
        '["src/", "tests/", "pyproject.toml"]'
    ) in normalized_design
    assert config["project"]["type"] == "library"
    assert config["project"]["commands"] == {
        "lint": ["uv", "run", "ruff", "check", "src", "tests"],
        "type_check": ["uv", "run", "mypy", "src", "tests"],
        "test": ["uv", "run", "pytest", "-q"],
        "build": ["uv", "build"],
    }


def test_repository_build_config_excludes_all_runtime_trees() -> None:
    import tomllib

    project = tomllib.loads(
        (Path(__file__).parents[1] / "pyproject.toml").read_text(encoding="utf-8")
    )
    wheel = project["tool"]["hatch"]["build"]["targets"]["wheel"]
    sdist = project["tool"]["hatch"]["build"]["targets"]["sdist"]

    assert wheel["packages"] == ["auto_engineering"]
    assert set(sdist["exclude"]) >= {
        "/.ae-state",
        "/.ae-runtime",
        "/.venv",
        "/dist",
        "/build",
        "/_scratch",
        "/**/__pycache__",
    }


def _evidence(tmp_path=None) -> dict[str, object]:
    runtime_root = (tmp_path / "installed") if tmp_path else "/opt/ae-release"
    development_root = (tmp_path / "development") if tmp_path else "/src/auto-engineering"
    if tmp_path:
        runtime_root.mkdir(parents=True, exist_ok=True)
        development_root.mkdir(parents=True, exist_ok=True)
    return {
        "host": "codex",
        "build_id": "5.8.0-rc.5+sha256.aaaaaaaaaaaaaaaa",
        "project_state": "fresh",
        "semantic_enforcement": "full",
        "usage_status": "complete",
        "unexpected_stops": 0,
        "manual_protocol_repairs": 0,
        "unapproved_changes": 0,
        "installation": {
            "status": "pass",
            "discovered": True,
            "runtime_root": str(runtime_root),
            "development_root": str(development_root),
            "source_isolated": True,
            "source_kind": "marketplace",
            "source_ref": "qianminjian/Auto-engineering",
            "source_build_id": "5.8.0-rc.5+sha256.aaaaaaaaaaaaaaaa",
            "source_content_sha256": "a" * 64,
        },
        "usage": {
            "input_tokens": 900_000,
            "cached_input_tokens": 800_001,
            "output_tokens": 9_999,
            "host_context_count": 3,
            "round_trips": 3,
            "cost_usd": None,
        },
        "canary": {
            "status": "pass",
            "manual_protocol_repairs": 0,
            "stages": ["architect", "developer", "critic"],
            "recovery_verified": True,
            "recovery_actions": [{
                "status": "verified",
                "method": "coordinator_repair",
                "action_message_id": "architect-action",
                "result_causation_id": "architect-action",
                "projection_status": "worker_outcomes_committed",
            }],
            "event_store_source": {
                "kind": "event_store",
                "root": "/tmp/canary-project",
                "thread_id": "thread-1",
                "event_store_path": ".ae-state/events.db",
                "semantic_signature": [9, 9, 9],
            },
        },
        "golden_project": {
            "status": "pass",
            "business_gates": ["typecheck", "unit_test", "build"],
            "final_verdict": "pass",
        },
    }


def _fixture_registry(root: Path, host: str, build_id: str) -> dict[str, object]:
    marketplace_root = (root / host / "marketplace").resolve()
    if host == "codex":
        plugin_root = marketplace_root / "plugins/auto-engineering"
        source_kind = "local"
        authority, team = (
            "Developer ID Application: OpenAI OpCo, LLC (2DC432GLL2)",
            "2DC432GLL2",
        )
    else:
        plugin_root = (root / host / "cache/auto-engineering").resolve()
        source_kind = "directory"
        authority, team = (
            "Developer ID Application: Anthropic PBC (Q6L2SF6YDW)",
            "Q6L2SF6YDW",
        )
    marketplace_plugin_root = (
        plugin_root if host == "codex"
        else marketplace_root / "plugins/auto-engineering"
    )
    return {
        "schema_version": "1.1",
        "host": host,
        "host_cli_path": str((root / "fake-host-cli").resolve()),
        "marketplace_name": "auto-engineering",
        "marketplace_source_kind": source_kind,
        "marketplace_root": str(marketplace_root),
        "plugin_id": "auto-engineering@auto-engineering",
        "plugin_root": str(plugin_root),
        "marketplace_plugin_root": str(marketplace_plugin_root),
        "build_id": build_id,
        "content_sha256": "a" * 64,
        "build_info_sha256": "b" * 64,
        "build_info_bytes": 1,
        "cli_signature": {
            "verification_status": "verified",
            "platform": "macos",
            "executables": [{
                "path": str((root / "fake-host-cli").resolve()),
                "authority": authority,
                "team_identifier": team,
                "cdhash": "c" * 40,
            }],
        },
    }


@pytest.mark.parametrize("publisher,sha256,accepted", [
    ("OpenAI OpCo, LLC", "d" * 64, True),
    ("Other Vendor", "d" * 64, False),
    ("OpenAI OpCo, LLC", "invalid", False),
])
def test_windows_installation_signature_evidence_checks_publisher_and_digest(
    tmp_path: Path, publisher: str, sha256: str, accepted: bool,
) -> None:
    build_id = "5.8.0-rc.5+sha256." + "a" * 16
    registry = _fixture_registry(tmp_path, "codex", build_id)
    registry["cli_signature"] = {
        "verification_status": "verified",
        "platform": "windows",
        "executables": [{
            "path": str((tmp_path / "codex.exe").resolve()),
            "publisher": publisher,
            "subject": "CN=OpenAI OpCo, LLC, O=OpenAI OpCo, LLC, C=US",
            "thumbprint": "c" * 40,
            "sha256": sha256,
        }],
    }
    installation = {
        "source_kind": "marketplace",
        "source_ref": registry["marketplace_root"],
        "source_build_id": build_id,
        "source_content_sha256": "a" * 64,
        "registry_evidence": registry,
    }
    if accepted:
        product_acceptance_module._validate_installation_source(
            installation, build_id=build_id, host="codex",
        )
    else:
        with pytest.raises(product_acceptance_module.ProductAcceptanceError):
            product_acceptance_module._validate_installation_source(
                installation, build_id=build_id, host="codex",
            )


@pytest.mark.parametrize(
    "journal_history", ["matching", "missing", "duplicate_hides_event"]
)
def test_canary_acceptance_rechecks_rejection_chain_against_journal(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    journal_history: str,
) -> None:
    evidence = _evidence(tmp_path)
    canary = evidence["canary"]
    assert isinstance(canary, dict)
    source = canary["event_store_source"]
    assert isinstance(source, dict)
    source["root"] = str(tmp_path)

    rejection_payload = {
        "action_message_id": "architect-action",
        "candidate_sha256": "a" * 64,
        "candidate_result_message_id": "rejected-result",
        "error_code": "RESULT_REJECTED",
        "violations": ["fixture"],
        "rejection_source": "core_result",
    }
    second_rejection_payload = {
        **rejection_payload,
        "candidate_sha256": "b" * 64,
        "candidate_result_message_id": "second-rejected-result",
        "violations": ["second-fixture"],
    }
    accepted_payload = {"result_message_id": "accepted-result"}

    def event(kind: str, payload: dict[str, object], causation_id: str | None):
        return SimpleNamespace(
            event_type=SimpleNamespace(value=kind),
            causation_id=causation_id,
            to_dict=lambda payload=payload: {"payload": payload},
        )

    stream = [
        event("ActionIssued", {"action": {
            "message_id": "architect-action",
            "stage": "architect",
            "spawn": {},
        }}, None),
        event("ResultRejectionRecorded", rejection_payload, "architect-action"),
    ]
    if journal_history == "duplicate_hides_event":
        stream.append(
            event(
                "ResultRejectionRecorded",
                second_rejection_payload,
                "architect-action",
            )
        )
    stream.append(event("ResultAccepted", accepted_payload, "architect-action"))

    class FakeEventStore:
        def __init__(self, *_args: object, **_kwargs: object) -> None:
            pass

        def __enter__(self):
            return self

        def __exit__(self, *_args: object) -> None:
            return None

        def thread_ids(self) -> list[str]:
            return ["thread-1"]

        def semantic_signature(self, _thread_id: str) -> tuple[int, ...]:
            return (9, 9, 9)

        def load_stream(self, _thread_id: str):
            return stream

    monkeypatch.setattr(product_acceptance_module, "SQLiteEventStore", FakeEventStore)
    if journal_history == "matching":
        history = [rejection_payload]
    elif journal_history == "duplicate_hides_event":
        history = [rejection_payload, rejection_payload]
    else:
        history = [{**rejection_payload, "candidate_sha256": "b" * 64}]
    journal_path = (
        tmp_path / ".ae-state" / "host-runtime" / "outcomes" / "architect-action.json"
    )
    journal_path.parent.mkdir(parents=True)
    journal_path.write_text(json.dumps({
        "schema_version": "1.1",
        "status": "accepted",
        "action_message_id": "architect-action",
        "accepted_result_message_id": "accepted-result",
        "attempt": len(history) + 1,
        "rejection_history": history,
        "result": {
            "message_id": "accepted-result",
            "causation_id": "architect-action",
        },
    }), encoding="utf-8")

    if journal_history == "matching":
        product_acceptance_module._validate_canary_event_store(
            evidence, canary_root=tmp_path
        )
    else:
        with pytest.raises(
            ProductAcceptanceError,
            match="CANARY_RECOVERY_EVENT_BINDING_MISSING",
        ):
            product_acceptance_module._validate_canary_event_store(
                evidence, canary_root=tmp_path
            )


_TERMINAL_ACCEPTANCE_SUMMARY = {
    "scope": "core",
    "status": "core_incomplete",
    "verified_checks": ["design_coverage", "system_deep_audit"],
    "unverified_items": [
        "project_gates", "task_verification", "product_business_acceptance",
    ],
    "coverage": {"verified": 2, "total": 4},
    "release_eligible": False,
}


def test_terminal_acceptance_summary_rejects_incomplete_core_checks() -> None:
    with pytest.raises(
        ProductAcceptanceError, match="TERMINAL_CORE_CHECKS_INCOMPLETE"
    ):
        product_acceptance_module._validate_terminal_acceptance_summary({
            "acceptance_summary": _TERMINAL_ACCEPTANCE_SUMMARY,
        })
    complete = {
        **_TERMINAL_ACCEPTANCE_SUMMARY,
        "status": "core_verified_product_unverified",
        "verified_checks": [
            "design_coverage", "system_deep_audit", "project_gates",
            "task_verification",
        ],
        "unverified_items": ["product_business_acceptance"],
        "coverage": {"verified": 4, "total": 4},
    }
    product_acceptance_module._validate_terminal_acceptance_summary({
        "acceptance_summary": complete,
    })
    incomplete = {
        **_TERMINAL_ACCEPTANCE_SUMMARY,
        "unverified_items": ["task_verification", "product_business_acceptance"],
    }

    with pytest.raises(
        ProductAcceptanceError, match="TERMINAL_ACCEPTANCE_SUMMARY_INVALID"
    ):
        product_acceptance_module._validate_terminal_acceptance_summary({
            "acceptance_summary": incomplete,
        })


def _business_evidence_payload(build_id: str) -> dict[str, object]:
    gate_output = "a" * 64
    gates = {
        name: {
            "status": "pass",
            "command": BUSINESS_GATE_COMMANDS[name],
            "exit_code": 0,
            "evidence_path": f".ae-state/product-evidence/{name}.log",
            "evidence_sha256": gate_output,
        }
        for name in ("typecheck", "unit_test", "build")
    }
    return {
        "schema_version": "1.0",
        "scenario_id": "auto-engineering-loop-v1",
        "build_id": build_id,
        "gate_source": {
            "project": "auto-engineering",
            "build_id": build_id,
            "content_sha256": "a" * 64,
        },
        "gates": gates,
        "final_verdict": "pass",
        "source": {
            "path": ".ae-state/product-evidence/business-evidence.json",
            "sha256": "b" * 64,
            "bytes": 128,
        },
    }


def test_complete_product_evidence_passes(tmp_path) -> None:
    assert evaluate_product_evidence(
        _evidence(tmp_path), evidence_root=tmp_path
    )["status"] == "pass"


def test_product_evidence_rejects_boolean_unexpected_stop_count(tmp_path) -> None:
    evidence = _evidence(tmp_path)
    evidence["unexpected_stops"] = False

    with pytest.raises(
        ProductAcceptanceError,
        match="UNEXPECTED_STOP_COUNT_INVALID",
    ):
        evaluate_product_evidence(evidence, evidence_root=tmp_path)


def test_l4_rejects_recorded_manual_protocol_repair(tmp_path) -> None:
    evidence = _evidence(tmp_path)
    evidence["manual_protocol_repairs"] = 1

    with pytest.raises(
        ProductAcceptanceError,
        match="MANUAL_PROTOCOL_REPAIRS_PRESENT",
    ):
        evaluate_product_evidence(evidence, evidence_root=tmp_path)


@pytest.mark.parametrize("repair_source", ["project", "canary"])
def test_l3_rejects_recorded_manual_protocol_repair(tmp_path, repair_source) -> None:
    evidence = _evidence(tmp_path)
    evidence["validation_level"] = "L3"
    if repair_source == "project":
        evidence["manual_protocol_repairs"] = 1
    else:
        evidence["canary"]["manual_protocol_repairs"] = 1

    with pytest.raises(
        ProductAcceptanceError,
        match="MANUAL_PROTOCOL_REPAIRS_PRESENT",
    ):
        evaluate_product_evidence(evidence, evidence_root=tmp_path)


def test_product_evidence_rejects_native_resume_without_canonical_proof() -> None:
    evidence = _evidence()
    evidence["canary"]["recovery_actions"][0]["method"] = "native_outcome_resume"

    with pytest.raises(
        ProductAcceptanceError,
        match="CANARY_RECOVERY_NOT_VERIFIED",
    ):
        evaluate_product_evidence(evidence)


def test_product_evidence_rejects_claim_only_usage(tmp_path) -> None:
    evidence = _evidence(tmp_path)
    evidence.pop("usage")
    with pytest.raises(ProductAcceptanceError, match="USAGE_NUMERIC_EVIDENCE_MISSING"):
        evaluate_product_evidence(evidence, evidence_root=tmp_path)


def test_product_evidence_enforces_input_budget(tmp_path) -> None:
    evidence = _evidence(tmp_path)
    evidence["usage"]["input_tokens"] = 1_000_001
    with pytest.raises(ProductAcceptanceError, match="CODEX_INPUT_BUDGET_EXCEEDED"):
        evaluate_product_evidence(evidence, evidence_root=tmp_path)


def test_claude_cost_policy_is_explicit_without_changing_default(tmp_path) -> None:
    evidence = _evidence(tmp_path)
    evidence["host"] = "claude-code"
    evidence["usage"]["cost_usd"] = 2.5

    with pytest.raises(ProductAcceptanceError, match="CLAUDE_COST_BUDGET_EXCEEDED"):
        evaluate_product_evidence(evidence, evidence_root=tmp_path)

    verdict = evaluate_product_evidence(
        evidence,
        evidence_root=tmp_path,
        max_claude_cost_usd=3.0,
    )
    assert verdict["policy"] == {"max_claude_cost_usd": 3.0}


@pytest.mark.parametrize("value", [math.nan, math.inf, -1.0])
def test_claude_cost_policy_rejects_invalid_limit(value: float) -> None:
    with pytest.raises(ProductAcceptanceError, match="CLAUDE_COST_POLICY_INVALID"):
        evaluate_product_evidence(
            {"host": "codex"},
            max_claude_cost_usd=value,
        )


def test_acceptance_rejects_fresh_claim_without_project_start_file(tmp_path) -> None:
    proof = {
        "path": ".ae-state/product-evidence/project-start.json",
        "sha256": "a" * 64,
        "bytes": 128,
    }
    evidence = {"project_state": "fresh", "project_start_evidence": proof}
    artifact = {"project_start_evidence": proof}

    with pytest.raises(
        ProductAcceptanceError,
        match="PROJECT_START_EVIDENCE_MISSING",
    ):
        _validate_project_start_evidence(
            artifact,
            evidence,
            source_root=tmp_path,
        )


@pytest.mark.parametrize(
    ("receipt_nonce", "exit_code"),
    [("f" * 32, 0), ("0123456789abcdef0123456789abcdef", 75)],
)
def test_acceptance_rejects_invalid_adapter_run_receipt(
    tmp_path: Path,
    receipt_nonce: str,
    exit_code: int,
) -> None:
    evidence_root = tmp_path / ".ae-state/product-evidence"
    evidence_root.mkdir(parents=True)
    identity_path = evidence_root / "build-identity.json"
    identity_path.write_text("{}", encoding="utf-8")
    started_at = int(time.time())
    run_nonce = "0123456789abcdef0123456789abcdef"
    start_path = evidence_root / "project-start.json"
    start_path.write_text(json.dumps({
        "schema_version": "2.0",
        "state_root_preexisting": False,
        "captured_at_epoch": started_at,
        "run_nonce": run_nonce,
    }), encoding="utf-8")
    receipt_path = evidence_root / "adapter-run.json"
    receipt_path.write_text(json.dumps({
        "schema_version": "1.0",
        "run_nonce": receipt_nonce,
        "started_at_epoch": started_at,
        "finished_at_epoch": started_at + 1,
        "exit_code": exit_code,
    }), encoding="utf-8")
    start_raw = start_path.read_bytes()
    receipt_raw = receipt_path.read_bytes()
    proof = {
        "path": ".ae-state/product-evidence/project-start.json",
        "sha256": hashlib.sha256(start_raw).hexdigest(),
        "bytes": len(start_raw),
        "run_receipt": {
            "path": ".ae-state/product-evidence/adapter-run.json",
            "sha256": hashlib.sha256(receipt_raw).hexdigest(),
            "bytes": len(receipt_raw),
        },
    }

    with pytest.raises(ProductAcceptanceError, match="PROJECT_START_EVIDENCE_INVALID"):
        _validate_project_start_evidence(
            {
                "project_start_evidence": proof,
                "build_identity_preflight": {
                    "source": {
                        "path": ".ae-state/product-evidence/build-identity.json",
                    },
                },
            },
            {"project_start_evidence": proof},
            source_root=tmp_path,
        )


@pytest.mark.parametrize("value", [math.nan, math.inf, -math.inf])
def test_product_acceptance_rejects_non_finite_numbers(value: float) -> None:
    with pytest.raises(ProductAcceptanceError, match="USAGE_NUMERIC_EVIDENCE_MISSING"):
        _number(value, "USAGE_NUMERIC_EVIDENCE_MISSING")


def test_product_evidence_resolves_runtime_source_isolation(tmp_path) -> None:
    evidence = _evidence(tmp_path)
    evidence["installation"]["development_root"] = evidence["installation"]["runtime_root"]
    with pytest.raises(ProductAcceptanceError, match="RUNTIME_SOURCE_NOT_ISOLATED"):
        evaluate_product_evidence(evidence, evidence_root=tmp_path)


def test_product_evidence_requires_marketplace_build_binding(tmp_path) -> None:
    evidence = _evidence(tmp_path)
    evidence["installation"] = {
        **evidence["installation"],
        "source_kind": "archive_smoke",
        "source_ref": "release.tar.gz",
        "source_build_id": evidence["build_id"],
        "source_content_sha256": "abc" * 21 + "a",
    }
    with pytest.raises(
        ProductAcceptanceError,
        match="INSTALLATION_SOURCE_EVIDENCE_MISSING",
    ):
        evaluate_product_evidence(evidence, evidence_root=tmp_path)


def test_single_host_release_gate_cannot_bypass_artifact(tmp_path) -> None:
    with pytest.raises(ProductAcceptanceError, match="EVIDENCE_ARTIFACT_MISSING"):
        evaluate_host_evidence(_evidence(tmp_path), evidence_root=tmp_path)


@pytest.mark.parametrize(("field", "value", "code"), [
    ("usage_status", "measurement_incomplete", "USAGE_INCOMPLETE"),
    ("project_state", "reused", "PROJECT_STATE_NOT_FRESH"),
    ("semantic_enforcement", "partial", "SEMANTIC_ENFORCEMENT_PARTIAL"),
    ("unexpected_stops", 1, "UNEXPECTED_STOP"),
    ("unapproved_changes", 1, "UNAPPROVED_DESIGN_CHANGE"),
    ("unapproved_changes", None, "UNAPPROVED_CHANGE_COUNT_UNVERIFIED"),
])
def test_incomplete_product_evidence_blocks_release(
    field: str, value: object, code: str,
) -> None:
    evidence = _evidence()
    evidence[field] = value

    with pytest.raises(ProductAcceptanceError, match=code):
        evaluate_product_evidence(evidence)


def test_not_run_canary_cannot_be_reported_as_product_pass() -> None:
    evidence = _evidence()
    evidence["canary"] = {"status": "not_run"}

    with pytest.raises(ProductAcceptanceError, match="CANARY_NOT_PASSED"):
        evaluate_product_evidence(evidence)


@pytest.mark.parametrize("stages", [None, [["architect"]]])
def test_malformed_canary_stages_return_stable_acceptance_error(stages) -> None:
    evidence = _evidence()
    evidence["canary"]["stages"] = stages

    with pytest.raises(ProductAcceptanceError, match="CANARY_STAGES_INCOMPLETE"):
        evaluate_product_evidence(evidence)


@pytest.mark.parametrize("business_gates", [None, [["typecheck"]]])
def test_malformed_business_gates_return_stable_acceptance_error(business_gates) -> None:
    evidence = _evidence()
    evidence["golden_project"]["business_gates"] = business_gates

    with pytest.raises(ProductAcceptanceError, match="BUSINESS_GATES_INCOMPLETE"):
        evaluate_product_evidence(evidence)


def test_release_requires_both_hosts_on_same_build(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import hashlib
    import json
    evidences = []
    for host in ("codex", "claude-code"):
        evidence = {**_evidence(tmp_path / host), "host": host}
        registry = _fixture_registry(tmp_path, host, evidence["build_id"])
        evidence["installation"]["source_ref"] = registry["marketplace_root"]
        evidence["installation"]["registry_evidence"] = registry
        if host == "claude-code":
            evidence["usage"] = {
                "input_tokens": 99_999,
                "cached_input_tokens": 80_001,
                "output_tokens": 5_001,
                "host_context_count": 3,
                "round_trips": 3,
                "cost_usd": 1.5,
            }
        usage = evidence["usage"]
        artifact = tmp_path / f"{host}.json"
        payload = {
            "schema_version": "1.3", "host": host,
            "installation_registry": registry,
            "build_id": evidence["build_id"],
            "installed_build_id": evidence["build_id"],
            "build_identity_preflight": {
                "status": "pass",
                    "build_id": evidence["build_id"],
                    "version": "5.8.0-rc.5",
                    "source_kind": "packaged",
                    "content_sha256": "a" * 64,
            },
            "plugin_discovered": True,
            "acceptance_policy": {"max_claude_cost_usd": 2.0},
            "business_evidence": _business_evidence_payload(evidence["build_id"]),
            "runtime_root": evidence["installation"]["runtime_root"],
            "event_types": ["ActionIssued", "ResultAccepted", "LoopCompleted"],
            "terminal_action": {
                "action": "done", "reason_code": "GOAL_ACHIEVED",
                "acceptance_summary": _TERMINAL_ACCEPTANCE_SUMMARY,
            },
            "trajectory": {
                "invocation_count": 1, "attempt_count": 3,
                "host_context_count": 3,
                "manual_protocol_repairs": 0,
                "unexpected_stops": 0, "traceability_complete": True,
                "final_disposition": "TERMINAL",
            },
            "action_receipts": [
                {
                    "action_message_id": f"action-{index}",
                    "host_context_id": f"context-{index}",
                    "provider_context_id": f"provider-context-{index}",
                    "stage": ("architect", "developer", "critic")[index],
                    "build_id": evidence["build_id"],
                    "status": "completed",
                    "usage": {
                        **{
                            key: value // 3
                            for key, value in usage.items()
                            if key in {"input_tokens", "cached_input_tokens", "output_tokens"}
                        },
                        "round_trips": 1,
                    },
                }
                for index in range(3)
            ],
        }
        if host == "claude-code":
            payload["action_receipts"][0]["usage"]["cost_usd"] = usage["cost_usd"]
            raw_host_output = tmp_path / host / "claude-result.jsonl"
            raw_host_output.write_text(
                json.dumps({
                    "type": "result",
                    "total_cost_usd": 1.5,
                    "usage": {
                        "input_tokens": 99_999,
                        "cache_read_input_tokens": 80_001,
                        "cache_creation_input_tokens": 0,
                        "output_tokens": 5_001,
                    },
                }) + "\n",
                encoding="utf-8",
            )
            raw_bytes = raw_host_output.read_bytes()
            raw_host_output.write_bytes(b"")
            start_attempt(raw_host_output, index=0)
            raw_host_output.write_bytes(raw_bytes)
            finish_attempt(raw_host_output, index=0, exit_code=0)
            attempt_path = attempt_manifest_path(raw_host_output)
            attempt_bytes = attempt_path.read_bytes()
            payload["host_usage_attestation"] = {
                "path": raw_host_output.relative_to(tmp_path / host).as_posix(),
                "sha256": hashlib.sha256(raw_bytes).hexdigest(),
                "bytes": len(raw_bytes),
                "source": "claude-cli-result",
                "attempt_manifest": {
                    "path": attempt_path.relative_to(tmp_path / host).as_posix(),
                    "sha256": hashlib.sha256(attempt_bytes).hexdigest(),
                    "bytes": len(attempt_bytes),
                },
            }
        payload["attempt_receipts"] = list(payload["action_receipts"])
        payload["machine_claims"] = {
            "usage_status": "complete",
            "unexpected_stops": 0,
            "manual_protocol_repairs": 0,
            "traceability_complete": True,
        }
        payload["native_result_manifest"] = [
            {
                "action_message_id": f"action-{index}",
                "worker_id": f"worker-{index}",
                "path": f".ae-state/host-runtime/native-results/{index}.json",
                "sha256": "a" * 64,
                "bytes": 1,
            }
            for index in range(3)
        ]
        evidence["canary_source"] = evidence["canary"]
        payload["canary"] = evidence["canary"]
        artifact.write_text(json.dumps(payload), encoding="utf-8")
        digest = hashlib.sha256(artifact.read_bytes()).hexdigest()
        evidences.append({**evidence, "evidence_artifact": {
            "path": artifact.name, "sha256": digest,
        }})

    monkeypatch.setattr(
        product_acceptance_module,
        "_validate_canary_event_store",
        lambda *_args, **_kwargs: None,
    )
    monkeypatch.setattr(
        product_acceptance_module,
        "_validate_canary_worker_observations",
        lambda *_args, **_kwargs: None,
    )

    with pytest.raises(ProductAcceptanceError, match="RELEASE_PROJECT_ROOTS_REQUIRED"):
        evaluate_release_evidence(
            evidences,
            evidence_root=tmp_path,
            candidate_build_info={
                "version": "5.8.0-rc.5",
                "build_id": "5.8.0-rc.5+sha256.aaaaaaaaaaaaaaaa",
                "content_sha256": "a" * 64,
            },
        )

    codex_artifact = tmp_path / "codex.json"
    codex_payload = json.loads(codex_artifact.read_text(encoding="utf-8"))
    codex_payload.pop("acceptance_policy")
    codex_artifact.write_text(json.dumps(codex_payload), encoding="utf-8")
    broken_codex = dict(evidences[0])
    broken_codex["evidence_artifact"] = {
        "path": codex_artifact.name,
        "sha256": hashlib.sha256(codex_artifact.read_bytes()).hexdigest(),
    }
    with pytest.raises(ProductAcceptanceError, match="ACCEPTANCE_POLICY_MISSING"):
        evaluate_release_evidence(
            [broken_codex, evidences[1]],
            evidence_root=tmp_path,
        )
    codex_payload["acceptance_policy"] = {"max_claude_cost_usd": 2.0}
    codex_artifact.write_text(json.dumps(codex_payload), encoding="utf-8")
    restored_codex = dict(evidences[0])
    restored_codex["evidence_artifact"] = {
        "path": codex_artifact.name,
        "sha256": hashlib.sha256(codex_artifact.read_bytes()).hexdigest(),
    }

    claude_artifact = tmp_path / "claude-code.json"
    claude_payload = json.loads(claude_artifact.read_text(encoding="utf-8"))
    claude_payload.pop("host_usage_attestation")
    claude_artifact.write_text(json.dumps(claude_payload), encoding="utf-8")
    broken_claude = dict(evidences[1])
    broken_claude["evidence_artifact"] = {
        "path": claude_artifact.name,
        "sha256": hashlib.sha256(claude_artifact.read_bytes()).hexdigest(),
    }
    with pytest.raises(ProductAcceptanceError, match="HOST_USAGE_ATTESTATION_MISSING"):
        evaluate_release_evidence(
            [restored_codex, broken_claude],
            evidence_root=tmp_path,
        )


def test_current_claude_artifact_requires_raw_usage_attestation(tmp_path) -> None:
    del tmp_path
    with pytest.raises(ProductAcceptanceError, match="HOST_USAGE_ATTESTATION_MISSING"):
        _validate_host_usage_attestation({}, required=True)


def test_current_artifact_requires_acceptance_policy() -> None:
    with pytest.raises(ProductAcceptanceError, match="ACCEPTANCE_POLICY_MISSING"):
        _validate_declared_cost_policy(
            {}, max_claude_cost_usd=2.0, required=True
        )


def test_acceptance_policy_rejects_boolean_cost_limit() -> None:
    with pytest.raises(ProductAcceptanceError, match="ACCEPTANCE_POLICY_MISMATCH"):
        _validate_declared_cost_policy(
            {"acceptance_policy": {"max_claude_cost_usd": True}},
            max_claude_cost_usd=1.0,
            required=True,
        )


def test_candidate_archive_build_identity_is_read_from_verified_package(tmp_path) -> None:
    archive, _, _ = create_candidate_archive(tmp_path)

    identity = product_acceptance_module._read_candidate_build_info(archive)

    assert identity["version"] == "5.8.0-rc.5"
    assert identity["build_id"].startswith("5.8.0-rc.5+sha256.")
    assert identity["build_id"].endswith(identity["content_sha256"][:16])


@pytest.mark.parametrize(
    ("member_names", "error_code"),
    [
        (
            ("scripts/install_acceptance.py",),
            "CANDIDATE_PLUGIN_PROJECTION_MISMATCH",
        ),
        (
            ("plugins/auto-engineering/scripts/install_acceptance.py",),
            "CANDIDATE_PLUGIN_PROJECTION_MISMATCH",
        ),
        (
            (
                "scripts/install_acceptance.py",
                "plugins/auto-engineering/scripts/install_acceptance.py",
            ),
            "CANDIDATE_BUILD_CONTENT_MISMATCH",
        ),
    ],
    ids=[
        "scripts/install_acceptance.py-CANDIDATE_PLUGIN_PROJECTION_MISMATCH",
        "plugins/auto-engineering/scripts/install_acceptance.py-CANDIDATE_PLUGIN_PROJECTION_MISMATCH",
        "scripts/install_acceptance.py-CANDIDATE_BUILD_CONTENT_MISMATCH",
    ],
)
def test_candidate_archive_rejects_tampered_payload(
    tmp_path: Path, member_names: tuple[str, ...], error_code: str,
) -> None:
    archive, _, _ = create_candidate_archive(tmp_path)
    tampered = tmp_path / "tampered.tar.gz"
    rewrite_archive_members(archive, tampered, member_names)

    with pytest.raises(ProductAcceptanceError, match=error_code):
        product_acceptance_module._read_candidate_build_info(tampered)


def test_candidate_archive_rejects_noncanonical_duplicate_member(tmp_path: Path) -> None:
    archive, _, _ = create_candidate_archive(tmp_path)
    aliased = tmp_path / "aliased.tar.gz"
    add_archive_member_alias(
        archive,
        aliased,
        "scripts/install_acceptance.py",
        "./scripts/install_acceptance.py",
    )

    with pytest.raises(ProductAcceptanceError, match="CANDIDATE_ARCHIVE_INVALID"):
        product_acceptance_module._read_candidate_build_info(aliased)


def test_release_rejects_reused_action_context(tmp_path) -> None:
    evidence = _evidence(tmp_path)
    registry = _fixture_registry(tmp_path, "codex", evidence["build_id"])
    evidence["installation"]["source_ref"] = registry["marketplace_root"]
    evidence["installation"]["registry_evidence"] = registry
    artifact = tmp_path / "codex.json"
    payload = {
        "schema_version": "1.3",
        "installation_registry": registry,
        "host": "codex",
        "build_id": evidence["build_id"],
        "installed_build_id": evidence["build_id"],
        "plugin_discovered": True,
        "acceptance_policy": {"max_claude_cost_usd": 2.0},
        "business_evidence": _business_evidence_payload(evidence["build_id"]),
        "runtime_root": evidence["installation"]["runtime_root"],
        "event_types": ["ActionIssued", "ResultAccepted", "LoopCompleted"],
        "terminal_action": {
            "action": "done",
            "acceptance_summary": _TERMINAL_ACCEPTANCE_SUMMARY,
        },
        "trajectory": {
            "invocation_count": 1, "attempt_count": 3,
            "host_context_count": 3,
            "manual_protocol_repairs": 0,
            "unexpected_stops": 0, "traceability_complete": True,
            "final_disposition": "TERMINAL",
        },
        "action_receipts": [
            {"action_message_id": f"a-{i}", "host_context_id": "reused",
             "provider_context_id": "provider-context",
             "stage": ("architect", "developer", "critic")[i],
             "build_id": evidence["build_id"], "status": "completed", "usage": {
                 "input_tokens": 300_000,
                 "cached_input_tokens": 266_667,
                 "output_tokens": 3_333,
                 "round_trips": 1,
             }}
            for i in range(3)
        ],
    }
    payload["attempt_receipts"] = [
        {**receipt, "host_context_id": f"context-{index}"}
        for index, receipt in enumerate(payload["action_receipts"])
    ]
    payload["machine_claims"] = {
        "usage_status": "complete",
        "unexpected_stops": 0,
        "manual_protocol_repairs": 0,
        "traceability_complete": True,
    }
    payload["native_result_manifest"] = [
        {
            "action_message_id": f"a-{index}",
            "worker_id": f"worker-{index}",
            "path": f".ae-state/host-runtime/native-results/{index}.json",
            "sha256": "a" * 64,
            "bytes": 1,
        }
        for index in range(3)
    ]
    artifact.write_text(json.dumps(payload), encoding="utf-8")
    import hashlib
    digest = hashlib.sha256(artifact.read_bytes()).hexdigest()
    evidence["evidence_artifact"] = {"path": artifact.name, "sha256": digest}
    with pytest.raises(ProductAcceptanceError, match="ACTION_CONTEXT_REUSED"):
        product_acceptance_module._validate_receipts(payload, evidence)


def test_release_rejects_duplicate_host_evidence(tmp_path) -> None:
    artifact = tmp_path / "evidence.jsonl"
    artifact.write_text("evidence", encoding="utf-8")
    import hashlib
    digest = hashlib.sha256(artifact.read_bytes()).hexdigest()
    codex = {**_evidence(), "evidence_artifact": {
        "path": artifact.name, "sha256": digest,
    }}
    claude = {**codex, "host": "claude-code"}

    with pytest.raises(ProductAcceptanceError, match="BOTH_HOSTS_REQUIRED"):
        evaluate_release_evidence([codex, claude, codex], evidence_root=tmp_path)


def test_release_requires_canary_roots_with_stable_error(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    evidences = []
    for host in ("codex", "claude-code"):
        artifact = tmp_path / f"{host}.json"
        artifact.write_text('{"schema_version":"1.2"}', encoding="utf-8")
        evidences.append({
            "host": host,
            "build_id": "5.8.0-rc.5+sha256.aaaaaaaaaaaaaaaa",
            "evidence_artifact": {
                "path": artifact.name,
                "sha256": hashlib.sha256(artifact.read_bytes()).hexdigest(),
            },
        })
    monkeypatch.setattr(
        product_acceptance_module,
        "evaluate_host_evidence",
        lambda *_args, **_kwargs: {"levels": {"golden_project": "pass"}},
    )

    with pytest.raises(ProductAcceptanceError, match="CANARY_ROOTS_REQUIRED"):
        evaluate_release_evidence(
            evidences,
            evidence_root=tmp_path,
            source_roots={
                "codex": tmp_path / "codex-source",
                "claude-code": tmp_path / "claude-source",
            },
            candidate_build_info={
                "version": "5.8.0-rc.5",
                "build_id": "5.8.0-rc.5+sha256.aaaaaaaaaaaaaaaa",
                "content_sha256": "a" * 64,
            },
        )


def test_release_rejects_artifact_that_does_not_prove_its_claims(tmp_path) -> None:
    artifact = tmp_path / "evidence.json"
    artifact.write_text('{}', encoding="utf-8")
    import hashlib
    digest = hashlib.sha256(artifact.read_bytes()).hexdigest()
    base = {**_evidence(), "evidence_artifact": {
        "path": artifact.name, "sha256": digest,
    }}

    with pytest.raises(ProductAcceptanceError, match="EVIDENCE_ARTIFACT_CLAIMS_INVALID"):
        evaluate_release_evidence(
            [base, {**base, "host": "claude-code"}], evidence_root=tmp_path,
        )


@pytest.mark.parametrize("event_types", [None, [["ActionIssued"]]])
def test_host_evidence_rejects_malformed_event_type_list(event_types, tmp_path) -> None:
    import hashlib
    import json

    evidence = _evidence(tmp_path)
    evidence["installation"]["registry_evidence"] = {}
    artifact = tmp_path / "codex.json"
    artifact.write_text(json.dumps({
        "schema_version": "1.3",
        "host": "codex",
        "build_id": evidence["build_id"],
        "installed_build_id": evidence["build_id"],
        "installation_registry": {},
        "plugin_discovered": True,
        "runtime_root": evidence["installation"]["runtime_root"],
        "terminal_action": {"action": "done"},
        "event_types": event_types,
        "trajectory": {
            "final_disposition": "TERMINAL",
            "unexpected_stops": 0,
            "host_context_count": 0,
            "traceability_complete": True,
            "invocation_count": 1,
        },
        "action_receipts": [],
    }), encoding="utf-8")
    evidence["evidence_artifact"] = {
        "path": artifact.name,
        "sha256": hashlib.sha256(artifact.read_bytes()).hexdigest(),
    }

    with pytest.raises(
        ProductAcceptanceError, match="EVIDENCE_ARTIFACT_CLAIMS_INVALID",
    ):
        evaluate_host_evidence(evidence, evidence_root=tmp_path)


def test_release_rejects_terminal_without_acceptance_boundary(tmp_path) -> None:
    import hashlib

    evidence = _evidence(tmp_path)
    artifact = tmp_path / "codex.json"
    payload = {
        "schema_version": "1.1",
        "host": "codex",
        "build_id": evidence["build_id"],
        "installed_build_id": evidence["build_id"],
        "plugin_discovered": True,
        "runtime_root": evidence["installation"]["runtime_root"],
        "event_types": ["ActionIssued", "ResultAccepted", "LoopCompleted"],
        "terminal_action": {"action": "done"},
        "trajectory": {
            "invocation_count": 1, "manual_protocol_repairs": 0,
            "unexpected_stops": 0, "traceability_complete": True,
            "final_disposition": "TERMINAL",
        },
        "action_receipts": [],
    }
    artifact.write_text(json.dumps(payload), encoding="utf-8")
    evidence["evidence_artifact"] = {
        "path": artifact.name,
        "sha256": hashlib.sha256(artifact.read_bytes()).hexdigest(),
    }
    with pytest.raises(ProductAcceptanceError, match="EVIDENCE_ARTIFACT_CLAIMS_INVALID"):
        evaluate_host_evidence(evidence, evidence_root=tmp_path)


def test_release_rejects_artifact_hash_or_build_mismatch(tmp_path) -> None:
    artifact = tmp_path / "evidence.jsonl"
    artifact.write_text("evidence", encoding="utf-8")
    base = {**_evidence(), "evidence_artifact": {
        "path": artifact.name, "sha256": "0" * 64,
    }}
    with pytest.raises(ProductAcceptanceError, match="EVIDENCE_ARTIFACT_MISMATCH"):
        evaluate_release_evidence(
            [base, {**base, "host": "claude-code"}], evidence_root=tmp_path,
        )
