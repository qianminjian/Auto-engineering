"""Result recovery projection 的 Worker 产物修复合同测试。"""

from __future__ import annotations

import hashlib
from typing import Any

from auto_engineering.cli.compact_action_view import compact_host_action
from auto_engineering.cli.gap_scan_repair_guidance import gap_scan_repair_guidance
from auto_engineering.cli.host_recovery_projection import (
    project_host_attestation_repair_action,
)
from auto_engineering.cli.result_recovery_projection import (
    project_result_repair_action,
    record_result_rejection_fact,
)
from auto_engineering.engine.state import EngineState
from auto_engineering.loop.event_store import SQLiteEventStore
from auto_engineering.loop.events import LoopEvent, LoopEventType


def test_architect_empty_batch_plan_rejection_has_actionable_repair_guidance() -> None:
    action = {
        "message_id": "action-architect-plan-repair",
        "action": "architect",
        "instruction": "完成当前规划",
        "expected_format": {"type": "batch_plan"},
        "host_execution": {"work_files": {"coordinator_result": "coordinator.json"}},
    }

    projected = project_result_repair_action(
        action,
        {
            "error_code": "HOST_EVIDENCE_INVALID",
            "message": (
                "COORDINATOR_RESULT_INVALID:batch_plan 或 plan_patch 至少提供一个"
                "; COORDINATOR_RESULT_INVALID:plan_patch.add_batches 至少需 1 个 batch"
            ),
            "violations": [],
        },
        state_reconciliation_expected_format=lambda: {},
        state_reconciliation_result_contract=lambda: {},
    )

    assert "batch_plan" in projected["instruction"]
    assert "plan_patch.add_batches" in projected["instruction"]
    assert "至少一个非空 batch" in projected["instruction"]
    assert "保持当前 Action" in projected["instruction"]
    assert projected["expected_format"] == action["expected_format"]


def test_architect_missing_plan_repair_forbids_worker_prompt_reads() -> None:
    action = {
        "message_id": "action-architect-missing-plan",
        "action": "architect",
        "stage": "architect",
        "instruction": "完成当前规划",
        "expected_format": {"plan": "string (markdown, min 50 chars)"},
        "spawn": {"count": 1, "invocations": [{"worker_id": "architect-0"}]},
    }

    projected = project_result_repair_action(
        action,
        {
            "error_code": "HOST_EVIDENCE_INVALID",
            "message": "COORDINATOR_RESULT_INVALID:缺少必填字段 'plan'",
            "violations": [],
        },
        state_reconciliation_expected_format=lambda: {},
        state_reconciliation_result_contract=lambda: {},
    )

    instruction = projected["instruction"]
    assert "plan" in instruction
    assert "至少 50 个字符" in instruction
    assert "不得读取 spawn.invocations[].prompt_ref" in instruction
    assert "native_launch_prompt" in instruction
    assert "不得重新启动 Worker" in instruction


def test_architect_tdd_topology_repair_shows_same_batch_shape() -> None:
    action = {
        "message_id": "action-architect-tdd-topology-repair",
        "action": "architect",
        "stage": "architect",
        "instruction": "完成当前规划",
        "expected_format": {"batch_plan": "array"},
    }

    projected = project_result_repair_action(
        action,
        {
            "error_code": "ARCHITECT_PLAN_INVALID",
            "message": (
                "Architect 计划无法初始化执行树: "
                "ARCHITECT_TEST_IMPLEMENTATION_ORDER_INVALID: 普通测试任务 "
                "B1-T1 引用了未来 batch 的实现 B2-T1"
            ),
            "violations": [],
        },
        state_reconciliation_expected_format=lambda: {},
        state_reconciliation_result_contract=lambda: {},
    )

    instruction = projected["instruction"]
    assert "同批次正确示例" in instruction
    assert "B<n>-T2(implementation, depends_on=[B<n>-T1])" in instruction
    assert "禁止把实现拆到后续 batch" in instruction
    assert "移动连续任务以调整批次边界" in instruction
    assert "不得只移动一项后丢弃被挤出的任务" in instruction


