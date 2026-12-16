"""test_cli_dev_loop_tick.py — T9c: v5.8 tick 模式 CLI 契约.

覆盖 ae dev-loop --init/--tick/--result/--status/--resume (§B13 CLI 契约):
  - --init "req" → 第一个 action JSON (stdout)
  - --tick 无 --result → 退出码 1 + 结构化 resume 指令
  - --status → restore → 状态摘要 JSON
  - 互斥校验 (--init + --tick 不可同时)
  - 裸 ae dev-loop 无 flag 不进入旧路径

CliRunner + tmp .ae-state, 不跑真实 LLM/子进程 gate (只测 init/校验/status).
"""

from __future__ import annotations

import hashlib
import importlib
import json
import os
import signal
import subprocess
from contextlib import suppress
from pathlib import Path

import click
import pytest
from click.testing import CliRunner

from auto_engineering.cli import main
from tests.subprocess_env import build_test_subprocess_env

pytestmark = pytest.mark.usefixtures("codex_host_context")


def _last_json_line(output: str) -> dict:
    """取输出最后一非空行解析为 JSON (跳过 logging/进度 stderr 混入)."""
    lines = [ln for ln in output.strip().splitlines() if ln.strip()]
    return json.loads(lines[-1])


def _stage_native_result(
    project_root: Path,
    action: dict,
    worker: dict,
    envelope: dict,
) -> Path:
    """按宿主 Hook 的正式入口捕获并绑定原生回包。"""
    from auto_engineering.host.execution_assembler import HostExecutionAssembler

    native_path = project_root / worker["native_result_path"]
    HostExecutionAssembler(project_root).stage_native_result(
        action=action,
        worker_id=worker["worker_id"],
        native_result_file=native_path,
        raw_envelope=json.dumps(envelope, ensure_ascii=False).encode("utf-8"),
    )
    return native_path


def test_public_cli_records_host_worker_fact_without_manual_outcomes_json(
    tmp_path: Path,
) -> None:
    """公开 CLI 入口完成业务产物到宿主 outcomes 的确定性合并。"""

    (tmp_path / "pyproject.toml").write_text(
        "[project]\nname='record-fixture'\n", encoding="utf-8"
    )
    (tmp_path / "src").mkdir()
    (tmp_path / "tests").mkdir()
    runner = CliRunner()
    initialized = runner.invoke(
        main,
        ["dev-loop", "--init", "实现 X", "--project-root", str(tmp_path)],
    )
    assert initialized.exit_code == 0, initialized.output
    assert not (tmp_path / "ae.toml").exists()
    action = _last_json_line(initialized.output)

    from auto_engineering.host import HostPlatform
    from auto_engineering.host.adapters import adapter_for

    adapter = adapter_for(HostPlatform.CODEX)
    profile = adapter.profile(
        detected=adapter.capabilities,
        authorized=adapter.capabilities,
    )
    mapped = adapter.map_action(action, profile=profile).payload
    worker = mapped["host_execution"]["workers"][0]
    private_path = tmp_path / worker["outcome_path"]
    private_path.parent.mkdir(parents=True, exist_ok=True)
    private_path.write_text(json.dumps({
        "worker_id": worker["worker_id"],
        "status": "completed",
        "payload": {"plan": "按设计实现"},
        "summary": "Architect 完成规划",
    }), encoding="utf-8")

    recorded = runner.invoke(
        main,
        [
            "dev-loop", "--record-worker-outcome",
            "--worker-id", worker["worker_id"],
            "--worker-status", "completed",
            "--native-worker-handle", "codex-native-1",
            "--isolation-evidence", "fork_turns=none",
            "--project-root", str(tmp_path),
        ],
    )
    assert recorded.exit_code == 0, recorded.output
    body = _last_json_line(recorded.output)
    assert body["status"] == "worker_outcome_recorded"
    shared_path = tmp_path / mapped["host_execution"]["work_files"]["outcomes"]
    assert json.loads(shared_path.read_text(encoding="utf-8"))["outcomes"][0][
        "native_worker_handle"
    ] == "codex-native-1"


def test_finalize_missing_coordinator_preserves_completed_worker_for_recovery(
    tmp_path: Path,
) -> None:
    """Coordinator 产物缺失不能把已完成 Worker 记成协议失败或重启它。"""

    (tmp_path / "pyproject.toml").write_text(
        "[project]\nname='coordinator-recovery-fixture'\n", encoding="utf-8"
    )
    (tmp_path / "src").mkdir()
    (tmp_path / "tests").mkdir()
    runner = CliRunner()
    initialized = runner.invoke(
        main,
        ["dev-loop", "--init", "实现 X", "--project-root", str(tmp_path)],
    )
    assert initialized.exit_code == 0, initialized.output
    action = _last_json_line(initialized.output)

    from auto_engineering.host import HostPlatform
    from auto_engineering.host.adapters import adapter_for

    adapter = adapter_for(HostPlatform.CODEX)
    profile = adapter.profile(
        detected=adapter.capabilities,
        authorized=adapter.capabilities,
    )
    mapped = adapter.map_action(action, profile=profile).payload
    worker = mapped["host_execution"]["workers"][0]
    private_path = tmp_path / worker["outcome_path"]
    private_path.parent.mkdir(parents=True, exist_ok=True)
    private_path.write_text(json.dumps({
        "worker_id": worker["worker_id"],
        "status": "completed",
        "payload": {"plan": "按设计实现"},
        "summary": "Worker 已完成",
    }), encoding="utf-8")
    recorded = runner.invoke(main, [
        "dev-loop", "--record-worker-outcome",
        "--worker-id", worker["worker_id"],
        "--worker-status", "completed",
        "--native-worker-handle", "codex-native-recovery",
        "--actual-model", "unreported",
        "--isolation-evidence", "fork_turns=none",
        "--project-root", str(tmp_path),
    ])
    assert recorded.exit_code == 0, recorded.output

    work_files = mapped["host_execution"]["work_files"]
    outcomes = tmp_path / work_files["outcomes"]
    coordinator = tmp_path / work_files["coordinator_result"]
    result_file = tmp_path / work_files["result"]
    assert outcomes.is_file()
    assert not coordinator.exists()
    finalized = runner.invoke(main, [
        "dev-loop", "--finalize-result", str(outcomes),
        "--coordinator-result", str(coordinator),
        "--output-result", str(result_file),
        "--project-root", str(tmp_path),
    ])

    assert finalized.exit_code != 0
    assert "COORDINATOR_RESULT_UNAVAILABLE" in finalized.output
    from auto_engineering.host.outcome_journal import OutcomeJournal

    assert OutcomeJournal(tmp_path).load(action["message_id"]) is None
    resumed = runner.invoke(main, [
        "dev-loop", "--resume", action["thread_id"],
        "--project-root", str(tmp_path),
    ])
    assert resumed.exit_code == 0, resumed.output
    recovery = _last_json_line(resumed.output)
    assert recovery["message_id"] == action["message_id"]
    assert "spawn" not in recovery
    assert recovery["host_execution"]["recovery"]["status"] == (
        "native_outcomes_ready"
    )
    assert recovery["host_execution"]["recovery"]["coordinator_result_ready"] is False


@pytest.mark.parametrize("observation_fault", ["missing_file", "ambiguous_json"])
def test_public_cli_rejects_codex_status_only_wait_without_valid_observation(
    tmp_path: Path,
    observation_fault: str,
) -> None:
    """Codex status-only 必须有文件且内容无歧义的完成观察。"""

    (tmp_path / "pyproject.toml").write_text(
        "[project]\nname='codex-status-only-fixture'\n", encoding="utf-8"
    )
    (tmp_path / "src").mkdir()
    (tmp_path / "tests").mkdir()
    runner = CliRunner()
    initialized = runner.invoke(
        main,
        ["dev-loop", "--init", "实现 X", "--project-root", str(tmp_path)],
    )
    assert initialized.exit_code == 0, initialized.output
    action = _last_json_line(initialized.output)

    from auto_engineering.host import HostPlatform
    from auto_engineering.host.adapters import adapter_for

    adapter = adapter_for(HostPlatform.CODEX)
    profile = adapter.profile(
        detected=adapter.capabilities,
        authorized=adapter.capabilities,
    )
    mapped = adapter.map_action(action, profile=profile).payload
    worker = mapped["host_execution"]["workers"][0]
    private_path = tmp_path / worker["outcome_path"]
    private_path.parent.mkdir(parents=True, exist_ok=True)
    private_path.write_text(json.dumps({
        "worker_id": worker["worker_id"],
        "status": "completed",
        "payload": {"plan": "按设计实现"},
        "summary": "Worker 完成",
    }), encoding="utf-8")

    observed = runner.invoke(
        main,
        [
            "dev-loop", "--record-worker-observation",
            "--worker-id", worker["worker_id"],
            "--observation-status", "completed",
            "--observation-wait-attempt", "1",
            "--owner-known",
            "--observation-handle", "codex-native-status-only",
            "--project-root", str(tmp_path),
        ],
    )
    assert observed.exit_code == 0, observed.output

    observation_path = tmp_path / worker["observation_path"]
    if observation_fault == "missing_file":
        observation_path.unlink()
    else:
        observation_bytes = observation_path.read_bytes()
        ambiguous_observation = observation_bytes.replace(
            b'"native_status":"completed"',
            b'"native_status":"failed","native_status":"completed"',
        )
        assert ambiguous_observation != observation_bytes
        observation_path.write_bytes(ambiguous_observation)

    recorded = runner.invoke(
        main,
        [
            "dev-loop", "--record-worker-outcome",
            "--worker-id", worker["worker_id"],
            "--worker-status", "completed",
            "--native-worker-handle", "codex-native-status-only",
            "--native-result-file", worker["native_result_path"],
            "--native-status-only",
            "--actual-model", "unreported",
            "--isolation-evidence", "fork_turns=none",
            "--project-root", str(tmp_path),
        ],
    )
    assert recorded.exit_code != 0, recorded.output
    expected_error = (
        "WORKER_OBSERVATION_MISSING"
        if observation_fault == "missing_file"
        else "WORKER_OBSERVATION_INVALID"
    )
    assert f"{expected_error}:{worker['worker_id']}" in recorded.output
    assert not (tmp_path / mapped["host_execution"]["work_files"]["outcomes"]).exists()


def test_public_cli_routes_invalid_worker_artifact_to_failure_outcome(
    tmp_path: Path,
) -> None:
    """私有 Worker 产物非法时，公开 CLI 仍返回统一失败事实。"""

    (tmp_path / "pyproject.toml").write_text(
        "[project]\nname='invalid-worker-artifact-fixture'\n", encoding="utf-8"
    )
    (tmp_path / "src").mkdir()
    (tmp_path / "tests").mkdir()
    runner = CliRunner()
    initialized = runner.invoke(
        main,
        ["dev-loop", "--init", "实现 X", "--project-root", str(tmp_path)],
    )
    assert initialized.exit_code == 0, initialized.output
    action = _last_json_line(initialized.output)

    from auto_engineering.host import HostPlatform
    from auto_engineering.host.adapters import adapter_for

    adapter = adapter_for(HostPlatform.CLAUDE_CODE)
    profile = adapter.profile(
        detected=adapter.capabilities,
        authorized=adapter.capabilities,
    )
    mapped = adapter.map_action(action, profile=profile).payload
    worker = mapped["host_execution"]["workers"][0]
    private_path = tmp_path / worker["outcome_path"]
    private_path.parent.mkdir(parents=True, exist_ok=True)
    malformed_private = {"batch_id": "private-invalid"}
    private_path.write_text(json.dumps(malformed_private), encoding="utf-8")

    recorded = runner.invoke(
        main,
        [
            "dev-loop", "--record-worker-outcome",
            "--worker-id", worker["worker_id"],
            "--worker-status", "completed",
            "--native-worker-handle", "claude-native-1",
            "--actual-model", "sonnet",
            "--isolation-evidence", "fresh_context",
            "--native-result-file", str(tmp_path / worker["native_result_path"]),
            "--project-root", str(tmp_path),
        ],
    )

    assert recorded.exit_code == 0, recorded.output
    body = _last_json_line(recorded.output)
    assert body["status"] == "worker_outcome_recorded"
    assert body["failure_code"] == "HOST_PROTOCOL_FAILURE"
    assert body["outcome"]["status"] == "failed"
    assert body["outcome"]["payload"]["native_output_available"] is False
    diagnostics = body["outcome"]["payload"]["diagnostics"]
    assert diagnostics["action_message_id"] == action["message_id"]
    assert diagnostics["worker_id"] == worker["worker_id"]
    assert diagnostics["artifacts"][1]["source"] == "native_result"
    assert diagnostics["artifacts"][1]["exists"] is False
    assert json.loads(private_path.read_text(encoding="utf-8")) == malformed_private
    shared_path = tmp_path / mapped["host_execution"]["work_files"]["outcomes"]
    assert json.loads(shared_path.read_text(encoding="utf-8"))["outcomes"][0][
        "status"
    ] == "failed"


@pytest.mark.loop_scenario(id="R03", level="L2", evidence=["protocol_failure", "action_not_advanced"])
def test_public_cli_routes_invalid_native_business_result_to_failure_outcome(
    tmp_path: Path, scenario_evidence,
) -> None:
    """原生回包缺少结构化业务 JSON 时，不能进入 Coordinator 修复死循环。"""

    (tmp_path / "pyproject.toml").write_text(
        "[project]\nname='invalid-native-result-fixture'\n", encoding="utf-8"
    )
    (tmp_path / "src").mkdir()
    (tmp_path / "tests").mkdir()
    runner = CliRunner()
    initialized = runner.invoke(
        main,
        ["dev-loop", "--init", "实现 X", "--project-root", str(tmp_path)],
    )
    assert initialized.exit_code == 0, initialized.output
    action = _last_json_line(initialized.output)

    from auto_engineering.host import HostPlatform
    from auto_engineering.host.adapters import adapter_for

    adapter = adapter_for(HostPlatform.CLAUDE_CODE)
    profile = adapter.profile(
        detected=adapter.capabilities,
        authorized=adapter.capabilities,
    )
    mapped = adapter.map_action(action, profile=profile).payload
    worker = mapped["host_execution"]["workers"][0]
    native_path = _stage_native_result(tmp_path, mapped, worker, {
        "agentId": "claude-native-invalid",
        "status": "completed",
        "content": [{"type": "text", "text": "只返回了自然语言，没有业务 JSON"}],
    })

    recorded = runner.invoke(
        main,
        [
            "dev-loop", "--record-worker-outcome",
            "--worker-id", worker["worker_id"],
            "--worker-status", "completed",
            "--native-worker-handle", "claude-native-invalid",
            "--actual-model", "unreported",
            "--isolation-evidence", "fresh_context",
            "--native-result-file", str(native_path),
            "--project-root", str(tmp_path),
        ],
    )

    assert recorded.exit_code == 0, recorded.output
    body = _last_json_line(recorded.output)
    assert body["status"] == "worker_outcome_recorded"
    assert body["failure_code"] == "HOST_PROTOCOL_FAILURE"
    assert body["outcome"]["status"] == "failed"
    assert body["outcome"]["payload"]["native_output_available"] is True
    native_diagnostics = body["outcome"]["payload"]["diagnostics"]["artifacts"][1]
    assert native_diagnostics["exists"] is True
    assert len(native_diagnostics["sha256"]) == 16
    from auto_engineering.loop.event_store import SQLiteEventStore

    with SQLiteEventStore(tmp_path / ".ae-state" / "events.db") as events:
        active = events.load_action_snapshot(action["thread_id"])
        stream = events.load_stream(action["thread_id"])
    scenario_evidence.assert_true(
        "protocol_failure",
        body["failure_code"] == "HOST_PROTOCOL_FAILURE"
        and body["outcome"]["status"] == "failed",
    )
    scenario_evidence.assert_true(
        "action_not_advanced",
        active is not None
        and active["message_id"] == action["message_id"]
        and sum(event.event_type.value == "ActionIssued" for event in stream) == 1,
    )


@pytest.mark.loop_scenario(id="R03", level="L2")
def test_public_cli_finalize_preserves_invalid_native_failure(
    tmp_path: Path,
) -> None:
    _assert_public_cli_finalize_preserves_native_failure(tmp_path, "invalid_native")


def test_public_cli_finalizes_native_private_conflict_as_protocol_failure(
    tmp_path: Path,
) -> None:
    _assert_public_cli_finalize_preserves_native_failure(
        tmp_path, "native_private_conflict"
    )


def _assert_public_cli_finalize_preserves_native_failure(
    tmp_path: Path,
    failure_mode: str,
) -> None:
    """record 与 finalize 串联时不得把已记录失败改写成缺失结果。"""

    (tmp_path / "pyproject.toml").write_text(
        "[project]\nname='invalid-native-finalize-fixture'\n", encoding="utf-8"
    )
    (tmp_path / "src").mkdir()
    (tmp_path / "tests").mkdir()
    runner = CliRunner()
    initialized = runner.invoke(
        main,
        ["dev-loop", "--init", "实现 X", "--project-root", str(tmp_path)],
    )
    assert initialized.exit_code == 0, initialized.output
    action = _last_json_line(initialized.output)

    from auto_engineering.host import HostPlatform
    from auto_engineering.host.adapters import adapter_for

    adapter = adapter_for(HostPlatform.CLAUDE_CODE)
    profile = adapter.profile(
        detected=adapter.capabilities,
        authorized=adapter.capabilities,
    )
    mapped = adapter.map_action(action, profile=profile).payload
    worker = mapped["host_execution"]["workers"][0]
    if failure_mode == "native_private_conflict":
        private_path = tmp_path / worker["outcome_path"]
        private_path.parent.mkdir(parents=True, exist_ok=True)
        private_path.write_text(json.dumps({
            "worker_id": worker["worker_id"], "status": "completed",
            "payload": {"plan": "私有计划"}, "summary": "私有结果",
        }), encoding="utf-8")
    native_path = _stage_native_result(tmp_path, mapped, worker, {
        "agentId": "claude-native-invalid-finalize",
        "status": "completed",
        "content": [{"type": "text", "text": (
            '{"plan":"原生计划"}'
            if failure_mode == "native_private_conflict" else "只有自然语言"
        )}],
    })

    recorded = runner.invoke(main, [
        "dev-loop", "--record-worker-outcome",
        "--worker-id", worker["worker_id"],
        "--worker-status", "completed",
        "--native-worker-handle", "claude-native-invalid-finalize",
        "--actual-model", "unreported",
        "--isolation-evidence", "fresh_context",
        "--native-result-file", str(native_path),
        "--project-root", str(tmp_path),
    ])
    assert recorded.exit_code == 0, recorded.output
    assert _last_json_line(recorded.output)["failure_code"] == (
        "HOST_PROTOCOL_FAILURE"
    )

    work_files = mapped["host_execution"]["work_files"]
    coordinator = tmp_path / work_files["coordinator_result"]
    coordinator.parent.mkdir(parents=True, exist_ok=True)
    coordinator.write_text("{}", encoding="utf-8")
    result_file = tmp_path / work_files["result"]
    finalized = runner.invoke(main, [
        "dev-loop", "--finalize-result", str(coordinator),
        "--output-result", str(result_file),
        "--project-root", str(tmp_path),
    ])
    assert finalized.exit_code == 0, finalized.output
    result = _last_json_line(finalized.output)
    assert result["spawned"] is False
    assert result["spawn_error_code"] == "HOST_PROTOCOL_FAILURE"
    assert (
        "WORKER_NATIVE_RESULT_CONFLICT"
        if failure_mode == "native_private_conflict"
        else "WORKER_NATIVE_RESULT_INVALID"
    ) in result["spawn_error"]
    assert "HOST_PROTOCOL_FAILURE" in result["spawn_error"]
    assert "HOST_WORKER_OUTPUT_MISSING" not in result["spawn_error"]

    ticked = runner.invoke(main, [
        "dev-loop", "--tick", "--result", str(result_file),
        "--project-root", str(tmp_path),
    ])
    assert ticked.exit_code == 0, ticked.output
    assert _last_json_line(ticked.output)["error_code"] == (
        "HOST_PROTOCOL_RETRY_EXHAUSTED"
    )
    from auto_engineering.host.outcome_journal import OutcomeJournal
    from auto_engineering.loop.event_store import SQLiteEventStore

    journal = OutcomeJournal(tmp_path).load(action["message_id"])
    assert journal is not None
    assert journal["status"] == "protocol_failed"
    assert journal["core_error_code"] == "HOST_PROTOCOL_RETRY_EXHAUSTED"
    assert journal["result"]["spawn_error_code"] == "HOST_PROTOCOL_FAILURE"
    with SQLiteEventStore(tmp_path / ".ae-state" / "events.db") as events:
        stream = events.load_stream(action["thread_id"])
        active = events.load_action_snapshot(action["thread_id"])
    assert active is not None
    assert active["message_id"] == action["message_id"]
    assert sum(event.event_type.value == "ActionIssued" for event in stream) == 1
    assert "ResultAccepted" not in {event.event_type.value for event in stream}


