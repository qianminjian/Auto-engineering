"""action/stage-result 契约测试 (v7.0 T33a — 消费者驱动契约).

固化 TickOrchestrator 与任意驱动 (AgentDriver/StandaloneDriver) 之间的两个唯一
耦合点形状:
  - action JSON   (引擎→驱动): action.schema.json ↔ _build_action / ActionDone / ActionError
  - stage-result  (驱动→引擎): stage-result.schema.json ↔ actions.RESULT_SCHEMA

核心防漂移断言: stage-result.schema.json 的 per-stage required 必须与运行时权威
actions.RESULT_SCHEMA 完全一致 —— 代码改了 required 但 schema 没同步 → 本测试红。

单文件 pytest --timeout=60, 无真实子进程/LLM (复用 tick 测试的快速 stub helper).
"""

from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import MagicMock

import pytest
from jsonschema import Draft202012Validator

from auto_engineering.engine.state import EngineState
from auto_engineering.loop.actions import (
    RESULT_SCHEMA,
    ActionDone,
    ActionError,
    business_result_contract,
    validate_result_format,
)
from auto_engineering.loop.protocol import action_envelope
from auto_engineering.loop.tick_orchestrator import TickOrchestrator

_SCHEMA_DIR = Path(__file__).resolve().parent.parent / "auto_engineering" / "loop"
_ACTION_SCHEMA = json.loads((_SCHEMA_DIR / "action.schema.json").read_text(encoding="utf-8"))
_RESULT_SCHEMA_JSON = json.loads((_SCHEMA_DIR / "stage-result.schema.json").read_text(encoding="utf-8"))

_action_validator = Draft202012Validator(_ACTION_SCHEMA)
_result_validator = Draft202012Validator(_RESULT_SCHEMA_JSON)

# Phase 0 stage (结构自由, RESULT_SCHEMA 不校验), 但 _build_action 会产出
_PHASE0_STAGES = ("gap_scan", "gap_review", "research")

_VALID_PLAN = "实现组件, 包含完整的 TDD Red-Green-Refactor 循环 + Gate 验证流程, 确保文件隔离检查通过"


def test_business_result_contract_rejects_undeclared_field_type() -> None:
    with pytest.raises(
        ValueError,
        match="RESULT_FIELD_TYPE_UNDECLARED:critic:future_payload",
    ):
        business_result_contract(
            "critic",
            {"verdict": "APPROVE | MAJOR", "future_payload": "object"},
        )


def test_developer_result_contract_requires_current_batch_task_ids() -> None:
    contract = business_result_contract(
        "developer",
        {
            "batch_id": "string",
            "task_ids": "array",
            "files_changed": "array",
            "test_results": "object",
        },
    )

    assert contract is not None
    assert contract["required"] == [
        "batch_id", "task_ids", "files_changed", "test_results",
    ]


def test_developer_contract_recovery_binds_missing_batch_scope_identity() -> None:
    from auto_engineering.host.result_contract import ResultContractService

    action = {
        "stage": "developer",
        "extensions": {
            "execution_scope": {
                "batch_id": "B3",
                "task_ids": ["B3-T1", "B3-T2"],
            },
        },
        "result_contract": {
            "schema_version": "1.0",
            "required": ["batch_id", "files_changed", "test_results"],
            "properties": {
                "batch_id": {"type": "string"},
                "task_ids": {"type": "array"},
                "files_changed": {"type": "array"},
                "test_results": {"type": "object"},
            },
            "additionalProperties": False,
        },
    }

    normalized = ResultContractService.normalize_business_payload(
        action=action,
        coordinator_payload={"files_changed": [], "test_results": {"passed": 1}},
    )

    assert normalized["batch_id"] == "B3"
    assert normalized["task_ids"] == ["B3-T1", "B3-T2"]


def test_optional_result_field_must_be_omitted_instead_of_null() -> None:
    errors = validate_result_format(
        {
            "stage": "critic",
            "verdict": "APPROVE",
            "findings": [],
            "strengths": None,
        },
        "critic",
    )

    assert any("strengths" in error and "list" in error for error in errors)