def test_architect_topology_and_coverage_repair_allows_only_lossless_rebalance() -> None:
    action = {
        "message_id": "action-architect-tdd-coverage-repair",
        "action": "architect",
        "stage": "architect",
        "instruction": "完成当前规划",
        "expected_format": {"batch_plan": "array"},
    }

    projected = project_result_repair_action(
        action,
        {
            "error_code": "HOST_EVIDENCE_INVALID",
            "message": "ARCHITECT_RESULT_COVERAGE_LOSS",
            "violations": [
                "ARCHITECT_TEST_IMPLEMENTATION_ORDER_INVALID:test=B1-T3,implementation=B2-T1",
                "ARCHITECT_RESULT_MISSING_TASKS:B2-T5,B3-T5,B5-T5",
            ],
        },
        state_reconciliation_expected_format=lambda: {},
        state_reconciliation_result_contract=lambda: {},
    )

    instruction = projected["instruction"]
    assert "可移动连续任务来调整现有批次边界" in instruction
    assert "保持原 batch_id 列表、全局 task.id 顺序和全部任务" in instruction
    assert "逐项补回缺失任务" in instruction
    assert "不得重新分批" not in instruction


def test_architect_topology_repair_uses_structured_diagnostic_when_message_is_generic() -> None:
    action = {
        "message_id": "action-architect-tdd-diagnostic",
        "action": "architect",
        "stage": "architect",
        "instruction": "完成当前规划",
        "expected_format": {"batch_plan": "array"},
    }

    projected = project_result_repair_action(
        action,
        {
            "error_code": "ARCHITECT_PLAN_INVALID",
            "message": "Result 未被 Core 接受",
            "violations": [
                "ARCHITECT_TEST_IMPLEMENTATION_ORDER_INVALID:test=B1-T1,implementation=B2-T1"
            ],
        },
        state_reconciliation_expected_format=lambda: {},
        state_reconciliation_result_contract=lambda: {},
    )

    assert "B1-T1" in projected["instruction"]
    assert "B2-T1" in projected["instruction"]
    assert "测试任务 B1-T1 的 depends_on 中删除 B2-T1" in projected["instruction"]
    assert "实现任务 B2-T1 的 depends_on 添加 B1-T1" in projected["instruction"]


def test_architect_repair_names_test_ids_missing_from_implementation_dependencies() -> None:
    action = {
        "message_id": "action-architect-missing-test-link",
        "action": "architect",
        "stage": "architect",
        "instruction": "完成当前规划",
        "expected_format": {"batch_plan": "array"},
    }

    projected = project_result_repair_action(
        action,
        {
            "error_code": "ARCHITECT_PLAN_INVALID",
            "message": (
                "Architect 计划无法初始化执行树: "
                "ARCHITECT_TEST_IMPLEMENTATION_ORDER_INVALID: 同模块测试任务均须"
                "通过 depends_on 引用，缺失的测试任务 id：B2-T3"
            ),
            "violations": [
                "ARCHITECT_TEST_IMPLEMENTATION_ORDER_INVALID:missing_tests=B2-T3"
            ],
        },
        state_reconciliation_expected_format=lambda: {},
        state_reconciliation_result_contract=lambda: {},
    )

    instruction = projected["instruction"]
    assert "缺少实现依赖的测试任务：B2-T3" in instruction
    assert "为每个对应的实现任务添加 depends_on" in instruction
    assert "删除测试任务对实现任务的 depends_on" in instruction