def test_public_cli_rejects_replacing_captured_native_result_after_protocol_failure(
    tmp_path: Path,
) -> None:
    """协议失败后不能用同一 Action 的新正文覆盖已捕获回包。"""

    (tmp_path / "pyproject.toml").write_text(
        "[project]\nname='protocol-repair-fixture'\n", encoding="utf-8"
    )
    (tmp_path / "src").mkdir()
    (tmp_path / "tests").mkdir()
    runner = CliRunner()
    initialized = runner.invoke(
        main,
        ["dev-loop", "--init", "实现 X", "--project-root", str(tmp_path)],
    )
    assert initialized.exit_code == 0, initialized.output
    action = _last_json_line(initialized.output)

    from auto_engineering.host import HostPlatform
    from auto_engineering.host.adapters import adapter_for

    adapter = adapter_for(HostPlatform.CLAUDE_CODE)
    profile = adapter.profile(
        detected=adapter.capabilities,
        authorized=adapter.capabilities,
    )
    mapped = adapter.map_action(action, profile=profile).payload
    worker = mapped["host_execution"]["workers"][0]
    private_path = tmp_path / worker["outcome_path"]
    private_path.parent.mkdir(parents=True, exist_ok=True)
    private_path.write_text(
        json.dumps({
            "worker_id": worker["worker_id"],
            "status": "completed",
            "payload": {"verdict": "APPROVE"},
            "summary": 1,
        }),
        encoding="utf-8",
    )
    invalid_native = {
        "agentId": "claude-native-repair",
        "status": "completed",
        "content": [{"type": "text", "text": "invalid native result"}],
    }
    native_path = _stage_native_result(tmp_path, mapped, worker, invalid_native)

    first_record = runner.invoke(main, [
        "dev-loop", "--record-worker-outcome",
        "--worker-id", worker["worker_id"],
        "--worker-status", "completed",
        "--native-worker-handle", "claude-native-repair",
        "--actual-model", "unreported",
        "--isolation-evidence", "fresh_context",
        "--native-result-file", str(native_path),
        "--project-root", str(tmp_path),
    ])
    assert first_record.exit_code == 0, first_record.output
    assert _last_json_line(first_record.output)["failure_code"] == (
        "HOST_PROTOCOL_FAILURE"
    )

    from auto_engineering.host.worker_evidence_contracts import (
        HostEvidenceValidationError,
    )

    with pytest.raises(
        HostEvidenceValidationError,
        match="WORKER_NATIVE_RESULT_CONFLICT",
    ):
        _stage_native_result(tmp_path, mapped, worker, {"verdict": "APPROVE"})
    assert json.loads(native_path.read_text(encoding="utf-8")) == invalid_native


@pytest.mark.loop_scenario(id="R04", level="L2", evidence=["artifact_preserved", "no_duplicate_spawn"])
def test_public_cli_repairs_private_artifact_through_finalize_validate_tick(
    tmp_path: Path, scenario_evidence,
) -> None:
    """坏私有产物的 repair 必须真正走完 record→finalize→validate→tick。"""

    (tmp_path / "pyproject.toml").write_text(
        "[project]\nname='protocol-repair-chain-fixture'\n", encoding="utf-8"
    )
    (tmp_path / "src").mkdir()
    (tmp_path / "tests").mkdir()
    design = tmp_path / "design.md"
    design.write_text(
        "## B1 音色克隆\n\n### C1 上传\n明确上传契约。\n",
        encoding="utf-8",
    )
    runner = CliRunner()

    initialized = runner.invoke(
        main,
        [
            "dev-loop", "--init", "实现 X", "--design-doc", str(design),
            "--project-root", str(tmp_path),
        ],
    )
    assert initialized.exit_code == 0, initialized.output
    gap_action = _last_json_line(initialized.output)
    gap_files = gap_action["host_execution"]["work_files"]
    gap_coordinator = tmp_path / gap_files["coordinator_result"]
    gap_result = tmp_path / gap_files["result"]
    gap_coordinator.parent.mkdir(parents=True, exist_ok=True)
    gap_coordinator.write_text(json.dumps({
        "gaps": [],
        "section_findings": [{
            "section_ref": "§C1",
            "verdict": "clear",
            "evidence": ["上传契约明确且可验证。"],
        }],
    }, ensure_ascii=False), encoding="utf-8")
    assert runner.invoke(main, [
        "dev-loop", "--finalize-result", str(gap_coordinator),
        "--output-result", str(gap_result), "--project-root", str(tmp_path),
    ]).exit_code == 0
    assert runner.invoke(main, [
        "dev-loop", "--validate-result", str(gap_result),
        "--project-root", str(tmp_path),
    ]).exit_code == 0
    architect_action = _last_json_line(runner.invoke(main, [
        "dev-loop", "--tick", "--result", str(gap_result),
        "--project-root", str(tmp_path),
    ]).output)
    worker = architect_action["host_execution"]["workers"][0]
    work_files = architect_action["host_execution"]["work_files"]
    private_path = tmp_path / worker["outcome_path"]
    native_path = tmp_path / worker["native_result_path"]
    private_path.parent.mkdir(parents=True, exist_ok=True)
    native_path.parent.mkdir(parents=True, exist_ok=True)

    valid_payload = {
        "plan": (
            "按原设计完成上传组件的实现、测试、契约验证、类型检查、"
            "构建验收、最终交付审计，并保留完整可重放的审计证据。"
        ),
        "batch_plan": [{
            "batch_id": "B1",
            "component": "上传",
            "design_item_refs": ["C1-1"],
            "tasks": [{
                "id": "B1-T1",
                "description": "实现上传组件",
                "kind": "implementation",
                "module_ref": "上传",
                "file_targets": ["src/upload.py"],
                "depends_on": [],
            }],
        }],
        "file_list": ["src/upload.py"],
        "contracts": {},
    }
    private_path.write_text("{", encoding="utf-8")
    captured_native = {
        "worker_id": worker["worker_id"],
        "status": "completed",
        "payload": valid_payload,
        "summary": "native repair chain",
    }
    native_path = _stage_native_result(
        tmp_path, architect_action, worker, captured_native,
    )
    first_record = runner.invoke(main, [
        "dev-loop", "--record-worker-outcome",
        "--worker-id", worker["worker_id"], "--worker-status", "failed",
        "--native-worker-handle", "repair-chain-native",
            "--actual-model", "unreported", "--isolation-evidence", "fork_turns=none",
        "--native-result-file", str(native_path), "--project-root", str(tmp_path),
    ])
    assert first_record.exit_code == 0, first_record.output
    assert _last_json_line(first_record.output)["failure_code"] == (
        "HOST_PROTOCOL_FAILURE"
    )

    private_path.write_text(json.dumps({
        "status": "completed", "payload": valid_payload,
    }, ensure_ascii=False), encoding="utf-8")
    coordinator = tmp_path / work_files["coordinator_result"]
    result_file = tmp_path / work_files["result"]
    coordinator.parent.mkdir(parents=True, exist_ok=True)
    coordinator.write_text("{}", encoding="utf-8")
    finalized = runner.invoke(main, [
        "dev-loop", "--finalize-result", str(coordinator),
        "--output-result", str(result_file), "--project-root", str(tmp_path),
    ])
    assert finalized.exit_code == 0, finalized.output
    assert _last_json_line(finalized.output)["spawn_error_code"] == (
        "HOST_PROTOCOL_FAILURE"
    )
    repair_action = _last_json_line(runner.invoke(main, [
        "dev-loop", "--tick", "--result", str(result_file),
        "--project-root", str(tmp_path),
    ]).output)
    assert repair_action["host_execution"]["recovery"]["status"] == (
        "worker_artifact_repair"
    )
    assert repair_action["host_execution"]["recovery"]["spawn_permitted"] is False
    assert "spawn" not in repair_action
    assert repair_action["extensions"]["ae"]["execution_control"][
        "disposition"
    ] == "CONTINUE"

    repaired = runner.invoke(main, [
        "dev-loop", "--record-worker-outcome",
        "--worker-id", worker["worker_id"], "--worker-status", "completed",
        "--native-worker-handle", "repair-chain-native",
        "--native-result-file", str(native_path), "--actual-model", "host-model",
        "--isolation-evidence", "fork_turns=none", "--project-root", str(tmp_path),
    ])
    assert repaired.exit_code == 0, repaired.output
    assert _last_json_line(repaired.output)["outcome"]["status"] == "completed"
    assert not private_path.exists()

    repaired_coordinator = tmp_path / work_files["coordinator_result"]
    repaired_result = tmp_path / work_files["result"]
    repaired_coordinator.write_text(
        json.dumps(valid_payload, ensure_ascii=False), encoding="utf-8"
    )
    finalized = runner.invoke(main, [
        "dev-loop", "--finalize-result", str(repaired_coordinator),
        "--output-result", str(repaired_result), "--project-root", str(tmp_path),
    ])
    assert finalized.exit_code == 0, finalized.output
    validated = runner.invoke(main, [
        "dev-loop", "--validate-result", str(repaired_result),
        "--project-root", str(tmp_path),
    ])
    assert validated.exit_code == 0, validated.output
    replay_copy = tmp_path / ".ae-state" / "replay" / "accepted-result.json"
    replay_copy.parent.mkdir(parents=True, exist_ok=True)
    replay_copy.write_bytes(repaired_result.read_bytes())
    advanced = runner.invoke(main, [
        "dev-loop", "--tick", "--result", str(repaired_result),
        "--project-root", str(tmp_path),
    ])
    assert advanced.exit_code == 0, advanced.output
    next_action = _last_json_line(advanced.output)
    assert next_action["message_id"] != architect_action["message_id"]
    assert next_action["action"] != "error"
    assert next_action["extensions"]["ae"]["execution_control"][
        "disposition"
    ] == "CONTINUE"

    quarantine = list(
        (tmp_path / ".ae-state/host-runtime/worker-outcome-quarantine").glob(
            "*.json"
        )
    )
    assert len(quarantine) == 1
    from auto_engineering.host.outcome_journal import OutcomeJournal
    from auto_engineering.loop.event_store import SQLiteEventStore

    accepted = OutcomeJournal(tmp_path).load(architect_action["message_id"])
    assert accepted is not None
    assert accepted["status"] == "accepted"
    assert accepted["accepted_result_message_id"] == next_action["causation_id"]
    with SQLiteEventStore(tmp_path / ".ae-state" / "events.db") as events:
        stream = events.load_stream(architect_action["thread_id"])
        active = events.load_action_snapshot(architect_action["thread_id"])
    assert active is not None
    assert active["message_id"] == next_action["message_id"]
    assert sum(
        event.event_type.value == "ResultAccepted"
        and event.causation_id == architect_action["message_id"]
        for event in stream
    ) == 1

    replayed = runner.invoke(main, [
        "dev-loop", "--tick", "--result", str(replay_copy),
        "--project-root", str(tmp_path),
    ])
    assert replayed.exit_code == 0, replayed.output
    replayed_action = _last_json_line(replayed.output)
    assert replayed_action.get("message_id") == next_action["message_id"], replayed.output

    with SQLiteEventStore(tmp_path / ".ae-state" / "events.db") as events:
        replayed_stream = events.load_stream(architect_action["thread_id"])
        replayed_active = events.load_action_snapshot(architect_action["thread_id"])
    assert replayed_active == active
    assert len(replayed_stream) == len(stream)
    assert sum(
        event.event_type.value == "ResultAccepted"
        and event.causation_id == architect_action["message_id"]
        for event in replayed_stream
    ) == 1
    scenario_evidence.assert_true(
        "artifact_preserved",
        len(quarantine) == 1
        and accepted is not None
        and accepted["status"] == "accepted"
        and accepted["accepted_result_message_id"] == next_action["causation_id"],
    )
    scenario_evidence.assert_true(
        "no_duplicate_spawn",
        repair_action["host_execution"]["recovery"]["spawn_permitted"] is False
        and "spawn" not in repair_action
        and replayed_active == active
        and len(replayed_stream) == len(stream),
    )


def test_public_cli_fails_closed_with_structured_error_when_native_handle_is_missing(
    tmp_path: Path,
) -> None:
    """缺少原生句柄时停在宿主边界，不写共享 outcomes 或伪造完成事实。"""

    (tmp_path / "pyproject.toml").write_text(
        "[project]\nname='missing-handle-fixture'\n", encoding="utf-8"
    )
    (tmp_path / "src").mkdir()
    (tmp_path / "tests").mkdir()
    runner = CliRunner()
    initialized = runner.invoke(
        main,
        ["dev-loop", "--init", "实现 X", "--project-root", str(tmp_path)],
    )
    assert initialized.exit_code == 0, initialized.output
    action = _last_json_line(initialized.output)

    from auto_engineering.host import HostPlatform
    from auto_engineering.host.adapters import adapter_for

    adapter = adapter_for(HostPlatform.CLAUDE_CODE)
    profile = adapter.profile(
        detected=adapter.capabilities,
        authorized=adapter.capabilities,
    )
    mapped = adapter.map_action(action, profile=profile).payload
    worker = mapped["host_execution"]["workers"][0]
    private_path = tmp_path / worker["outcome_path"]
    private_path.parent.mkdir(parents=True, exist_ok=True)
    private_path.write_text(json.dumps({
        "worker_id": worker["worker_id"],
        "status": "completed",
        "payload": {"plan": "按设计实现"},
        "summary": "Architect 完成规划",
    }), encoding="utf-8")

    failed = runner.invoke(
        main,
        [
            "dev-loop", "--record-worker-outcome",
            "--worker-id", worker["worker_id"],
            "--worker-status", "completed",
            "--actual-model", "unreported",
            "--isolation-evidence", "fresh_context",
            "--project-root", str(tmp_path),
        ],
    )

    assert failed.exit_code == 1, failed.output
    body = _last_json_line(failed.output)
    assert body["error_code"] == "HOST_WORKER_ATTESTATION_MISSING"
    assert body["worker_id"] == worker["worker_id"]
    assert body["stop_reason"] == "native_worker_handle_missing"
    assert not (tmp_path / mapped["host_execution"]["work_files"]["outcomes"]).exists()


def test_public_cli_records_native_result_when_worker_did_not_write_private_outcome(
    tmp_path: Path,
) -> None:
    """原生返回漏写 outcome 时，公开 CLI 不应把可恢复问题升级为人工 Gate。"""

    (tmp_path / "pyproject.toml").write_text(
        "[project]\nname='native-result-fixture'\n", encoding="utf-8"
    )
    (tmp_path / "src").mkdir()
    (tmp_path / "tests").mkdir()
    runner = CliRunner()
    initialized = runner.invoke(
        main,
        ["dev-loop", "--init", "实现 X", "--project-root", str(tmp_path)],
    )
    assert initialized.exit_code == 0, initialized.output
    action = _last_json_line(initialized.output)

    from auto_engineering.host import HostPlatform
    from auto_engineering.host.adapters import adapter_for

    adapter = adapter_for(HostPlatform.CLAUDE_CODE)
    profile = adapter.profile(
        detected=adapter.capabilities,
        authorized=adapter.capabilities,
    )
    mapped = adapter.map_action(action, profile=profile).payload
    worker = mapped["host_execution"]["workers"][0]
    native_path = _stage_native_result(tmp_path, mapped, worker, {
        "agentId": "claude-native-1",
        "content": [{
            "type": "text",
            "text": "```json\n{\"batch_id\":\"B1\","
            "\"test_results\":{\"passed\":8}}\n```",
        }],
    })

    recorded = runner.invoke(
        main,
        [
            "dev-loop", "--record-worker-outcome",
            "--worker-id", worker["worker_id"],
            "--worker-status", "completed",
            "--native-worker-handle", "claude-native-1",
            "--native-result-file", str(native_path),
            "--actual-model", "unreported",
            "--isolation-evidence", "fresh_context",
            "--project-root", str(tmp_path),
        ],
    )
    assert recorded.exit_code == 0, recorded.output
    private = json.loads(
        (tmp_path / worker["outcome_path"]).read_text(encoding="utf-8")
    )
    assert private["worker_id"] == worker["worker_id"]
    assert private["payload"]["batch_id"] == "B1"
    assert _last_json_line(recorded.output)["status"] == "worker_outcome_recorded"


def test_public_cli_can_stage_native_result_from_stdin(
    tmp_path: Path,
) -> None:
    """宿主无需先用 shell 写临时文件即可完成同一回写边界。"""

    (tmp_path / "pyproject.toml").write_text(
        "[project]\nname='native-stdin-fixture'\n", encoding="utf-8"
    )
    (tmp_path / "src").mkdir()
    (tmp_path / "tests").mkdir()
    runner = CliRunner()
    initialized = runner.invoke(
        main,
        ["dev-loop", "--init", "实现 X", "--project-root", str(tmp_path)],
    )
    assert initialized.exit_code == 0, initialized.output
    action = _last_json_line(initialized.output)

    from auto_engineering.host import HostPlatform
    from auto_engineering.host.adapters import adapter_for

    adapter = adapter_for(HostPlatform.CLAUDE_CODE)
    profile = adapter.profile(
        detected=adapter.capabilities,
        authorized=adapter.capabilities,
    )
    mapped = adapter.map_action(action, profile=profile).payload
    worker = mapped["host_execution"]["workers"][0]
    native_result = {
        "agentId": "claude-native-stdin-1",
        "content": [{
            "type": "text",
            "text": "```json\n{\"batch_id\":\"B1\","
            "\"test_results\":{\"passed\":9}}\n```",
        }],
    }

    recorded = runner.invoke(
        main,
        [
            "dev-loop", "--record-worker-outcome",
            "--worker-id", worker["worker_id"],
            "--worker-status", "completed",
            "--native-worker-handle", "claude-native-stdin-1",
            "--native-result-file", worker["native_result_path"],
            "--native-result-stdin",
            "--actual-model", "unreported",
            "--isolation-evidence", "fresh_context",
            "--project-root", str(tmp_path),
        ],
        input=json.dumps(native_result, ensure_ascii=False),
    )

    assert recorded.exit_code == 0, recorded.output
    native_path = tmp_path / worker["native_result_path"]
    assert json.loads(native_path.read_text(encoding="utf-8")) == native_result
    private = json.loads(
        (tmp_path / worker["outcome_path"]).read_text(encoding="utf-8")
    )
    assert private["payload"]["test_results"]["passed"] == 9


def test_tick_preflight_projects_attestation_repair_before_worker_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """宿主漏回写不能先消耗 Core 的 Worker 失败预算。"""
    from auto_engineering.cli.dev_loop import (
        _project_submitted_worker_failure_recovery,
    )
    from auto_engineering.host.path_contract import worker_outcome_path
    from auto_engineering.host.spawn_contract import WorkerInvocationSpec

    for key in (
        "AE_HOST_PLATFORM",
        "CODEX_THREAD_ID",
        "CODEX_SESSION_ID",
        "CLAUDE_CODE_SESSION_ID",
        "CLAUDE_SESSION_ID",
    ):
        monkeypatch.delenv(key, raising=False)

    invocation = WorkerInvocationSpec(
        worker_id="architect-0",
        role="architect",
        prompt_ref=".ae-state/effects/prompt/worker.txt",
        prompt_sha256="a" * 64,
        requested_effort="xhigh",
        isolation="fresh_context",
        capabilities={
            "may_drive_loop": False,
            "may_spawn_workers": False,
        },
        receipt_path=".ae-state/spawn-proofs/architect-0.json",
        outcome_path=".ae-state/host-runtime/worker-outcomes/architect-0.json",
    )
    invocation = WorkerInvocationSpec(
        **{
            **invocation.to_dict(),
            "outcome_path": worker_outcome_path(
                "architect-action-preflight", "architect-0", 1
            ),
        }
    )
    action = {
        "schema_version": "1.1",
        "message_id": "architect-action-preflight",
        "thread_id": "thread-preflight",
        "stage": "architect",
        "action": "architect",
        "project_root": str(tmp_path),
        "execution_generation": 1,
        "spawn": {
            "contract_version": "1.0",
            "count": 1,
            "parallel": False,
            "effort": "xhigh",
            "invocations": [invocation.to_dict()],
        },
        "host_execution": {
            "platform": "codex",
            "workers": [{
                "worker_id": invocation.worker_id,
                "outcome_path": invocation.outcome_path,
                "record_worker_outcome": {
                    "argv_template": ["runner", "--record-worker-outcome"],
                },
            }],
            "work_files": {
                "outcomes": ".ae-state/host-runtime/work/a/outcomes.json",
                "coordinator_result": (
                    ".ae-state/host-runtime/work/a/coordinator-result.json"
                ),
                "result": ".ae-state/host-runtime/work/a/result.json",
            },
        },
    }
    private_path = tmp_path / invocation.outcome_path
    private_path.parent.mkdir(parents=True, exist_ok=True)
    private_path.write_text(json.dumps({
        "worker_id": invocation.worker_id,
        "status": "completed",
        "payload": {"plan": "按设计实现"},
        "summary": "Architect 已完成规划",
    }), encoding="utf-8")
    journal_path = (
        tmp_path / ".ae-state/host-runtime/outcomes/"
        / f"{action['message_id']}.json"
    )
    journal_path.parent.mkdir(parents=True, exist_ok=True)
    journal_path.write_text(
        json.dumps({"status": "worker_failed", "failure_attempt": 2}),
        encoding="utf-8",
    )

    recovered = _project_submitted_worker_failure_recovery(
        action=action,
        submitted_result={
            "spawned": False,
            "spawn_error_code": "HOST_WORKER_FAILED",
            "spawn_retry_attempt": 1,
        },
        root=tmp_path,
    )

    assert recovered is not None
    assert recovered["host_execution"]["recovery"]["status"] == (
        "worker_attestation_pending"
    )
    assert recovered["host_execution"]["recovery"]["spawn_permitted"] is False
    assert "spawn" not in recovered
    assert recovered["host_execution"]["recovery"]["record_plan"]["count"] == 1