def test_deep_audit_result_rejects_unknown_finding_authority_class() -> None:
    errors = validate_result_format(
        {
            "stage": "system_deep_audit",
            "findings": [{
                "severity": "P0",
                "authority_class": "typo",
                "dimension": "architecture",
                "file": "module.py",
                "line": 10,
                "description": "缺少状态校验",
                "evidence": "非法状态可推进",
                "suggested_fix": "补校验",
            }],
            "p0_count": 0,
            "p1_count": 0,
            "p2_count": 0,
            "total_audited_files": 1,
        },
        "system_deep_audit",
    )

    assert any("authority_class" in error for error in errors)


def test_deep_audit_result_rejects_non_object_findings() -> None:
    errors = validate_result_format(
        {
            "stage": "system_deep_audit",
            "findings": ["a P0 finding"],
            "p0_count": 0,
            "p1_count": 0,
            "p2_count": 0,
            "total_audited_files": 1,
        },
        "system_deep_audit",
    )

    assert any("finding" in error and "对象" in error for error in errors)


# ── 快速 stub helper (复用 test_tick_orchestrator 模式, 无真实 LLM/子进程) ──


def _pass_gate_runner(gate_names, project_root):
    return {name: MagicMock(passed=True, message="ok") for name in gate_names}


def _pass_guardrail():
    g = MagicMock()
    g.check.return_value = MagicMock(action="pass")
    return g


def _orchestrator() -> TickOrchestrator:
    return TickOrchestrator(
        gate_runner=_pass_gate_runner,
        guardrail=_pass_guardrail(),
    )


# ── result fixtures (合法契约样本) ──


def _valid_result(stage: str) -> dict:
    fixtures: dict[str, dict] = {
        "architect": {
            "stage": "architect",
            "plan": _VALID_PLAN,
            "batch_plan": [{"batch_id": "b1", "component": "c1", "tasks": []}],
            "file_list": ["auto_engineering/foo.py"],
            "contracts": {},
        },
        "developer": {
            "stage": "developer",
            "batch_id": "b1",
            "task_ids": ["b1-t1"],
            "files_changed": ["auto_engineering/foo.py"],
            "commit_hash": "abc123",
            "test_results": {"passed": 3, "failed": 0},
        },
        "critic": {
            "stage": "critic",
            "verdict": "APPROVE",
            "findings": [],
            "critic_feedback": "looks good",
        },
        "component_verifier": {
            "stage": "component_verifier",
            "component": "c1",
            "coverage_map": [{"design_item": "x", "status": "IMPLEMENTED"}],
            "missing_count": 0,
            "diverged_count": 0,
        },
        "project_setup": {
            "stage": "project_setup",
            "result_type": "project_setup_failed",
            "artifacts": [],
            "failure_code": "PROJECT_SETUP_BUILD_FAILED",
            "failure_summary": "构建失败",
            "attempts_in_action": 2,
        },
    }
    return {
        "schema_version": "1.1",
        "message_type": "result",
        "message_id": f"result-{stage}",
        "thread_id": "thread-1",
        "tick": 1,
        "causation_id": f"action-{stage}",
        "correlation_id": "thread-1",
        "extensions": {},
        **fixtures[stage],
    }


class TestSchemaFilesVersionedAndValid:
    def test_action_schema_meta_valid(self):
        Draft202012Validator.check_schema(_ACTION_SCHEMA)

    def test_result_schema_meta_valid(self):
        Draft202012Validator.check_schema(_RESULT_SCHEMA_JSON)

    def test_both_schemas_versioned_have_id(self):
        assert _ACTION_SCHEMA["$id"].endswith("action.schema.json")
        assert _RESULT_SCHEMA_JSON["$id"].endswith("stage-result.schema.json")
        assert "v1.1" in _ACTION_SCHEMA["$comment"]
        assert "v1.1" in _RESULT_SCHEMA_JSON["$comment"]

    def test_architect_may_return_only_a_design_change_request(self):
        result = _valid_result("architect")
        result.pop("plan")
        result.pop("batch_plan")
        result.pop("file_list")
        result["design_change_requests"] = [{
            "source": "research",
            "source_ref": "gap-1",
            "requested_authority": "binding",
            "change_summary": "由纯前端改为 BFF",
            "affected_design_refs": ["§4.1"],
        }]

        assert validate_result_format(result, "architect") == []
        assert list(_result_validator.iter_errors(result)) == []

    @pytest.mark.parametrize("schema", [_ACTION_SCHEMA, _RESULT_SCHEMA_JSON])
    def test_protocol_envelope_fields_are_required(self, schema):
        for field in (
            "schema_version",
            "message_type",
            "message_id",
            "thread_id",
            "tick",
            "stage",
            "correlation_id",
            "extensions",
        ):
            assert field in schema["required"]