def test_compact_repair_action_references_prompt_with_repair_guidance(tmp_path) -> None:
    from auto_engineering.host import HostPlatform
    from auto_engineering.host.adapters import adapter_for

    original_prompt = "原始 Architect 协调提示"
    original_path = ".ae-state/effects/prompt/coordinator-original.txt"
    prompt_file = tmp_path / original_path
    prompt_file.parent.mkdir(parents=True)
    prompt_file.write_text(original_prompt, encoding="utf-8")
    original_digest = hashlib.sha256(original_prompt.encode("utf-8")).hexdigest()
    action = {
        "message_id": "action-architect-prompt-repair",
        "action": "architect",
        "stage": "architect",
        "project_root": str(tmp_path),
        "instruction": original_prompt,
        "expected_format": {"batch_plan": "array"},
        "spawn": {
            "contract_version": "1.0",
            "count": 1,
            "effort": "low",
            "parallel": False,
            "invocations": [{
                "worker_id": "architect-0",
                "role": "architect",
                "prompt_ref": ".ae-state/effects/prompt/architect.txt",
                "prompt_sha256": "a" * 64,
                "requested_effort": "low",
                "isolation": "fresh_context",
                "capabilities": {
                    "may_drive_loop": False,
                    "may_spawn_workers": False,
                },
                "receipt_path": ".ae-state/spawn-proofs/architect.json",
            }],
        },
        "coordinator_prompt_ref": {
            "path": original_path,
            "sha256": original_digest,
            "size_bytes": len(original_prompt.encode("utf-8")),
            "media_type": "text/plain; charset=utf-8",
        },
    }

    repaired_action = project_result_repair_action(
        action,
        {
            "error_code": "ARCHITECT_PLAN_INVALID",
            "message": "Result 未被 Core 接受",
            "violations": [
                "ARCHITECT_TEST_IMPLEMENTATION_ORDER_INVALID:test=B1-T1,implementation=B2-T1"
            ],
        },
        state_reconciliation_expected_format=lambda: {},
        state_reconciliation_result_contract=lambda: {},
    )

    adapter = adapter_for(HostPlatform.CLAUDE_CODE)
    profile = adapter.profile(
        detected=adapter.capabilities,
        authorized=adapter.capabilities,
    )
    mapped = adapter.map_action(repaired_action, profile=profile).payload
    compact = compact_host_action(mapped, tmp_path)
    prompt_ref = compact["coordinator_prompt_ref"]
    prompt_path = tmp_path / prompt_ref["path"]
    rendered_prompt = prompt_path.read_text(encoding="utf-8")

    assert prompt_ref["sha256"] != original_digest
    assert "精确修正关系" in rendered_prompt
    assert "测试任务 B1-T1 的 depends_on 中删除 B2-T1" in rendered_prompt
    assert "实现任务 B2-T1 的 depends_on 添加 B1-T1" in rendered_prompt


def test_critic_audit_count_repair_uses_structured_numeric_diagnostic() -> None:
    action = {
        "message_id": "action-critic-audit-count-diagnostic",
        "action": "critic",
        "stage": "critic",
        "instruction": "完成当前审查",
        "expected_format": {"assurance_bundle": "object"},
    }

    projected = project_result_repair_action(
        action,
        {
            "error_code": "ASSURANCE_AUDIT_FILE_COUNT_MISMATCH",
            "message": "Result 未被 Core 接受",
            "violations": [
                "ASSURANCE_AUDIT_FILE_COUNT_MISMATCH:expected=5,reported=4"
            ],
        },
        state_reconciliation_expected_format=lambda: {},
        state_reconciliation_result_contract=lambda: {},
    )

    assert "system_audit.total_audited_files 必须等于 expected=5" in projected["instruction"]


def test_critic_assurance_repair_explains_bundle_type_and_exact_file_count() -> None:
    action = {
        "message_id": "action-critic-assurance-repair",
        "action": "critic",
        "stage": "critic",
        "instruction": "完成当前审查",
        "expected_format": {"assurance_bundle": "object"},
        "spawn": {"count": 1, "invocations": [{"worker_id": "critic-0"}]},
    }
    responses = (
        (
            {
                "error_code": "HOST_EVIDENCE_INVALID",
                "message": "宿主语义产物无法组装为合法 Result",
                "violations": [
                    "COORDINATOR_FIELD_TYPE_INVALID:assurance_bundle:object"
                ],
            },
            ("assurance_bundle 必须是 JSON object", "component_verification", "system_audit"),
        ),
        (
            {
                "error_code": "ASSURANCE_AUDIT_FILE_COUNT_MISMATCH",
                "message": "审计报告文件数与 Core 指定范围不一致：expected=2, reported=1。",
                "violations": [],
            },
            ("total_audited_files", "expected=2", "去重文件数"),
        ),
    )

    for response, required_guidance in responses:
        projected = project_result_repair_action(
            action,
            response,
            state_reconciliation_expected_format=lambda: {},
            state_reconciliation_result_contract=lambda: {},
        )

        for expected in required_guidance:
            assert expected in projected["instruction"]
        assert "不得重启 Critic Worker" in projected["instruction"]
        assert "不得读取 spawn.invocations[].prompt_ref" in projected["instruction"]