@pytest.mark.parametrize(
    "submitted_error_code",
    ["HOST_WORKER_FAILED", "HOST_PROTOCOL_FAILURE", "HOST_WORKER_OUTPUT_INVALID"],
)
def test_tick_preflight_projects_native_result_repair_before_worker_failure(
    tmp_path: Path,
    submitted_error_code: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """原生回包已落盘但漏调用 record 时不得消费 Worker 失败预算。"""
    from auto_engineering.cli.dev_loop import (
        _project_submitted_worker_failure_recovery,
    )
    from auto_engineering.host.action_mapper_contracts import worker_fencing_token
    from auto_engineering.host.path_contract import (
        worker_native_result_path,
        worker_outcome_path,
    )
    from auto_engineering.host.runtime_driver import fencing_token_for
    from auto_engineering.host.spawn_contract import WorkerInvocationSpec

    for key in (
        "AE_HOST_PLATFORM",
        "CODEX_THREAD_ID",
        "CODEX_SESSION_ID",
        "CLAUDE_CODE_SESSION_ID",
        "CLAUDE_SESSION_ID",
    ):
        monkeypatch.delenv(key, raising=False)

    invocation = WorkerInvocationSpec(
        worker_id="architect-0",
        role="architect",
        prompt_ref=".ae-state/effects/prompt/worker.txt",
        prompt_sha256="b" * 64,
        requested_effort="xhigh",
        isolation="fresh_context",
        capabilities={
            "may_drive_loop": False,
            "may_spawn_workers": False,
        },
        receipt_path=".ae-state/spawn-proofs/architect-0.json",
        outcome_path=worker_outcome_path("native-result-repair", "architect-0", 1),
    )
    native_ref = worker_native_result_path(
        "native-result-repair", "architect-0", 1
    )
    action = {
        "schema_version": "1.1",
        "message_id": "native-result-repair",
        "thread_id": "thread-native-result-repair",
        "stage": "architect",
        "action": "architect",
        "project_root": str(tmp_path),
        "execution_generation": 1,
        "fencing_token": fencing_token_for(
            "native-result-repair", "session-a", 1
        ),
        "spawn": {
            "contract_version": "1.0",
            "count": 1,
            "parallel": False,
            "effort": "xhigh",
            "invocations": [invocation.to_dict()],
        },
        "host_execution": {
            "platform": "claude-code",
            "workers": [{
                "worker_id": invocation.worker_id,
                "execution_generation": 1,
                "fencing_token": worker_fencing_token(
                    "native-result-repair", invocation.worker_id, 1
                ),
                "outcome_path": invocation.outcome_path,
                "native_result_path": native_ref,
                "record_worker_outcome": {
                    "argv_template": ["runner", "--record-worker-outcome"],
                },
            }],
            "work_files": {
                "outcomes": ".ae-state/host-runtime/work/a/outcomes.json",
                "coordinator_result": (
                    ".ae-state/host-runtime/work/a/coordinator-result.json"
                ),
                "result": ".ae-state/host-runtime/work/a/result.json",
            },
        },
    }
    native_path = tmp_path / native_ref
    native_path.parent.mkdir(parents=True, exist_ok=True)
    private_path = tmp_path / invocation.outcome_path
    private_path.parent.mkdir(parents=True, exist_ok=True)
    private_path.write_text(
        json.dumps({"status": "completed", "payload": {"retrieval_status": "success"}}),
        encoding="utf-8",
    )
    _stage_native_result(tmp_path, action, {
        "worker_id": invocation.worker_id,
        "native_result_path": native_ref,
    }, {"retrieval_status": "success", "result": "structured"})
    if submitted_error_code in {"HOST_PROTOCOL_FAILURE", "HOST_WORKER_OUTPUT_INVALID"}:
        outcomes_path = tmp_path / action["host_execution"]["work_files"]["outcomes"]
        outcomes_path.parent.mkdir(parents=True, exist_ok=True)
        outcomes_path.write_text(json.dumps({
            "outcomes": [{
                "worker_id": invocation.worker_id,
                "native_worker_handle": "native-handle",
                "status": "failed",
                "payload": {
                    "error_code": "HOST_WORKER_OUTPUT_INVALID",
                    "native_output_available": True,
                },
                "summary": "HOST_WORKER_OUTPUT_INVALID",
                "actual_model": "host-model",
                "isolation_evidence": "fresh_context",
            }],
        }), encoding="utf-8")

    recovered = _project_submitted_worker_failure_recovery(
        action=action,
        submitted_result={
            "spawned": False,
            "spawn_error_code": submitted_error_code,
            "spawn_retry_attempt": 1,
        },
        root=tmp_path,
    )

    assert recovered is not None
    assert recovered["host_execution"]["recovery"]["status"] == (
        "worker_artifact_repair"
    )
    assert recovered["host_execution"]["recovery"]["detail"] == (
        "private_artifact_invalid_native_result_available"
    )
    assert recovered["host_execution"]["recovery"]["required_operation"] == (
        "repair_worker_artifact_then_finalize"
    )
    assert recovered["host_execution"]["recovery"]["spawn_permitted"] is False
    assert "spawn" not in recovered
    assert recovered["host_execution"]["recovery"]["record_plan"]["count"] == 1

    diagnostics = recovered["host_execution"]["recovery"]["diagnostics"]
    assert diagnostics == {
        "action_message_id": "native-result-repair",
        "execution_generation": 1,
        "missing_fields": ["summary", "worker_id"],
        "source_artifact_types": ["private_worker_artifact", "bound_native_result"],
        "artifacts": [
            {
                "source": "private_worker_artifact",
                "path": invocation.outcome_path,
                "sha256": hashlib.sha256(private_path.read_bytes()).hexdigest()[:16],
            },
            {
                "source": "bound_native_result",
                "path": native_ref,
                "sha256": hashlib.sha256(native_path.read_bytes()).hexdigest()[:16],
            },
        ],
        "recovery_decision": "repair_from_bound_native_result",
    }
    from auto_engineering.cli.compact_action_view import compact_host_action

    compact = compact_host_action(recovered, tmp_path)
    assert compact["host_execution"]["recovery"]["diagnostics"] == diagnostics


def test_tick_preflight_recovers_all_ready_native_results_for_multi_worker_action(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from importlib import import_module

    dev_loop = import_module("auto_engineering.cli.dev_loop")
    from auto_engineering.cli.dev_loop import (
        _project_submitted_worker_failure_recovery,
    )
    from auto_engineering.host.action_mapper_contracts import worker_fencing_token
    from auto_engineering.host.path_contract import (
        worker_native_result_path,
        worker_outcome_path,
    )
    from auto_engineering.host.runtime_driver import fencing_token_for
    from auto_engineering.host.spawn_contract import WorkerInvocationSpec

    action_id = "multi-native-result-recovery"
    worker_ids = ["architect-0", "architect-1"]
    invocations = []
    templates = []
    for worker_id in worker_ids:
        invocation = WorkerInvocationSpec(
            worker_id=worker_id,
            role="architect",
            prompt_ref=f".ae-state/effects/prompt/{worker_id}.txt",
            prompt_sha256="c" * 64,
            requested_effort="xhigh",
            isolation="fresh_context",
            capabilities={"may_drive_loop": False, "may_spawn_workers": False},
            receipt_path=f".ae-state/spawn-proofs/{worker_id}.json",
            outcome_path=worker_outcome_path(action_id, worker_id, 1),
        )
        native_ref = worker_native_result_path(action_id, worker_id, 1)
        invocations.append(invocation.to_dict())
        templates.append({
            "worker_id": worker_id,
            "execution_generation": 1,
            "fencing_token": worker_fencing_token(action_id, worker_id, 1),
            "outcome_path": invocation.outcome_path,
            "native_result_path": native_ref,
        })
        native_path = tmp_path / native_ref
        native_path.parent.mkdir(parents=True, exist_ok=True)
        native_path.write_text(
            json.dumps({"verdict": f"APPROVE-{worker_id}"}),
            encoding="utf-8",
        )

    action = {
        "schema_version": "1.1",
        "message_id": action_id,
        "thread_id": "thread-multi-native-result-recovery",
        "stage": "architect",
        "action": "architect",
        "project_root": str(tmp_path),
        "execution_generation": 1,
        "fencing_token": fencing_token_for(action_id, "session-a", 1),
        "spawn": {
            "contract_version": "1.0",
            "count": len(invocations),
            "parallel": True,
            "effort": "xhigh",
            "invocations": invocations,
        },
        "host_execution": {
            "platform": "claude-code",
            "workers": templates,
            "work_files": {
                "outcomes": ".ae-state/host-runtime/work/a/outcomes.json",
                "coordinator_result": (
                    ".ae-state/host-runtime/work/a/coordinator-result.json"
                ),
                "result": ".ae-state/host-runtime/work/a/result.json",
            },
        },
    }
    monkeypatch.setattr(
        dev_loop,
        "_map_bound_action_for_host",
        lambda candidate, _root, **_kwargs: candidate,
    )
    from auto_engineering.host.worker_artifact_repair import (
        bound_native_result_path_is_valid,
        path_has_symlink_component,
    )

    assert bound_native_result_path_is_valid(
        action=action,
        template=templates[0],
        worker_id=worker_ids[0],
        native_ref=templates[0]["native_result_path"],
    )
    assert not path_has_symlink_component(
        tmp_path, templates[0]["native_result_path"]
    )
    from auto_engineering.cli.native_result_recovery import native_result_worker_ids

    assert native_result_worker_ids(
        action["host_execution"],
        action=action,
        root=tmp_path,
        root_bound_path_fn=lambda path, root: root / path,
    ) == worker_ids
    recovered = _project_submitted_worker_failure_recovery(
        action=action,
        submitted_result={
            "spawned": False,
            "spawn_error_code": "HOST_WORKER_FAILED",
            "spawn_retry_attempt": 1,
        },
        root=tmp_path,
    )

    assert recovered is not None
    assert "spawn" not in recovered
    assert recovered["host_execution"]["recovery"]["spawn_permitted"] is False
    assert recovered["host_execution"]["recovery"]["worker_ids"] == worker_ids
    assert recovered["host_execution"]["recovery"]["record_plan"]["count"] == 2
    assert "recovery.worker_ids 中每个 Worker" in recovered["instruction"]

    second_native_path = tmp_path / templates[1]["native_result_path"]
    second_native_path.write_text('{"result":"invalid"}', encoding="utf-8")
    partially_recovered = _project_submitted_worker_failure_recovery(
        action=action,
        submitted_result={
            "spawned": False,
            "spawn_error_code": "HOST_WORKER_FAILED",
            "spawn_retry_attempt": 1,
        },
        root=tmp_path,
    )
    assert partially_recovered is not None
    assert partially_recovered["host_execution"]["recovery"]["worker_ids"] == [
        worker_ids[0]
    ]
    assert partially_recovered["host_execution"]["recovery"]["record_plan"]["count"] == 2

    first_native_path = tmp_path / templates[0]["native_result_path"]
    first_native_path.write_text('{"result":"invalid"}', encoding="utf-8")
    assert _project_submitted_worker_failure_recovery(
        action=action,
        submitted_result={
            "spawned": False,
            "spawn_error_code": "HOST_WORKER_FAILED",
            "spawn_retry_attempt": 1,
        },
        root=tmp_path,
    ) is None



def test_public_init_blocks_any_older_unfinished_event_thread(
    tmp_path: Path,
) -> None:
    """较新的终态 thread 不能掩盖较早的未终态 thread。"""

    from auto_engineering.loop.event_store import SQLiteEventStore
    from auto_engineering.loop.events import LoopEvent, LoopEventType

    def append_event(thread_id: str, event_type: LoopEventType, payload: dict) -> None:
        events.append([LoopEvent.create(
            thread_id=thread_id,
            sequence=events.next_sequence(thread_id),
            event_type=event_type,
            payload=payload,
            correlation_id=thread_id,
        )])

    state_dir = tmp_path / ".ae-state"
    state_dir.mkdir()
    with SQLiteEventStore(state_dir / "events.db") as events:
        append_event("unfinished-thread", LoopEventType.LOOP_INITIALIZED, {})
        append_event("finished-thread", LoopEventType.LOOP_INITIALIZED, {})
        append_event("finished-thread", LoopEventType.LOOP_COMPLETED, {})

    result = CliRunner().invoke(
        main,
        ["dev-loop", "--init", "实现 X", "--project-root", str(tmp_path)],
    )

    assert result.exit_code != 0
    assert "PROJECT_THREAD_ACTIVE" in result.output
    assert "unfinished-thread" in result.output


def test_worker_execution_identity_rejects_stop_report_from_other_host_platform(
    tmp_path, monkeypatch
) -> None:
    """不同宿主即使 session id 相同，也不能互相证明 owner 已终止。"""
    from dataclasses import replace

    from auto_engineering.cli.dev_loop import _bind_worker_execution_identity
    from auto_engineering.cli.host_worker_ownership import (
        ExecutionOwnershipUncertainError,
    )
    from auto_engineering.host.runtime_driver import HostRunLease, HostRunLeaseStore
    from auto_engineering.host.stop_report import (
        HostStopReport,
        HostStopReportStore,
    )

    monkeypatch.setenv("AE_HOST_PLATFORM", "codex")
    monkeypatch.setenv("CODEX_THREAD_ID", "platform-thread")
    monkeypatch.setenv("CODEX_SESSION_ID", "shared-session-id")
    action = {
        "message_id": "platform-action",
        "thread_id": "platform-thread",
        "spawn": {"invocations": []},
        "extensions": {"ae": {"runtime": {"build_id": "build-1"}}},
    }
    bound = _bind_worker_execution_identity(action, tmp_path)
    lease_action = {
        **bound,
        "extensions": {
            "ae": {
                "execution_control": {
                    "schema_version": "1.0",
                    "disposition": "CONTINUE",
                    "continuation_required": True,
                    "yield_allowed": False,
                    "allowed_stop_reasons": [],
                },
                "runtime": {"build_id": "build-1"},
            }
        },
    }
    lease = HostRunLease.from_action(
        lease_action,
        platform="codex",
        host_session_id="shared-session-id",
    )
    HostRunLeaseStore(tmp_path).save(lease)
    report = HostStopReport.from_lease(
        lease,
        event_name="SessionEnd",
        termination_category="session_ended_with_continue",
        reason="session ended",
        lease_cleared=True,
    )
    HostStopReportStore(tmp_path).save(replace(report, platform="claude-code"))

    monkeypatch.setenv("CODEX_SESSION_ID", "new-codex-session")
    with pytest.raises(ExecutionOwnershipUncertainError) as error:
        _bind_worker_execution_identity(action, tmp_path)

    assert error.value.owner_uncertain is True
    assert error.value.owner_session_id == "shared-session-id"


def test_worker_execution_identity_reuses_same_session_and_rotates_on_takeover(
    tmp_path, monkeypatch
) -> None:
    from auto_engineering.cli.dev_loop import _bind_worker_execution_identity
    from auto_engineering.host.runtime_driver import (
        HostRunLease,
        HostRunLeaseStore,
    )
    from auto_engineering.host.stop_report import handle_host_session_end

    monkeypatch.setenv("AE_HOST_PLATFORM", "codex")
    monkeypatch.setenv("CODEX_THREAD_ID", "session-a")
    monkeypatch.setenv("CODEX_SESSION_ID", "session-a")
    action = {
        "message_id": "action-fence",
        "thread_id": "thread-fence",
        "spawn": {"invocations": []},
        "extensions": {"ae": {"runtime": {"build_id": "build-1"}}},
    }

    first = _bind_worker_execution_identity(action, tmp_path)
    lease_action = {
        **first,
        "extensions": {
            "ae": {
                "execution_control": {
                    "schema_version": "1.0",
                    "disposition": "CONTINUE",
                    "continuation_required": True,
                    "yield_allowed": False,
                    "allowed_stop_reasons": [],
                },
                "runtime": {"build_id": "build-1"},
            }
        },
    }
    HostRunLeaseStore(tmp_path).save(HostRunLease.from_action(
        lease_action,
        platform="codex",
        host_session_id="session-a",
    ))
    same_session = _bind_worker_execution_identity(action, tmp_path)
    assert handle_host_session_end(
        tmp_path, {"hook_event_name": "HostProcessExit", "session_id": "session-a"}
    )["lease_cleared"] is True
    monkeypatch.setenv("CODEX_THREAD_ID", "session-b")
    monkeypatch.setenv("CODEX_SESSION_ID", "session-b")
    takeover = _bind_worker_execution_identity(action, tmp_path)

    assert same_session["execution_generation"] == 1
    assert takeover["execution_generation"] == 2
    assert same_session["fencing_token"] != takeover["fencing_token"]


def test_worker_execution_identity_does_not_reuse_cross_platform_session_id(
    tmp_path, monkeypatch
) -> None:
    """跨宿主平台不能仅凭相同 session 字符串继承活动租约。"""
    from auto_engineering.cli.dev_loop import _bind_worker_execution_identity
    from auto_engineering.cli.host_worker_ownership import (
        ExecutionOwnershipUncertainError,
    )
    from auto_engineering.host.runtime_driver import HostRunLease, HostRunLeaseStore

    action = {
        "message_id": "cross-platform-action",
        "thread_id": "cross-platform-thread",
        "spawn": {"invocations": []},
        "extensions": {"ae": {"runtime": {"build_id": "build-1"}}},
    }
    monkeypatch.setenv("AE_HOST_PLATFORM", "codex")
    monkeypatch.setenv("CODEX_THREAD_ID", "cross-platform-thread")
    monkeypatch.setenv("CODEX_SESSION_ID", "shared-session-id")
    first = _bind_worker_execution_identity(action, tmp_path)
    lease_action = {
        **first,
        "extensions": {
            "ae": {
                "execution_control": {
                    "schema_version": "1.0",
                    "disposition": "CONTINUE",
                    "continuation_required": True,
                    "yield_allowed": False,
                    "allowed_stop_reasons": [],
                },
                "runtime": {"build_id": "build-1"},
            }
        },
    }
    HostRunLeaseStore(tmp_path).save(HostRunLease.from_action(
        lease_action,
        platform="codex",
        host_session_id="shared-session-id",
    ))

    monkeypatch.setenv("AE_HOST_PLATFORM", "claude-code")
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "shared-session-id")
    with pytest.raises(ExecutionOwnershipUncertainError) as error:
        _bind_worker_execution_identity(action, tmp_path)

    assert error.value.owner_uncertain is True
    assert error.value.owner_session_id == "shared-session-id"


@pytest.mark.parametrize("mismatch", ["thread_id", "build_id"])
def test_worker_execution_identity_rejects_same_session_lease_identity_mismatch(
    tmp_path, monkeypatch, mismatch: str
) -> None:
    """相同 Action/Session 字符串不能掩盖 lease 的线程或 Build 错绑。"""
    from auto_engineering.cli.dev_loop import _bind_worker_execution_identity
    from auto_engineering.cli.host_worker_ownership import (
        ExecutionOwnershipUncertainError,
    )
    from auto_engineering.host.runtime_driver import HostRunLease, HostRunLeaseStore

    monkeypatch.setenv("AE_HOST_PLATFORM", "codex")
    monkeypatch.setenv("CODEX_THREAD_ID", "current-thread")
    monkeypatch.setenv("CODEX_SESSION_ID", "shared-session-id")
    action = {
        "message_id": "identity-mismatch-action",
        "thread_id": "current-thread",
        "spawn": {"invocations": []},
        "extensions": {"ae": {"runtime": {"build_id": "build-current"}}},
    }
    bound_action = _bind_worker_execution_identity(action, tmp_path)
    lease_action = {
        **bound_action,
        "extensions": {
            "ae": {
                "execution_control": {
                    "schema_version": "1.0",
                    "disposition": "CONTINUE",
                    "continuation_required": True,
                    "yield_allowed": False,
                    "allowed_stop_reasons": [],
                },
                "runtime": {
                    "build_id": (
                        "build-stale" if mismatch == "build_id" else "build-current"
                    )
                },
            }
        },
    }
    if mismatch == "thread_id":
        lease_action["thread_id"] = "stale-thread"
    HostRunLeaseStore(tmp_path).save(HostRunLease.from_action(
        lease_action,
        platform="codex",
        host_session_id="shared-session-id",
    ))

    with pytest.raises(ExecutionOwnershipUncertainError) as error:
        _bind_worker_execution_identity(action, tmp_path)

    assert error.value.owner_uncertain is True
    assert error.value.owner_session_id == "shared-session-id"


@pytest.mark.loop_scenario(id="R09", level="L1")
def test_worker_execution_identity_reuses_fact_generation_during_native_recovery(
    tmp_path, monkeypatch
) -> None:
    """跨宿主接管时，已有 native-result 必须继续绑定原代路径。"""
    from auto_engineering.cli.dev_loop import _bind_worker_execution_identity
    from auto_engineering.host.path_contract import worker_native_result_path
    from auto_engineering.host.runtime_driver import HostRunLease, HostRunLeaseStore
    from auto_engineering.host.stop_report import handle_host_session_end

    monkeypatch.setenv("AE_HOST_PLATFORM", "claude-code")
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "session-a")
    action = {
        "message_id": "action-native-recovery",
        "thread_id": "thread-native-recovery",
        "spawn": {"invocations": [{"worker_id": "architect-0"}]},
        "extensions": {"ae": {"runtime": {"build_id": "build-1"}}},
    }
    first = _bind_worker_execution_identity(action, tmp_path)
    lease_action = {
        **first,
        "extensions": {
            "ae": {
                "execution_control": {
                    "schema_version": "1.0",
                    "disposition": "CONTINUE",
                    "continuation_required": True,
                    "yield_allowed": False,
                    "allowed_stop_reasons": [],
                },
                "runtime": {"build_id": "build-1"},
            }
        },
    }
    HostRunLeaseStore(tmp_path).save(HostRunLease.from_action(
        lease_action,
        platform="claude-code",
        host_session_id="session-a",
    ))
    assert handle_host_session_end(
        tmp_path, {"hook_event_name": "HostProcessExit", "session_id": "session-a"}
    )["lease_cleared"] is True
    native_path = tmp_path / worker_native_result_path(
        action["message_id"], "architect-0", 1,
    )
    native_path.parent.mkdir(parents=True, exist_ok=True)
    native_path.write_text(
        json.dumps({"plan": "已完成"}),
        encoding="utf-8",
    )

    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "session-b")
    takeover = _bind_worker_execution_identity(action, tmp_path)

    assert takeover["execution_generation"] == 1
    assert takeover["fencing_token"] != first["fencing_token"]


