"""Worker artifact、失败记录和同 Action repair 的边界回归。"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest

from auto_engineering.host.native_result_capture import capture_bound_native_result
from auto_engineering.host.outcome_repair import (
    assembly_rejection_can_extend_outcomes,
    merge_authoritative_outcomes,
)
from auto_engineering.host.path_contract import (
    worker_native_result_path,
    worker_outcome_path,
)
from auto_engineering.host.spawn_contract import SpawnContractError, SpawnPlan
from auto_engineering.host.worker_artifact_inspector import (
    classify_private_worker_artifacts,
    inspect_private_worker_artifacts,
)
from auto_engineering.host.worker_artifact_repair import (
    bound_native_business_is_valid,
    quarantine_private_artifact,
)
from auto_engineering.host.worker_evidence import (
    HostEvidenceValidationError,
    NativeWorkerOutcome,
)
from auto_engineering.host.worker_evidence_contracts import (
    WorkerOutcomeCollectionError,
)
from auto_engineering.host.worker_failure_recovery import (
    read_recorded_failure_outcomes,
)


def _action(tmp_path: Path) -> dict[str, object]:
    from tests.test_host_execution_assembler import _action as build_action

    return build_action(tmp_path)


def _outcome(worker_id: str = "critic-0", status: str = "completed") -> NativeWorkerOutcome:
    return NativeWorkerOutcome(
        worker_id=worker_id,
        native_worker_handle="native-1",
        status=status,
        payload={"verdict": "APPROVE"},
        summary="测试结果",
        actual_model="deterministic-test",
    )


def test_outcome_repair_preserves_authoritative_fact_and_rejects_invalid_input() -> None:
    current = [_outcome()]
    merged = merge_authoritative_outcomes([_outcome().to_dict()], current)
    assert merged["critic-0"].native_worker_handle == "native-1"
    with pytest.raises(HostEvidenceValidationError, match="OUTCOME_JOURNAL_OUTCOMES_INVALID"):
        merge_authoritative_outcomes([{"worker_id": "critic-0"}], current)


def test_assembly_rejection_can_extend_outcomes_only_for_matching_authority() -> None:
    outcome = _outcome()
    assert assembly_rejection_can_extend_outcomes(
        {"status": "assembly_rejected", "outcomes": [outcome.to_dict()]},
        [outcome],
    ) is True
    assert assembly_rejection_can_extend_outcomes(
        {"status": "prepared", "outcomes": [outcome.to_dict()]}, [outcome]
    ) is False
    assert assembly_rejection_can_extend_outcomes(
        {"status": "assembly_rejected", "outcomes": [{"worker_id": "critic-0"}]},
        [outcome],
    ) is False
    assert assembly_rejection_can_extend_outcomes(
        {"status": "assembly_rejected", "outcomes": [outcome.to_dict(), "bad"]},
        [outcome],
    ) is False


def test_bound_native_business_and_quarantine_are_root_bound_and_idempotent(tmp_path: Path) -> None:
    action = _action(tmp_path)
    invocation = SpawnPlan.from_action(action).invocations[0]
    native_ref = ".ae-state/host-runtime/native-results/native.json"
    native_path = tmp_path / native_ref
    native_path.parent.mkdir(parents=True, exist_ok=True)
    native_path.write_text(json.dumps({"verdict": "APPROVE"}), encoding="utf-8")
    template = {"native_result_path": native_ref}
    assert bound_native_business_is_valid(
        project_root=tmp_path, invocation=invocation, template=template
    ) is True
    assert bound_native_business_is_valid(
        project_root=tmp_path, invocation=invocation,
        template={"native_result_path": "../escape.json"},
    ) is False
    native_path.write_text("not-json", encoding="utf-8")
    assert bound_native_business_is_valid(
        project_root=tmp_path, invocation=invocation, template=template
    ) is False

    action_view = {"message_id": "action/artifact"}
    quarantine_private_artifact(
        project_root=tmp_path,
        action=action_view,
        worker_id="critic/0",
        outcome_ref="private.json",
        raw_bytes=b"broken",
        violations=["summary_missing"],
        execution_generation=2,
        fencing_token="a" * 64,
    )
    quarantine_root = tmp_path / ".ae-state/host-runtime/worker-outcome-quarantine"
    files = list(quarantine_root.glob("*.json"))
    assert len(files) == 1
    assert json.loads(files[0].read_text(encoding="utf-8"))["worker_id"] == "critic/0"
    with pytest.raises(HostEvidenceValidationError, match="QUARANTINE_BINDING_INVALID"):
        quarantine_private_artifact(
            project_root=tmp_path,
            action={},
            worker_id="critic-0",
            outcome_ref="private.json",
            raw_bytes=b"broken",
        violations=[],
        execution_generation=None,
        fencing_token=None,
    )


def test_duplicate_native_json_keys_cannot_authorize_private_artifact_repair(
    tmp_path: Path,
) -> None:
    action = _action(tmp_path)
    invocation = SpawnPlan.from_action(action).invocations[0]
    native_ref = ".ae-state/host-runtime/native-results/native.json"
    native_path = tmp_path / native_ref
    native_path.parent.mkdir(parents=True, exist_ok=True)
    original_bytes = b'{"plan":"first","plan":"second"}'
    native_path.write_bytes(original_bytes)

    assert bound_native_business_is_valid(
        project_root=tmp_path,
        invocation=invocation,
        template={"native_result_path": native_ref},
    ) is False
    assert native_path.read_bytes() == original_bytes


def test_classifier_exposes_native_result_rejection_reason(
    tmp_path: Path,
) -> None:
    action = _action(tmp_path)
    invocation = SpawnPlan.from_action(action).invocations[0]
    template = action["host_execution"]["workers"][0]
    private_path = tmp_path / invocation.outcome_path
    private_path.parent.mkdir(parents=True, exist_ok=True)
    private_path.write_text(json.dumps({"status": "completed"}), encoding="utf-8")
    native_ref = ".ae-state/host-runtime/native-results/native.json"
    template["native_result_path"] = native_ref

    classification = classify_private_worker_artifacts(
        project_root=tmp_path, action=action
    )
    assert getattr(classification, "native_result_rejection", None) == (
        "WORKER_NATIVE_RESULT_MISSING"
    )

    native_path = tmp_path / native_ref
    native_path.parent.mkdir(parents=True, exist_ok=True)
    native_path.write_bytes(b"not-json")
    classification = classify_private_worker_artifacts(
        project_root=tmp_path, action=action
    )
    assert getattr(classification, "native_result_rejection", None) == (
        "WORKER_NATIVE_RESULT_INVALID_JSON"
    )

    action["execution_generation"] = 1
    action["fencing_token"] = "f" * 64
    template["execution_generation"] = 1
    template["fencing_token"] = "e" * 64
    template["native_result_path"] = worker_native_result_path(
        action["message_id"], invocation.worker_id, 1
    )
    template["outcome_path"] = worker_outcome_path(
        action["message_id"], invocation.worker_id, 1
    )
    action["spawn"]["invocations"][0]["outcome_path"] = template["outcome_path"]
    bound_private_path = tmp_path / template["outcome_path"]
    bound_private_path.parent.mkdir(parents=True, exist_ok=True)
    bound_private_path.write_text(
        json.dumps({"status": "completed"}), encoding="utf-8"
    )
    canonical_native_ref = template["native_result_path"]
    template["native_result_path"] = ".ae-state/host-runtime/native-results/wrong.json"
    classification = classify_private_worker_artifacts(
        project_root=tmp_path, action=action
    )
    assert getattr(classification, "native_result_rejection", None) == (
        "WORKER_NATIVE_RESULT_BINDING_INVALID"
    )
    template["native_result_path"] = canonical_native_ref
    bound_native_path = tmp_path / template["native_result_path"]
    bound_native_path.parent.mkdir(parents=True, exist_ok=True)
    bound_native_path.write_text(json.dumps({"verdict": "APPROVE"}), encoding="utf-8")
    classification = classify_private_worker_artifacts(
        project_root=tmp_path, action=action
    )
    assert getattr(classification, "native_result_rejection", None) == (
        "WORKER_NATIVE_RESULT_CONTENT_MISMATCH"
    )

    action["execution_generation"] = 2
    template["execution_generation"] = 2
    template["native_result_path"] = worker_native_result_path(
        action["message_id"], invocation.worker_id, 2
    )
    template["outcome_path"] = worker_outcome_path(
        action["message_id"], invocation.worker_id, 2
    )
    action["spawn"]["invocations"][0]["outcome_path"] = template["outcome_path"]
    bound_private_path = tmp_path / template["outcome_path"]
    bound_private_path.parent.mkdir(parents=True, exist_ok=True)
    bound_private_path.write_text(
        json.dumps({"status": "completed"}), encoding="utf-8"
    )
    canonical_native_ref = template["native_result_path"]
    host_envelope = b'{"native_worker_handle":"fake-handle"}'
    capture_bound_native_result(
        tmp_path,
        action_message_id=action["message_id"],
        worker_id=invocation.worker_id,
        execution_generation=2,
        fencing_token=template["fencing_token"],
        native_result_ref=canonical_native_ref,
        raw_envelope=host_envelope,
    )
    classification = classify_private_worker_artifacts(
        project_root=tmp_path, action=action
    )
    assert getattr(classification, "native_result_rejection", None) == (
        "WORKER_NATIVE_RESULT_HOST_FIELDS"
    )


def test_quarantine_rejects_existing_conflicting_evidence_without_moving_source(
    tmp_path: Path,
) -> None:
    action = {"message_id": "action/artifact"}
    source = tmp_path / "private.json"
    source.write_bytes(b"broken")
    kwargs = {
        "project_root": tmp_path,
        "action": action,
        "worker_id": "critic-0",
        "outcome_ref": "private.json",
        "raw_bytes": b"broken",
        "violations": ["summary_missing"],
        "execution_generation": 2,
        "fencing_token": "a" * 64,
    }
    quarantine_private_artifact(**kwargs)
    archived = next(
        (tmp_path / ".ae-state/host-runtime/worker-outcome-quarantine").glob(
            "*.artifact"
        )
    )
    archived.write_bytes(b"conflicting-evidence")

    with pytest.raises(HostEvidenceValidationError, match="QUARANTINE_CONFLICT"):
        quarantine_private_artifact(**kwargs, source_path=source)

    assert archived.read_bytes() == b"conflicting-evidence"
    assert source.read_bytes() == b"broken"


def test_quarantine_reuses_identical_evidence_and_rejects_symlink(
    tmp_path: Path,
) -> None:
    source = tmp_path / "private.json"
    source.write_bytes(b"broken")
    kwargs = {
        "project_root": tmp_path,
        "action": {"message_id": "action/artifact"},
        "worker_id": "critic-0",
        "outcome_ref": "private.json",
        "raw_bytes": b"broken",
        "violations": ["summary_missing"],
        "execution_generation": 2,
        "fencing_token": "a" * 64,
    }
    quarantine_private_artifact(**kwargs)
    archived = next(
        (tmp_path / ".ae-state/host-runtime/worker-outcome-quarantine").glob(
            "*.artifact"
        )
    )
    quarantine_private_artifact(**kwargs, source_path=source)
    assert archived.read_bytes() == b"broken"

    archived.unlink()
    target = tmp_path / "other-evidence"
    target.write_bytes(b"keep")
    archived.symlink_to(target)
    with pytest.raises(HostEvidenceValidationError, match="QUARANTINE_CONFLICT"):
        quarantine_private_artifact(**kwargs)
    assert target.read_bytes() == b"keep"


def test_quarantine_rejects_conflicting_index_without_replacing_it(
    tmp_path: Path,
) -> None:
    source = tmp_path / "private.json"
    source.write_bytes(b"broken")
    kwargs = {
        "project_root": tmp_path,
        "action": {"message_id": "action/artifact"},
        "worker_id": "critic-0",
        "outcome_ref": "private.json",
        "raw_bytes": b"broken",
        "violations": ["summary_missing"],
        "execution_generation": 2,
        "fencing_token": "a" * 64,
    }
    quarantine_private_artifact(**kwargs)
    index = next(
        (tmp_path / ".ae-state/host-runtime/worker-outcome-quarantine").glob(
            "*.json"
        )
    )
    original = index.read_bytes()
    quarantine_private_artifact(**kwargs, source_path=source)
    assert index.read_bytes() == original

    index.write_bytes(b"conflicting-index")
    with pytest.raises(HostEvidenceValidationError, match="QUARANTINE_CONFLICT"):
        quarantine_private_artifact(**kwargs, source_path=source)
    assert index.read_bytes() == b"conflicting-index"
    assert source.read_bytes() == b"broken"

    index.unlink()
    target = tmp_path / "other-index"
    target.write_bytes(b"keep")
    index.symlink_to(target)
    with pytest.raises(HostEvidenceValidationError, match="QUARANTINE_CONFLICT"):
        quarantine_private_artifact(**kwargs, source_path=source)
    assert target.read_bytes() == b"keep"
    assert source.read_bytes() == b"broken"


def test_quarantine_rejects_state_directory_symlink_escape(tmp_path: Path) -> None:
    project_root = tmp_path / "project"
    project_root.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    (project_root / ".ae-state").symlink_to(outside, target_is_directory=True)

    with pytest.raises(HostEvidenceValidationError, match="QUARANTINE_PATH_OUTSIDE_ROOT"):
        quarantine_private_artifact(
            project_root=project_root,
            action={"message_id": "action/artifact"},
            worker_id="critic-0",
            outcome_ref="private.json",
            raw_bytes=b"broken",
            violations=["summary_missing"],
            execution_generation=2,
            fencing_token="a" * 64,
        )

    assert list(outside.iterdir()) == []


def test_quarantine_rejects_internal_state_directory_symlink(
    tmp_path: Path,
) -> None:
    project_root = tmp_path / "project"
    project_root.mkdir()
    owned = project_root / "user-owned"
    owned.mkdir()
    sentinel = owned / "keep.txt"
    sentinel.write_bytes(b"untouched")
    source = project_root / "private.json"
    source.write_bytes(b"broken")
    (project_root / ".ae-state").symlink_to(owned, target_is_directory=True)

    with pytest.raises(
        HostEvidenceValidationError,
        match="WORKER_ARTIFACT_QUARANTINE_PATH_SYMLINK",
    ):
        quarantine_private_artifact(
            project_root=project_root,
            action={"message_id": "action/artifact"},
            worker_id="critic-0",
            outcome_ref="private.json",
            raw_bytes=b"broken",
            violations=["summary_missing"],
            execution_generation=2,
            fencing_token="a" * 64,
            source_path=source,
        )

    assert source.read_bytes() == b"broken"
    assert sentinel.read_bytes() == b"untouched"
    assert list(owned.iterdir()) == [sentinel]


def test_failure_recovery_requires_current_action_and_all_workers_to_fail(tmp_path: Path) -> None:
    action = _action(tmp_path)
    assert read_recorded_failure_outcomes(tmp_path, {}) is None
    outcomes_path = tmp_path / action["spawn"]["invocations"][0]["outcome_path"]  # type: ignore[index]
    outcomes_path.parent.mkdir(parents=True, exist_ok=True)
    outcomes_path.write_text("not-json", encoding="utf-8")
    action["host_execution"]["work_files"] = {"outcomes": str(outcomes_path)}  # type: ignore[index]
    assert read_recorded_failure_outcomes(tmp_path, action) is None

    action["host_execution"]["work_files"]["outcomes"] = "../outside.json"  # type: ignore[index]
    assert read_recorded_failure_outcomes(tmp_path, action) is None
    action["host_execution"]["work_files"]["outcomes"] = str(outcomes_path)  # type: ignore[index]
    outcomes_path.write_text(json.dumps({"outcomes": [{"worker_id": "critic-0"}]}), encoding="utf-8")
    assert read_recorded_failure_outcomes(tmp_path, action) is None
    outcomes_path.write_text(
        json.dumps({"outcomes": [_outcome(status="failed").to_dict()]}),
        encoding="utf-8",
    )
    recorded = read_recorded_failure_outcomes(tmp_path, action)
    assert recorded is not None and recorded[0].status == "failed"
    outcomes_path.write_text(
        json.dumps({"outcomes": [_outcome(status="completed").to_dict()]}),
        encoding="utf-8",
    )
    assert read_recorded_failure_outcomes(tmp_path, action) is None
    action["spawn"] = {}  # type: ignore[index]
    assert read_recorded_failure_outcomes(tmp_path, action) is None


def test_classifier_fail_closes_malformed_private_artifact_without_native_result(
    tmp_path: Path,
) -> None:
    action = _action(tmp_path)
    action["host_execution"]["workers"][0]["native_result_path"] = (
        ".ae-state/host-runtime/native-results/critic-0.json"
    )  # type: ignore[index]
    invocation = action["spawn"]["invocations"][0]  # type: ignore[index]
    private = tmp_path / invocation["outcome_path"]
    private.parent.mkdir(parents=True, exist_ok=True)
    private.write_text(json.dumps({"status": "completed"}), encoding="utf-8")

    classification = classify_private_worker_artifacts(
        project_root=tmp_path,
        action=action,
    )

    assert classification.code == "HOST_PROTOCOL_FAILURE"
    assert classification.worker_id == "critic-0"
    assert classification.detail == "private_artifact_invalid"
    assert classification.missing_fields == ("payload", "summary", "worker_id")
    assert len(classification.artifact_refs) == 2
    assert classification.artifact_refs[0][0] == "private_worker_artifact"
    assert classification.artifact_refs[0][2] is not None
    assert classification.artifact_refs[1][0] == "bound_native_result"
    assert classification.artifact_refs[1][2] is None


def test_classifier_reports_hashes_when_private_artifact_is_unreadable(
    tmp_path: Path,
) -> None:
    action = _action(tmp_path)
    action["host_execution"]["workers"][0]["native_result_path"] = (
        ".ae-state/host-runtime/native-results/critic-0.json"
    )  # type: ignore[index]
    invocation = action["spawn"]["invocations"][0]  # type: ignore[index]
    private = tmp_path / invocation["outcome_path"]
    private.parent.mkdir(parents=True, exist_ok=True)
    private.write_bytes(b"not-json")

    classification = classify_private_worker_artifacts(
        project_root=tmp_path,
        action=action,
    )

    assert classification.code == "HOST_PROTOCOL_FAILURE"
    assert classification.detail == "JSONDecodeError"
    assert classification.missing_fields == ()
    assert classification.artifact_refs[0] == (
        "private_worker_artifact",
        invocation["outcome_path"],
        hashlib.sha256(b"not-json").hexdigest()[:16],
    )
    assert classification.artifact_refs[1] == (
        "bound_native_result",
        ".ae-state/host-runtime/native-results/critic-0.json",
        None,
    )


def test_collector_rejects_missing_drift_and_unreported_worker_artifacts(tmp_path: Path) -> None:
    action = _action(tmp_path)
    worker = action["spawn"]["invocations"][0]  # type: ignore[index]
    with pytest.raises(WorkerOutcomeCollectionError, match="HOST_WORKER_OUTPUT_MISSING"):
        inspect_private_worker_artifacts(project_root=tmp_path, action=action)
    action["host_execution"]["workers"][0]["outcome_path"] = "wrong.json"  # type: ignore[index]
    with pytest.raises(WorkerOutcomeCollectionError, match="outcome_path_drift"):
        inspect_private_worker_artifacts(project_root=tmp_path, action=action)
    action["host_execution"]["workers"][0]["outcome_path"] = worker["outcome_path"]  # type: ignore[index]
    private = tmp_path / worker["outcome_path"]
    private.parent.mkdir(parents=True, exist_ok=True)
    private.write_text(json.dumps({"worker_id": "critic-0", "status": "completed", "payload": {}}), encoding="utf-8")
    with pytest.raises(
        WorkerOutcomeCollectionError,
        match="HOST_WORKER_ATTESTATION_MISSING:critic-0:private_business_artifact_only",
    ):
        inspect_private_worker_artifacts(project_root=tmp_path, action=action)


def test_classifier_uses_same_private_normalization_for_bare_expected_payload(
    tmp_path: Path,
) -> None:
    action = _action(tmp_path)
    action["expected_format"] = {
        "verdict": "string",
        "findings": "array",
    }
    worker = action["spawn"]["invocations"][0]  # type: ignore[index]
    private = tmp_path / worker["outcome_path"]
    private.parent.mkdir(parents=True, exist_ok=True)
    private.write_text(
        json.dumps({"verdict": "APPROVE", "findings": []}),
        encoding="utf-8",
    )

    classification = classify_private_worker_artifacts(
        project_root=tmp_path,
        action=action,
    )

    assert classification.code == "HOST_WORKER_ATTESTATION_MISSING"
    assert classification.detail == "private_business_artifact_only"


def test_collector_rejects_outside_path_and_invalid_spawn_contract(tmp_path: Path) -> None:
    action = _action(tmp_path)
    action["spawn"]["invocations"][0]["outcome_path"] = "../outside.json"  # type: ignore[index]
    with pytest.raises(WorkerOutcomeCollectionError, match="HOST_PROTOCOL_FAILURE"):
        inspect_private_worker_artifacts(project_root=tmp_path, action=action)
    with pytest.raises(WorkerOutcomeCollectionError, match="HOST_PROTOCOL_FAILURE"):
        inspect_private_worker_artifacts(project_root=tmp_path, action={"spawn": {}})
    with pytest.raises(SpawnContractError):
        SpawnPlan.for_recording({"host_execution": {"recovery": {"record_plan": {}}}})


@pytest.mark.parametrize(
    "raw",
    [
        [],
        {
            "worker_id": "other",
            "native_worker_handle": "native",
            "status": "completed",
            "payload": {},
            "summary": "bad",
            "actual_model": "test",
        },
        {
            "worker_id": "critic-0",
            "native_worker_handle": "unreported:x",
            "status": "completed",
            "payload": {},
            "summary": "bad",
            "actual_model": "test",
        },
    ],
)
def test_collector_rejects_noncanonical_private_artifacts(
    tmp_path: Path, raw: object
) -> None:
    action = _action(tmp_path)
    worker = action["spawn"]["invocations"][0]  # type: ignore[index]
    private = tmp_path / worker["outcome_path"]
    private.parent.mkdir(parents=True, exist_ok=True)
    private.write_text(json.dumps(raw), encoding="utf-8")
    with pytest.raises(
        WorkerOutcomeCollectionError,
        match="HOST_PROTOCOL_FAILURE:critic-0:private_artifact_invalid",
    ):
        inspect_private_worker_artifacts(project_root=tmp_path, action=action)


def test_inspector_rejects_template_drift_and_unreadable_private_artifact(
    tmp_path: Path,
) -> None:
    action = _action(tmp_path)
    action["host_execution"]["workers"][0].pop("outcome_path")  # type: ignore[index]
    with pytest.raises(WorkerOutcomeCollectionError, match="outcome_path_missing"):
        inspect_private_worker_artifacts(project_root=tmp_path, action=action)
    action = _action(tmp_path / "nested")
    worker = action["spawn"]["invocations"][0]  # type: ignore[index]
    action["host_execution"]["workers"][0]["native_result_path"] = (  # type: ignore[index]
        ".ae-state/host-runtime/native-results/native.json"
    )
    native_path = tmp_path / "nested/.ae-state/host-runtime/native-results/native.json"
    native_path.parent.mkdir(parents=True, exist_ok=True)
    native_path.write_text(json.dumps({"verdict": "APPROVE"}), encoding="utf-8")
    private = tmp_path / "nested" / worker["outcome_path"]
    private.parent.mkdir(parents=True, exist_ok=True)
    private.write_text("not-json", encoding="utf-8")
    with pytest.raises(
        WorkerOutcomeCollectionError,
        match="private_artifact_unreadable_native_result_available",
    ):
        inspect_private_worker_artifacts(project_root=tmp_path / "nested", action=action)
    native_path.unlink()
    with pytest.raises(
        WorkerOutcomeCollectionError,
        match="HOST_PROTOCOL_FAILURE:critic-0:JSONDecodeError",
    ):
        inspect_private_worker_artifacts(project_root=tmp_path / "nested", action=action)


def test_inspector_rejects_outcome_path_symlink_before_resolving(tmp_path: Path) -> None:
    action = _action(tmp_path)
    worker = action["spawn"]["invocations"][0]  # type: ignore[index]
    private = tmp_path / worker["outcome_path"]
    private.parent.mkdir(parents=True, exist_ok=True)
    outside = tmp_path.parent / "private-worker-outside.json"
    outside.write_text("{}", encoding="utf-8")
    private.symlink_to(outside)
    with pytest.raises(WorkerOutcomeCollectionError, match="outcome_path_symlink"):
        inspect_private_worker_artifacts(project_root=tmp_path, action=action)