def test_architect_obligation_target_rejection_has_actionable_repair_guidance() -> None:
    action = {
        "message_id": "action-architect-obligation-repair",
        "action": "architect",
        "instruction": "完成当前规划",
        "expected_format": {
            "obligations": "[{source_ref, implementation_targets, verification_targets}]"
        },
        "spawn": {"count": 1, "invocations": [{"worker_id": "architect-0"}]},
    }

    projected = project_result_repair_action(
        action,
        {
            "error_code": "ARCHITECT_PLAN_INVALID",
            "message": (
                "Architect 计划无法初始化执行树: obligation O1 "
                "必须同时覆盖实现和验证任务"
            ),
            "violations": [],
        },
        state_reconciliation_expected_format=lambda: {},
        state_reconciliation_result_contract=lambda: {},
    )

    instruction = projected["instruction"]
    assert "O1" in instruction
    assert "implementation_targets" in instruction
    assert "verification_targets" in instruction
    assert "test/contract_test" in instruction
    assert "不得重新启动 Worker" in instruction
    assert projected["result_rejection"]["active_action_message_id"] == action["message_id"]


def test_gap_scan_rejections_explain_incomplete_fields_and_clear_classification() -> None:
    action = {
        "message_id": "action-gap-scan-repair",
        "action": "gap_scan",
        "instruction": "完成当前 Gap Scan",
        "expected_format": {"type": "gap_scan"},
    }
    guidance_by_error = {
        "GAP_ANALYSIS_INCOMPLETE": (
            "GAP_ANALYSIS_INCOMPLETE: gap G-001 缺少可审计的证据、影响、推荐或选项",
            ("problem_statement", "impact", "recommendation", "options", "blocking_rule"),
        ),
        "GAP_ANALYSIS_CLARITY_INVALID": (
            "GAP_ANALYSIS_CLARITY_INVALID: gap G-001 的 clarity 必须是 missing、vague 或 partial",
            ("clarity=clear", "从 gaps 移除", "section_findings"),
        ),
        "GAP_ANALYSIS_IMPLEMENTATION_MISCLASSIFIED": (
            "GAP_ANALYSIS_IMPLEMENTATION_MISCLASSIFIED: 明确设计不能因实现缺失成为 Gap",
            ("从 gaps 移除", "section_findings", "实现、测试或配置缺失", "设计文档本身缺少必要行为"),
        ),
    }

    for error_code, (message, required_guidance) in guidance_by_error.items():
        projected = project_result_repair_action(
            action,
            {"error_code": error_code, "message": message, "violations": []},
            state_reconciliation_expected_format=lambda: {},
            state_reconciliation_result_contract=lambda: {},
        )

        for expected_text in required_guidance:
            assert expected_text in projected["instruction"]
        assert projected["expected_format"] == action["expected_format"]
        assert projected["result_rejection"]["active_action_message_id"] == action["message_id"]


def test_gap_scan_implementation_repair_removes_all_reported_gap_ids_at_once() -> None:
    action = {
        "message_id": "action-gap-scan-multiple-implementation-gaps",
        "action": "gap_scan",
        "instruction": "完成当前 Gap Scan",
        "expected_format": {"type": "gap_scan"},
    }

    projected = project_result_repair_action(
        action,
        {
            "error_code": "GAP_ANALYSIS_IMPLEMENTATION_MISCLASSIFIED",
            "message": (
                'GAP_ANALYSIS_IMPLEMENTATION_MISCLASSIFIED:gap_ids='
                '["gap-source","gap-tests"]；这些章节已有明确设计契约'
            ),
            "violations": [],
        },
        state_reconciliation_expected_format=lambda: {},
        state_reconciliation_result_contract=lambda: {},
    )

    instruction = projected["instruction"]
    assert "gap-source、gap-tests" in instruction
    assert "一次性从 gaps 移除所有这类项目" in instruction
    assert "不能只删第一项或逐项等待下一轮" in instruction
    assert "section_findings" in instruction