def test_worker_execution_identity_waits_for_owner_termination_before_takeover(
    tmp_path, monkeypatch
) -> None:
    """Worker 已终态仍不足以证明旧 Coordinator 已退出。"""
    from auto_engineering.cli.dev_loop import _bind_worker_execution_identity
    from auto_engineering.host.action_mapper_contracts import worker_fencing_token
    from auto_engineering.host.path_contract import worker_native_result_path
    from auto_engineering.host.runtime_driver import HostRunLease, HostRunLeaseStore
    from auto_engineering.host.worker_observation import WorkerObservationRecord
    from auto_engineering.host.worker_observation_store import WorkerObservationStore

    monkeypatch.setenv("AE_HOST_PLATFORM", "claude-code")
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "session-a")
    action = {
        "message_id": "action-invalid-native-takeover",
        "thread_id": "thread-invalid-native-takeover",
        "spawn": {"invocations": [{"worker_id": "developer-0"}]},
    }
    first = _bind_worker_execution_identity(action, tmp_path)
    lease_action = {
        **first,
        "extensions": {
            "ae": {
                "execution_control": {
                    "schema_version": "1.0",
                    "disposition": "CONTINUE",
                    "continuation_required": True,
                    "yield_allowed": False,
                    "allowed_stop_reasons": [],
                },
                "runtime": {"build_id": "build-1"},
            }
        },
    }
    HostRunLeaseStore(tmp_path).save(HostRunLease.from_action(
        lease_action,
        platform="claude-code",
        host_session_id="session-a",
    ))
    native_path = tmp_path / worker_native_result_path(
        action["message_id"], "developer-0", 1,
    )
    native_path.parent.mkdir(parents=True, exist_ok=True)
    native_path.write_text("{}", encoding="utf-8")
    WorkerObservationStore(tmp_path).save(WorkerObservationRecord(
        schema_version="1.0",
        action_message_id=action["message_id"],
        worker_id="developer-0",
        execution_generation=1,
        fencing_token=worker_fencing_token(
            action["message_id"], "developer-0", 1
        ),
        observed_at="2026-10-04T00:00:00Z",
        native_status="failed",
        wait_attempt=3,
        owner_known=True,
        native_worker_handle="native-developer-0",
    ))

    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "session-b")
    from auto_engineering.cli.host_worker_ownership import (
        ExecutionOwnershipUncertainError,
    )

    with pytest.raises(ExecutionOwnershipUncertainError) as error:
        _bind_worker_execution_identity(action, tmp_path)

    assert first["execution_generation"] == 1
    assert error.value.generation == 1
    assert error.value.owner_uncertain is True
    assert error.value.owner_session_id == "session-a"


def test_worker_execution_identity_waits_without_owner_report_after_lease_cleanup(
    tmp_path, monkeypatch
) -> None:
    """租约已清理且没有 owner 终止报告时，Worker 终态仍不可升代。"""
    from auto_engineering.cli.dev_loop import _bind_worker_execution_identity
    from auto_engineering.host.action_mapper_contracts import worker_fencing_token
    from auto_engineering.host.path_contract import worker_native_result_path
    from auto_engineering.host.worker_observation import WorkerObservationRecord
    from auto_engineering.host.worker_observation_store import WorkerObservationStore

    monkeypatch.setenv("AE_HOST_PLATFORM", "codex")
    monkeypatch.setenv("CODEX_THREAD_ID", "new-session")
    monkeypatch.setenv("CODEX_SESSION_ID", "new-session")
    action = {
        "message_id": "action-invalid-native-no-lease",
        "thread_id": "thread-invalid-native-no-lease",
        "spawn": {"invocations": [{"worker_id": "developer-0"}]},
    }
    native_path = tmp_path / worker_native_result_path(
        action["message_id"], "developer-0", 1,
    )
    native_path.parent.mkdir(parents=True, exist_ok=True)
    native_path.write_text("[]", encoding="utf-8")
    WorkerObservationStore(tmp_path).save(WorkerObservationRecord(
        schema_version="1.0",
        action_message_id=action["message_id"],
        worker_id="developer-0",
        execution_generation=1,
        fencing_token=worker_fencing_token(
            action["message_id"], "developer-0", 1
        ),
        observed_at="2026-10-04T00:00:00Z",
        native_status="failed",
        wait_attempt=3,
        owner_known=True,
        native_worker_handle="native-developer-0",
    ))

    from auto_engineering.cli.host_worker_ownership import (
        ExecutionOwnershipUncertainError,
    )

    with pytest.raises(ExecutionOwnershipUncertainError) as error:
        _bind_worker_execution_identity(action, tmp_path)

    assert error.value.generation == 1
    assert error.value.owner_uncertain is True


def test_worker_retry_after_failure_journal_gets_new_stable_generation(
    tmp_path, monkeypatch
) -> None:
    from auto_engineering.cli.dev_loop import _bind_worker_execution_identity

    monkeypatch.setenv("AE_HOST_PLATFORM", "codex")
    monkeypatch.setenv("CODEX_THREAD_ID", "session-a")
    monkeypatch.setenv("CODEX_SESSION_ID", "session-a")
    action = {
        "message_id": "action-retry-generation",
        "thread_id": "thread-retry-generation",
        "spawn": {"invocations": []},
    }
    first = _bind_worker_execution_identity(action, tmp_path)
    journal = tmp_path / ".ae-state/host-runtime/outcomes/action-retry-generation.json"
    journal.parent.mkdir(parents=True, exist_ok=True)
    journal.write_text(
        json.dumps({"status": "worker_failed", "failure_attempt": 1}),
        encoding="utf-8",
    )

    retry = _bind_worker_execution_identity(action, tmp_path)
    retry_read = _bind_worker_execution_identity(action, tmp_path)
    preflight = _bind_worker_execution_identity(
        action, tmp_path, include_failure_journal=False
    )
    assert first["execution_generation"] == 1
    assert retry["execution_generation"] == 2
    assert retry_read["execution_generation"] == 2
    assert preflight["execution_generation"] == 1
    assert retry["fencing_token"] != first["fencing_token"]


def test_worker_retry_ignores_invalid_prior_native_artifact(
    tmp_path, monkeypatch
) -> None:
    """非法旧 native 回包不能占住重试代际并制造 outcomes 冲突。"""
    from auto_engineering.cli.dev_loop import _bind_worker_execution_identity
    from auto_engineering.host.action_mapper_contracts import worker_fencing_token
    from auto_engineering.host.path_contract import worker_native_result_path
    from auto_engineering.host.runtime_driver import HostRunLease, HostRunLeaseStore
    from auto_engineering.host.worker_observation import WorkerObservationRecord
    from auto_engineering.host.worker_observation_store import WorkerObservationStore

    monkeypatch.setenv("AE_HOST_PLATFORM", "claude-code")
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "session-a")
    action = {
        "message_id": "action-invalid-native-retry",
        "thread_id": "thread-invalid-native-retry",
        "spawn": {"invocations": [{"worker_id": "developer-0"}]},
        "extensions": {"ae": {"runtime": {"build_id": "build-1"}}},
    }
    first = _bind_worker_execution_identity(action, tmp_path)
    lease_action = {
        **first,
        "extensions": {
            "ae": {
                "execution_control": {
                    "schema_version": "1.0",
                    "disposition": "CONTINUE",
                    "continuation_required": True,
                    "yield_allowed": False,
                    "allowed_stop_reasons": [],
                },
                "runtime": {"build_id": "build-1"},
            }
        },
    }
    HostRunLeaseStore(tmp_path).save(HostRunLease.from_action(
        lease_action,
        platform="claude-code",
        host_session_id="session-a",
    ))
    native_path = tmp_path / worker_native_result_path(
        action["message_id"], "developer-0", 1,
    )
    native_path.parent.mkdir(parents=True, exist_ok=True)
    native_path.write_text(json.dumps({
        "status": "completed",
        "content": [{"type": "text", "text": "not a business JSON"}],
    }), encoding="utf-8")
    journal = tmp_path / ".ae-state/host-runtime/outcomes/action-invalid-native-retry.json"
    journal.parent.mkdir(parents=True, exist_ok=True)
    journal.write_text(json.dumps({
        "status": "worker_failed",
        "failure_attempt": 1,
    }), encoding="utf-8")
    from auto_engineering.host.stop_report import handle_host_session_end

    assert handle_host_session_end(
        tmp_path, {"hook_event_name": "HostProcessExit", "session_id": "session-a"}
    )["lease_cleared"] is True
    WorkerObservationStore(tmp_path).save(WorkerObservationRecord(
        schema_version="1.0",
        action_message_id=action["message_id"],
        worker_id="developer-0",
        execution_generation=1,
        fencing_token=worker_fencing_token(
            action["message_id"], "developer-0", 1
        ),
        observed_at="2026-10-04T00:00:00Z",
        native_status="failed",
        wait_attempt=3,
        owner_known=True,
        native_worker_handle="native-developer-0",
    ))

    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "session-b")
    retry = _bind_worker_execution_identity(action, tmp_path)

    assert first["execution_generation"] == 1
    assert retry["execution_generation"] == 2


def test_prepare_and_finalize_mapping_share_the_same_worker_artifact_generation(
    tmp_path, monkeypatch
) -> None:
    """宿主发起和 Finalizer 必须指向同一代 Worker 私有产物。"""

    from auto_engineering.cli.dev_loop import (
        _map_bound_action_for_host,
        _prepare_action_for_host,
    )
    from auto_engineering.engine.state import EngineState
    from auto_engineering.loop.action_builder import ActionBuilder

    monkeypatch.setenv("AE_HOST_PLATFORM", "codex")
    monkeypatch.setenv("CODEX_THREAD_ID", "session-a")
    monkeypatch.setenv("CODEX_SESSION_ID", "session-a")
    action = ActionBuilder(tmp_path).build_action(EngineState(
        thread_id="thread-manifest",
        current_stage="architect",
        requirement="实现确定性治理内核",
    ))
    action.update({
        "message_id": "action-manifest",
        "correlation_id": "thread-manifest",
        "causation_id": "thread-manifest",
        "capability_requirements": {},
        "extensions": {
            "ae": {
                "execution_control": {
                    "schema_version": "1.0",
                    "disposition": "CONTINUE",
                    "continuation_required": True,
                    "yield_allowed": False,
                    "allowed_stop_reasons": [],
                },
                "runtime": {"build_id": "build-manifest"},
            }
        },
    })

    prepared = _prepare_action_for_host(action, tmp_path, compact_view=False)
    remapped = _map_bound_action_for_host(action, tmp_path)

    prepared_worker = prepared["host_execution"]["workers"][0]
    remapped_worker = remapped["host_execution"]["workers"][0]
    assert prepared_worker["outcome_path"] == remapped_worker["outcome_path"]

    private_path = tmp_path / prepared_worker["outcome_path"]
    private_path.parent.mkdir(parents=True, exist_ok=True)
    private_path.write_text(json.dumps({
        "worker_id": prepared_worker["worker_id"],
        "status": "completed",
        "payload": {"plan": "按设计实现"},
        "summary": "Worker 已完成业务产出",
    }), encoding="utf-8")
    resumed = _prepare_action_for_host(action, tmp_path, compact_view=False)
    assert "spawn" not in resumed
    assert resumed["host_execution"]["recovery"]["status"] == (
        "worker_attestation_pending"
    )
    assert resumed["host_execution"]["recovery"]["spawn_permitted"] is False


def test_cleanup_removes_generation_bound_worker_artifact(
    tmp_path, monkeypatch
) -> None:
    """完成 Action 后不能遗留上一代私有 outcome 诱发下次误读。"""

    from auto_engineering.cli.dev_loop import (
        _cleanup_completed_action_work_files,
        _prepare_action_for_host,
    )
    from auto_engineering.engine.state import EngineState
    from auto_engineering.loop.action_builder import ActionBuilder

    monkeypatch.setenv("AE_HOST_PLATFORM", "codex")
    monkeypatch.setenv("CODEX_THREAD_ID", "session-cleanup")
    monkeypatch.setenv("CODEX_SESSION_ID", "session-cleanup")
    action = ActionBuilder(tmp_path).build_action(EngineState(
        thread_id="thread-cleanup",
        current_stage="architect",
        requirement="实现确定性治理内核",
    ))
    action.update({
        "message_id": "action-cleanup",
        "correlation_id": "thread-cleanup",
        "causation_id": "thread-cleanup",
        "capability_requirements": {},
        "extensions": {
            "ae": {
                "execution_control": {
                    "schema_version": "1.0",
                    "disposition": "CONTINUE",
                    "continuation_required": True,
                    "yield_allowed": False,
                    "allowed_stop_reasons": [],
                },
                "runtime": {"build_id": "build-cleanup"},
            }
        },
    })
    prepared = _prepare_action_for_host(action, tmp_path, compact_view=False)
    private_path = tmp_path / prepared["host_execution"]["workers"][0]["outcome_path"]
    private_path.parent.mkdir(parents=True, exist_ok=True)
    private_path.write_text("{}", encoding="utf-8")
    # 以生产规则计算 Action 工作目录，避免把测试绑定到具体哈希字面量。
    import hashlib
    work_dir = tmp_path / ".ae-state/host-runtime/work/" / hashlib.sha256(
        b"action-cleanup"
    ).hexdigest()[:24]
    work_dir.mkdir(parents=True, exist_ok=True)
    result_file = work_dir / "result.json"
    result_file.write_text("{}", encoding="utf-8")

    _cleanup_completed_action_work_files(
        root=tmp_path,
        result_file=result_file,
        completed_action=action,
        next_action={"message_id": "next-action"},
    )

    assert not private_path.exists()


def test_cleanup_preserves_work_files_until_core_accepts_result(
    tmp_path, monkeypatch
) -> None:
    """Core 拒绝候选 Result 时必须保留工作文件供同一 Action 修复。"""

    from auto_engineering.cli.dev_loop import _cleanup_completed_action_work_files

    monkeypatch.setenv("AE_HOST_PLATFORM", "codex")
    monkeypatch.setenv("CODEX_THREAD_ID", "session-cleanup-repair")
    monkeypatch.setenv("CODEX_SESSION_ID", "session-cleanup-repair")
    message_id = "action-cleanup-repair"
    import hashlib
    work_dir = tmp_path / ".ae-state/host-runtime/work/" / hashlib.sha256(
        message_id.encode()
    ).hexdigest()[:24]
    work_dir.mkdir(parents=True, exist_ok=True)
    files = {
        name: work_dir / name
        for name in ("outcomes.json", "coordinator-result.json", "result.json")
    }
    for path in files.values():
        path.write_text("{}", encoding="utf-8")

    _cleanup_completed_action_work_files(
        root=tmp_path,
        result_file=files["result.json"],
        completed_action={"message_id": message_id},
        next_action={"message_id": "next-action"},
        commit_confirmed=False,
    )

    assert all(path.exists() for path in files.values())


def test_status_uses_bound_host_mapping_for_active_action(tmp_path, monkeypatch) -> None:
    """status 展示的宿主 Action 必须与实际执行合同使用同一映射入口。"""

    from auto_engineering.cli import main
    dev_loop_module = importlib.import_module("auto_engineering.cli.dev_loop")

    initialized = CliRunner().invoke(
        main,
        ["dev-loop", "--init", "实现 X", "--project-root", str(tmp_path)],
    )
    assert initialized.exit_code == 0, initialized.output
    calls = []

    def spy(action, root, **kwargs):
        calls.append((action, root))
        return action

    monkeypatch.setattr(dev_loop_module, "_map_bound_action_for_host", spy)
    dev_loop_module.run_tick_status(tmp_path)

    assert calls


def test_status_reports_legacy_active_action_without_crashing(tmp_path, monkeypatch, capsys) -> None:
    """旧在途 Action 只能给出稳定恢复提示，不能让 status 裸崩。"""
    dev_loop_module = importlib.import_module("auto_engineering.cli.dev_loop")

    initialized = CliRunner().invoke(
        main,
        ["dev-loop", "--init", "实现 X", "--project-root", str(tmp_path)],
    )
    assert initialized.exit_code == 0, initialized.output
    monkeypatch.setattr(
        dev_loop_module,
        "_load_active_action",
        lambda thread_id, events: {
            "message_id": "legacy-action",
            "thread_id": thread_id,
            "action": "developer",
            "stage": "developer",
            "spawn": {"agents": []},
        },
    )
    from auto_engineering.host.spawn_contract import SpawnContractError
    monkeypatch.setattr(
        dev_loop_module,
        "_map_bound_action_for_host",
        lambda action, root, **kwargs: (_ for _ in ()).throw(
            SpawnContractError("SPAWN_LEGACY_FIELD_REJECTED")
        ),
    )

    dev_loop_module.run_tick_status(tmp_path)
    summary = json.loads(capsys.readouterr().out)

    assert summary["active_action_error"] == "SPAWN_LEGACY_FIELD_REJECTED"
    assert summary["recovery_required"] is True


def test_active_action_uses_event_store_as_the_only_source() -> None:
    """正常运行只消费 EventStore，不从其他状态源拼接 Action。"""

    from auto_engineering.cli.dev_loop import _load_active_action

    class Events:
        def load_action_snapshot(self, thread_id):
            return {"message_id": "event-action", "thread_id": thread_id}

    assert _load_active_action("thread-1", Events()) == {
        "message_id": "event-action",
        "thread_id": "thread-1",
    }


def test_active_event_action_is_authoritative_without_state_splicing() -> None:
    """EventStore 有 Action 时不得从其他状态源补宿主字段。"""

    from auto_engineering.cli.dev_loop import _load_active_action

    event_action = {"message_id": "same-action", "thread_id": "thread-1"}
    class Events:
        def load_action_snapshot(self, thread_id):
            return event_action

    assert _load_active_action("thread-1", Events()) == event_action


def test_active_action_does_not_fall_back_when_event_is_missing() -> None:
    """EventStore 缺少 Action 时必须返回空值，不能消费第二状态源。"""

    from auto_engineering.cli.dev_loop import _load_active_action

    class Events:
        def load_action_snapshot(self, thread_id):
            return None

    assert _load_active_action("thread-1", Events()) is None


def test_state_source_conflict_is_returned_as_protocol_error_action(
    tmp_path, monkeypatch
) -> None:
    """状态源分叉必须让宿主拿到稳定错误，而不是 Python traceback。"""

    from auto_engineering.cli import main
    dev_loop_module = importlib.import_module("auto_engineering.cli.dev_loop")

    initialized = CliRunner().invoke(
        main,
        ["dev-loop", "--init", "实现 X", "--project-root", str(tmp_path)],
    )
    assert initialized.exit_code == 0, initialized.output
    monkeypatch.setattr(
        dev_loop_module,
        "_load_active_action",
        lambda *_args: (_ for _ in ()).throw(ValueError("STATE_SOURCE_CONFLICT")),
    )

    result = CliRunner().invoke(
        main,
        ["dev-loop", "--tick", "--result", "missing.json", "--project-root", str(tmp_path)],
    )

    assert result.exit_code == 0, result.output
    payload = _last_json_line(result.output)
    assert payload["action"] == "error"
    assert payload["error_code"] == "STATE_SOURCE_CONFLICT"
    assert "Traceback" not in result.output


def test_status_reports_recovery_required_on_state_source_conflict(
    tmp_path, monkeypatch
) -> None:
    """status 在状态分叉时只读报告恢复要求，不制造新 Action。"""

    from auto_engineering.cli import main
    dev_loop_module = importlib.import_module("auto_engineering.cli.dev_loop")

    initialized = CliRunner().invoke(
        main,
        ["dev-loop", "--init", "实现 X", "--project-root", str(tmp_path)],
    )
    assert initialized.exit_code == 0, initialized.output
    monkeypatch.setattr(
        dev_loop_module,
        "_load_active_action",
        lambda *_args: (_ for _ in ()).throw(ValueError("STATE_SOURCE_CONFLICT")),
    )

    result = CliRunner().invoke(
        main,
        ["dev-loop", "--status", "--project-root", str(tmp_path)],
    )

    assert result.exit_code == 0, result.output
    payload = _last_json_line(result.output)
    assert payload["active_action_error"] == "STATE_SOURCE_CONFLICT"
    assert payload["recovery_required"] is True


def test_status_reports_recovery_required_on_design_source_drift(
    tmp_path, monkeypatch
) -> None:
    """历史状态的设计源漂移必须稳定报告恢复要求，不输出 traceback。"""

    from auto_engineering.cli import main
    from auto_engineering.loop.design_decision_ledger import DesignDecisionError
    from auto_engineering.loop.tick_orchestrator import TickOrchestrator

    initialized = CliRunner().invoke(
        main,
        ["dev-loop", "--init", "实现 X", "--project-root", str(tmp_path)],
    )
    assert initialized.exit_code == 0, initialized.output

    def raise_source_drift(*_args, **_kwargs):
        raise DesignDecisionError("DESIGN_LEDGER_SOURCE_MISMATCH")

    monkeypatch.setattr(
        TickOrchestrator, "restore_from_event_store", raise_source_drift
    )
    result = CliRunner().invoke(
        main,
        ["dev-loop", "--status", "--project-root", str(tmp_path)],
    )

    assert result.exit_code == 0, result.output
    payload = _last_json_line(result.output)
    assert payload["active_action_error"] == "DESIGN_LEDGER_SOURCE_MISMATCH"
    assert payload["recovery_required"] is True
    assert "Traceback" not in result.output


def test_status_reports_invalid_event_projection_without_crashing(
    tmp_path, monkeypatch
) -> None:
    """无法按当前 Reducer 投影的历史事件应成为可读恢复状态。"""

    from auto_engineering.cli import main
    from auto_engineering.loop.tick_orchestrator import TickOrchestrator

    initialized = CliRunner().invoke(
        main,
        ["dev-loop", "--init", "实现 X", "--project-root", str(tmp_path)],
    )
    assert initialized.exit_code == 0, initialized.output

    def raise_invalid_projection(*_args, **_kwargs):
        raise RuntimeError(
            "STATE_RECOVERY_INVALID: STATE_PATCH_FORBIDDEN: StageAdvanced"
        )

    monkeypatch.setattr(
        TickOrchestrator, "restore_from_event_store", raise_invalid_projection
    )
    result = CliRunner().invoke(
        main,
        ["dev-loop", "--status", "--project-root", str(tmp_path)],
    )

    assert result.exit_code == 0, result.output
    summary = _last_json_line(result.output)
    assert summary["error_code"] == "STATE_RECOVERY_INVALID"
    assert summary["recovery_required"] is True
    assert summary["state_preserved"] is True
    assert "Traceback" not in result.output