class TestResultSchemaMirrorsRuntimeSSOT:
    """stage-result.schema.json per-stage required == actions.RESULT_SCHEMA (防漂移)."""

    @staticmethod
    def _schema_required_map() -> dict[str, list[str]]:
        out: dict[str, list[str]] = {}

        def collect(clauses: list[dict]) -> None:
            for clause in clauses:
                condition = clause.get("if", {})
                properties = condition.get("properties", {})
                stage = properties.get("stage", {})
                const = stage.get("const")
                then = clause.get("then", {})
                if isinstance(const, str):
                    out[const] = then["required"]
                nested = then.get("allOf")
                if isinstance(nested, list):
                    collect(nested)

        collect(_RESULT_SCHEMA_JSON["allOf"])
        return out

    def test_every_runtime_stage_covered_by_schema(self):
        m = self._schema_required_map()
        for stage in RESULT_SCHEMA:
            assert stage in m, f"stage-result.schema.json 缺 stage '{stage}'"

    def test_no_orphan_stage_in_schema(self):
        m = self._schema_required_map()
        for stage in m:
            assert stage in RESULT_SCHEMA, f"schema 含 RESULT_SCHEMA 未定义的 stage '{stage}'"

    def test_required_fields_identical_per_stage(self):
        m = self._schema_required_map()
        for stage, spec in RESULT_SCHEMA.items():
            assert sorted(m[stage]) == sorted(spec["required"]), (
                f"stage '{stage}' required 漂移: schema={sorted(m[stage])} "
                f"vs RESULT_SCHEMA={sorted(spec['required'])}"
            )


    def test_refine_schema_accepts_typed_obligation_updates(self):
        result = _valid_result("architect")
        result.pop("batch_plan")
        result["plan_patch"] = {
            "base_revision": 1,
            "add_batches": [{"batch_id": "b2", "tasks": []}],
            "obligation_updates": [{
                "source_ref": "§1",
                "add_implementation_targets": ["B2-T1"],
                "add_verification_targets": ["B2-T2"],
                "add_contract_refs": ["ExistingAPI"],
            }],
        }

        assert list(_result_validator.iter_errors(result)) == []


class TestActionSchemaStagesMirrorSSOT:
    def _enum(self) -> set[str]:
        return set(_ACTION_SCHEMA["properties"]["action"]["enum"])

    def test_intermediate_stages_match_ssot(self):
        intermediate = self._enum() - {
            "gate", "skip", "resource_wait", "session_rollover", "done", "error",
        }
        if "project_setup_required" in intermediate:
            intermediate.remove("project_setup_required")
            intermediate.add("project_setup")
        expected = (set(RESULT_SCHEMA) - {"session_claimed"}) | set(_PHASE0_STAGES)
        assert intermediate == expected, (
            f"action enum 中间 stage 漂移: {intermediate} vs {expected}"
        )

    def test_terminal_actions_present(self):
        assert {"gate", "skip", "done", "error"} <= self._enum()