def test_gap_scan_incomplete_repair_lists_all_reported_gap_ids() -> None:
    guidance = gap_scan_repair_guidance(
        "GAP_ANALYSIS_INCOMPLETE",
        'GAP_ANALYSIS_INCOMPLETE:gap_ids=["gap-a","gap；b"]；字段不完整',
    )

    assert "gap-a、gap；b" in guidance
    assert "一次性补齐" in guidance


def test_gap_scan_clarity_repair_lists_all_reported_gap_ids() -> None:
    guidance = gap_scan_repair_guidance(
        "GAP_ANALYSIS_CLARITY_INVALID",
        'GAP_ANALYSIS_CLARITY_INVALID:gap_ids=["gap-a","gap-b"]；clarity 非法',
    )

    assert "gap-a、gap-b" in guidance
    assert "clarity=clear" in guidance


def test_gap_scan_identity_repairs_are_actionable_and_keep_scope() -> None:
    cases = (
        (
            "GAP_ANALYSIS_ID_INVALID",
            'GAP_ANALYSIS_ID_INVALID:gap_ids=["index-0"]；id 缺失',
            ("index-0", "唯一的字符串 id"),
        ),
        (
            "GAP_ANALYSIS_ID_DUPLICATE",
            'GAP_ANALYSIS_ID_DUPLICATE:gap_ids=["gap-a"]；id 重复',
            ("gap-a", "只调整重复项的 id"),
        ),
        (
            "GAP_ANALYSIS_SECTION_INVALID",
            'GAP_ANALYSIS_SECTION_INVALID:gap_ids=["gap-a"]；章节未知',
            ("gap-a", "canonical 章节"),
        ),
    )
    for code, message, expected in cases:
        guidance = gap_scan_repair_guidance(code, message)
        assert all(item in guidance for item in expected)
        assert "当前 Action" in guidance or "当前设计章节清单" in guidance


def test_worker_artifact_repair_projection_forbids_respawn() -> None:
    action = {
        "message_id": "action-1",
        "instruction": "执行当前 Action",
        "spawn": {
            "count": 1,
            "invocations": [{"worker_id": "critic-0"}],
        },
        "host_execution": {
            "work_files": {
                "outcomes": ".ae-state/work/outcomes.json",
                "coordinator_result": ".ae-state/work/coordinator.json",
                "result": ".ae-state/work/result.json",
            }
        },
    }
    captured: dict[str, Any] = {}

    def project_result_repair(
        mapped_action: dict[str, Any],
        rejection: dict[str, Any],
    ) -> dict[str, Any]:
        captured["rejection"] = rejection
        return dict(mapped_action)

    projected = project_host_attestation_repair_action(
        action,
        worker_id="critic-0",
        detail="private_artifact_incomplete_native_result_available",
        repair_kind="worker_artifact",
        project_result_repair_action_fn=project_result_repair,
    )

    recovery = projected["host_execution"]["recovery"]
    assert captured["rejection"]["error_code"] == "HOST_WORKER_ARTIFACT_REPAIRABLE"
    assert recovery["status"] == "worker_artifact_repair"
    assert recovery["required_operation"] == "repair_worker_artifact_then_finalize"
    assert recovery["spawn_permitted"] is False
    assert recovery["repair_kind"] == "worker_artifact"
    assert recovery["outcomes_ref"] == (
        ".ae-state/work/outcomes.json"
    )
    assert "spawn" not in projected
    assert "禁止重新启动 Worker" in projected["instruction"]