def test_late_python_packaging_gap_reports_active_action_without_traceback(
    tmp_path: Path,
) -> None:
    """新包晚出现时保留原 Action，不让恢复 traceback 丢掉结果。"""
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "main.py").write_text("VALUE = 1\n", encoding="utf-8")
    (tmp_path / "pyproject.toml").write_text(
        "[project]\nname='demo'\nversion='0.1.0'\n"
        "[tool.pytest.ini_options]\ntestpaths=['tests']\n",
        encoding="utf-8",
    )
    runner = CliRunner()
    initialized = runner.invoke(
        main,
        ["dev-loop", "--init", "实现 Python 包", "--project-root", str(tmp_path)],
    )
    assert initialized.exit_code == 0, initialized.output
    active = _last_json_line(initialized.output)
    assert active["action"] == "architect"
    package = tmp_path / "src" / "demo"
    package.mkdir()
    (package / "__init__.py").write_text("", encoding="utf-8")

    status = runner.invoke(
        main, ["dev-loop", "--status", "--project-root", str(tmp_path)],
    )
    assert status.exit_code == 0, status.output
    summary = _last_json_line(status.output)
    assert summary["error_code"] == "PROJECT_PROFILE_REVALIDATION_REQUIRED"
    assert summary["missing_capabilities"] == ["python_packaging"]
    assert summary["active_action_message_id"] == active["message_id"]
    assert "仅补齐 missing_capabilities" in summary["suggestion"]
    assert "同一 Action" in summary["suggestion"]
    assert "不得重置 EventStore" in summary["suggestion"]
    assert "Traceback" not in status.output

    result_file = tmp_path / "result.json"
    result_file.write_text("{}", encoding="utf-8")
    for operation in (
        ["--validate-result", str(result_file)],
        ["--tick", "--result", str(result_file)],
    ):
        response = runner.invoke(
            main, ["dev-loop", *operation, "--project-root", str(tmp_path)],
        )
        assert response.exit_code == 0, response.output
        error = _last_json_line(response.output)
        assert error["error_code"] == "PROJECT_PROFILE_REVALIDATION_REQUIRED"
        assert error["missing_capabilities"] == ["python_packaging"]
        assert error["active_action_message_id"] == active["message_id"]
        assert error["state_preserved"] is True
        assert "Traceback" not in response.output


def test_tick_returns_state_recovery_invalid_without_crashing(
    tmp_path, monkeypatch
) -> None:
    """tick 必须把无法投影的历史流作为稳定协议错误返回。"""

    from auto_engineering.cli import main
    from auto_engineering.loop.tick_orchestrator import TickOrchestrator

    initialized = CliRunner().invoke(
        main,
        ["dev-loop", "--init", "实现 X", "--project-root", str(tmp_path)],
    )
    assert initialized.exit_code == 0, initialized.output
    result_file = tmp_path / "result.json"
    result_file.write_text("{}", encoding="utf-8")

    def raise_invalid_projection(*_args, **_kwargs):
        raise RuntimeError(
            "STATE_RECOVERY_INVALID: STATE_PATCH_FORBIDDEN: StageAdvanced"
        )

    monkeypatch.setattr(
        TickOrchestrator, "restore_from_event_store", raise_invalid_projection
    )
    result = CliRunner().invoke(
        main,
        [
            "dev-loop", "--tick", "--result", str(result_file),
            "--project-root", str(tmp_path),
        ],
    )

    assert result.exit_code == 0, result.output
    action = _last_json_line(result.output)
    assert action["action"] == "error"
    assert action["error_code"] == "STATE_RECOVERY_INVALID"
    assert "Traceback" not in result.output


def test_validate_returns_state_recovery_invalid_without_crashing(
    tmp_path, monkeypatch
) -> None:
    """validate 必须拒绝 Result 并稳定报告无法还原的事件流。"""

    from auto_engineering.cli import main
    from auto_engineering.loop.tick_orchestrator import TickOrchestrator

    initialized = CliRunner().invoke(
        main,
        ["dev-loop", "--init", "实现 X", "--project-root", str(tmp_path)],
    )
    assert initialized.exit_code == 0, initialized.output
    result_file = tmp_path / "result.json"
    result_file.write_text("{}", encoding="utf-8")

    def raise_invalid_projection(*_args, **_kwargs):
        raise RuntimeError(
            "STATE_RECOVERY_INVALID: STATE_PATCH_FORBIDDEN: StageAdvanced"
        )

    monkeypatch.setattr(
        TickOrchestrator, "restore_from_event_store", raise_invalid_projection
    )
    result = CliRunner().invoke(
        main,
        [
            "dev-loop", "--validate-result", str(result_file),
            "--project-root", str(tmp_path),
        ],
    )

    assert result.exit_code == 0, result.output
    action = _last_json_line(result.output)
    assert action["action"] == "error"
    assert action["error_code"] == "STATE_RECOVERY_INVALID"
    assert "Traceback" not in result.output


def test_status_projects_persisted_state_reconciliation_gate_after_design_drift(
    tmp_path, monkeypatch
) -> None:
    """已持久化的恢复 Gate 不应被设计源漂移遮蔽成另一种错误。"""

    from auto_engineering.cli import main
    dev_loop_module = importlib.import_module("auto_engineering.cli.dev_loop")
    from auto_engineering.loop.design_decision_ledger import DesignDecisionError
    from auto_engineering.loop.tick_orchestrator import TickOrchestrator

    initialized = CliRunner().invoke(
        main,
        ["dev-loop", "--init", "实现 X", "--project-root", str(tmp_path)],
    )
    assert initialized.exit_code == 0, initialized.output
    thread_id = _last_json_line(initialized.output)["thread_id"]
    gate = {
        "message_id": "gate-1",
        "thread_id": thread_id,
        "tick": 2,
        "stage": "developer",
        "action": "gate",
        "gate": {"id": "state_reconciliation", "options": [{"id": "reinitialize"}]},
        "expected_format": {"gate_resolution": {"gate_id": "state_reconciliation"}},
    }

    monkeypatch.setattr(
        TickOrchestrator,
        "restore_from_event_store",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(
            DesignDecisionError("DESIGN_LEDGER_SOURCE_MISMATCH")
        ),
    )
    monkeypatch.setattr(dev_loop_module, "_load_active_action", lambda *_args: gate)

    result = CliRunner().invoke(
        main,
        ["dev-loop", "--status", "--project-root", str(tmp_path)],
    )

    assert result.exit_code == 0, result.output
    payload = _last_json_line(result.output)
    assert payload["active_action"]["action"] == "gate"
    assert payload["active_action"]["gate"]["id"] == "state_reconciliation"
    assert "active_action_error" not in payload


def test_tick_returns_protocol_error_on_design_source_drift(
    tmp_path, monkeypatch
) -> None:
    """tick 恢复设计源漂移时必须返回协议错误，而不是中断宿主进程。"""

    from auto_engineering.cli import main
    from auto_engineering.loop.design_decision_ledger import DesignDecisionError
    from auto_engineering.loop.tick_orchestrator import TickOrchestrator

    initialized = CliRunner().invoke(
        main,
        ["dev-loop", "--init", "实现 X", "--project-root", str(tmp_path)],
    )
    assert initialized.exit_code == 0, initialized.output
    result_file = tmp_path / "result.json"
    result_file.write_text("{}", encoding="utf-8")

    def raise_source_drift(*_args, **_kwargs):
        raise DesignDecisionError("DESIGN_LEDGER_SOURCE_MISMATCH")

    monkeypatch.setattr(
        TickOrchestrator, "restore_from_event_store", raise_source_drift
    )
    result = CliRunner().invoke(
        main,
        [
            "dev-loop", "--tick", "--result", str(result_file),
            "--project-root", str(tmp_path),
        ],
    )

    assert result.exit_code == 0, result.output
    payload = _last_json_line(result.output)
    assert payload["action"] == "error"
    assert payload["error_code"] == "DESIGN_LEDGER_SOURCE_MISMATCH"
    assert "Traceback" not in result.output


def test_validate_returns_protocol_error_on_design_source_drift(
    tmp_path, monkeypatch
) -> None:
    """validate 恢复设计源漂移时必须返回稳定错误且不校验旧 Result。"""

    from auto_engineering.cli import main
    from auto_engineering.loop.design_decision_ledger import DesignDecisionError
    from auto_engineering.loop.tick_orchestrator import TickOrchestrator

    initialized = CliRunner().invoke(
        main,
        ["dev-loop", "--init", "实现 X", "--project-root", str(tmp_path)],
    )
    assert initialized.exit_code == 0, initialized.output
    result_file = tmp_path / "result.json"
    result_file.write_text("{}", encoding="utf-8")

    def raise_source_drift(*_args, **_kwargs):
        raise DesignDecisionError("DESIGN_LEDGER_SOURCE_MISMATCH")

    monkeypatch.setattr(
        TickOrchestrator, "restore_from_event_store", raise_source_drift
    )
    result = CliRunner().invoke(
        main,
        [
            "dev-loop", "--validate-result", str(result_file),
            "--project-root", str(tmp_path),
        ],
    )

    assert result.exit_code == 0, result.output
    payload = _last_json_line(result.output)
    assert payload["action"] == "error"
    assert payload["error_code"] == "DESIGN_LEDGER_SOURCE_MISMATCH"
    assert "Traceback" not in result.output


def test_finalize_stops_with_stable_error_on_state_source_conflict(
    tmp_path, monkeypatch, capsys
) -> None:
    """Finalizer 遇到状态分叉时不能消费任何宿主产物。"""

    from auto_engineering.cli import main
    from auto_engineering.cli.dev_loop import run_tick_finalize
    dev_loop_module = importlib.import_module("auto_engineering.cli.dev_loop")

    initialized = CliRunner().invoke(
        main,
        ["dev-loop", "--init", "实现 X", "--project-root", str(tmp_path)],
    )
    assert initialized.exit_code == 0, initialized.output
    monkeypatch.setattr(
        dev_loop_module,
        "_load_active_action",
        lambda *_args: (_ for _ in ()).throw(ValueError("STATE_SOURCE_CONFLICT")),
    )

    run_tick_finalize(
        tmp_path / "outcomes.json",
        tmp_path / "coordinator.json",
        tmp_path,
    )

    payload = _last_json_line(capsys.readouterr().out)
    assert payload["error_code"] == "STATE_SOURCE_CONFLICT"


def test_finalize_reports_exhausted_result_repair_without_traceback(
    tmp_path, monkeypatch, capsys
) -> None:
    """修复预算耗尽时，公开 Finalizer 必须返回结构化错误而非 traceback。"""

    from auto_engineering.cli.dev_loop import run_tick_finalize
    from auto_engineering.host.execution_assembler import HostExecutionAssembler
    from auto_engineering.host.outcome_journal import OutcomeJournalTransitionError

    initialized = CliRunner().invoke(
        main,
        ["dev-loop", "--init", "实现登录功能", "--project-root", str(tmp_path)],
    )
    assert initialized.exit_code == 0, initialized.output
    action = _last_json_line(initialized.output)
    work_files = action["host_execution"]["work_files"]
    coordinator = tmp_path / work_files["coordinator_result"]
    coordinator.parent.mkdir(parents=True, exist_ok=True)
    coordinator.write_text("{}", encoding="utf-8")

    def raise_exhausted(*_args, **_kwargs):
        raise OutcomeJournalTransitionError("OUTCOME_REPAIR_EXHAUSTED")

    monkeypatch.setattr(HostExecutionAssembler, "finalize", raise_exhausted)
    monkeypatch.setattr(HostExecutionAssembler, "finalize_to_file", raise_exhausted)
    with pytest.raises(SystemExit) as exc_info:
        run_tick_finalize(None, coordinator, tmp_path)

    payload = _last_json_line(capsys.readouterr().out)
    assert payload["action"] == "error"
    assert payload["error_code"] == "HOST_RESULT_REPAIR_EXHAUSTED"
    assert exc_info.value.code == 1


def test_finalize_repair_action_returns_zero(
    tmp_path, monkeypatch, capsys
) -> None:
    """finalize 产出可修复 Action 时，协议响应本身不是进程错误。"""
    dev_loop_module = importlib.import_module("auto_engineering.cli.dev_loop")
    from auto_engineering.host.execution_assembler import (
        HostEvidenceValidationError,
        HostExecutionAssembler,
    )

    initialized = CliRunner().invoke(
        main,
        ["dev-loop", "--init", "实现 X", "--project-root", str(tmp_path)],
    )
    assert initialized.exit_code == 0, initialized.output
    action = _last_json_line(initialized.output)
    coordinator = tmp_path / action["host_execution"]["work_files"]["coordinator_result"]
    coordinator.parent.mkdir(parents=True, exist_ok=True)
    coordinator.write_text("{}", encoding="utf-8")

    def reject(*_args, **_kwargs):
        raise HostEvidenceValidationError(("ARCHITECT_RESULT_COVERAGE_LOSS",))

    monkeypatch.setattr(HostExecutionAssembler, "finalize", reject)
    monkeypatch.setattr(HostExecutionAssembler, "finalize_to_file", reject)
    monkeypatch.setattr(
        dev_loop_module,
        "_project_result_repair_action",
        lambda *_args: {
            "action": "architect",
            "result_rejection": {"repair_required": True},
        },
    )

    dev_loop_module.run_tick_finalize(None, coordinator, tmp_path)

    assert json.loads(capsys.readouterr().out.strip())["result_rejection"][
        "repair_required"
    ] is True