class TestControlActionContract:
    def _envelope(self, **payload) -> dict:
        return {
            "schema_version": "1.1",
            "message_type": "action",
            "message_id": "action-1",
            "thread_id": "thread-1",
            "tick": 1,
            "stage": "architect",
            "correlation_id": "thread-1",
            "extensions": {},
            **payload,
        }

    def test_gate_action_is_declared(self):
        action = self._envelope(
            action="gate",
            gate={
                "id": "checkpoint_architect",
                "type": "stage_checkpoint",
                "question": "是否继续？",
                "options": ["继续", "终止 loop"],
            },
        )
        _action_validator.validate(action)

    def test_skip_action_is_declared(self):
        action = self._envelope(
            action="skip",
            reason="没有可验证的设计项",
            next_transition="plate_deep_audit",
        )
        _action_validator.validate(action)

    def test_unknown_top_level_field_is_rejected(self):
        action = self._envelope(action="architect", unexpected="not allowed")
        assert not _action_validator.is_valid(action)

    def test_real_checkpoint_gate_conforms(self):
        orchestrator = _orchestrator()
        orchestrator.set_pause_at_stages(["architect"])
        action = orchestrator.init("实现协议")

        assert action["action"] == "gate"
        _action_validator.validate(action)

    def test_real_skip_declares_next_transition(self):
        orchestrator = _orchestrator()
        state = EngineState(
            requirement="实现协议",
            current_stage="component_verifier",
            thread_id="thread-1",
        )
        raw = orchestrator.action_builder.build_action(state)
        action = action_envelope(raw)

        assert action["action"] == "skip"
        assert action["next_transition"] == "plate_deep_audit"
        _action_validator.validate(action)


class TestActionRoundTrip:
    """≥2 真实 _build_action 输出符合 action.schema.json (绑定代码非仅 fixture)."""

    def test_real_architect_action_conforms(self):
        o = _orchestrator()
        action = o.init("实现登录功能")  # 真实 _build_action(architect)
        assert action["action"] == "architect"
        _action_validator.validate(action)  # raises if invalid

    def test_real_gap_scan_action_conforms(self, tmp_path):
        (tmp_path / ".ae-state").mkdir(parents=True, exist_ok=True)
        (tmp_path / "pyproject.toml").write_text("[project]\nname='demo'\n")
        (tmp_path / "demo").mkdir()
        design = tmp_path / "design.md"
        design.write_text("## B2 StageRouter\n\ncontent\n", encoding="utf-8")
        o = _orchestrator()
        o.project_root = tmp_path
        action = o.init("req", design_doc_path=str(design))  # 真实 _build_action(gap_scan)
        assert action["action"] == "gap_scan"
        assert action["context"]["project_profile_summary"]["profile_id"]
        assert "project_profile_summary" in action["instruction"]
        assert action["context"]["design_doc_digest"].startswith("sha256:")
        assert action["result_contract"]["required"] == [
            "gaps",
            "section_findings",
        ]
        assert all(
            section["section_id"].startswith("section:")
            for section in action["context"]["design_sections"]
        )
        _action_validator.validate(action)

    def test_real_gap_scan_instruction_separates_design_gaps_from_missing_work(
        self, tmp_path,
    ) -> None:
        (tmp_path / ".ae-state").mkdir(parents=True, exist_ok=True)
        design = tmp_path / "design.md"
        design.write_text(
            "## A1 Counter\n\n### A1.1 Contract\n\n"
            "Implement `next_value(current, step)` and test strict input types.\n",
            encoding="utf-8",
        )
        (tmp_path / "pyproject.toml").write_text(
            '[project]\nname = "counter-test"\nversion = "0.1.0"\n',
            encoding="utf-8",
        )
        (tmp_path / "src").mkdir()
        o = _orchestrator()
        o.project_root = tmp_path

        action = o.init("按设计实现 Counter", design_doc_path=str(design))

        instruction = action["instruction"]
        assert "设计本身缺少必要接口、行为或验收约束" in instruction
        assert "设计已明确的实现任务：缺源码/测试/配置不构成 Gap" in instruction
        assert "section_findings" in instruction

    def test_real_project_setup_action_conforms_with_attempt_policy(self, tmp_path):
        o = _orchestrator()
        o.project_root = tmp_path
        action = o.init("req")
        _action_validator.validate(action)
        assert action["setup_attempt_policy"]["max_retries_in_action"] == 1

    def test_real_gap_review_action_conforms(self, tmp_path):
        o = _orchestrator()
        state = EngineState(
            requirement="实现协议",
            current_stage="gap_review",
            thread_id="thread-1",
            gap_report_json=json.dumps({
                "gaps": [{
                    "id": "gap-1", "design_section_ref": "§1",
                    "grade": "component", "clarity": "vague",
                    "summary": "需明确契约", "depends_on": [],
                }],
            }),
        )
        action = action_envelope(o.action_builder.build_action(state))

        assert action["action"] == "gap_review"
        assert action["gap_review_contract"]["display_scope"] == "current_gap_only"
        _action_validator.validate(action)

    def test_gap_review_schema_requires_single_item_host_contract(self):
        action = {
            "schema_version": "1.1",
            "message_type": "action",
            "message_id": "gap-review-contract",
            "thread_id": "thread-1",
            "tick": 1,
            "stage": "gap_review",
            "action": "gap_review",
            "correlation_id": "correlation-1",
            "extensions": {},
        }

        assert not _action_validator.is_valid(action)

    def test_done_action_conforms(self):
        action = action_envelope(
            ActionDone(
                "GOAL_ACHIEVED",
                reason="all gates pass",
                tick=5,
                thread_id="thread-1",
            ).to_dict()
        )
        _action_validator.validate(action)

    def test_error_action_conforms(self):
        action = action_envelope(
            ActionError(
                error_code="STAGE_MISMATCH",
                message="bad stage",
            ).to_dict(),
            thread_id="thread-1",
            tick=1,
            stage=None,
        )
        _action_validator.validate(action)

    def test_error_action_missing_code_rejected(self):
        assert not _action_validator.is_valid({"action": "error", "message": "x"})

    def test_unknown_action_value_rejected(self):
        assert not _action_validator.is_valid({"action": "not_a_stage"})