def test_result_rejection_is_an_idempotent_event_store_fact(tmp_path) -> None:
    state = EngineState(thread_id="thread-1")
    action = {
        "schema_version": "1.1",
        "message_type": "action",
        "thread_id": "thread-1",
        "message_id": "action-1",
        "tick": state.tick,
        "stage": state.current_stage,
        "correlation_id": state.thread_id,
        "extensions": {},
        "action": "architect",
    }
    journal_record = {
        "status": "rejected",
        "action_message_id": "action-1",
        "rejection": {
            "candidate_sha256": "a" * 64,
            "candidate_result_message_id": "result-rejected-1",
            "error_code": "RESULT_INVALID",
            "violations": ["plan"],
            "rejection_source": "core_result",
        },
    }
    store = SQLiteEventStore(tmp_path / "events.db")
    store.commit_tick(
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
                payload={"action": action},
                correlation_id="thread-1",
            ),
        ],
        state=state,
        action=action,
    )

    assert record_result_rejection_fact(
        event_store=store,
        state=state,
        action=action,
        journal_record=journal_record,
    ) is True
    assert record_result_rejection_fact(
        event_store=store,
        state=state,
        action=action,
        journal_record=journal_record,
    ) is False

    stream = store.load_stream("thread-1")
    assert [event.event_type for event in stream] == [
        LoopEventType.LOOP_INITIALIZED,
        LoopEventType.ACTION_ISSUED,
        LoopEventType.RESULT_REJECTION_RECORDED,
    ]
    assert store.load_projection("thread-1").to_dict() == state.to_dict()
    assert store.load_action_snapshot("thread-1")["message_id"] == "action-1"
    store.close()


