"""Architect Worker 计划覆盖合同回归。"""

from __future__ import annotations

from copy import deepcopy

from auto_engineering.loop.architect_plan_coverage import (
    architect_plan_coverage_violations,
    architect_plan_manifest,
)
from auto_engineering.loop.architect_task_contract import validate_architect_batch_plan
from auto_engineering.loop.architect_validation import validate_architect_obligations


def _plan() -> list[dict]:
    return [
        {
            "batch_id": "B1",
            "component": "Core",
            "tasks": [{"id": "B1-T1", "description": "实现 B1"}],
        },
        {
            "batch_id": "B2",
            "component": "Core",
            "tasks": [{"id": "B2-T1", "description": "实现 B2"}],
        },
    ]


def test_architect_plan_manifest_is_stable_and_complete() -> None:
    manifest = architect_plan_manifest(_plan())

    assert manifest is not None
    assert manifest["schema_version"] == "1.0"
    assert manifest["batch_ids"] == ["B1", "B2"]
    assert manifest["task_ids"] == ["B1-T1", "B2-T1"]
    assert len(manifest["digest"]) == 64


def test_architect_coverage_rejects_coordinator_subset() -> None:
    violations = architect_plan_coverage_violations(
        worker_payloads=[{"batch_plan": _plan()}],
        coordinator_payload={"batch_plan": [_plan()[0]]},
    )

    assert violations[0] == "ARCHITECT_RESULT_COVERAGE_LOSS"
    assert "B2" in violations[3]
    assert "B2-T1" in violations[5]


def test_architect_coverage_accepts_equivalent_nested_projection() -> None:
    nested = [{
        "component": "Core",
        "batches": _plan(),
    }]

    assert architect_plan_coverage_violations(
        worker_payloads=[{"batch_plan": nested}],
        coordinator_payload={"batch_plan": _plan()},
    ) == ()


def test_architect_coverage_allows_non_identity_metadata_repair() -> None:
    repaired = [dict(item) for item in _plan()]
    repaired[0] = {
        **repaired[0],
        "description": "规范化后的 B1 路由",
    }

    assert architect_plan_coverage_violations(
        worker_payloads=[{"batch_plan": _plan()}],
        coordinator_payload={"batch_plan": repaired},
    ) == ()


def test_architect_coverage_reports_exact_missing_and_extra_identity() -> None:
    candidate = [
        {
            "batch_id": "B1",
            "component": "Core",
            "tasks": [{"id": "B1-T1", "description": "实现 B1"}],
        },
        {
            "batch_id": "B3",
            "component": "Core",
            "tasks": [{"id": "B3-T1", "description": "错误重建"}],
        },
    ]

    violations = architect_plan_coverage_violations(
        worker_payloads=[{"batch_plan": _plan()}],
        coordinator_payload={"batch_plan": candidate},
    )

    assert "ARCHITECT_RESULT_MISSING_BATCHES:B2" in violations
    assert "ARCHITECT_RESULT_EXTRA_BATCHES:B3" in violations
    assert "ARCHITECT_RESULT_MISSING_TASKS:B2-T1" in violations
    assert "ARCHITECT_RESULT_EXTRA_TASKS:B3-T1" in violations


def test_architect_coverage_reports_invalid_source_and_candidate_reasons() -> None:
    violations = architect_plan_coverage_violations(
        worker_payloads=[{"batch_plan": [{"batch_id": "B1"}]}],
        coordinator_payload={"batch_plan": "not-a-plan"},
    )

    assert violations[0] == "ARCHITECT_RESULT_COVERAGE_INVALID"
    assert any(
        item.startswith("ARCHITECT_RESULT_COVERAGE_CANDIDATE_REASON:")
        for item in violations
    )


def test_architect_coverage_rejects_missing_worker_plan() -> None:
    violations = architect_plan_coverage_violations(
        worker_payloads=[{"plan": "没有 canonical batch plan"}],
        coordinator_payload={"batch_plan": _plan()},
    )

    assert violations[0] == "ARCHITECT_RESULT_COVERAGE_INVALID"
    assert any(
        item.startswith("ARCHITECT_RESULT_COVERAGE_SOURCE_REASON:")
        for item in violations
    )


def test_tdd_repair_can_rebalance_batch_boundaries_without_losing_identity() -> None:
    def task(task_id: str, kind: str, module: str, depends_on: list[str]) -> dict:
        return {
            "id": task_id,
            "description": f"{kind} {module}",
            "kind": kind,
            "module_ref": module,
            "file_targets": [f"{module}/{kind}.py"],
            "depends_on": depends_on,
        }

    source = [
        {
            "batch_id": "B1",
            "tasks": [
                task("B1-T1", "test", "a", []),
                task("B1-T2", "implementation", "a", ["B1-T1"]),
                task("B1-T3", "test", "b", []),
            ],
        },
        {
            "batch_id": "B2",
            "tasks": [
                task("B2-T1", "implementation", "b", ["B1-T3"]),
                task("B2-T2", "test", "c", []),
                task("B2-T3", "implementation", "c", ["B2-T2"]),
                task("B2-T4", "test", "d", []),
                task("B2-T5", "implementation", "d", ["B2-T4"]),
            ],
        },
        {
            "batch_id": "B3",
            "tasks": [
                task("B3-T1", "test", "e", []),
                task("B3-T2", "implementation", "e", ["B3-T1"]),
            ],
        },
    ]
    candidate = deepcopy(source)
    moved_test = candidate[0]["tasks"].pop()
    candidate[1]["tasks"].insert(0, moved_test)
    moved_pair = candidate[1]["tasks"][-2:]
    candidate[1]["tasks"] = candidate[1]["tasks"][:-2]
    candidate[2]["tasks"] = moved_pair + candidate[2]["tasks"]

    assert validate_architect_obligations({"batch_plan": source}, {}) == (
        "ARCHITECT_TEST_IMPLEMENTATION_ORDER_INVALID: 普通测试任务 "
        "B1-T3 (b) 引用了未来 batch 的实现 B2-T1"
    )
    assert [len(batch["tasks"]) for batch in candidate] == [2, 4, 4]
    assert validate_architect_batch_plan(candidate) is None
    assert architect_plan_coverage_violations(
        worker_payloads=[{"batch_plan": source}],
        coordinator_payload={"batch_plan": candidate},
    ) == ()
    assert validate_architect_obligations({"batch_plan": candidate}, {}) is None