class TestResultRoundTrip:
    """result fixture 同时通过 JSON schema 与运行时 validate_result_format (双校验一致)."""

    @pytest.mark.parametrize("stage", ["architect", "developer", "critic", "component_verifier", "project_setup"])
    def test_valid_result_passes_both_validators(self, stage):
        r = _valid_result(stage)
        _result_validator.validate(r)  # schema OK
        assert validate_result_format(r, stage) == []  # runtime OK

    def test_missing_required_rejected_by_both(self):
        r = _valid_result("architect")
        del r["plan"]  # 缺必填
        assert not _result_validator.is_valid(r)
        assert validate_result_format(r, "architect") != []

    def test_bad_verdict_rejected_by_both(self):
        r = _valid_result("critic")
        r["verdict"] = "WRONG"
        assert not _result_validator.is_valid(r)
        assert validate_result_format(r, "critic") != []

    def test_bad_coverage_status_rejected_by_both(self):
        r = _valid_result("component_verifier")
        r["coverage_map"] = [{"design_item": "x", "status": "BOGUS"}]
        assert not _result_validator.is_valid(r)
        assert validate_result_format(r, "component_verifier") != []

    def test_research_unavailable_may_carry_null_search_error(self):
        """搜索未启用时，契约允许显式的 null 错误值并保持双校验一致。"""
        result = {
            "schema_version": "1.1",
            "message_type": "result",
            "message_id": "research-result-1",
            "thread_id": "thread-1",
            "tick": 1,
            "stage": "research",
            "causation_id": "research-action-1",
            "correlation_id": "thread-1",
            "extensions": {},
            "search_status": "not_needed",
            "search_error": None,
        }
        _result_validator.validate(result)
        assert validate_result_format(result, "research") == []


class TestResultEnvelopeContract:
    def _result(self, **overrides) -> dict:
        result = {
            "schema_version": "1.1",
            "message_type": "result",
            "message_id": "result-1",
            "thread_id": "thread-1",
            "tick": 1,
            "stage": "critic",
            "causation_id": "action-1",
            "correlation_id": "thread-1",
            "extensions": {},
            "verdict": "APPROVE",
            "findings": [],
        }
        result.update(overrides)
        return result

    def test_v11_result_is_valid(self):
        _result_validator.validate(self._result())

    def test_result_without_causation_is_rejected(self):
        result = self._result()
        del result["causation_id"]
        assert not _result_validator.is_valid(result)

    def test_unsupported_schema_version_is_rejected(self):
        assert not _result_validator.is_valid(
            self._result(schema_version="9.9")
        )

    def test_wrong_message_type_is_rejected(self):
        assert not _result_validator.is_valid(
            self._result(message_type="action")
        )

    def test_unknown_top_level_field_is_rejected(self):
        assert not _result_validator.is_valid(
            self._result(unexpected="not allowed")
        )
