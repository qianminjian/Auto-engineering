"""宿主候选 Result 与 Core 接受事实的事务边界。"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest

from auto_engineering.host.outcome_journal import (
    OutcomeJournal,
    OutcomeJournalTransitionError,
)
from auto_engineering.host.outcome_recovery import OutcomeRecoveryService
from auto_engineering.host.worker_evidence import HostEvidenceValidationError


def _result(action_id: str, *, suffix: str = "1") -> dict[str, object]:
    return {
        "message_type": "result",
        "message_id": f"result-{suffix}",
        "causation_id": action_id,
    }


def test_candidate_is_not_accepted_until_core_confirms(tmp_path: Path) -> None:
    journal = OutcomeJournal(tmp_path)

    journal.prepare("action-1", _result("action-1"), fingerprint="fp-1")

    record = journal.load("action-1")
    assert record is not None
    assert record["status"] == "prepared"
    assert "accepted_result_message_id" not in record


def test_protocol_failure_is_marked_exhausted_only_after_matching_core_error(
    tmp_path: Path,
) -> None:
    journal = OutcomeJournal(tmp_path)
    result = {
        **_result("action-1"), "thread_id": "thread-1", "spawned": False,
        "spawn_error_code": "HOST_PROTOCOL_FAILURE",
    }
    path = journal.path_for("action-1")
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps({
        "schema_version": "1.0", "status": "protocol_failed",
        "failure_kind": "protocol", "action_message_id": "action-1",
        "result": result,
    }), encoding="utf-8")

    assert journal.complete_from_core(
        {**result, "message_id": "other"},
        {"action": "error", "error_code": "HOST_PROTOCOL_RETRY_EXHAUSTED"},
    ) is False
    assert "core_error_code" not in (journal.load("action-1") or {})

    assert journal.complete_from_core(
        result, {"action": "error", "error_code": "HOST_PROTOCOL_RETRY_EXHAUSTED"},
    ) is False
    record = journal.load("action-1")
    assert record is not None
    assert record["status"] == "protocol_failed"
    assert record["core_error_code"] == "HOST_PROTOCOL_RETRY_EXHAUSTED"


def test_malformed_protocol_failure_marker_cannot_authorize_stop(
    tmp_path: Path,
) -> None:
    journal = OutcomeJournal(tmp_path)
    result = {
        **_result("action-1"), "thread_id": "thread-1", "spawned": False,
        "spawn_error_code": "HOST_PROTOCOL_FAILURE",
    }
    path = journal.path_for("action-1")
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps({
        "schema_version": "1.0", "status": "protocol_failed",
        "failure_kind": "protocol", "action_message_id": "action-1",
        "core_error_code": [], "result": result,
    }), encoding="utf-8")

    assert journal.complete_from_core(
        result, {"action": "error", "error_code": "HOST_PROTOCOL_RETRY_EXHAUSTED"},
    ) is False
    assert (journal.load("action-1") or {}).get("core_error_code") == []


def test_core_cannot_accept_same_result_id_with_different_payload(
    tmp_path: Path,
) -> None:
    journal = OutcomeJournal(tmp_path)
    prepared = _result("action-1")
    journal.prepare("action-1", prepared, fingerprint="fp-1")

    with pytest.raises(
        OutcomeJournalTransitionError,
        match="OUTCOME_RESULT_PAYLOAD_MISMATCH",
    ):
        journal.complete_from_core(
            {**prepared, "causation_id": "action-1", "verdict": "PASS"},
            {"action": "done"},
        )

    record = journal.load("action-1")
    assert record is not None
    assert record["status"] == "prepared"


@pytest.mark.parametrize(
    ("prepared_value", "submitted_value"),
    [(True, 1), (1, 1.0)],
)
def test_core_candidate_binding_preserves_json_value_types(
    tmp_path: Path,
    prepared_value: object,
    submitted_value: object,
) -> None:
    journal = OutcomeJournal(tmp_path)
    prepared = {**_result("action-1"), "flag": prepared_value}
    submitted = {**prepared, "flag": submitted_value}
    journal.prepare("action-1", prepared, fingerprint="fp-1")

    with pytest.raises(
        OutcomeJournalTransitionError,
        match="OUTCOME_RESULT_PAYLOAD_MISMATCH",
    ):
        journal.complete_from_core(submitted, {"action": "done"})


def test_corrupt_outcome_journal_raises_stable_error_with_decode_cause(
    tmp_path: Path,
) -> None:
    journal = OutcomeJournal(tmp_path)
    path = journal.path_for("action-corrupt")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("{", encoding="utf-8")

    with pytest.raises(
        OutcomeJournalTransitionError, match="OUTCOME_JOURNAL_INVALID"
    ) as error:
        journal.load("action-corrupt")

    assert isinstance(error.value.__cause__, json.JSONDecodeError)


def test_unreadable_outcome_journal_raises_stable_error_with_io_cause(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    journal = OutcomeJournal(tmp_path)
    target = journal.path_for("action-unreadable")
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text("{}", encoding="utf-8")
    original_read_text = Path.read_text

    def fail_target(path: Path, *args: object, **kwargs: object) -> str:
        if path == target:
            raise PermissionError("unreadable journal")
        return original_read_text(path, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", fail_target)

    with pytest.raises(
        OutcomeJournalTransitionError, match="OUTCOME_JOURNAL_INVALID"
    ) as error:
        journal.load("action-unreadable")

    assert isinstance(error.value.__cause__, PermissionError)


def test_outcome_journal_rejects_directory_symlink_outside_project(
    tmp_path: Path,
) -> None:
    project = tmp_path / "project"
    project.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    journal_dir = project / ".ae-state/host-runtime/outcomes"
    journal_dir.parent.mkdir(parents=True)
    try:
        journal_dir.symlink_to(outside, target_is_directory=True)
    except OSError as exc:
        pytest.skip(f"目录符号链接不可用：{exc}")

    with pytest.raises(OutcomeJournalTransitionError, match="ACTION_IDENTITY_INVALID"):
        OutcomeJournal(project).path_for("action-1")


def test_core_rejection_preserves_repairable_active_action(tmp_path: Path) -> None:
    journal = OutcomeJournal(tmp_path)
    journal.prepare("action-1", _result("action-1"), fingerprint="fp-1")

    journal.reject(
        "action-1",
        error_code="RESULT_FIELD_MISSING",
        violations=["scan_coverage"],
    )

    rejected = journal.load("action-1")
    assert rejected is not None
    assert rejected["status"] == "rejected"
    assert rejected["repairable"] is True
    assert rejected["action_message_id"] == "action-1"
    assert rejected["rejection"]["error_code"] == "RESULT_FIELD_MISSING"

    journal.prepare("action-1", _result("action-1", suffix="2"), fingerprint="fp-2")
    repaired = journal.load("action-1")
    assert repaired is not None
    assert repaired["status"] == "prepared"
    assert repaired["attempt"] == 2
    assert len(repaired["rejection_history"]) == 1


def test_core_rejection_retains_safe_architect_topology_diagnostic(
    tmp_path: Path,
) -> None:
    journal = OutcomeJournal(tmp_path)
    journal.prepare("action-1", _result("action-1"), fingerprint="fp-1")

    journal.complete_from_core(
        {**_result("action-1"), "causation_id": "action-1"},
        {
            "action": "error",
            "error_code": "ARCHITECT_PLAN_INVALID",
            "message": (
                "Architect 计划无法初始化执行树: "
                "ARCHITECT_TEST_IMPLEMENTATION_ORDER_INVALID: 普通测试任务 "
                "B1-T1 引用了未来 batch 的实现 B2-T1"
            ),
            "violations": [],
        },
    )

    rejected = journal.load("action-1")
    assert rejected is not None
    assert rejected["rejection"]["violations"] == [
        "ARCHITECT_TEST_IMPLEMENTATION_ORDER_INVALID:test=B1-T1,implementation=B2-T1"
    ]


def test_core_rejection_retains_exact_ids_for_reversed_tdd_dependency(
    tmp_path: Path,
) -> None:
    journal = OutcomeJournal(tmp_path)
    journal.prepare("action-1", _result("action-1"), fingerprint="fp-1")

    journal.complete_from_core(
        {**_result("action-1"), "causation_id": "action-1"},
        {
            "action": "error",
            "error_code": "ARCHITECT_PLAN_INVALID",
            "message": (
                "Architect 计划无法初始化执行树: "
                "ARCHITECT_TEST_IMPLEMENTATION_ORDER_INVALID: 测试任务 "
                "B2-T2 不得依赖实现任务 B2-T1"
            ),
            "violations": [],
        },
    )

    rejected = journal.load("action-1")
    assert rejected is not None
    assert rejected["rejection"]["violations"] == [
        "ARCHITECT_TEST_IMPLEMENTATION_ORDER_INVALID:test=B2-T2,implementation=B2-T1"
    ]


def test_core_rejection_retains_missing_tdd_test_task_ids(
    tmp_path: Path,
) -> None:
    journal = OutcomeJournal(tmp_path)
    journal.prepare("action-1", _result("action-1"), fingerprint="fp-1")

    journal.complete_from_core(
        {**_result("action-1"), "causation_id": "action-1"},
        {
            "action": "error",
            "error_code": "ARCHITECT_PLAN_INVALID",
            "message": (
                "Architect 计划无法初始化执行树: "
                "ARCHITECT_TEST_IMPLEMENTATION_ORDER_INVALID: 同模块测试任务均须"
                "通过 depends_on 引用，缺失的测试任务 id：B2-T3"
            ),
            "violations": [],
        },
    )

    rejected = journal.load("action-1")
    assert rejected is not None
    assert rejected["rejection"]["violations"] == [
        "ARCHITECT_TEST_IMPLEMENTATION_ORDER_INVALID:missing_tests=B2-T3"
    ]


def test_core_rejection_retains_only_numeric_assurance_count_diagnostic(
    tmp_path: Path,
) -> None:
    journal = OutcomeJournal(tmp_path)
    journal.prepare("action-1", _result("action-1"), fingerprint="fp-1")

    journal.complete_from_core(
        {**_result("action-1"), "causation_id": "action-1"},
        {
            "action": "error",
            "error_code": "ASSURANCE_AUDIT_FILE_COUNT_MISMATCH",
            "message": "审计文件数量不符：expected=5, reported=4。",
            "violations": [],
        },
    )

    rejected = journal.load("action-1")
    assert rejected is not None
    assert rejected["rejection"]["violations"] == [
        "ASSURANCE_AUDIT_FILE_COUNT_MISMATCH:expected=5,reported=4"
    ]


def test_core_repair_transaction_becomes_bounded_after_three_attempts(
    tmp_path: Path,
) -> None:
    """Core 连续拒绝同一 Action 时不能形成无限 Coordinator 修复循环。"""
    journal = OutcomeJournal(tmp_path)

    for attempt in range(1, 4):
        journal.prepare(
            "action-1",
            _result("action-1", suffix=str(attempt)),
            fingerprint=f"fp-{attempt}",
        )
        journal.reject(
            "action-1",
            error_code="ARCHITECT_PLAN_INVALID",
            violations=["OBLIGATION_UPDATE_REQUIRED:GAP-1"],
        )
        record = journal.load("action-1")
        assert record is not None
        assert record["attempt"] == attempt
        assert record["repairable"] is (attempt < 3)

    with pytest.raises(OutcomeJournalTransitionError, match="REPAIR_EXHAUSTED"):
        journal.prepare(
            "action-1",
            _result("action-1", suffix="4"),
            fingerprint="fp-4",
        )


@pytest.mark.parametrize(
    ("fingerprint", "expected_error"),
    [
        (None, "OUTCOME_JOURNAL_OUTCOMES_FINGERPRINT_MISSING"),
        ([], "OUTCOME_JOURNAL_OUTCOMES_FINGERPRINT_INVALID"),
        ("omit-schema", "OUTCOME_JOURNAL_OUTCOMES_FINGERPRINT_MISSING"),
    ],
)
def test_schema_1_1_outcome_journal_requires_valid_outcomes_fingerprint(
    fingerprint: object,
    expected_error: str,
) -> None:
    journal: dict[str, object] = {
        "action_message_id": "action-1",
        "outcomes": [{"worker_id": "worker-1", "status": "completed"}],
    }
    if fingerprint != "omit-schema":
        journal["schema_version"] = "1.1"
    if fingerprint is not None and fingerprint != "omit-schema":
        journal["outcomes_fingerprint"] = fingerprint

    with pytest.raises(HostEvidenceValidationError, match=expected_error):
        OutcomeRecoveryService.authoritative_outcomes(
            journal=journal,
            action_message_id="action-1",
            required=True,
        )


def test_schema_1_0_outcome_journal_keeps_legacy_fingerprint_compatibility() -> None:
    outcomes = [{"worker_id": "worker-1", "status": "completed"}]
    assert OutcomeRecoveryService.authoritative_outcomes(
        journal={
            "schema_version": "1.0",
            "action_message_id": "action-1",
            "outcomes": outcomes,
        },
        action_message_id="action-1",
        required=True,
    ) == outcomes


def test_assembly_rejection_starts_repair_transaction_before_result_exists(
    tmp_path: Path,
) -> None:
    journal = OutcomeJournal(tmp_path)

    rejected = journal.reject_assembly(
        "action-1",
        coordinator_payload={"section_findings": [{"section_ref": "1"}]},
        error_code="HOST_EVIDENCE_INVALID",
        violations=["SECTION_FINDING_UNKNOWN:1"],
    )

    assert rejected["status"] == "assembly_rejected"
    assert rejected["repairable"] is True
    assert rejected["semantic_payload"]["section_findings"][0]["section_ref"] == "1"

    journal.prepare("action-1", _result("action-1"), fingerprint="fp-2")
    repaired = journal.load("action-1")
    assert repaired is not None
    assert repaired["attempt"] == 2
    assert repaired["rejection_history"][0]["error_code"] == (
        "HOST_EVIDENCE_INVALID"
    )


def test_assembly_rejection_preserves_completed_worker_facts(
    tmp_path: Path,
) -> None:
    journal = OutcomeJournal(tmp_path)
    outcomes = [{"worker_id": "architect-0", "status": "completed"}]
    outcomes_fingerprint = hashlib.sha256(
        json.dumps(
            {"action_message_id": "action-1", "outcomes": outcomes},
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        ).encode("utf-8")
    ).hexdigest()
    journal.prepare(
        "action-1",
        _result("action-1"),
        fingerprint="result-fp",
        extra={
            "outcomes_fingerprint": outcomes_fingerprint,
            "outcomes": outcomes,
            "completed_at": "2026-08-25T10:00:00+00:00",
        },
    )

    rejected = journal.reject_assembly(
        "action-1",
        coordinator_payload={"batch_plan": []},
        error_code="HOST_EVIDENCE_INVALID",
        violations=["PLAN_INVALID"],
    )

    assert rejected["outcomes_fingerprint"] == outcomes_fingerprint
    assert rejected["outcomes"] == outcomes
    assert rejected["completed_at"] == "2026-08-25T10:00:00+00:00"


def test_identical_assembly_rejection_is_idempotent(tmp_path: Path) -> None:
    journal = OutcomeJournal(tmp_path)
    first = journal.reject_assembly(
        "action-1",
        coordinator_payload={"section_findings": []},
        error_code="HOST_EVIDENCE_INVALID",
        violations=["SECTION_FINDING_MISSING"],
    )
    repeated = journal.reject_assembly(
        "action-1",
        coordinator_payload={"section_findings": []},
        error_code="HOST_EVIDENCE_INVALID",
        violations=["SECTION_FINDING_MISSING"],
    )
    assert repeated == first
    assert repeated["attempt"] == 1


def test_first_assembly_rejection_preserves_current_worker_facts(
    tmp_path: Path,
) -> None:
    """首次组装失败也必须保留本次已收集的 Worker 事实供恢复复用。"""
    journal = OutcomeJournal(tmp_path)
    outcomes = [{"worker_id": "architect-0", "status": "completed"}]

    rejected = journal.reject_assembly(
        "action-1",
        coordinator_payload={"plan": "过短"},
        error_code="HOST_EVIDENCE_INVALID",
        violations=["COORDINATOR_RESULT_INVALID"],
        outcomes=outcomes,
    )

    assert rejected["outcomes"] == outcomes
    assert rejected["outcomes_fingerprint"]


def test_assembly_rejection_repairs_inconsistent_outcome_pair(
    tmp_path: Path,
) -> None:
    """旧 Journal 的 outcomes 与指纹失配时不能继续复制损坏状态。"""
    journal = OutcomeJournal(tmp_path)
    first_outcomes = [{"worker_id": "architect-0", "status": "failed"}]
    journal.reject_assembly(
        "action-1",
        coordinator_payload={"plan": "首次计划"},
        error_code="HOST_EVIDENCE_INVALID",
        outcomes=first_outcomes,
    )

    corrupted = journal.load("action-1")
    assert corrupted is not None
    corrupted["outcomes_fingerprint"] = "0" * 64
    journal.path_for("action-1").write_text(
        json.dumps(corrupted),
        encoding="utf-8",
    )

    current_outcomes = [{"worker_id": "architect-0", "status": "completed"}]
    repaired = journal.reject_assembly(
        "action-1",
        coordinator_payload={"plan": "修复计划"},
        error_code="HOST_EVIDENCE_INVALID",
        outcomes=current_outcomes,
    )

    assert repaired["outcomes"] == current_outcomes
    expected = hashlib.sha256(
        json.dumps(
            {
                "action_message_id": "action-1",
                "outcomes": current_outcomes,
            },
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        ).encode("utf-8")
    ).hexdigest()
    assert repaired["outcomes_fingerprint"] == expected


def test_assembly_repair_becomes_bounded_after_three_attempts(
    tmp_path: Path,
) -> None:
    """同一 Action 的语义修复不能形成无限反馈循环。"""
    journal = OutcomeJournal(tmp_path)

    for attempt in range(1, 4):
        rejected = journal.reject_assembly(
            "action-1",
            coordinator_payload={"section_findings": [], "attempt": attempt},
            error_code="HOST_EVIDENCE_INVALID",
            violations=["SECTION_FINDING_MISSING"],
        )
        assert rejected["attempt"] == attempt
        assert rejected["repairable"] is (attempt < 3)


def test_explicit_recovery_reopens_only_exhausted_assembly_repair(
    tmp_path: Path,
) -> None:
    journal = OutcomeJournal(tmp_path)

    for attempt in range(1, 4):
        journal.reject_assembly(
            "action-1",
            coordinator_payload={"section_findings": [], "attempt": attempt},
            error_code="HOST_EVIDENCE_INVALID",
            violations=["SECTION_FINDING_MISSING"],
        )

    reopened = journal.reopen_assembly_repair(
        "action-1", reason="修复结果契约后显式恢复"
    )

    assert reopened["status"] == "assembly_rejected"
    assert reopened["attempt"] == 2
    assert reopened["repairable"] is True
    assert reopened["reopened_reason"] == "修复结果契约后显式恢复"
    assert len(reopened["rejection_history"]) == 3


def test_only_prepared_candidate_can_be_accepted(tmp_path: Path) -> None:
    journal = OutcomeJournal(tmp_path)

    with pytest.raises(OutcomeJournalTransitionError, match="NOT_PREPARED"):
        journal.accept("action-1", accepted_result_message_id="result-1")

    journal.prepare("action-1", _result("action-1"), fingerprint="fp-1")
    journal.accept("action-1", accepted_result_message_id="result-1")

    accepted = json.loads(journal.path_for("action-1").read_text())
    assert accepted["status"] == "accepted"
    assert accepted["accepted_result_message_id"] == "result-1"
    assert accepted["repairable"] is False

    with pytest.raises(OutcomeJournalTransitionError, match="ALREADY_ACCEPTED"):
        journal.prepare("action-1", _result("action-1", suffix="2"), fingerprint="fp-2")