class TestInitMode:
    def test_init_emits_architect_action(self, tmp_path) -> None:
        runner = CliRunner()
        result = runner.invoke(
            main,
            ["dev-loop", "--init", "实现登录功能",
             "--project-root", str(tmp_path)],
        )
        assert result.exit_code == 0, result.output
        action = _last_json_line(result.output)
        assert action["action"] == "project_setup_required"
        assert action["stage"] == "project_setup"
        assert "thread_id" in action
        # 新运行只创建 EventStore，不生成第二套持久化状态。
        assert (tmp_path / ".ae-state" / "events.db").exists()
        assert (tmp_path / ".ae-state" / ".gitignore").read_text() == (
            "*\n!.gitignore\n"
        )

    def test_product_compact_view_omits_inline_prompt_from_stdout(
        self, tmp_path
    ) -> None:
        runner = CliRunner()
        result = runner.invoke(
            main,
            ["dev-loop", "--init", "实现登录功能",
             "--project-root", str(tmp_path)],
            env={"AE_HOST_ACTION_VIEW": "compact"},
        )

        assert result.exit_code == 0, result.output
        action = _last_json_line(result.output)
        assert action["view"] == "compact"
        assert "instruction" not in action
        assert "context" not in action
        assert "subagent_prompt" not in action
        prompt_ref = action["coordinator_prompt_ref"]
        prompt_path = tmp_path / prompt_ref["path"]
        assert prompt_path.is_file()
        assert hashlib.sha256(prompt_path.read_bytes()).hexdigest() == (
            prompt_ref["sha256"]
        )

    def test_init_requires_requirement(self, tmp_path) -> None:
        runner = CliRunner()
        result = runner.invoke(
            main, ["dev-loop", "--init", "--project-root", str(tmp_path)])
        assert result.exit_code != 0

    def test_init_uses_full_design_doc_when_requirement_omitted(self, tmp_path) -> None:
        design = tmp_path / "design.md"
        design.write_text("# Voice Clone\n## 页面\n", encoding="utf-8")
        runner = CliRunner()

        result = runner.invoke(
            main,
            [
                "dev-loop",
                "--init",
                "--design-doc",
                str(design),
                "--project-root",
                str(tmp_path),
            ],
        )

        assert result.exit_code == 0, result.output
        action = _last_json_line(result.output)
        assert action["action"] == "project_setup_required"

    def test_init_rejects_existing_design_path_as_requirement(self, tmp_path) -> None:
        design = tmp_path / "design.md"
        design.write_text("# Design\n", encoding="utf-8")
        runner = CliRunner()

        result = runner.invoke(
            main,
            [
                "dev-loop",
                "--init",
                "design.md",
                "--project-root",
                str(tmp_path),
            ],
        )

        assert result.exit_code != 0
        assert "DESIGN_DOC_REQUIRED" in result.output
        assert "--design-doc design.md" in result.output

    def test_second_init_fails_with_unique_resume_instruction(
        self, tmp_path
    ) -> None:
        runner = CliRunner()
        first = runner.invoke(
            main,
            ["dev-loop", "--init", "实现 X", "--project-root", str(tmp_path)],
        )
        assert first.exit_code == 0, first.output
        thread_id = _last_json_line(first.output)["thread_id"]

        second = runner.invoke(
            main,
            ["dev-loop", "--init", "实现 Y", "--project-root", str(tmp_path)],
        )

        assert second.exit_code != 0
        assert "PROJECT_THREAD_ACTIVE" in second.output
        assert f"--resume {thread_id}" in second.output

    def test_resume_rejects_terminal_thread_instead_of_replaying_its_action(
        self, tmp_path
    ) -> None:
        """resume 不能绕过项目级唯一未终态 thread 选择。"""
        from auto_engineering.loop.event_store import SQLiteEventStore
        from auto_engineering.loop.events import LoopEvent, LoopEventType

        runner = CliRunner()
        initialized = runner.invoke(
            main,
            ["dev-loop", "--init", "实现 X", "--project-root", str(tmp_path)],
        )
        assert initialized.exit_code == 0, initialized.output
        thread_id = _last_json_line(initialized.output)["thread_id"]

        store = SQLiteEventStore(tmp_path / ".ae-state" / "events.db")
        try:
            store.append([
                LoopEvent.create(
                    thread_id=thread_id,
                    sequence=store.next_sequence(thread_id),
                    event_type=LoopEventType.LOOP_COMPLETED,
                    payload={"reason": "test"},
                    correlation_id=thread_id,
                )
            ])
        finally:
            store.close()

        from auto_engineering.cli.dev_loop import run_tick_resume

        with pytest.raises(click.ClickException, match="EVENT_THREAD_NOT_ACTIVE"):
            run_tick_resume(thread_id, tmp_path)

    @pytest.mark.loop_scenario(id="R11", level="L2", evidence=["stable_identity_error", "action_preserved"])
    def test_public_resume_rejects_mismatched_stop_report_action_identity(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        scenario_evidence,
    ) -> None:
        """错绑的 Stop Report 不得让公开 resume 复用伪代际或崩出 traceback。"""
        from auto_engineering.host.runtime_driver import HostRunLeaseStore
        from auto_engineering.host.stop_report import (
            HostStopReportStore,
            handle_host_session_end,
        )
        from auto_engineering.loop.event_store import SQLiteEventStore

        (tmp_path / "pyproject.toml").write_text(
            "[project]\nname='resume-stop-report-fixture'\n", encoding="utf-8"
        )
        (tmp_path / "src").mkdir()
        (tmp_path / "tests").mkdir()
        monkeypatch.setenv("AE_HOST_PLATFORM", "codex")
        monkeypatch.setenv("CODEX_THREAD_ID", "codex-thread-stop-report")
        monkeypatch.setenv("CODEX_SESSION_ID", "codex-session-stop-report")
        runner = CliRunner()
        initialized = runner.invoke(
            main,
            ["dev-loop", "--init", "实现恢复合同", "--project-root", str(tmp_path)],
        )
        assert initialized.exit_code == 0, initialized.output
        action = _last_json_line(initialized.output)
        lease = HostRunLeaseStore(tmp_path).load()
        assert lease is not None
        assert lease.action_message_id == action["message_id"]

        stopped = handle_host_session_end(
            tmp_path,
            {
                "hook_event_name": "HostProcessExit",
                "session_id": "codex-session-stop-report",
            },
        )
        assert stopped["lease_cleared"] is True
        report_store = HostStopReportStore(tmp_path)
        report_path = next(report_store.root.glob("*.json"))
        report = json.loads(report_path.read_text(encoding="utf-8"))
        report["continuation"]["action_identity"]["message_id"] = "other-action"
        report_path.write_text(json.dumps(report), encoding="utf-8")
        mismatched_report_bytes = report_path.read_bytes()
        with SQLiteEventStore(tmp_path / ".ae-state" / "events.db") as events:
            snapshot_before_resume = events.load_action_snapshot(action["thread_id"])
            stream_before_resume = events.load_stream(action["thread_id"])

        resumed = runner.invoke(
            main,
            [
                "dev-loop",
                "--resume",
                action["thread_id"],
                "--project-root",
                str(tmp_path),
            ],
        )

        assert resumed.exit_code != 0
        assert "HOST_STOP_REPORT_INDEXED_REPORT_INVALID" in resumed.output
        assert "Traceback" not in resumed.output
        assert report_path.read_bytes() == mismatched_report_bytes
        with SQLiteEventStore(tmp_path / ".ae-state" / "events.db") as events:
            snapshot_after_resume = events.load_action_snapshot(action["thread_id"])
            assert snapshot_after_resume == snapshot_before_resume
            stream_after_resume = events.load_stream(action["thread_id"])
        assert stream_after_resume == stream_before_resume
        assert sum(event.event_type.value == "ActionIssued" for event in stream_after_resume) == 1
        assert "ResultAccepted" not in {
            event.event_type.value for event in stream_after_resume
        }
        scenario_evidence.assert_true(
            "stable_identity_error",
            resumed.exit_code != 0
            and "HOST_STOP_REPORT_INDEXED_REPORT_INVALID" in resumed.output
            and "Traceback" not in resumed.output,
        )
        scenario_evidence.assert_true(
            "action_preserved",
            snapshot_after_resume == snapshot_before_resume
            and stream_after_resume == stream_before_resume,
        )

    def test_public_resume_rejects_action_snapshot_not_matching_event_stream(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """公开恢复不能把被改写的快照当作 EventStore 事实。"""
        from auto_engineering.loop.event_store import SQLiteEventStore

        (tmp_path / "pyproject.toml").write_text(
            "[project]\nname='resume-tampered-snapshot-fixture'\n", encoding="utf-8"
        )
        (tmp_path / "src").mkdir()
        (tmp_path / "tests").mkdir()
        monkeypatch.setenv("AE_HOST_PLATFORM", "codex")
        monkeypatch.setenv("CODEX_THREAD_ID", "codex-thread-tampered-snapshot")
        monkeypatch.setenv("CODEX_SESSION_ID", "codex-session-tampered-snapshot")
        runner = CliRunner()
        initialized = runner.invoke(
            main,
            ["dev-loop", "--init", "实现恢复合同", "--project-root", str(tmp_path)],
        )
        assert initialized.exit_code == 0, initialized.output
        action = _last_json_line(initialized.output)
        with SQLiteEventStore(tmp_path / ".ae-state" / "events.db") as events:
            snapshot = events.load_action_snapshot(action["thread_id"])
            assert snapshot is not None
            tampered = {
                **snapshot,
                "extensions": {
                    **snapshot.get("extensions", {}),
                    "untrusted_snapshot_marker": True,
                },
            }
            events._conn.execute(
                "UPDATE action_snapshots SET action_json = ? WHERE thread_id = ?",
                (json.dumps(tampered), action["thread_id"]),
            )
            canonical_stream = events.load_stream(action["thread_id"])

        resumed = runner.invoke(
            main,
            [
                "dev-loop",
                "--resume",
                action["thread_id"],
                "--project-root",
                str(tmp_path),
            ],
        )

        assert resumed.exit_code != 0
        assert "ACTION_SNAPSHOT_CONTENT_MISMATCH" in resumed.output
        assert "Traceback" not in resumed.output
        with SQLiteEventStore(tmp_path / ".ae-state" / "events.db") as events:
            assert events.load_stream(action["thread_id"]) == canonical_stream

    @pytest.mark.loop_scenario(id="R09", level="L2", evidence=["ambiguous_owner_waits"])
    @pytest.mark.parametrize("stop_event", [None, "StopFailure"])
    def test_public_resume_waits_when_session_changes_without_termination_evidence(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        stop_event: str | None,
        scenario_evidence,
    ) -> None:
        """仅更换 Session、没有 owner 终止事实时，resume 必须等待且不 spawn。"""
        from auto_engineering.host.outcome_journal import OutcomeJournal
        from auto_engineering.host.runtime_driver import HostRunLeaseStore
        from auto_engineering.host.stop_report import handle_host_session_end
        from auto_engineering.loop.event_store import SQLiteEventStore

        (tmp_path / "pyproject.toml").write_text(
            "[project]\nname='resume-worker-owner-unknown'\n", encoding="utf-8"
        )
        (tmp_path / "src").mkdir()
        (tmp_path / "tests").mkdir()
        monkeypatch.setenv("AE_HOST_PLATFORM", "codex")
        monkeypatch.setenv("CODEX_THREAD_ID", "owner-unknown-thread-a")
        monkeypatch.setenv("CODEX_SESSION_ID", "owner-unknown-session-a")
        runner = CliRunner()
        initialized = runner.invoke(
            main,
            ["dev-loop", "--init", "实现恢复合同", "--project-root", str(tmp_path)],
        )
        assert initialized.exit_code == 0, initialized.output
        action = _last_json_line(initialized.output)
        assert isinstance(action.get("spawn"), dict), action
        lease = HostRunLeaseStore(tmp_path).load()
        assert lease is not None
        assert lease.action_message_id == action["message_id"]
        initial_status = runner.invoke(
            main,
            ["dev-loop", "--status", "--project-root", str(tmp_path)],
        )
        assert initial_status.exit_code == 0, initial_status.output
        initial_status_payload = _last_json_line(initial_status.output)
        assert initial_status_payload["active_action"]["extensions"]["ae"][
            "execution_control"
        ]["disposition"] == "CONTINUE"
        assert initial_status_payload["next_operation"]["operation"] == (
            "resume_active_action"
        )
        if stop_event is not None:
            stopped = handle_host_session_end(
                tmp_path,
                {
                    "hook_event_name": stop_event,
                    "session_id": "owner-unknown-session-a",
                },
            )
            assert stopped["lease_cleared"] is False

        with SQLiteEventStore(tmp_path / ".ae-state" / "events.db") as events:
            canonical_action = events.load_action_snapshot(action["thread_id"])
            stream_before = events.load_stream(action["thread_id"])

        monkeypatch.setenv("CODEX_THREAD_ID", "owner-unknown-thread-b")
        monkeypatch.setenv("CODEX_SESSION_ID", "owner-unknown-session-b")
        monkeypatch.setenv("AE_HOST_ACTION_VIEW", "compact")
        resumed = runner.invoke(
            main,
            [
                "dev-loop", "--resume", action["thread_id"],
                "--project-root", str(tmp_path),
            ],
        )

        assert resumed.exit_code == 0, resumed.output
        waiting = _last_json_line(resumed.output)
        assert waiting["action"] == "resource_wait"
        assert waiting["reason_code"] == "OWNER_SESSION_OWNERSHIP_UNCERTAIN"
        assert waiting["active_action_message_id"] == action["message_id"]
        assert "spawn" not in waiting
        assert waiting["extensions"]["ae"]["execution_control"]["disposition"] == "WAIT_RESOURCE"
        assert waiting["host_execution"]["recovery"]["required_operation"] == (
            "wait_for_owner_termination_proof"
        )

        status = runner.invoke(
            main,
            ["dev-loop", "--status", "--project-root", str(tmp_path)],
        )
        assert status.exit_code == 0, status.output
        status_payload = _last_json_line(status.output)
        assert "active_action" in status_payload, status.output
        assert status_payload["canonical_active_action"]["message_id"] == action[
            "message_id"
        ]
        assert status_payload["canonical_active_action"]["action"] == action[
            "action"
        ]
        active_status = status_payload["active_action"]
        assert active_status["action"] == "resource_wait"
        assert "next_operation" not in status_payload
        assert active_status["reason_code"] == "OWNER_SESSION_OWNERSHIP_UNCERTAIN"
        assert active_status["message"] == waiting["message"]
        assert active_status["suggestion"] == waiting["suggestion"]
        assert active_status["host_execution"]["recovery"]["spawn_permitted"] is False
        assert active_status["host_execution"]["recovery"]["required_operation"] == (
            "wait_for_owner_termination_proof"
        )
        assert "spawn" not in active_status
        with SQLiteEventStore(tmp_path / ".ae-state" / "events.db") as events:
            final_action = events.load_action_snapshot(action["thread_id"])
            final_stream = events.load_stream(action["thread_id"])
            assert final_action == canonical_action
            assert final_stream == stream_before
        scenario_evidence.assert_true(
            "ambiguous_owner_waits",
            waiting["reason_code"] == "OWNER_SESSION_OWNERSHIP_UNCERTAIN"
            and waiting["active_action_message_id"] == action["message_id"]
            and "spawn" not in waiting
            and status_payload["canonical_active_action"]["message_id"]
            == action["message_id"]
            and final_action == canonical_action
            and final_stream == stream_before,
        )

        stale_finalize = runner.invoke(
            main,
            [
                "dev-loop",
                "--finalize-result",
                str(tmp_path / "stale-coordinator-result.json"),
                "--project-root",
                str(tmp_path),
            ],
        )
        assert stale_finalize.exit_code != 0
        assert "HOST_ACTION_NOT_FINALIZABLE" in stale_finalize.output
        assert "HOST_OUTCOME_INPUT_INVALID" not in stale_finalize.output
        assert OutcomeJournal(tmp_path).load(action["message_id"]) is None
        with SQLiteEventStore(tmp_path / ".ae-state" / "events.db") as events:
            assert events.load_action_snapshot(action["thread_id"]) == canonical_action
            assert events.load_stream(action["thread_id"]) == stream_before

    @pytest.mark.loop_scenario(id="R09", level="L2")
    def test_public_resume_waits_after_matching_owner_session_end_without_worker_terminal_observation(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """SessionEnd 不是进程退出证明，也不能替代逐 Worker 终态证据。"""
        from io import StringIO

        from auto_engineering.host.codex_hook_dispatch import main as codex_hook_main
        from auto_engineering.host.runtime_driver import HostRunLeaseStore
        from auto_engineering.loop.event_store import SQLiteEventStore

        (tmp_path / "pyproject.toml").write_text(
            "[project]\nname='resume-owner-session-end-proof'\n", encoding="utf-8"
        )
        (tmp_path / "src").mkdir()
        (tmp_path / "tests").mkdir()
        monkeypatch.setenv("AE_HOST_PLATFORM", "codex")
        monkeypatch.setenv("CODEX_THREAD_ID", "owner-ended-thread-a")
        monkeypatch.setenv("CODEX_SESSION_ID", "owner-ended-session-a")
        runner = CliRunner()
        initialized = runner.invoke(
            main,
            ["dev-loop", "--init", "实现恢复合同", "--project-root", str(tmp_path)],
        )
        assert initialized.exit_code == 0, initialized.output
        action = _last_json_line(initialized.output)
        assert isinstance(action.get("spawn"), dict), action
        stop_output = StringIO()
        assert codex_hook_main(
            StringIO(json.dumps({
                "hook_event_name": "SessionEnd",
                "cwd": str(tmp_path),
                "session_id": "owner-ended-session-a",
                "reason": "other",
            })),
            stop_output,
        ) == 0
        stopped = json.loads(stop_output.getvalue())
        assert stopped["lease_cleared"] is False
        assert HostRunLeaseStore(tmp_path).load() is not None
        with SQLiteEventStore(tmp_path / ".ae-state" / "events.db") as events:
            canonical_action = events.load_action_snapshot(action["thread_id"])
            stream_before = events.load_stream(action["thread_id"])

        monkeypatch.setenv("CODEX_THREAD_ID", "owner-ended-thread-b")
        monkeypatch.setenv("CODEX_SESSION_ID", "owner-ended-session-b")
        resumed = runner.invoke(
            main,
            ["dev-loop", "--resume", action["thread_id"], "--project-root", str(tmp_path)],
        )

        assert resumed.exit_code == 0, resumed.output
        waiting = _last_json_line(resumed.output)
        assert waiting["message_id"] == action["message_id"]
        assert waiting["action"] == "resource_wait", waiting
        assert waiting["reason_code"] == "OWNER_SESSION_OWNERSHIP_UNCERTAIN"
        assert waiting["active_action_message_id"] == action["message_id"]
        assert "spawn" not in waiting
        assert waiting["extensions"]["ae"]["execution_control"]["disposition"] == "WAIT_RESOURCE"
        with SQLiteEventStore(tmp_path / ".ae-state" / "events.db") as events:
            assert events.load_action_snapshot(action["thread_id"]) == canonical_action
            assert events.load_stream(action["thread_id"]) == stream_before

    @pytest.mark.loop_scenario(id="R09", level="L2")
    @pytest.mark.parametrize("owner_ended", [True, False])
    def test_public_resume_rotates_worker_generation_after_matching_terminal_observation(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, owner_ended: bool,
    ) -> None:
        self._assert_resume_with_terminal_observation(
            tmp_path, monkeypatch, owner_ended=owner_ended,
            host_fence_matches=True,
        )

    def test_public_resume_rejects_terminal_observation_from_other_host(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        self._assert_resume_with_terminal_observation(
            tmp_path, monkeypatch, owner_ended=True,
            host_fence_matches=False,
        )

    def _assert_resume_with_terminal_observation(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
        *, owner_ended: bool, host_fence_matches: bool,
    ) -> None:
        """owner 与 Worker 均有终态证据才允许跨 Session 接管。"""
        from auto_engineering.host.action_mapper_contracts import worker_fencing_token
        from auto_engineering.host.stop_report import handle_host_session_end
        from auto_engineering.host.worker_observation import (
            WorkerObservationRecord,
            observation_path_for,
        )
        from auto_engineering.host.worker_observation_store import WorkerObservationStore
        from auto_engineering.loop.event_store import SQLiteEventStore

        (tmp_path / "pyproject.toml").write_text(
            "[project]\nname='resume-worker-owner-terminal'\n", encoding="utf-8"
        )
        (tmp_path / "src").mkdir()
        (tmp_path / "tests").mkdir()
        monkeypatch.setenv("AE_HOST_PLATFORM", "codex")
        monkeypatch.setenv("CODEX_THREAD_ID", "owner-terminal-thread-a")
        monkeypatch.setenv("CODEX_SESSION_ID", "owner-terminal-session-a")
        runner = CliRunner()
        initialized = runner.invoke(
            main,
            ["dev-loop", "--init", "实现恢复合同", "--project-root", str(tmp_path)],
        )
        assert initialized.exit_code == 0, initialized.output
        action = _last_json_line(initialized.output)
        invocation = action["spawn"]["invocations"][0]
        worker_id = invocation["worker_id"]
        generation = action["execution_generation"]
        if owner_ended:
            stopped = handle_host_session_end(
                tmp_path,
                {
                    "hook_event_name": "HostProcessExit",
                    "session_id": "owner-terminal-session-a",
                },
            )
            assert stopped["lease_cleared"] is True
        with SQLiteEventStore(tmp_path / ".ae-state" / "events.db") as events:
            canonical_action = events.load_action_snapshot(action["thread_id"])
            stream_before = events.load_stream(action["thread_id"])
        record = WorkerObservationRecord(
            schema_version="1.1",
            action_message_id=action["message_id"],
            worker_id=worker_id,
            execution_generation=generation,
            fencing_token=worker_fencing_token(
                action["message_id"], worker_id, generation
            ),
            observed_at="2026-10-04T00:00:00Z",
            native_status="failed",
            wait_attempt=3,
            owner_known=True,
            native_worker_handle="native-worker-terminal",
            host_fencing_token=(
                action["fencing_token"] if host_fence_matches else "b" * 64
            ),
        )
        assert observation_path_for(tmp_path, record).is_relative_to(tmp_path.resolve())
        WorkerObservationStore(tmp_path).save(record)

        monkeypatch.setenv("CODEX_THREAD_ID", "owner-terminal-thread-b")
        monkeypatch.setenv("CODEX_SESSION_ID", "owner-terminal-session-b")
        resumed = runner.invoke(
            main,
            [
                "dev-loop", "--resume", action["thread_id"],
                "--project-root", str(tmp_path),
            ],
        )

        assert resumed.exit_code == 0, resumed.output
        recovered = _last_json_line(resumed.output)
        if owner_ended and host_fence_matches:
            assert recovered["action"] == action["action"]
            assert recovered["message_id"] == action["message_id"]
            assert recovered["execution_generation"] == generation + 1
            assert recovered["spawn"]["invocations"][0]["outcome_path"].endswith(
                f"-g{generation + 1}.json"
            )
        else:
            assert recovered["action"] == "resource_wait"
            assert recovered["message_id"] == action["message_id"]
            assert recovered["reason_code"] == (
                "WORKER_OWNERSHIP_UNCERTAIN"
                if owner_ended else "OWNER_SESSION_OWNERSHIP_UNCERTAIN"
            )
            assert ("子任务" if owner_ended else "原会话") in recovered["suggestion"]
            assert "不要重复启动" in recovered["suggestion"]
            assert "保留现场" in recovered["suggestion"]
            assert recovered["active_action_message_id"] == action["message_id"]
            assert "spawn" not in recovered
            assert recovered["extensions"]["ae"]["execution_control"][
                "disposition"
            ] == "WAIT_RESOURCE"
        with SQLiteEventStore(tmp_path / ".ae-state" / "events.db") as events:
            assert events.load_action_snapshot(action["thread_id"]) == canonical_action
            assert events.load_stream(action["thread_id"]) == stream_before

        from auto_engineering.loop.event_store import SQLiteEventStore

        with SQLiteEventStore(tmp_path / ".ae-state" / "events.db") as events:
            snapshot = events.load_action_snapshot(action["thread_id"])
        assert snapshot is not None
        assert snapshot["message_id"] == action["message_id"]


class TestTickMode:
    def test_tick_without_result_returns_active_resume_operation(
        self,
        tmp_path,
    ) -> None:
        runner = CliRunner()
        initialized = runner.invoke(
            main,
            ["dev-loop", "--init", "实现 X", "--project-root", str(tmp_path)],
        )
        assert initialized.exit_code == 0, initialized.output
        thread_id = _last_json_line(initialized.output)["thread_id"]
        result = runner.invoke(
            main, ["dev-loop", "--tick", "--project-root", str(tmp_path)])
        assert result.exit_code == 1
        error = _last_json_line(result.output)
        assert error["error_code"] == "TICK_RESULT_REQUIRED"
        assert error["next_operation"] == {
            "operation": "resume_active_action",
            "thread_id": thread_id,
            "argv": ["dev-loop", "--resume", thread_id],
        }

    def test_status_exposes_same_active_resume_operation(self, tmp_path) -> None:
        runner = CliRunner()
        initialized = runner.invoke(
            main,
            ["dev-loop", "--init", "实现 X", "--project-root", str(tmp_path)],
        )
        assert initialized.exit_code == 0, initialized.output
        thread_id = _last_json_line(initialized.output)["thread_id"]

        status = runner.invoke(
            main,
            ["dev-loop", "--status", "--project-root", str(tmp_path)],
        )

        assert status.exit_code == 0, status.output
        summary = _last_json_line(status.output)
        assert summary["next_operation"] == {
            "operation": "resume_active_action",
            "thread_id": thread_id,
            "argv": ["dev-loop", "--resume", thread_id],
        }
        assert summary["active_action"]["stage"] == "project_setup"
        assert "result" in summary["active_action"]["work_files"]

        repeated = runner.invoke(
            main,
            ["dev-loop", "--status", "--project-root", str(tmp_path)],
        )
        assert repeated.exit_code == 0, repeated.output
        repeated_summary = _last_json_line(repeated.output)
        assert repeated_summary["tick"] == summary["tick"]
        assert repeated_summary["active_action"]["message_id"] == (
            summary["active_action"]["message_id"]
        )

    def test_validate_result_is_non_mutating_and_rejects_invalid_json(
        self, tmp_path
    ) -> None:
        runner = CliRunner()
        init = runner.invoke(
            main,
            ["dev-loop", "--init", "实现 X", "--project-root", str(tmp_path)],
        )
        assert init.exit_code == 0, init.output
        before = runner.invoke(
            main,
            ["dev-loop", "--status", "--project-root", str(tmp_path)],
        )
        result_file = tmp_path / "invalid-result.json"
        result_file.write_text("{", encoding="utf-8")

        validation = runner.invoke(
            main,
            [
                "dev-loop",
                "--validate-result",
                str(result_file),
                "--project-root",
                str(tmp_path),
            ],
        )
        after = runner.invoke(
            main,
            ["dev-loop", "--status", "--project-root", str(tmp_path)],
        )

        assert validation.exit_code == 1
        assert _last_json_line(validation.output)["error_code"] == "RESULT_PARSE_ERROR"
        assert _last_json_line(after.output) == _last_json_line(before.output)

    def test_validate_result_repair_action_returns_zero(
        self, tmp_path, monkeypatch, capsys
    ) -> None:
        """validate 产出可修复 Action 时，协议响应本身不是进程错误。"""
        dev_loop_module = importlib.import_module("auto_engineering.cli.dev_loop")
        from auto_engineering.host.outcome_journal import OutcomeJournal
        from auto_engineering.loop.event_store import SQLiteEventStore
        from auto_engineering.loop.events import LoopEventType
        from auto_engineering.loop.tick_orchestrator import TickOrchestrator

        initialized = CliRunner().invoke(
            main,
            ["dev-loop", "--init", "实现 X", "--project-root", str(tmp_path)],
        )
        assert initialized.exit_code == 0, initialized.output
        active_action = _last_json_line(initialized.output)
        result_file = tmp_path / "candidate-result.json"
        rejected_result = {
            "message_type": "result",
            "message_id": "candidate-result-1",
            "causation_id": active_action["message_id"],
        }
        result_file.write_text(json.dumps(rejected_result), encoding="utf-8")

        class FakeOrchestrator:
            def read_result_file(self, _result_file):
                return rejected_result, None

            def active_action_snapshot(self):
                return active_action

            def validate_result_dict(self, submitted_result):
                assert submitted_result == rejected_result
                result_file.write_text('{"message_id":"replacement"}', encoding="utf-8")
                return {
                    "action": "error",
                    "error_code": "HOST_EVIDENCE_INVALID",
                    "message": "需要修复当前 Action",
                }

            def state_snapshot(self):
                with SQLiteEventStore(tmp_path / ".ae-state" / "events.db") as store:
                    return store.load_projection(active_action["thread_id"])

        monkeypatch.setattr(
            TickOrchestrator,
            "restore_from_event_store",
            classmethod(lambda cls, *args, **kwargs: FakeOrchestrator()),
        )
        def record_rejected_candidate(**kwargs):
            assert kwargs["submitted_result"] == rejected_result
            journal = OutcomeJournal(tmp_path)
            journal.prepare(
                active_action["message_id"],
                rejected_result,
                fingerprint="b" * 64,
            )
            journal.reject(
                active_action["message_id"],
                error_code="HOST_EVIDENCE_INVALID",
                violations=["plan"],
            )
            return True

        monkeypatch.setattr(
            dev_loop_module,
            "_record_outcome_acceptance",
            record_rejected_candidate,
        )
        monkeypatch.setattr(
            dev_loop_module,
            "_project_result_repair_action",
            lambda *_args: {
                "action": "architect",
                "result_rejection": {"repair_required": True},
            },
        )

        dev_loop_module.run_tick_validate(result_file, tmp_path)

        output = capsys.readouterr().out
        assert json.loads(output.strip())["result_rejection"]["repair_required"] is True
        with SQLiteEventStore(tmp_path / ".ae-state" / "events.db") as store:
            facts = store.load_stream(active_action["thread_id"])
        rejection_event = next(
            event for event in facts
            if event.event_type is LoopEventType.RESULT_REJECTION_RECORDED
        )
        assert rejection_event.causation_id == active_action["message_id"]
        assert rejection_event.to_dict()["payload"]["candidate_result_message_id"] == (
            "candidate-result-1"
        )

    def test_project_setup_completion_commits_profile_stage_and_next_action(
        self, tmp_path
    ) -> None:
        """真跑回归：独立 CLI 进程恢复后必须原子进入 gap_scan。"""

        design = tmp_path / "design.md"
        design.write_text("# 产品设计\n## 页面\n实现页面。\n", encoding="utf-8")
        runner = CliRunner()
        initialized = runner.invoke(
            main,
            [
                "dev-loop", "--init", "--design-doc", str(design),
                "--project-root", str(tmp_path),
            ],
        )
        assert initialized.exit_code == 0, initialized.output
        action = _last_json_line(initialized.output)
        assert action["stage"] == "project_setup"

        (tmp_path / "src").mkdir()
        (tmp_path / "tests").mkdir()
        (tmp_path / "package.json").write_text(json.dumps({
            "scripts": {
                "test": "node -e \"console.log('1 test passed')\"",
                "lint": "node -e \"console.log('lint passed')\"",
                "typecheck": "node -e \"console.log('typecheck passed')\"",
                "build": "node -e \"console.log('build passed')\"",
            },
            "devDependencies": {"typescript": "^5.0.0"},
        }), encoding="utf-8")
        work_files = action["host_execution"]["work_files"]
        coordinator_file = tmp_path / work_files["coordinator_result"]
        result_file = tmp_path / work_files["result"]
        coordinator_file.parent.mkdir(parents=True, exist_ok=True)
        coordinator_file.write_text(json.dumps({
            "result_type": "project_setup_completed",
            "artifacts": ["package.json", "src", "tests"],
        }), encoding="utf-8")

        finalized = runner.invoke(
            main,
            [
                "dev-loop", "--finalize-result", str(coordinator_file),
                "--output-result", str(result_file),
                "--project-root", str(tmp_path),
            ],
        )
        assert finalized.exit_code == 0, finalized.output
        validation = runner.invoke(
            main,
            [
                "dev-loop", "--validate-result", str(result_file),
                "--project-root", str(tmp_path),
            ],
        )
        assert validation.exit_code == 0, validation.output

        ticked = runner.invoke(
            main,
            [
                "dev-loop", "--tick", "--result", str(result_file),
                "--project-root", str(tmp_path),
            ],
        )

        assert ticked.exit_code == 0, ticked.output
        next_action = _last_json_line(ticked.output)
        assert next_action["stage"] == "gap_scan"

    def test_node_project_setup_accepts_marked_entry_via_public_cli(
        self, tmp_path
    ) -> None:
        """公开 CLI 不得把 Node 工具链的最小入口误判为业务实现。"""
        design = tmp_path / "design.md"
        design.write_text("# 产品设计\n## 页面\n实现页面。\n", encoding="utf-8")
        runner = CliRunner()
        initialized = runner.invoke(
            main,
            [
                "dev-loop", "--init", "--design-doc", str(design),
                "--project-root", str(tmp_path),
            ],
        )
        assert initialized.exit_code == 0, initialized.output
        action = _last_json_line(initialized.output)
        assert action["stage"] == "project_setup"

        (tmp_path / "src").mkdir()
        (tmp_path / "tests").mkdir()
        (tmp_path / "src" / "main.js").write_text(
            "// setup smoke entry — replaced after architect stage\n"
            "export {};\n",
            encoding="utf-8",
        )
        (tmp_path / "tests" / "smoke.test.js").write_text(
            "// setup smoke\n", encoding="utf-8"
        )
        (tmp_path / "package.json").write_text(json.dumps({
            "scripts": {
                "test": "node -e \"console.log('test passed')\"",
                "lint": "node -e \"console.log('lint passed')\"",
                "typecheck": "node -e \"console.log('typecheck passed')\"",
                "build": "node -e \"console.log('build passed')\"",
            },
        }), encoding="utf-8")
        work_files = action["host_execution"]["work_files"]
        coordinator_file = tmp_path / work_files["coordinator_result"]
        result_file = tmp_path / work_files["result"]
        coordinator_file.parent.mkdir(parents=True, exist_ok=True)
        coordinator_file.write_text(json.dumps({
            "result_type": "project_setup_completed",
            "artifacts": ["package.json", "src/main.js", "tests/smoke.test.js"],
        }), encoding="utf-8")

        finalized = runner.invoke(main, [
            "dev-loop", "--finalize-result", str(coordinator_file),
            "--output-result", str(result_file), "--project-root", str(tmp_path),
        ])
        assert finalized.exit_code == 0, finalized.output
        validated = runner.invoke(main, [
            "dev-loop", "--validate-result", str(result_file),
            "--project-root", str(tmp_path),
        ])
        assert validated.exit_code == 0, validated.output
        ticked = runner.invoke(main, [
            "dev-loop", "--tick", "--result", str(result_file),
            "--project-root", str(tmp_path),
        ])

        assert ticked.exit_code == 0, ticked.output
        assert _last_json_line(ticked.output)["stage"] == "gap_scan"

    def test_project_setup_failure_result_is_bounded_across_public_cli_ticks(
        self, tmp_path
    ) -> None:
        """公开 CLI 必须把宿主失败逐 Tick 交回 Core，第三次进入 WAIT_RESOURCE。"""
        runner = CliRunner()
        initialized = runner.invoke(
            main,
            ["dev-loop", "--init", "实现一个页面", "--project-root", str(tmp_path)],
        )
        assert initialized.exit_code == 0, initialized.output
        action = _last_json_line(initialized.output)
        assert action["action"] == "project_setup_required"

        for attempt in range(1, 4):
            work_files = action["host_execution"]["work_files"]
            coordinator = tmp_path / work_files["coordinator_result"]
            result = tmp_path / work_files["result"]
            coordinator.parent.mkdir(parents=True, exist_ok=True)
            coordinator.write_text(json.dumps({
                "result_type": "project_setup_failed",
                "artifacts": [],
                "failure_code": "PROJECT_SETUP_BUILD_FAILED",
                "failure_summary": "构建产物包含绝对路径 symlink",
                "attempts_in_action": 2,
            }), encoding="utf-8")
            finalized = runner.invoke(main, [
                "dev-loop", "--finalize-result", str(coordinator),
                "--output-result", str(result), "--project-root", str(tmp_path),
            ])
            assert finalized.exit_code == 0, finalized.output
            validated = runner.invoke(main, [
                "dev-loop", "--validate-result", str(result),
                "--project-root", str(tmp_path),
            ])
            assert validated.exit_code == 0, validated.output
            retryable_result = result.read_bytes()
            ticked = runner.invoke(main, [
                "dev-loop", "--tick", "--result", str(result),
                "--project-root", str(tmp_path),
            ])
            assert ticked.exit_code == 0, ticked.output
            action = _last_json_line(ticked.output)
            if attempt < 3:
                assert action["action"] == "project_setup_required"
                assert action["setup_failure_streak"] == attempt

        assert action["action"] == "resource_wait"
        assert action["reason_code"] == "PROJECT_SETUP_RETRY_EXHAUSTED"
        assert action["setup_failure_streak"] == 3

        from auto_engineering.loop.event_store import SQLiteEventStore

        with SQLiteEventStore(tmp_path / ".ae-state" / "events.db") as events:
            event_count_before_yield_replay = len(events.load_stream(action["thread_id"]))

        # WAIT_RESOURCE 是当前宿主调用的 yield 边界；即使宿主按当前等待
        # Action 重新生成 Result，CLI 也只能返回同一等待视图，不能继续消费 Tick。
        retry_payload = json.loads(retryable_result)
        retry_payload["message_id"] = "setup-after-resource-wait"
        retry_payload["causation_id"] = action["message_id"]
        retry_payload["tick"] = action["tick"]
        wait_result = tmp_path / action["host_execution"]["work_files"]["result"]
        wait_result.parent.mkdir(parents=True, exist_ok=True)
        wait_result.write_text(json.dumps(retry_payload), encoding="utf-8")
        replayed = runner.invoke(main, [
            "dev-loop", "--tick", "--result", str(wait_result),
            "--project-root", str(tmp_path),
        ])
        assert replayed.exit_code == 0, replayed.output
        replayed_action = _last_json_line(replayed.output)
        assert replayed_action["action"] == "resource_wait"
        assert replayed_action["reason_code"] == "PROJECT_SETUP_RETRY_EXHAUSTED"
        assert replayed_action["setup_failure_streak"] == 3
        assert replayed_action["active_action_message_id"] == action["active_action_message_id"]

        status = runner.invoke(main, [
            "dev-loop", "--status", "--format", "json",
            "--project-root", str(tmp_path),
        ])
        assert status.exit_code == 0, status.output
        status_body = _last_json_line(status.output)
        assert status_body["active_action"]["host_execution"][
            "resource_recovery"
        ]["required_operation"] == "repair_environment_then_submit_setup_result"
        assert "next_operation" not in status_body
        recovery_action = status_body["active_action"]
        assert recovery_action["expected_format"]["result_type"] == (
            "project_setup_completed"
        )
        recovery_operations = recovery_action["host_execution"]["operations"]
        assert "--finalize-result" in recovery_operations["finalize"]["argv"]
        assert "--validate-result" in recovery_operations["validate"]["argv"]
        assert "--tick" in recovery_operations["submit"]["argv"]

        with SQLiteEventStore(tmp_path / ".ae-state" / "events.db") as events:
            assert len(events.load_stream(action["thread_id"])) == event_count_before_yield_replay

        # WAIT_RESOURCE 仍允许宿主在修复项目能力后恢复原 Setup Action。
        (tmp_path / "src").mkdir()
        (tmp_path / "tests").mkdir()
        (tmp_path / "package.json").write_text(json.dumps({
            "scripts": {
                "test": "node -e \"console.log('1 test passed')\"",
                "lint": "node -e \"console.log('lint passed')\"",
                "typecheck": "node -e \"console.log('typecheck passed')\"",
                "build": "node -e \"console.log('build passed')\"",
            },
            "devDependencies": {"typescript": "^5.0.0"},
        }), encoding="utf-8")
        recovery_files = recovery_action["work_files"]
        recovery_coordinator = tmp_path / recovery_files["coordinator_result"]
        recovery_coordinator.parent.mkdir(parents=True, exist_ok=True)
        recovery_coordinator.write_text(json.dumps({
            "result_type": "project_setup_completed",
            "artifacts": ["package.json", "src", "tests"],
        }), encoding="utf-8")
        recovered = runner.invoke(
            main, recovery_operations["finalize"]["argv"][1:]
        )
        assert recovered.exit_code == 0, recovered.output
        recovered_validation = runner.invoke(
            main, recovery_operations["validate"]["argv"][1:]
        )
        assert recovered_validation.exit_code == 0, recovered_validation.output
        recovered_tick = runner.invoke(
            main, recovery_operations["submit"]["argv"][1:]
        )
        assert recovered_tick.exit_code == 0, recovered_tick.output
        assert _last_json_line(recovered_tick.output)["action"] == "architect"


class TestStatusMode:
    def test_status_action_summary_exposes_current_gap_and_work_contract(
        self,
    ) -> None:
        from auto_engineering.cli.dev_loop import _status_action_summary

        summary = _status_action_summary({
            "message_id": "action-7",
            "correlation_id": "thread-1",
            "causation_id": "result-6",
            "thread_id": "thread-1",
            "tick": 2,
            "execution_generation": 1,
            "action": "gap_review",
            "stage": "gap_review",
            "current_gap_index": 1,
            "total_gaps": 3,
            "current_gap": {"id": "gap-2", "summary": "缺少接口错误合同"},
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
            "work_files": {"result": ".ae-state/work/action-7/result.json"},
            "expected_format": {"decision": {"gap_id": "string"}},
            "context": {"private": "must-not-leak"},
        })

        assert summary == {
            "message_id": "action-7",
            "correlation_id": "thread-1",
            "causation_id": "result-6",
            "thread_id": "thread-1",
            "tick": 2,
            "execution_generation": 1,
            "action": "gap_review",
            "stage": "gap_review",
            "current_gap_index": 1,
            "total_gaps": 3,
            "current_gap": {"id": "gap-2", "summary": "缺少接口错误合同"},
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
            "work_files": {"result": ".ae-state/work/action-7/result.json"},
            "expected_format": {"decision": {"gap_id": "string"}},
        }

    def test_setup_resource_wait_status_does_not_prescribe_resume_before_recovery(self) -> None:
        from auto_engineering.cli.dev_loop import (
            _status_action_summary,
            _status_resume_operation,
        )
        from auto_engineering.host.project_setup_recovery import (
            apply_project_setup_recovery,
        )

        action = {
            "message_id": "setup-wait-1",
            "thread_id": "thread-setup-1",
            "action": "resource_wait",
            "stage": "project_setup",
            "retry_stage": "project_setup",
            "reason_code": "PROJECT_SETUP_RETRY_EXHAUSTED",
            "host_execution": {
                "resource_recovery": {
                    "schema_version": "1.0",
                    "status": "WAIT_RESOURCE",
                    "reason_code": "PROJECT_SETUP_RETRY_EXHAUSTED",
                    "recovery_result_type": "project_setup_completed",
                    "retry_mode": "revalidate_same_action",
                    "spawn_permitted": False,
                    "forbidden_operations": [
                        "submit_resource_wait", "advance_stage",
                    ],
                    "required_operation": "repair_environment_then_submit_setup_result",
                },
            },
            "extensions": {
                "ae": {
                    "execution_control": {
                        "schema_version": "1.0",
                        "disposition": "WAIT_RESOURCE",
                        "continuation_required": False,
                        "yield_allowed": True,
                        "allowed_stop_reasons": ["resource_wait"],
                        "reason_code": "PROJECT_SETUP_RETRY_EXHAUSTED",
                    },
                },
            },
        }
        operations = {
            "finalize": {"argv": ["runner", "--finalize-result", "result.json"]},
            "validate": {"argv": ["runner", "--validate-result", "result.json"]},
            "submit": {"argv": ["runner", "--tick", "--result", "result.json"]},
        }
        host_execution = {"operations": operations}
        mapped_action = dict(action)
        apply_project_setup_recovery(action, mapped_action, host_execution)
        mapped_action["host_execution"] = host_execution
        summary = _status_action_summary(mapped_action)

        assert summary["host_execution"]["resource_recovery"] == action[
            "host_execution"
        ]["resource_recovery"]
        assert summary["expected_format"] == {
            "result_type": "project_setup_completed",
            "artifacts": ["修复后的项目能力入口、工具链与最小非业务验证"],
        }
        assert summary["host_execution"]["operations"] == operations
        assert _status_resume_operation("thread-setup-1", summary) is None

    def test_status_does_not_expose_setup_recovery_operations_for_other_action(self) -> None:
        from auto_engineering.cli.action_status import status_action_summary

        summary = status_action_summary({
            "message_id": "developer-1",
            "thread_id": "thread-setup-1",
            "action": "developer",
            "stage": "developer",
            "retry_stage": "developer",
            "reason_code": "PROJECT_SETUP_RETRY_EXHAUSTED",
            "host_execution": {
                "resource_recovery": {
                    "status": "WAIT_RESOURCE",
                    "reason_code": "PROJECT_SETUP_RETRY_EXHAUSTED",
                    "required_operation": (
                        "repair_environment_then_submit_setup_result"
                    ),
                },
                "operations": {
                    "submit": {
                        "argv": ["runner", "--tick", "--result", "result.json"],
                    },
                },
            },
        })

        assert "operations" not in summary["host_execution"]

    def test_status_hides_incomplete_setup_recovery_operations(self) -> None:
        from auto_engineering.cli.action_status import status_action_summary

        action = {
            "action": "resource_wait",
            "stage": "project_setup",
            "retry_stage": "project_setup",
            "reason_code": "PROJECT_SETUP_RETRY_EXHAUSTED",
            "host_execution": {
                "resource_recovery": {
                    "status": "WAIT_RESOURCE",
                    "reason_code": "PROJECT_SETUP_RETRY_EXHAUSTED",
                    "recovery_result_type": "project_setup_completed",
                    "retry_mode": "revalidate_same_action",
                    "spawn_permitted": False,
                    "required_operation": (
                        "repair_environment_then_submit_setup_result"
                    ),
                },
                "operations": {
                    "submit": {
                        "argv": ["runner", "--tick", "--result", "result.json"],
                    },
                },
            },
        }

        summary = status_action_summary(action)

        assert "operations" not in summary["host_execution"]

    @pytest.mark.parametrize(
        ("reason_code", "required_operation"),
        [
            ("WORKER_OWNERSHIP_UNCERTAIN", "wait_for_terminal_worker_observation"),
            ("PROJECT_SETUP_RETRY_EXHAUSTED", "other_operation"),
        ],
    )
    def test_status_does_not_resume_unrecognized_resource_wait(
        self, reason_code: str, required_operation: str,
    ) -> None:
        from auto_engineering.cli.dev_loop import _status_resume_operation

        status_action = {
            "thread_id": "thread-resource-1",
            "action": "resource_wait",
            "stage": "project_setup",
            "retry_stage": "project_setup",
            "reason_code": reason_code,
            "host_execution": {
                "resource_recovery": {
                    "status": "WAIT_RESOURCE",
                    "reason_code": reason_code,
                    "resume_operation": "resume_active_action",
                    "retry_mode": "reexecute_active_action",
                    "spawn_permitted": False,
                    "required_operation": required_operation,
                },
            },
            "extensions": {
                "ae": {
                    "execution_control": {
                        "disposition": "WAIT_RESOURCE",
                        "continuation_required": False,
                        "yield_allowed": True,
                    },
                },
            },
        }

        assert _status_resume_operation("thread-resource-1", status_action) is None

    def test_status_action_summary_exposes_issued_build_identity(self) -> None:
        from auto_engineering.cli.dev_loop import _status_action_summary

        summary = _status_action_summary({
            "message_id": "action-7",
            "extensions": {
                "ae": {
                    "runtime_revision": {
                        "engine_build_id": "build-issued",
                    },
                },
            },
        })

        assert summary["runtime_identity"] == {
            "engine_build_id": "build-issued",
        }

    def test_status_accepts_documented_json_format(self, tmp_path) -> None:
        """Skill 文档中的 --format json 调用必须保持兼容。"""
        runner = CliRunner()
        init = runner.invoke(
            main,
            ["dev-loop", "--init", "实现 X", "--project-root", str(tmp_path)],
        )
        assert init.exit_code == 0, init.output

        status = runner.invoke(
            main,
            [
                "dev-loop",
                "--status",
                "--format",
                "json",
                "--project-root",
                str(tmp_path),
            ],
        )

        assert status.exit_code == 0, status.output
        payload = _last_json_line(status.output)
        assert payload["current_stage"] == "project_setup"
        assert payload["runtime_identity"]["status"] == "match"

    def test_init_then_status_roundtrip(self, tmp_path) -> None:
        """--init 落 EventStore → 独立 --status 调用恢复并输出状态."""
        runner = CliRunner()
        init = runner.invoke(
            main,
            ["dev-loop", "--init", "实现 X", "--project-root", str(tmp_path)],
        )
        assert init.exit_code == 0, init.output
        init_action = _last_json_line(init.output)
        thread_id = init_action["thread_id"]

        status = runner.invoke(
            main, ["dev-loop", "--status", "--project-root", str(tmp_path)])
        assert status.exit_code == 0, status.output
        summary = _last_json_line(status.output)
        assert summary["thread_id"] == thread_id
        assert summary["current_stage"] == "project_setup"

    def test_resume_reloads_same_active_action_from_event_store(self, tmp_path) -> None:
        """新的 CLI 调用必须从 EventStore 恢复同一个 active Action。"""

        source_root = str(Path(__file__).parents[1])
        # 使用测试准备阶段已缓存的锁定依赖，仍由真实入口创建独立运行时。
        environment = build_test_subprocess_env({
            "PYTHONPATH": source_root,
        })

        def run_cli(*arguments: str) -> dict:
            with subprocess.Popen(
                [str(Path(source_root) / "scripts" / "ae-run"), *arguments],
                cwd=tmp_path,
                env=environment,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                start_new_session=True,
            ) as process:
                try:
                    stdout, _ = process.communicate(timeout=25)
                except subprocess.TimeoutExpired:
                    with suppress(ProcessLookupError):
                        os.killpg(process.pid, signal.SIGKILL)
                    pytest.fail(f"{arguments[1]} 子进程超过 25 秒", pytrace=False)
                assert process.returncode == 0, f"{arguments[1]} 退出码 {process.returncode}"
                return _last_json_line(stdout)

        initial_action = run_cli(
            "dev-loop", "--init", "实现跨进程恢复", "--project-root", str(tmp_path),
        )
        assert (tmp_path / ".ae-state" / ".ae-runtime" / "bin" / "python").is_file()

        resumed_action = run_cli(
            "dev-loop", "--resume", initial_action["thread_id"],
            "--project-root", str(tmp_path),
        )

        assert resumed_action["thread_id"] == initial_action["thread_id"]
        assert resumed_action["message_id"] == initial_action["message_id"]
        assert resumed_action["tick"] == initial_action["tick"]
        assert resumed_action["stage"] == initial_action["stage"]
        assert resumed_action.get("spawn") == initial_action.get("spawn")

    def test_status_without_event_store_errors(self, tmp_path) -> None:
        """无 EventStore → restore raise → 非零退出 (不静默假成功)."""
        runner = CliRunner()
        result = runner.invoke(
            main, ["dev-loop", "--status", "--project-root", str(tmp_path)])
        assert result.exit_code != 0

    def test_status_does_not_use_terminal_lease_as_event_fact(
        self, tmp_path, monkeypatch,
    ) -> None:
        from dataclasses import replace

        from auto_engineering.host.runtime_driver import (
            HostRunLease,
            HostRunLeaseStore,
        )

        runner = CliRunner()
        initialized = runner.invoke(
            main,
            ["dev-loop", "--init", "实现 X", "--project-root", str(tmp_path)],
        )
        assert initialized.exit_code == 0, initialized.output
        action = _last_json_line(initialized.output)
        lease = HostRunLease.from_action(
            action, platform="codex", host_session_id="terminal-session",
        )
        HostRunLeaseStore(tmp_path).save(replace(
            lease,
            disposition="TERMINAL",
            continuation_required=False,
            yield_allowed=True,
        ))

        status = runner.invoke(
            main, ["dev-loop", "--status", "--project-root", str(tmp_path)],
        )

        assert status.exit_code == 0, status.output
        summary = _last_json_line(status.output)
        assert summary["thread_id"] == action["thread_id"]
        assert summary["current_stage"] == "project_setup"
        assert summary["expected_stage"] == "project_setup"

        generic = runner.invoke(
            main, ["status", "--format", "json", "--project-root", str(tmp_path)],
        )
        assert generic.exit_code == 0, generic.output
        generic_summary = json.loads(generic.output)
        assert generic_summary["thread_id"] == action["thread_id"]
        assert generic_summary["stage"] == "project_setup"


class TestMutexAndLegacy:
    def test_relative_design_doc_resolves_against_explicit_project_root(
        self, tmp_path, monkeypatch,
    ) -> None:
        project = tmp_path / "target"
        launcher = tmp_path / "launcher"
        (project / "design").mkdir(parents=True)
        launcher.mkdir()
        (project / "design/spec.md").write_text(
            "# 设计\n## 模块\n实现模块。\n", encoding="utf-8",
        )
        monkeypatch.chdir(launcher)

        result = CliRunner().invoke(main, [
            "dev-loop", "--init", "按设计实现",
            "--design-doc", "design/spec.md",
            "--project-root", str(project),
        ])

        assert result.exit_code == 0, result.output

    def test_finalize_result_accepts_non_spawn_coordinator_payload(
        self, tmp_path
    ) -> None:
        runner = CliRunner()
        initialized = runner.invoke(
            main,
            ["dev-loop", "--init", "实现 X", "--project-root", str(tmp_path)],
        )
        assert initialized.exit_code == 0, initialized.output
        action = _last_json_line(initialized.output)
        work_files = action["host_execution"]["work_files"]
        payload = tmp_path / work_files["coordinator_result"]
        payload.parent.mkdir(parents=True, exist_ok=True)
        payload.write_text(
            json.dumps({
                "result_type": "project_setup_completed",
                "artifacts": ["pyproject.toml"],
            }),
            encoding="utf-8",
        )

        result = runner.invoke(
            main,
            [
                "dev-loop",
                "--finalize-result",
                str(tmp_path / "stale-coordinator-result.json"),
                "--output-result",
                str(tmp_path / "stale-result.json"),
                "--project-root",
                str(tmp_path),
            ],
        )

        assert result.exit_code == 0, result.output
        finalized = _last_json_line(result.output)
        assert finalized["message_type"] == "result"
        assert finalized["causation_id"] == action["message_id"]
        assert finalized["stage"] == action["stage"]
        assert finalized["result_type"] == "project_setup_completed"
        assert finalized["artifacts"] == ["pyproject.toml"]
        canonical_result = tmp_path / work_files["result"]
        assert json.loads(
            canonical_result.read_text(encoding="utf-8")
        ) == finalized
        assert not (tmp_path / "stale-result.json").exists()

    def test_finalize_missing_spawn_outputs_becomes_protocol_failure(
        self, tmp_path: Path, monkeypatch, capsys
    ) -> None:
        """真实 CLI Finalizer 不得把 spawn 空交接误报为输入错误。"""
        dev_loop_module = importlib.import_module("auto_engineering.cli.dev_loop")
        from auto_engineering.host.spawn_contract import WorkerInvocationSpec
        from auto_engineering.loop import event_store as event_store_module

        prompt_ref = ".ae-state/effects/prompt/worker.txt"
        invocation = WorkerInvocationSpec(
            worker_id="architect-0",
            role="architect",
            prompt_ref=prompt_ref,
            prompt_sha256="a" * 64,
            requested_effort="xhigh",
            isolation="fresh_context",
            capabilities={
                "may_drive_loop": False,
                "may_spawn_workers": False,
            },
            receipt_path=".ae-state/spawn-proofs/architect-0.json",
            outcome_path=".ae-state/host-runtime/worker-outcomes/architect-0.json",
        )
        action = {
            "schema_version": "1.1",
            "message_id": "architect-action-1",
            "thread_id": "thread-1",
            "stage": "architect",
            "spawn": {
                "contract_version": "1.0",
                "count": 1,
                "parallel": False,
                "effort": "xhigh",
                "invocations": [invocation.to_dict()],
            },
            "host_execution": {
                "platform": "codex",
                "work_files": {
                    "outcomes": ".ae-state/host-runtime/work/a/outcomes.json",
                    "coordinator_result": (
                        ".ae-state/host-runtime/work/a/coordinator-result.json"
                    ),
                    "result": ".ae-state/host-runtime/work/a/result.json",
                },
            },
        }

        class FakeEvents:
            def __init__(self, *args, **kwargs) -> None:
                del args, kwargs

            def unfinished_threads(self) -> list[str]:
                return ["thread-1"]

            def load_action_snapshot(self, thread_id: str):
                assert thread_id == "thread-1"
                return action

            def close(self) -> None:
                pass

        monkeypatch.setattr(event_store_module, "SQLiteEventStore", FakeEvents)
        monkeypatch.setattr(dev_loop_module, "_active_thread", lambda store: "thread-1")
        monkeypatch.setattr(dev_loop_module, "_map_action_for_host", lambda value: value)

        from auto_engineering.cli.dev_loop import run_tick_finalize

        # 旧调用者传入的路径伪装成合法成功产物；当前 Action 的 work_files
        # 缺失时也必须忽略它，不能把上一 Action 的结果投影进来。
        (tmp_path / "missing-outcomes.json").write_text(
            json.dumps({"outcomes": [{"stale": True}]}), encoding="utf-8"
        )
        (tmp_path / "empty-coordinator.json").write_text(
            json.dumps({"stale": True}), encoding="utf-8"
        )
        run_tick_finalize(
            tmp_path / "missing-outcomes.json",
            tmp_path / "empty-coordinator.json",
            tmp_path,
            output_result_file=tmp_path / "result.json",
        )

        result = json.loads(capsys.readouterr().out.strip())
        assert result["spawned"] is False
        assert result["spawn_error_code"] == "HOST_PROTOCOL_FAILURE"
        canonical_result = (
            tmp_path / ".ae-state/host-runtime/work/a/result.json"
        )
        assert json.loads(canonical_result.read_text()) == result

        # 空 JSON 交接与缺文件必须共享同一失败事实；重复提交同一失败
        # 应保持幂等，真正的重试由新的 execution_generation 触发。
        (tmp_path / "empty-coordinator.json").write_text("{}")
        (tmp_path / "missing-outcomes.json").write_text('{"outcomes":[]}')
        run_tick_finalize(
            tmp_path / "missing-outcomes.json",
            tmp_path / "empty-coordinator.json",
            tmp_path,
            output_result_file=tmp_path / "result.json",
        )
        repeated = json.loads(capsys.readouterr().out.strip())
        assert repeated["spawned"] is False
        assert repeated["spawn_error_code"] == "HOST_PROTOCOL_FAILURE"
        assert repeated["spawn_retry_attempt"] == 1

    def test_finalize_private_outcome_enters_host_attestation_repair(
        self, tmp_path: Path, monkeypatch, capsys
    ) -> None:
        """私有 outcome 存在时不得推进 Worker 失败代际或重新 spawn。"""
        dev_loop_module = importlib.import_module("auto_engineering.cli.dev_loop")
        from auto_engineering.host.spawn_contract import WorkerInvocationSpec
        from auto_engineering.loop import event_store as event_store_module

        invocation = WorkerInvocationSpec(
            worker_id="architect-0",
            role="architect",
            prompt_ref=".ae-state/effects/prompt/worker.txt",
            prompt_sha256="a" * 64,
            requested_effort="xhigh",
            isolation="fresh_context",
            capabilities={
                "may_drive_loop": False,
                "may_spawn_workers": False,
            },
            receipt_path=".ae-state/spawn-proofs/architect-0.json",
            outcome_path=".ae-state/host-runtime/worker-outcomes/architect-0.json",
        )
        action = {
            "schema_version": "1.1",
            "message_id": "architect-action-attestation-repair",
            "thread_id": "thread-attestation-repair",
            "stage": "architect",
            "action": "architect",
            "spawn": {
                "contract_version": "1.0",
                "count": 1,
                "parallel": False,
                "effort": "xhigh",
                "invocations": [invocation.to_dict()],
            },
            "host_execution": {
                "platform": "codex",
                "workers": [{
                    "worker_id": "architect-0",
                    "prompt_ref": invocation.prompt_ref,
                    "outcome_path": invocation.outcome_path,
                    "record_worker_outcome": {
                        "argv_template": ["runner", "--record-worker-outcome"],
                    },
                }],
                "work_files": {
                    "outcomes": ".ae-state/host-runtime/work/a/outcomes.json",
                    "coordinator_result": (
                        ".ae-state/host-runtime/work/a/coordinator-result.json"
                    ),
                    "result": ".ae-state/host-runtime/work/a/result.json",
                },
            },
        }

        class FakeEvents:
            def __init__(self, *args, **kwargs) -> None:
                del args, kwargs

            def unfinished_threads(self) -> list[str]:
                return [action["thread_id"]]

            def load_action_snapshot(self, thread_id: str):
                assert thread_id == action["thread_id"]
                return action

            def close(self) -> None:
                pass

        monkeypatch.setattr(event_store_module, "SQLiteEventStore", FakeEvents)
        monkeypatch.setattr(
            dev_loop_module, "_active_thread", lambda store: action["thread_id"]
        )
        monkeypatch.setattr(
            dev_loop_module, "_map_bound_action_for_host",
            lambda value, root, **kwargs: value,
        )
        monkeypatch.setattr(dev_loop_module, "_map_action_for_host", lambda value: value)

        private_path = tmp_path / invocation.outcome_path
        private_path.parent.mkdir(parents=True, exist_ok=True)
        private_path.write_text(json.dumps({
            "worker_id": invocation.worker_id,
            "status": "completed",
            "payload": {"plan": "按设计实现"},
            "summary": "Architect 完成规划",
        }), encoding="utf-8")
        coordinator = tmp_path / "empty-coordinator.json"
        coordinator.write_text("{}", encoding="utf-8")

        from auto_engineering.cli.dev_loop import run_tick_finalize

        run_tick_finalize(
            tmp_path / "missing-outcomes.json",
            coordinator,
            tmp_path,
            output_result_file=tmp_path / "result.json",
        )

        result = _last_json_line(capsys.readouterr().out)
        assert result["action"] == "architect"
        assert "spawn" not in result
        assert result["host_execution"]["recovery"]["status"] == (
            "worker_attestation_pending"
        )
        assert result["host_execution"]["recovery"]["spawn_permitted"] is False
        assert result["host_execution"]["recovery"]["required_operation"] == (
            "record_worker_outcome_then_finalize"
        )
        assert result["result_rejection"]["error_code"] == (
            "HOST_WORKER_ATTESTATION_MISSING"
        )

    def test_internal_result_paths_are_bound_to_project_root_after_cwd_drift(
        self, tmp_path, monkeypatch
    ) -> None:
        runner = CliRunner()
        initialized = runner.invoke(
            main,
            ["dev-loop", "--init", "实现 X", "--project-root", str(tmp_path)],
        )
        assert initialized.exit_code == 0, initialized.output
        action = _last_json_line(initialized.output)

        action_key = hashlib.sha256(
            action["message_id"].encode("utf-8")
        ).hexdigest()[:24]
        work_dir = (
            tmp_path / ".ae-state" / "host-runtime" / "work" / action_key
        )
        work_dir.mkdir(parents=True, exist_ok=True)
        (work_dir / "coordinator-result.json").write_text(
            json.dumps({
                "result_type": "project_setup_completed",
                "artifacts": [],
            }),
            encoding="utf-8",
        )
        nested = tmp_path / ".ae-state" / "effects" / "prompt"
        nested.mkdir(parents=True)
        monkeypatch.chdir(nested)

        finalized = runner.invoke(
            main,
            [
                "dev-loop", "--finalize-result",
                str(work_dir / "coordinator-result.json"),
                "--output-result", str(work_dir / "result.json"),
                "--project-root", str(tmp_path),
            ],
        )
        assert finalized.exit_code == 0, finalized.output
        assert (work_dir / "result.json").is_file()
        assert not (nested / "result.json").exists()

        validated = runner.invoke(
            main,
            [
                "dev-loop", "--validate-result", str(work_dir / "result.json"),
                "--project-root", str(tmp_path),
            ],
        )
        assert validated.exit_code == 0, validated.output

        ticked = runner.invoke(
            main,
            [
                "dev-loop", "--tick", "--result", str(work_dir / "result.json"),
                "--project-root", str(tmp_path),
            ],
        )
        assert ticked.exit_code == 0, ticked.output
        assert not work_dir.exists()

    @pytest.mark.loop_scenario(id="R17", level="L2", evidence=["current_action_causation", "stale_result_ignored"])
    def test_finalize_rebinds_stale_paths_to_active_action_work_files(
        self, tmp_path, scenario_evidence
    ) -> None:
        """跨 Tick 误传旧路径时，Finalizer 仍只消费当前 Action 的文件。"""
        runner = CliRunner()
        design = tmp_path / "design.md"
        design.write_text(
            "## B1 设计\n### B1.1 函数\n实现一个函数。\n",
            encoding="utf-8",
        )
        initialized = runner.invoke(
            main,
            [
                "dev-loop", "--init", "实现 X", "--design-doc", str(design),
                "--project-root", str(tmp_path),
            ],
        )
        assert initialized.exit_code == 0, initialized.output
        first = _last_json_line(initialized.output)
        first_files = first["host_execution"]["work_files"]
        (tmp_path / "src").mkdir()
        (tmp_path / "tests").mkdir()
        (tmp_path / "package.json").write_text(
            json.dumps({
                "scripts": {
                    "test": "node -e \"console.log('1 test passed')\"",
                    "lint": "node -e \"console.log('lint passed')\"",
                    "typecheck": "node -e \"console.log('typecheck passed')\"",
                    "build": "node -e \"console.log('build passed')\"",
                },
                "devDependencies": {"typescript": "^5.0.0"},
            }),
            encoding="utf-8",
        )
        first_payload = tmp_path / first_files["coordinator_result"]
        first_payload.parent.mkdir(parents=True, exist_ok=True)
        first_payload.write_text(
            json.dumps({
                "result_type": "project_setup_completed",
                "artifacts": ["package.json", "src", "tests"],
            }),
            encoding="utf-8",
        )
        first_finalize = runner.invoke(
            main,
            [
                "dev-loop", "--finalize-result", str(first_payload),
                "--output-result", str(tmp_path / first_files["result"]),
                "--project-root", str(tmp_path),
            ],
        )
        assert first_finalize.exit_code == 0, first_finalize.output
        advanced = runner.invoke(
            main,
            [
                "dev-loop", "--tick", "--result",
                str(tmp_path / first_files["result"]),
                "--project-root", str(tmp_path),
            ],
            env={"AE_HOST_ACTION_VIEW": "compact"},
        )
        assert advanced.exit_code == 0, advanced.output
        current = _last_json_line(advanced.output)
        assert current["message_id"] != first["message_id"]
        section_contract = current["expected_format"]["section_findings"]
        assert "仅限这些引用" in section_contract
        assert "禁止新增、缩写或推断清单外章节" in section_contract
        findings_template = current["gap_scan_section_findings_template"]
        assert [item["section_ref"] for item in findings_template] == [
            item["section_ref"] for item in current["gap_scan_section_refs"]
        ]
        assert all(
            item["verdict"] == "" and item["evidence"] == []
            for item in findings_template
        )
        current_files = current["host_execution"]["work_files"]
        prompt_ref = current["coordinator_prompt_ref"]
        prompt_text = (tmp_path / prompt_ref["path"]).read_text(encoding="utf-8")
        prompt_context = json.loads(
            prompt_text.split(
                "## 本次任务上下文（编排器注入，禁止自行虚构）", 1,
            )[1].split("```json", 1)[1].split("```", 1)[0]
        )
        assert prompt_context["section_findings_template"] == findings_template
        section_ref = prompt_context["host_design_sections"][0]["section_ref"]
        current_payload = tmp_path / current_files["coordinator_result"]
        current_payload.parent.mkdir(parents=True, exist_ok=True)
        current_payload.write_text(
            json.dumps({
                "gaps": [],
                "section_findings": [{
                    "section_ref": "1",
                    "verdict": "clear",
                    "evidence": ["使用了报告中的错误章节编号"],
                }],
            }),
            encoding="utf-8",
        )
        rejected = runner.invoke(
            main,
            [
                "dev-loop", "--finalize-result", str(current_payload),
                "--output-result", str(tmp_path / current_files["result"]),
                "--project-root", str(tmp_path),
            ],
            env={"AE_HOST_ACTION_VIEW": "compact"},
        )
        assert rejected.exit_code == 0, rejected.output
        repair = _last_json_line(rejected.output)
        assert repair["message_id"] == current["message_id"]
        assert repair["result_rejection"]["repair_required"] is True
        violations = repair["result_rejection"]["violations"]
        assert violations[0] == "SECTION_FINDING_UNKNOWN:1"
        assert len(violations) == 2
        assert violations[1].startswith("SECTION_FINDING_MISSING:")
        assert not (tmp_path / current_files["result"]).exists()

        current_payload.write_text(
            json.dumps({
                "gaps": [],
                "section_findings": [{
                    "section_ref": section_ref,
                    "verdict": "clear",
                    "evidence": ["已核对完整设计文档"],
                }],
            }),
            encoding="utf-8",
        )

        # 模拟长会话保留了上一 Action 的参数；旧文件即使存在也不得被消费。
        stale_payload = tmp_path / first_files["coordinator_result"]
        stale_result = tmp_path / first_files["result"]
        stale_payload.parent.mkdir(parents=True, exist_ok=True)
        stale_payload.write_text(json.dumps({"stale": True}), encoding="utf-8")
        finalized = runner.invoke(
            main,
            [
                "dev-loop", "--finalize-result", str(stale_payload),
                "--output-result", str(stale_result),
                "--project-root", str(tmp_path),
            ],
        )

        assert finalized.exit_code == 0, finalized.output
        result = _last_json_line(finalized.output)
        assert result["causation_id"] == current["message_id"]
        assert result["gaps"] == []
        assert (tmp_path / current_files["result"]).is_file()
        assert not stale_result.exists()
        from auto_engineering.host.outcome_journal import OutcomeJournal
        from auto_engineering.loop.event_store import SQLiteEventStore

        prepared = OutcomeJournal(tmp_path).load(current["message_id"])
        assert prepared is not None
        assert prepared["status"] == "prepared"
        assert prepared["result"]["causation_id"] == current["message_id"]
        with SQLiteEventStore(tmp_path / ".ae-state" / "events.db") as events:
            active = events.load_action_snapshot(current["thread_id"])
            stream = events.load_stream(current["thread_id"])
        assert active is not None
        assert active["message_id"] == current["message_id"]
        assert not any(
            event.event_type.value == "ResultAccepted"
            and event.causation_id == current["message_id"]
            for event in stream
        )

        validated = runner.invoke(
            main,
            [
                "dev-loop", "--validate-result",
                str(tmp_path / current_files["result"]),
                "--project-root", str(tmp_path),
            ],
        )
        assert validated.exit_code == 0, validated.output
        submitted = runner.invoke(
            main,
            [
                "dev-loop", "--tick", "--result",
                str(tmp_path / current_files["result"]),
                "--project-root", str(tmp_path),
            ],
        )
        assert submitted.exit_code == 0, submitted.output
        next_action = _last_json_line(submitted.output)
        assert next_action["message_id"] != current["message_id"]
        assert next_action["extensions"]["ae"]["execution_control"][
            "disposition"
        ] == "CONTINUE"
        accepted = OutcomeJournal(tmp_path).load(current["message_id"])
        assert accepted is not None
        assert accepted["status"] == "accepted"
        assert accepted["accepted_result_message_id"] == (
            accepted["result"]["message_id"]
        )
        with SQLiteEventStore(tmp_path / ".ae-state" / "events.db") as events:
            stream = events.load_stream(current["thread_id"])
            active = events.load_action_snapshot(current["thread_id"])
        assert active is not None
        assert active["message_id"] == next_action["message_id"]
        assert sum(
            event.event_type.value == "ResultAccepted"
            and event.causation_id == current["message_id"]
            for event in stream
        ) == 1
        scenario_evidence.assert_true(
            "current_action_causation",
            result["causation_id"] == current["message_id"]
            and prepared["result"]["causation_id"] == current["message_id"],
        )
        scenario_evidence.assert_true(
            "stale_result_ignored",
            json.loads(stale_payload.read_text(encoding="utf-8")) == {"stale": True}
            and result["causation_id"] == current["message_id"]
            and prepared["result"]["causation_id"] == current["message_id"]
            and active["message_id"] == next_action["message_id"]
            and sum(
                event.event_type.value == "ResultAccepted"
                and event.causation_id == current["message_id"]
                for event in stream
            ) == 1,
        )

    def test_init_and_tick_mutex(self, tmp_path) -> None:
        runner = CliRunner()
        result = runner.invoke(
            main,
            ["dev-loop", "--init", "req", "--tick",
             "--project-root", str(tmp_path)],
        )
        assert result.exit_code == 1
        assert "互斥" in result.output

    def test_no_requirement_no_flags_errors(self, tmp_path) -> None:
        """裸 ae dev-loop 无 requirement 无 flag → 用法错误 (不进 legacy LLM 路径)."""
        runner = CliRunner()
        result = runner.invoke(
            main, ["dev-loop", "--project-root", str(tmp_path)])
        assert result.exit_code != 0