def test_result_rejection_keeps_persisted_projection_after_uncommitted_tick_changes(
    tmp_path,
) -> None:
    state = EngineState(thread_id="thread-stale-memory")
    action = {
        "schema_version": "1.1",
        "message_type": "action",
        "thread_id": state.thread_id,
        "message_id": "action-stale-memory",
        "tick": state.tick,
        "stage": state.current_stage,
        "correlation_id": state.thread_id,
        "extensions": {},
        "action": "architect",
    }
    journal_record = {
        "status": "rejected",
        "action_message_id": action["message_id"],
        "rejection": {
            "candidate_sha256": "b" * 64,
            "candidate_result_message_id": "result-stale-memory",
            "error_code": "ARCHITECT_PLAN_INVALID",
            "violations": ["ARCHITECT_TEST_IMPLEMENTATION_ORDER_INVALID"],
            "rejection_source": "core_result",
        },
    }
    store = SQLiteEventStore(tmp_path / "stale-memory-events.db")
    store.commit_tick(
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
    persisted_projection = store.load_projection(state.thread_id).to_dict()

    state.tick += 1
    state.current_stage = "architect"

    assert record_result_rejection_fact(
        event_store=store,
        state=state,
        action=action,
        journal_record=journal_record,
    ) is True
    assert store.load_projection(state.thread_id).to_dict() == persisted_projection
    assert store.load_stream(state.thread_id)[-1].event_type is (
        LoopEventType.RESULT_REJECTION_RECORDED
    )
    store.close()


def test_protocol_failure_projection_forbids_respawn_without_result_repair() -> None:
    action = {
        "message_id": "action-protocol",
        "instruction": "执行当前 Action",
        "spawn": {"count": 1, "invocations": [{"worker_id": "critic-0"}]},
        "host_execution": {
            "workers": [{"worker_id": "critic-0", "execution_generation": 3}],
            "work_files": {
                "outcomes": ".ae-state/work/outcomes.json",
                "coordinator_result": ".ae-state/work/coordinator.json",
                "result": ".ae-state/work/result.json",
            }
        },
    }

    projected = project_host_attestation_repair_action(
        action,
        worker_id="critic-0",
        detail="private_artifact_invalid",
        repair_kind="protocol_failure",
        missing_fields=("summary", "worker_id"),
        native_result_rejection="WORKER_NATIVE_RESULT_CONTENT_MISMATCH",
        artifact_refs=(
            ("private_worker_artifact", ".ae-state/private.json", "a" * 16),
            ("bound_native_result", ".ae-state/native.json", None),
        ),
        project_result_repair_action_fn=lambda *_args: {},
    )

    recovery = projected["host_execution"]["recovery"]
    assert recovery["status"] == "host_protocol_failure"
    assert recovery["required_operation"] == (
        "record_worker_protocol_failure_then_finalize"
    )
    assert recovery["error_code"] == "HOST_PROTOCOL_FAILURE"
    assert recovery["spawn_permitted"] is False
    assert "result_rejection" not in projected
    assert "spawn" not in projected
    assert recovery["diagnostics"] == {
        "action_message_id": "action-protocol",
        "execution_generation": 3,
        "missing_fields": ["summary", "worker_id"],
        "source_artifact_types": ["private_worker_artifact", "bound_native_result"],
        "native_result_rejection": "WORKER_NATIVE_RESULT_CONTENT_MISMATCH",
        "artifacts": [
            {
                "source": "private_worker_artifact",
                "path": ".ae-state/private.json",
                "sha256": "a" * 16,
            },
            {
                "source": "bound_native_result",
                "path": ".ae-state/native.json",
                "sha256": None,
            },
        ],
        "recovery_decision": "retain_evidence_no_verified_native_repair",
    }


def test_invalid_recovery_kind_and_missing_host_execution_fail_closed() -> None:
    action = {
        "message_id": "action-invalid-recovery",
        "spawn": {"invocations": [{"worker_id": "critic-0"}]},
    }
    projected = project_host_attestation_repair_action(
        action,
        worker_id="critic-0",
        detail="untrusted",
        repair_kind="unexpected-kind",
        project_result_repair_action_fn=lambda value, _rejection: dict(value),
    )
    assert "spawn" not in projected
    recovery = projected["host_execution"]["recovery"]
    assert recovery["status"] == "host_protocol_failure"
    assert recovery["error_code"] == "HOST_PROTOCOL_FAILURE"
    assert recovery["repair_kind"] == "protocol_failure"
    assert "recovery_kind_invalid" in recovery["detail"]


def test_gap_scan_repair_names_unexpected_fields_and_preserves_scan_work() -> None:
    action = {
        "message_id": "action-gap-scan-unexpected-field",
        "action": "gap_scan",
        "stage": "gap_scan",
        "instruction": "完成当前设计扫描",
        "expected_format": {"gaps": "array", "section_findings": "array"},
        "host_execution": {
            "work_files": {"coordinator_result": ".ae-state/current/coordinator.json"},
        },
    }

    projected = project_result_repair_action(
        action,
        {
            "error_code": "HOST_EVIDENCE_INVALID",
            "message": "宿主语义产物无法组装为合法 Result",
            "violations": ["COORDINATOR_FIELD_UNEXPECTED:gates_verified"],
        },
        state_reconciliation_expected_format=lambda: {},
        state_reconciliation_result_contract=lambda: {},
    )

    instruction = projected["instruction"]
    assert "gates_verified" in instruction
    assert "删除" in instruction or "移除" in instruction
    assert "保留" in instruction and "扫描" in instruction
    assert "保持当前 Action 身份" in instruction
    assert projected["repair_operation"] == {
        "operation": "repair_current_action",
        "action_message_id": action["message_id"],
        "coordinator_result_ref": ".ae-state/current/coordinator.json",
        "next_operations": ["finalize", "validate", "submit"],
    }


def test_component_verifier_repair_uses_active_scope_without_widening_it() -> None:
    action = {
        "message_id": "action-component-verifier-repair",
        "action": "component_verifier",
        "stage": "component_verifier",
        "instruction": "核对当前组件设计覆盖",
        "verification_scope": {
            "mode": "batch_design_items",
            "component": "AudioRecorder",
            "design_item_ids": ["REC-01", "REC-02"],
            "file_targets": ["src/components/AudioRecorder.tsx"],
        },
        "host_execution": {
            "work_files": {"coordinator_result": ".ae-state/current/coordinator.json"},
        },
    }

    projected = project_result_repair_action(
        action,
        {
            "error_code": "COMPONENT_VERIFICATION_SCOPE_INVALID",
            "message": "coverage_map 的 file 超出当前组件实现文件范围",
            "violations": [],
        },
        state_reconciliation_expected_format=lambda: {},
        state_reconciliation_result_contract=lambda: {},
    )

    instruction = projected["instruction"]
    assert "verification_scope.component" in instruction
    assert "design_item_ids" in instruction
    assert "file_targets" in instruction
    assert "只修正 coverage_map" in instruction
    assert "不得扩大范围" in instruction
    assert "不得重新启动 Worker" in instruction
    assert "保持当前 Action 身份" in instruction
