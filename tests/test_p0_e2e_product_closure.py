"""P0-E2E：真实 Gap Scan 宿主边界的第一条纵向回归轨迹。"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from copy import deepcopy
from pathlib import Path
from unittest.mock import MagicMock

import pytest
from click.testing import CliRunner

from auto_engineering.cli import main
from auto_engineering.cli.dev_loop import _compact_host_action
from auto_engineering.host import HostPlatform
from auto_engineering.host.adapters import adapter_for
from auto_engineering.host.capabilities import HostCapabilityError
from auto_engineering.host.execution_assembler import (
    HostEvidenceValidationError,
    HostExecutionAssembler,
    NativeWorkerOutcome,
)
from auto_engineering.host.outcome_journal import OutcomeJournal
from auto_engineering.host.process_identity import process_start_identity
from auto_engineering.host.worker_observation import WorkerObservationRecord
from auto_engineering.host.worker_observation_store import WorkerObservationStore
from auto_engineering.loop.architect_plan_coverage import architect_plan_manifest
from auto_engineering.loop.event_store import SQLiteEventStore
from auto_engineering.loop.events import LoopEventType
from auto_engineering.loop.tick_orchestrator import TickOrchestrator
from tests.subprocess_env import build_test_subprocess_env

pytestmark = pytest.mark.usefixtures("codex_host_context")


def _core(project_root: Path, event_store: SQLiteEventStore) -> TickOrchestrator:
    guardrail = MagicMock()
    guardrail.check.return_value = MagicMock(action="pass")
    return TickOrchestrator(
        project_root,
        event_store=event_store,
        guardrail=guardrail,
        gate_runner=lambda names, root: {
            name: MagicMock(passed=True, message="ok") for name in names
        },
    )


def _prove_adapter_observed_exit(project_root: Path) -> None:
    lock_dir = project_root / ".ae-state/host-runtime/.adapter-lock"
    lock_dir.mkdir(parents=True, exist_ok=True)
    host = subprocess.Popen([sys.executable, "-c", "pass"])
    host.wait(timeout=5)
    owner_pid = os.getpid()
    owner_identity = process_start_identity(owner_pid)
    assert owner_identity is not None
    (lock_dir / "owner.pid").write_text(str(owner_pid), encoding="ascii")
    (lock_dir / "owner.identity").write_text(owner_identity, encoding="ascii")
    (lock_dir / "host.pid").write_text(str(host.pid), encoding="ascii")


def _design_doc(project_root: Path) -> Path:
    path = project_root / "design.md"
    path.write_text(
        "## B1 音色克隆\n\n### C1 上传\n明确上传契约。\n",
        encoding="utf-8",
    )
    return path


def test_single_invocation_gap_scan_accepts_semantic_output_without_machine_echo(
    tmp_path: Path,
) -> None:
    """宿主只提交语义结果时，生产链应自动绑定机器事实并继续。"""

    (tmp_path / "pyproject.toml").write_text(
        "[project]\nname='p0-e2e-fixture'\n", encoding="utf-8"
    )
    (tmp_path / "src").mkdir()
    with SQLiteEventStore(tmp_path / "events.db") as events:
        core = _core(tmp_path, events)
        action = core.init(
            "按设计实现音色克隆页面",
            design_doc_path=str(_design_doc(tmp_path)),
        )
        assert action["stage"] == "gap_scan"

        adapter = adapter_for(HostPlatform.CODEX)
        profile = adapter.profile(
            detected=adapter.capabilities,
            authorized=adapter.capabilities,
        )
        mapped_action = adapter.map_action(action, profile=profile).payload
        compact_action = _compact_host_action(mapped_action, tmp_path)
        prompt_ref = compact_action["coordinator_prompt_ref"]
        prompt_text = (tmp_path / prompt_ref["path"]).read_text(encoding="utf-8")
        # 语义输入来自 Host Execution Package 的 Prompt Artifact，而不是
        # Canonical Action 私有 context；测试本身必须遵守真实宿主边界。
        assert "host_design_sections" in prompt_text
        assert "section_id" not in prompt_text
        semantic_output = {
            "gaps": [],
            "section_findings": [
                {
                    "section_ref": "§C1",
                    "verdict": "clear",
                    "evidence": ["设计章节已给出可核验的上传契约。"],
                }
            ],
        }

        assembler = HostExecutionAssembler(tmp_path)
        try:
            result = assembler.finalize(
                action=mapped_action,
                outcomes=[],
                coordinator_payload=semantic_output,
            )
        except HostEvidenceValidationError as exc:
            pytest.fail(
                "生产宿主仍要求 Agent 复制 Core-owned 字段，"
                f"而不是自动组装 canonical Result: {exc.violations}"
            )

        next_action = core.tick_dict(result)
        OutcomeJournal(tmp_path).complete_from_core(result, next_action)

    assert next_action["stage"] in {"architect", "gap_review"}
    assert next_action["action"] != "error"
    journal = tmp_path / ".ae-state/host-runtime/outcomes" / f"{action['message_id']}.json"
    persisted = json.loads(journal.read_text(encoding="utf-8"))
    assert persisted["status"] == "accepted"


@pytest.mark.loop_scenario(id="R15", level="L2", evidence=["result_causation_bound", "accepted_and_next_issued"])
def test_public_cli_gap_scan_finalize_validate_tick_roundtrip(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    scenario_evidence,
) -> None:
    """公开 CLI 必须完成 init→finalize→validate→tick 的单 Action 轨迹。"""

    (tmp_path / "pyproject.toml").write_text(
        "[project]\nname='public-cli-e2e'\n", encoding="utf-8"
    )
    (tmp_path / "src").mkdir()
    monkeypatch.setenv("AE_TOKEN_TRACKING", "1")

    class UsageCollector:
        def collect(self) -> dict[str, object]:
            return {
                "input_tokens": 30,
                "output_tokens": 6,
                "cache_read_tokens": 0,
                "cache_write_tokens": 0,
                "provider": "test",
                "usage_source": "test",
                "host_contexts": [{
                    "host_context_id": "test:main",
                    "input_tokens": 20,
                    "cache_read_tokens": 0,
                    "cache_write_tokens": 0,
                    "output_tokens": 4,
                    "model": "test-model",
                    "round_trips": 2,
                }, {
                    "host_context_id": "test:worker",
                    "input_tokens": 10,
                    "cache_read_tokens": 0,
                    "cache_write_tokens": 0,
                    "output_tokens": 2,
                    "model": "test-model",
                    "round_trips": 1,
                }],
            }

    monkeypatch.setattr(
        "auto_engineering.loop.tick_orchestrator.usage_collector_for",
        lambda _: UsageCollector(),
    )
    design = _design_doc(tmp_path)
    runner = CliRunner()

    initialized = runner.invoke(
        main,
        [
            "dev-loop", "--init", "按设计实现音色克隆页面",
            "--design-doc", str(design), "--project-root", str(tmp_path),
        ],
    )
    assert initialized.exit_code == 0, initialized.output
    action = json.loads(initialized.output.strip().splitlines()[-1])
    assert action["stage"] == "gap_scan"
    assert action["extensions"]["ae"]["execution_control"]["disposition"] == (
        "CONTINUE"
    )

    work_files = action["host_execution"]["work_files"]
    coordinator = tmp_path / work_files["coordinator_result"]
    result_file = tmp_path / work_files["result"]
    coordinator.parent.mkdir(parents=True, exist_ok=True)
    coordinator.write_text(json.dumps({
        "gaps": [],
        "section_findings": [{
            "section_ref": "§C1",
            "verdict": "clear",
            "evidence": ["设计章节已给出可核验的上传契约。"],
        }],
    }, ensure_ascii=False), encoding="utf-8")
    finalized = runner.invoke(
        main,
        [
            "dev-loop", "--finalize-result", str(coordinator),
            "--output-result", str(result_file),
            "--project-root", str(tmp_path),
        ],
    )
    assert finalized.exit_code == 0, finalized.output
    assert result_file.is_file()
    result = json.loads(result_file.read_text(encoding="utf-8"))
    assert result["causation_id"] == action["message_id"]

    validated = runner.invoke(
        main,
        [
            "dev-loop", "--validate-result", str(result_file),
            "--project-root", str(tmp_path),
        ],
    )
    assert validated.exit_code == 0, validated.output

    ticked = runner.invoke(
        main,
        [
            "dev-loop", "--tick", "--result", str(result_file),
            "--project-root", str(tmp_path),
        ],
    )
    assert ticked.exit_code == 0, ticked.output
    next_action = json.loads(ticked.output.strip().splitlines()[-1])
    assert next_action["action"] != "error"
    assert next_action["message_id"] != action["message_id"]
    assert next_action["extensions"]["ae"]["execution_control"][
        "disposition"
    ] == "CONTINUE"
    with SQLiteEventStore(tmp_path / ".ae-state" / "events.db") as events:
        usage_events = [
            event for event in events.load_stream(action["thread_id"])
            if event.event_type is LoopEventType.USAGE_RECORDED
        ]
    assert len(usage_events) == 1
    usage = usage_events[0].payload["usage"]
    assert len(usage["host_contexts"]) == 2
    assert sum(context["input_tokens"] for context in usage["host_contexts"]) == 30
    assert sum(context["round_trips"] for context in usage["host_contexts"]) == 3

    with SQLiteEventStore(tmp_path / ".ae-state" / "events.db") as events:
        stream = events.load_stream(action["thread_id"])
    assert sum(event.event_type.value == "ResultAccepted" for event in stream) == 1
    assert sum(event.event_type.value == "ActionIssued" for event in stream) == 2
    accepted = OutcomeJournal(tmp_path).load(action["message_id"])
    assert accepted is not None
    assert accepted["status"] == "accepted"
    assert accepted["accepted_result_message_id"] == result["message_id"]

    # 正常运行只创建 EventStore，不创建旧快照数据库。
    assert not (tmp_path / ".ae-state" / "checkpoints.db").exists()
    scenario_evidence.assert_true(
        "result_causation_bound",
        result["causation_id"] == action["message_id"]
        and accepted["accepted_result_message_id"] == result["message_id"],
    )
    scenario_evidence.assert_true(
        "accepted_and_next_issued",
        next_action["message_id"] != action["message_id"]
        and sum(event.event_type.value == "ResultAccepted" for event in stream) == 1
        and sum(event.event_type.value == "ActionIssued" for event in stream) == 2,
    )


@pytest.mark.parametrize(
    ("coordinator_payload", "case"),
    [
        ({}, "empty"),
        ({"gaps": []}, "missing-required"),
        ({"gaps": "none", "section_findings": []}, "wrong-type"),
    ],
)
@pytest.mark.loop_scenario(id="R16", level="L2", evidence=["invalid_inputs_repaired", "result_not_accepted"])
def test_public_cli_rejects_invalid_coordinator_shapes_without_advancing(
    tmp_path: Path,
    coordinator_payload: dict,
    case: str,
    scenario_evidence,
) -> None:
    """空、缺字段或类型错误的 Coordinator 结果只能同 Action 修复。"""

    (tmp_path / "pyproject.toml").write_text(
        "[project]\nname='invalid-coordinator-shape-e2e'\n", encoding="utf-8"
    )
    (tmp_path / "src").mkdir()
    design = _design_doc(tmp_path)
    runner = CliRunner()
    initialized = runner.invoke(
        main,
        [
            "dev-loop", "--init", "按设计实现音色克隆页面",
            "--design-doc", str(design), "--project-root", str(tmp_path),
        ],
    )
    assert initialized.exit_code == 0, initialized.output
    action = json.loads(initialized.output.strip().splitlines()[-1])
    assert action["stage"] == "gap_scan"

    work_files = action["host_execution"]["work_files"]
    coordinator = tmp_path / work_files["coordinator_result"]
    result = tmp_path / work_files["result"]
    coordinator.parent.mkdir(parents=True, exist_ok=True)
    coordinator.write_text(json.dumps(coordinator_payload), encoding="utf-8")
    finalized = runner.invoke(
        main,
        [
            "dev-loop", "--finalize-result", str(coordinator),
            "--output-result", str(result), "--project-root", str(tmp_path),
        ],
    )

    assert finalized.exit_code == 0, f"{case}: {finalized.output}"
    repair = json.loads(finalized.output.strip().splitlines()[-1])
    assert repair["message_id"] == action["message_id"]
    assert repair["result_rejection"]["repair_required"] is True
    assert repair["result_rejection"]["violations"]
    assert repair["extensions"]["ae"]["execution_control"][
        "disposition"
    ] == "CONTINUE"
    assert not result.exists()
    journal = OutcomeJournal(tmp_path).load(action["message_id"])
    assert journal is not None
    assert journal["status"] == "assembly_rejected"
    assert journal["rejection"]["error_code"] == "HOST_EVIDENCE_INVALID"

    status = runner.invoke(
        main, ["dev-loop", "--status", "--project-root", str(tmp_path)]
    )
    assert status.exit_code == 0, status.output
    current = json.loads(status.output.strip().splitlines()[-1])
    assert current["active_action"]["message_id"] == action["message_id"]
    with SQLiteEventStore(tmp_path / ".ae-state" / "events.db") as events:
        stream = events.load_stream(action["thread_id"])
    assert sum(event.event_type.value == "ActionIssued" for event in stream) == 1
    assert "ResultAccepted" not in {event.event_type.value for event in stream}
    rejection = next(
        event for event in stream
        if event.event_type.value == "ResultRejectionRecorded"
    )
    assert rejection.causation_id == action["message_id"]
    assert rejection.to_dict()["payload"]["rejection_source"] == "assembly"
    scenario_evidence.assert_true(
        "invalid_inputs_repaired",
        repair["result_rejection"]["repair_required"] is True
        and bool(repair["result_rejection"]["violations"])
        and repair["message_id"] == action["message_id"],
    )
    scenario_evidence.assert_true(
        "result_not_accepted",
        not result.exists()
        and current["active_action"]["message_id"] == action["message_id"]
        and "ResultAccepted" not in {event.event_type.value for event in stream},
    )


@pytest.mark.loop_scenario(id="R18", level="L2", evidence=["cancellation_preserved", "action_not_advanced"])
def test_public_cli_cancelled_worker_follows_failure_and_waits_on_same_action(
    tmp_path: Path, scenario_evidence,
) -> None:
    """Worker cancelled 经公开回写和 Tick 后不得伪装成功或换 Action。"""

    (tmp_path / "pyproject.toml").write_text(
        "[project]\nname='cancelled-worker-e2e'\n", encoding="utf-8"
    )
    (tmp_path / "src").mkdir()
    (tmp_path / "tests").mkdir()
    runner = CliRunner()
    initialized = runner.invoke(
        main,
        ["dev-loop", "--init", "验证取消态处理", "--project-root", str(tmp_path)],
    )
    assert initialized.exit_code == 0, initialized.output
    action = json.loads(initialized.output.strip().splitlines()[-1])

    adapter = adapter_for(HostPlatform.CODEX)
    profile = adapter.profile(
        detected=adapter.capabilities,
        authorized=adapter.capabilities,
    )
    mapped = adapter.map_action(action, profile=profile).payload
    worker = mapped["host_execution"]["workers"][0]
    private_outcome = tmp_path / worker["outcome_path"]
    private_outcome.parent.mkdir(parents=True, exist_ok=True)
    private_outcome.write_text(json.dumps({
        "worker_id": worker["worker_id"],
        "status": "cancelled",
        "payload": {},
        "summary": "native Worker confirmed cancelled",
    }), encoding="utf-8")

    recorded = runner.invoke(
        main,
        [
            "dev-loop", "--record-worker-outcome",
            "--worker-id", worker["worker_id"], "--worker-status", "cancelled",
            "--native-worker-handle", "native-cancelled-worker",
            "--actual-model", "synthetic-model",
            "--isolation-evidence", "fork_turns=none",
            "--project-root", str(tmp_path),
        ],
    )
    assert recorded.exit_code == 0, recorded.output
    outcomes = tmp_path / mapped["host_execution"]["work_files"]["outcomes"]
    recorded_outcome = json.loads(outcomes.read_text(encoding="utf-8"))["outcomes"][0]
    assert recorded_outcome["status"] == "cancelled"
    assert recorded_outcome["native_worker_handle"] == "native-cancelled-worker"

    work_files = mapped["host_execution"]["work_files"]
    coordinator = tmp_path / work_files["coordinator_result"]
    result = tmp_path / work_files["result"]
    coordinator.parent.mkdir(parents=True, exist_ok=True)
    coordinator.write_text("{}", encoding="utf-8")
    finalized = runner.invoke(
        main,
        [
            "dev-loop", "--finalize-result", str(outcomes),
            "--coordinator-result", str(coordinator),
            "--output-result", str(result), "--project-root", str(tmp_path),
        ],
    )
    assert finalized.exit_code == 0, finalized.output
    failure = json.loads(result.read_text(encoding="utf-8"))
    assert failure["spawned"] is False
    assert failure["spawn_error_code"] == "HOST_WORKER_FAILED"

    ticked = runner.invoke(
        main,
        [
            "dev-loop", "--tick", "--result", str(result),
            "--project-root", str(tmp_path),
        ],
    )
    assert ticked.exit_code == 0, ticked.output
    wait = json.loads(ticked.output.strip().splitlines()[-1])
    assert wait["action"] == "resource_wait"
    assert wait["reason_code"] == "HOST_WORKER_FAILED"
    assert wait["active_action_message_id"] == action["message_id"]
    execution_control = wait["extensions"]["ae"]["execution_control"]
    assert execution_control["disposition"] == "WAIT_RESOURCE"
    assert execution_control["reason_code"] == "HOST_WORKER_FAILED"
    journal = OutcomeJournal(tmp_path).load(action["message_id"])
    assert journal is not None
    assert journal["status"] == "worker_failed"
    assert journal["result"]["spawn_error_code"] == "HOST_WORKER_FAILED"
    with SQLiteEventStore(tmp_path / ".ae-state" / "events.db") as events:
        stream = events.load_stream(action["thread_id"])
    assert sum(event.event_type.value == "ActionIssued" for event in stream) == 1
    assert "ResultAccepted" not in {event.event_type.value for event in stream}
    scenario_evidence.assert_true(
        "cancellation_preserved",
        recorded_outcome["status"] == "cancelled"
        and recorded_outcome["native_worker_handle"] == "native-cancelled-worker"
        and journal["result"]["spawn_error_code"] == "HOST_WORKER_FAILED",
    )
    scenario_evidence.assert_true(
        "action_not_advanced",
        wait["active_action_message_id"] == action["message_id"]
        and sum(event.event_type.value == "ActionIssued" for event in stream) == 1
        and "ResultAccepted" not in {event.event_type.value for event in stream},
    )


@pytest.mark.loop_scenario(id="R10", level="L2", evidence=["stable_capability_error", "action_preserved"])
def test_public_cli_resume_fails_closed_when_host_capability_changes(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    scenario_evidence,
) -> None:
    """公开 resume 的宿主能力不满足时保留原 Action 并返回结构化错误。"""

    (tmp_path / "pyproject.toml").write_text(
        "[project]\nname='host-capability-change-e2e'\n", encoding="utf-8"
    )
    (tmp_path / "src").mkdir()
    runner = CliRunner()
    initialized = runner.invoke(
        main,
        ["dev-loop", "--init", "恢复时宿主能力变化", "--project-root", str(tmp_path)],
    )
    assert initialized.exit_code == 0, initialized.output
    action = json.loads(initialized.output.strip().splitlines()[-1])

    def reject_capability(_action: dict) -> dict:
        raise HostCapabilityError("ISOLATED_WORKER_INVOCATION_REQUIRED")

    monkeypatch.setattr(
        "auto_engineering.cli.host_action_runtime.map_action_for_host",
        reject_capability,
    )
    resumed = runner.invoke(
        main,
        [
            "dev-loop", "--resume", action["thread_id"],
            "--project-root", str(tmp_path),
        ],
    )

    assert resumed.exit_code == 0, resumed.output
    error = json.loads(resumed.output.strip().splitlines()[-1])
    assert error["action"] == "error"
    assert error["error_code"] == "ISOLATED_WORKER_INVOCATION_REQUIRED"
    assert error["message_id"] == action["message_id"]
    with SQLiteEventStore(tmp_path / ".ae-state" / "events.db") as events:
        stream = events.load_stream(action["thread_id"])
        active = events.load_action_snapshot(action["thread_id"])
    assert active is not None
    assert active["message_id"] == action["message_id"]
    assert sum(event.event_type.value == "ActionIssued" for event in stream) == 1
    assert "ResultAccepted" not in {event.event_type.value for event in stream}
    scenario_evidence.assert_true(
        "stable_capability_error",
        error["action"] == "error"
        and error["error_code"] == "ISOLATED_WORKER_INVOCATION_REQUIRED"
        and error["message_id"] == action["message_id"],
    )
    scenario_evidence.assert_true(
        "action_preserved",
        active["message_id"] == action["message_id"]
        and sum(event.event_type.value == "ActionIssued" for event in stream) == 1
        and "ResultAccepted" not in {event.event_type.value for event in stream},
    )


@pytest.mark.loop_scenario(id="R07", level="L2", evidence=["duplicate_is_idempotent"])
def test_public_cli_duplicate_result_replays_same_next_action(
    tmp_path: Path, scenario_evidence,
) -> None:
    """公开 CLI 重复提交同一 Result 时必须幂等，不得二次推进。"""

    (tmp_path / "pyproject.toml").write_text(
        "[project]\nname='public-cli-idempotency-e2e'\n", encoding="utf-8"
    )
    (tmp_path / "src").mkdir()
    design = _design_doc(tmp_path)
    runner = CliRunner()

    initialized = runner.invoke(
        main,
        [
            "dev-loop", "--init", "按设计实现音色克隆页面",
            "--design-doc", str(design), "--project-root", str(tmp_path),
        ],
    )
    assert initialized.exit_code == 0, initialized.output
    initial_action = json.loads(initialized.output.strip().splitlines()[-1])
    coordinator = tmp_path / initial_action["host_execution"]["work_files"][
        "coordinator_result"
    ]
    result_file = tmp_path / initial_action["host_execution"]["work_files"]["result"]
    coordinator.parent.mkdir(parents=True, exist_ok=True)
    coordinator.write_text(json.dumps({
        "gaps": [],
        "section_findings": [{
            "section_ref": "§C1",
            "verdict": "clear",
            "evidence": ["已核对完整设计文档"],
        }],
    }, ensure_ascii=False), encoding="utf-8")

    finalized = runner.invoke(
        main,
        [
            "dev-loop", "--finalize-result", str(coordinator),
            "--output-result", str(result_file), "--project-root", str(tmp_path),
        ],
    )
    assert finalized.exit_code == 0, finalized.output
    accepted_result = json.loads(result_file.read_text(encoding="utf-8"))

    first = runner.invoke(
        main,
        [
            "dev-loop", "--tick", "--result", str(result_file),
            "--project-root", str(tmp_path),
        ],
    )
    assert first.exit_code == 0, first.output
    first_next_action = json.loads(first.output.strip().splitlines()[-1])

    replay_file = tmp_path / "replay-result.json"
    replay_file.write_text(json.dumps(accepted_result), encoding="utf-8")
    second = runner.invoke(
        main,
        [
            "dev-loop", "--tick", "--result", str(replay_file),
            "--project-root", str(tmp_path),
        ],
    )
    assert second.exit_code == 0, second.output
    second_next_action = json.loads(second.output.strip().splitlines()[-1])

    assert second_next_action == first_next_action
    assert first_next_action["extensions"]["ae"]["execution_control"][
        "disposition"
    ] == "CONTINUE"
    with SQLiteEventStore(tmp_path / ".ae-state" / "events.db") as events:
        stream = events.load_stream(initial_action["thread_id"])
        active = events.load_action_snapshot(initial_action["thread_id"])
    assert sum(event.event_type.value == "ResultAccepted" for event in stream) == 1
    assert sum(event.event_type.value == "ActionIssued" for event in stream) == 2
    assert active is not None
    assert active["message_id"] == first_next_action["message_id"]
    accepted = OutcomeJournal(tmp_path).load(initial_action["message_id"])
    assert accepted is not None
    assert accepted["status"] == "accepted"
    assert accepted["accepted_result_message_id"] == accepted_result["message_id"]
    scenario_evidence.assert_true(
        "duplicate_is_idempotent",
        second_next_action == first_next_action
        and sum(event.event_type.value == "ResultAccepted" for event in stream) == 1
        and sum(event.event_type.value == "ActionIssued" for event in stream) == 2
        and active is not None
        and active["message_id"] == first_next_action["message_id"],
    )


@pytest.mark.loop_scenario(id="R05", level="L2", evidence=["action_preserved", "spawn_count_unchanged"])
def test_public_cli_resume_after_worker_outcome_does_not_respawn_worker(
    tmp_path: Path, scenario_evidence,
) -> None:
    """Worker 回写后宿主进程中断时，恢复必须复用 outcome 而非重复 spawn。"""

    (tmp_path / "pyproject.toml").write_text(
        "[project]\nname='public-cli-crash-recovery-e2e'\n",
        encoding="utf-8",
    )
    (tmp_path / "src").mkdir()
    (tmp_path / "tests").mkdir()
    source_root = Path(__file__).parents[1]
    environment = build_test_subprocess_env({
        "AE_HOST_PLATFORM": "codex",
        "CODEX_THREAD_ID": "public-cli-crash-recovery",
        "CODEX_SESSION_ID": "public-cli-crash-recovery",
        "PYTHONPATH": str(source_root),
    })

    def invoke_process(*arguments: str) -> dict[str, object]:
        completed = subprocess.run(
            [
                sys.executable,
                "-c",
                "from auto_engineering.cli import main; main()",
                "dev-loop",
                *arguments,
                "--project-root",
                str(tmp_path),
            ],
            cwd=tmp_path,
            env=environment,
            capture_output=True,
            text=True,
            check=False,
            timeout=60,
        )
        assert completed.returncode == 0, completed.stderr or completed.stdout
        lines = [line for line in completed.stdout.splitlines() if line.strip()]
        return json.loads(lines[-1])

    action = invoke_process("--init", "验证 Worker 中断恢复")
    assert action["stage"] == "architect"
    workers = action["host_execution"]["workers"]  # type: ignore[index]
    worker = workers[0]
    outcome_path = tmp_path / worker["outcome_path"]
    outcome_path.parent.mkdir(parents=True, exist_ok=True)
    outcome_path.write_text(json.dumps({
        "worker_id": worker["worker_id"],
        "status": "completed",
        "payload": {
            "plan": "按设计完成实现",
            "batch_plan": [{
                "batch_id": "B1",
                "component": "core",
                "tasks": [{
                    "id": "B1-T1",
                    "description": "实现核心",
                    "file_targets": ["src/core.py"],
                }],
            }],
            "file_list": ["src/core.py"],
            "contracts": {},
        },
        "summary": "architect completed before host interruption",
    }, ensure_ascii=False), encoding="utf-8")

    recorded = invoke_process(
        "--record-worker-outcome",
        "--worker-id", worker["worker_id"],
        "--worker-status", "completed",
        "--native-worker-handle", "native-before-crash",
        "--actual-model", "gpt-5.6-sol",
        "--isolation-evidence", "fork_turns=none",
    )
    assert recorded["status"] == "worker_outcome_recorded"

    # 先由外层桥接确认宿主进程退出，再用新 Session 恢复。
    from io import StringIO

    from auto_engineering.host.process_exit import main as process_exit_main

    host_output = tmp_path / "host-output.jsonl"
    host_output.write_text("", encoding="utf-8")
    _prove_adapter_observed_exit(tmp_path)
    exit_status = process_exit_main([
        "--project-root", str(tmp_path),
        "--host-output", str(host_output),
        "--exit-code", "0",
        "--reason-code", "HOST_SESSION_ENDED",
    ], stdout=StringIO())
    assert exit_status == 0
    stop_reports = list(
        (tmp_path / ".ae-state" / "host-runtime" / "stop-reports").glob("*.json")
    )
    assert len(stop_reports) == 1
    stop_report = json.loads(stop_reports[0].read_text(encoding="utf-8"))
    assert stop_report["action_message_id"] == action["message_id"]
    assert stop_report["reason_code"] == "HOST_SESSION_ENDED"
    assert stop_report["lease_cleared"] is True
    assert stop_report["termination_category"] == "host_process_exited_with_continue"
    assert stop_report["last_host_observation"]["event"] == "HostProcessExit"
    assert stop_report["continuation"]["action_identity"]["thread_id"] == (
        action["thread_id"]
    )
    assert stop_report["continuation"]["action_identity"]["message_id"] == (
        action["message_id"]
    )

    # 新 Session 只能从 Stop Report 与已提交 outcome 恢复，不能重启已完成 Worker。
    environment["CODEX_SESSION_ID"] = "public-cli-crash-recovery-session-2"
    resumed = invoke_process("--resume", action["thread_id"])
    assert resumed["message_id"] == action["message_id"]
    recovery = resumed["host_execution"]["recovery"]  # type: ignore[index]
    assert recovery["status"] == "native_outcomes_ready"
    assert recovery["spawn_permitted"] is False
    assert "workers" not in resumed["host_execution"]  # type: ignore[operator]
    assert recovery["coordinator_result_ready"] is False
    assert recovery["required_operation"] == "produce_coordinator_then_finalize"
    assert resumed["extensions"]["ae"]["execution_control"]["disposition"] == (
        "CONTINUE"
    )
    assert (tmp_path / worker["outcome_path"]).is_file()
    assert not (tmp_path / action["host_execution"]["work_files"]["result"]).exists()
    assert OutcomeJournal(tmp_path).load(action["message_id"]) is None
    with SQLiteEventStore(tmp_path / ".ae-state" / "events.db") as events:
        active = events.load_action_snapshot(action["thread_id"])
        stream = events.load_stream(action["thread_id"])
    assert active is not None
    assert active["message_id"] == action["message_id"]
    assert sum(event.event_type.value == "ActionIssued" for event in stream) == 1
    assert "ResultAccepted" not in {event.event_type.value for event in stream}
    scenario_evidence.assert_true(
        "action_preserved",
        active["message_id"] == action["message_id"]
        and resumed["message_id"] == action["message_id"],
    )
    scenario_evidence.assert_true(
        "spawn_count_unchanged",
        recovery["spawn_permitted"] is False
        and "workers" not in resumed["host_execution"]
        and sum(event.event_type.value == "ActionIssued" for event in stream) == 1,
    )


@pytest.mark.loop_scenario(id="R09", level="L2", evidence=["active_action_unique", "owner_proof_allows_recovery"])
def test_public_cli_native_recovery_reuses_generation_and_rotates_fence(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    scenario_evidence,
) -> None:
    """跨宿主公开 CLI 恢复应复用有效 native 事实并更新 fencing 身份。"""
    (tmp_path / "pyproject.toml").write_text(
        "[project]\nname='public-cli-native-recovery-e2e'\n",
        encoding="utf-8",
    )
    (tmp_path / "src").mkdir()
    (tmp_path / "tests").mkdir()
    monkeypatch.setenv("AE_HOST_PLATFORM", "codex")
    monkeypatch.setenv("AE_HOST_ACTION_VIEW", "compact")
    monkeypatch.setenv("CODEX_THREAD_ID", "host-session-a")
    monkeypatch.setenv("CODEX_SESSION_ID", "host-session-a")
    runner = CliRunner()

    initialized = runner.invoke(
        main,
        ["dev-loop", "--init", "验证 native 事实恢复", "--project-root", str(tmp_path)],
    )
    assert initialized.exit_code == 0, initialized.output
    action = json.loads(initialized.output.strip().splitlines()[-1])
    worker = action["host_execution"]["workers"][0]
    from auto_engineering.host.runtime_driver import HostRunLeaseStore

    lease_store = HostRunLeaseStore(tmp_path)
    initial_lease = lease_store.load()
    assert initial_lease is not None
    assert initial_lease.host_session_id == "host-session-a"
    original_generation = worker["execution_generation"]
    original_fence = worker["fencing_token"]
    native_path = tmp_path / worker["native_result_path"]
    native_path.parent.mkdir(parents=True, exist_ok=True)
    native_path.write_text(json.dumps({"plan": "有效的已落盘 Worker 结果"}), encoding="utf-8")

    from auto_engineering.host.stop_report import handle_host_session_end

    stopped = handle_host_session_end(
        tmp_path,
        {
            "hook_event_name": "HostProcessExit",
            "session_id": "host-session-a",
        },
    )
    assert stopped["lease_cleared"] is True
    stop_report_path = tmp_path / str(stopped["stop_report_path"])
    stop_report = json.loads(stop_report_path.read_text(encoding="utf-8"))
    assert stop_report["action_message_id"] == action["message_id"]
    assert stop_report["termination_category"] == "host_process_exited_with_continue"
    assert stop_report["last_host_observation"]["event"] == "HostProcessExit"
    assert stop_report["lease_cleared"] is True

    monkeypatch.setenv("CODEX_THREAD_ID", "host-session-b")
    monkeypatch.setenv("CODEX_SESSION_ID", "host-session-b")
    resumed = runner.invoke(
        main,
        ["dev-loop", "--resume", action["thread_id"], "--project-root", str(tmp_path)],
    )

    assert resumed.exit_code == 0, resumed.output
    resumed_action = json.loads(resumed.output.strip().splitlines()[-1])
    resumed_worker = resumed_action["host_execution"]["workers"][0]
    resumed_lease = lease_store.load()
    assert resumed_lease is not None
    assert resumed_lease.host_session_id == "host-session-b"
    assert resumed_action["message_id"] == action["message_id"]
    assert resumed_action["extensions"]["ae"]["execution_control"][
        "disposition"
    ] == "CONTINUE"
    assert resumed_worker["execution_generation"] == original_generation
    assert resumed_lease.fencing_token != initial_lease.fencing_token
    assert resumed_worker["fencing_token"] == original_fence
    assert resumed_worker["native_result_path"] == worker["native_result_path"]
    with SQLiteEventStore(tmp_path / ".ae-state" / "events.db") as events:
        stream = events.load_stream(action["thread_id"])
    assert sum(event.event_type.value == "ActionIssued" for event in stream) == 1
    scenario_evidence.assert_true(
        "active_action_unique",
        resumed_action["message_id"] == action["message_id"]
        and sum(event.event_type.value == "ActionIssued" for event in stream) == 1,
    )
    scenario_evidence.assert_true(
        "owner_proof_allows_recovery",
        stop_report["action_message_id"] == action["message_id"]
        and stop_report["termination_category"] == "host_process_exited_with_continue"
        and stop_report["last_host_observation"]["event"] == "HostProcessExit"
        and resumed_lease.host_session_id == "host-session-b"
        and resumed_lease.fencing_token != initial_lease.fencing_token
        and resumed_worker["execution_generation"] == original_generation
        and resumed_action["message_id"] == action["message_id"],
    )


@pytest.mark.loop_scenario(id="R19", level="L2", evidence=["timeout_report_bound", "recovery_is_safe"])
def test_public_cli_provider_stream_idle_timeout_recovers_same_action(
    tmp_path: Path, scenario_evidence,
) -> None:
    """Provider idle timeout 必须留下可恢复 Stop Report，不能丢 Action。"""
    (tmp_path / "pyproject.toml").write_text(
        "[project]\nname='public-cli-provider-timeout-e2e'\n",
        encoding="utf-8",
    )
    (tmp_path / "src").mkdir()
    (tmp_path / "tests").mkdir()
    environment = build_test_subprocess_env({
        "AE_HOST_PLATFORM": "codex",
        "CODEX_THREAD_ID": "provider-timeout-session-1",
        "CODEX_SESSION_ID": "provider-timeout-session-1",
        "PYTHONPATH": str(Path(__file__).parents[1]),
    })

    def invoke_process(*arguments: str) -> dict[str, object]:
        completed = subprocess.run(
            [
                sys.executable,
                "-c",
                "from auto_engineering.cli import main; main()",
                "dev-loop",
                *arguments,
                "--project-root",
                str(tmp_path),
            ],
            cwd=tmp_path,
            env=environment,
            capture_output=True,
            text=True,
            check=False,
            timeout=60,
        )
        assert completed.returncode == 0, completed.stderr or completed.stdout
        lines = [line for line in completed.stdout.splitlines() if line.strip()]
        return json.loads(lines[-1])

    action = invoke_process("--init", "验证 provider context timeout 恢复")
    assert action["stage"] == "architect"
    worker = action["host_execution"]["workers"][0]  # type: ignore[index]
    private_outcome = tmp_path / worker["outcome_path"]
    private_outcome.parent.mkdir(parents=True, exist_ok=True)
    private_outcome.write_text(json.dumps({
        "worker_id": worker["worker_id"],
        "status": "completed",
        "payload": {
            "plan": "按原 Action 恢复 Coordinator",
            "batch_plan": [{
                "batch_id": "B1",
                "component": "core",
                "tasks": [{
                    "id": "B1-T1",
                    "description": "保留已完成 Worker 事实",
                    "file_targets": ["src/core.py"],
                }],
            }],
            "file_list": ["src/core.py"],
            "contracts": {},
        },
        "summary": "worker completed before provider stream timeout",
    }, ensure_ascii=False), encoding="utf-8")
    recorded = invoke_process(
        "--record-worker-outcome",
        "--worker-id", worker["worker_id"],
        "--worker-status", "completed",
        "--native-worker-handle", "native-before-provider-timeout",
        "--actual-model", "gpt-5.6-sol",
        "--isolation-evidence", "fork_turns=none",
    )
    assert recorded["status"] == "worker_outcome_recorded"

    from io import StringIO

    from auto_engineering.host.process_exit import main as process_exit_main

    host_output = tmp_path / "host-output.jsonl"
    host_output.write_text(
        json.dumps({
            "type": "message",
            "is_api_error_message": True,
            "content": [{
                "type": "text",
                "text": "API Error: Stream idle timeout - no chunks received",
            }],
        }) + "\n" + json.dumps({
            "type": "result",
            "session_id": "provider-timeout-session-1",
            "is_error": True,
            "terminal_reason": "api_error",
            "result": "API Error: Stream idle timeout - no chunks received",
        }) + "\n",
        encoding="utf-8",
    )
    _prove_adapter_observed_exit(tmp_path)
    assert process_exit_main([
        "--project-root", str(tmp_path),
        "--host-output", str(host_output),
        "--exit-code", "1",
    ], stdout=StringIO()) == 0

    stop_report_path = next(
        (tmp_path / ".ae-state/host-runtime/stop-reports").glob("*.json")
    )
    stop_report = json.loads(stop_report_path.read_text(encoding="utf-8"))
    assert stop_report["action_message_id"] == action["message_id"]
    assert stop_report["reason_code"] == "HOST_PROVIDER_STREAM_IDLE_TIMEOUT"
    assert stop_report["lease_cleared"] is True
    assert stop_report["last_host_observation"]["reason"] == (
        "HOST_PROVIDER_STREAM_IDLE_TIMEOUT"
    )

    environment["CODEX_THREAD_ID"] = "provider-timeout-session-2"
    environment["CODEX_SESSION_ID"] = "provider-timeout-session-2"
    resumed = invoke_process("--resume", action["thread_id"])
    assert resumed["message_id"] == action["message_id"]
    recovery = resumed["host_execution"]["recovery"]  # type: ignore[index]
    assert recovery["status"] == "native_outcomes_ready"
    assert recovery["spawn_permitted"] is False
    assert "workers" not in resumed["host_execution"]  # type: ignore[operator]
    assert resumed["extensions"]["ae"]["execution_control"]["disposition"] == (
        "CONTINUE"
    )
    with SQLiteEventStore(tmp_path / ".ae-state/events.db") as events:
        stream = events.load_stream(action["thread_id"])
        active = events.load_action_snapshot(action["thread_id"])
    assert active is not None
    assert active["message_id"] == action["message_id"]
    assert sum(event.event_type is LoopEventType.ACTION_ISSUED for event in stream) == 1
    assert LoopEventType.RESULT_ACCEPTED not in {event.event_type for event in stream}
    assert OutcomeJournal(tmp_path).load(action["message_id"]) is None
    scenario_evidence.assert_true(
        "timeout_report_bound",
        stop_report["action_message_id"] == action["message_id"]
        and stop_report["reason_code"] == "HOST_PROVIDER_STREAM_IDLE_TIMEOUT"
        and stop_report["last_host_observation"]["reason"]
        == "HOST_PROVIDER_STREAM_IDLE_TIMEOUT",
    )
    scenario_evidence.assert_true(
        "recovery_is_safe",
        recovery["status"] == "native_outcomes_ready"
        and recovery["spawn_permitted"] is False
        and active["message_id"] == action["message_id"]
        and LoopEventType.RESULT_ACCEPTED not in {event.event_type for event in stream},
    )


@pytest.mark.loop_scenario(id="R20", level="L2", evidence=["both_host_transitions", "equivalent_next_action"])
def test_public_cli_codex_claude_action_transition_is_semantically_equivalent(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    scenario_evidence,
) -> None:
    """两宿主公开入口应对同一语义输入提交等价的 Core Action 转换。"""
    transitions: list[tuple[object, ...]] = []
    for platform in (HostPlatform.CODEX, HostPlatform.CLAUDE_CODE):
        project_root = tmp_path / platform.value
        project_root.mkdir()
        (project_root / "pyproject.toml").write_text(
            f"[project]\nname='host-equivalence-{platform.value}'\n",
            encoding="utf-8",
        )
        (project_root / "src").mkdir()
        design = _design_doc(project_root)
        session_id = f"host-equivalence-{platform.value}"
        monkeypatch.setenv("AE_HOST_PLATFORM", platform.value)
        monkeypatch.setenv("CODEX_THREAD_ID", session_id)
        monkeypatch.setenv("CODEX_SESSION_ID", session_id)
        monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", session_id)
        runner = CliRunner()

        initialized = runner.invoke(
            main,
            [
                "dev-loop", "--init", "按设计验证双宿主语义一致",
                "--design-doc", str(design), "--project-root", str(project_root),
            ],
        )
        assert initialized.exit_code == 0, initialized.output
        action = json.loads(initialized.output.strip().splitlines()[-1])
        assert action["stage"] == "gap_scan"
        assert action["host_execution"]["platform"] == platform.value
        work_files = action["host_execution"]["work_files"]
        coordinator = project_root / work_files["coordinator_result"]
        result_file = project_root / work_files["result"]
        coordinator.parent.mkdir(parents=True, exist_ok=True)
        coordinator.write_text(json.dumps({
            "gaps": [],
            "section_findings": [{
                "section_ref": "§C1",
                "verdict": "clear",
                "evidence": ["两宿主消费相同设计证据。"],
            }],
        }, ensure_ascii=False), encoding="utf-8")

        finalized = runner.invoke(
            main,
            [
                "dev-loop", "--finalize-result", str(coordinator),
                "--output-result", str(result_file),
                "--project-root", str(project_root),
            ],
        )
        assert finalized.exit_code == 0, finalized.output
        result = json.loads(result_file.read_text(encoding="utf-8"))
        assert result["causation_id"] == action["message_id"]
        validated = runner.invoke(
            main,
            [
                "dev-loop", "--validate-result", str(result_file),
                "--project-root", str(project_root),
            ],
        )
        assert validated.exit_code == 0, validated.output
        ticked = runner.invoke(
            main,
            [
                "dev-loop", "--tick", "--result", str(result_file),
                "--project-root", str(project_root),
            ],
        )
        assert ticked.exit_code == 0, ticked.output
        next_action = json.loads(ticked.output.strip().splitlines()[-1])
        assert next_action["action"] != "error"
        assert next_action["host_execution"]["platform"] == platform.value
        execution_control = next_action["extensions"]["ae"]["execution_control"]
        assert execution_control["disposition"] == "CONTINUE"
        invocations = next_action["spawn"]["invocations"]
        transitions.append((
            next_action["stage"],
            next_action["action"],
            next_action["expected_format"],
            execution_control["disposition"],
            tuple(item["worker_id"].split("-")[0] for item in invocations),
        ))

        with SQLiteEventStore(project_root / ".ae-state/events.db") as events:
            stream = events.load_stream(action["thread_id"])
            active = events.load_action_snapshot(action["thread_id"])
        assert active is not None
        assert active["message_id"] == next_action["message_id"]
        assert sum(
            event.event_type is LoopEventType.RESULT_ACCEPTED for event in stream
        ) == 1
        assert sum(
            event.event_type is LoopEventType.ACTION_ISSUED for event in stream
        ) == 2
        journal = OutcomeJournal(project_root).load(action["message_id"])
        assert journal is not None
        assert journal["status"] == "accepted"
        accepted_event = next(
            event for event in stream
            if event.event_type is LoopEventType.RESULT_ACCEPTED
        )
        assert journal["accepted_result_message_id"] == accepted_event.payload[
            "result_message_id"
        ]
        assert next_action["message_id"] != action["message_id"]

    assert transitions[0] == transitions[1]
    scenario_evidence.assert_true(
        "both_host_transitions",
        len(transitions) == 2
        and all(item[3] == "CONTINUE" for item in transitions),
    )
    scenario_evidence.assert_true(
        "equivalent_next_action",
        transitions[0] == transitions[1],
    )


@pytest.mark.loop_scenario(id="R12", level="L2", evidence=["timeout_routed", "action_preserved"])
def test_public_cli_worker_failure_preserves_action_for_resource_wait(
    tmp_path: Path, scenario_evidence,
) -> None:
    """Worker 明确失败时，公开 CLI 必须保留原 active Action 并有界重试。"""

    (tmp_path / "pyproject.toml").write_text(
        "[project]\nname='public-cli-failure-e2e'\n", encoding="utf-8"
    )
    (tmp_path / "src").mkdir()
    (tmp_path / "tests").mkdir()
    runner = CliRunner()
    initialized = runner.invoke(
        main,
        ["dev-loop", "--init", "实现失败重试边界", "--project-root", str(tmp_path)],
    )
    assert initialized.exit_code == 0, initialized.output
    action = json.loads(initialized.output.strip().splitlines()[-1])
    assert isinstance(action.get("spawn"), dict)

    adapter = adapter_for(HostPlatform.CODEX)
    profile = adapter.profile(
        detected=adapter.capabilities,
        authorized=adapter.capabilities,
    )
    mapped = adapter.map_action(action, profile=profile).payload
    host_execution = mapped["host_execution"]
    worker = host_execution["workers"][0]
    work_files = host_execution["work_files"]
    outcomes_path = tmp_path / work_files["outcomes"]
    coordinator_path = tmp_path / work_files["coordinator_result"]
    result_path = tmp_path / work_files["result"]
    outcomes_path.parent.mkdir(parents=True, exist_ok=True)
    coordinator_path.parent.mkdir(parents=True, exist_ok=True)
    outcomes_path.write_text(json.dumps({
        "outcomes": [NativeWorkerOutcome(
            worker_id=worker["worker_id"],
            native_worker_handle="codex-native-timeout",
            status="timeout",
            payload={},
            summary="native worker timed out",
            actual_model="fake-codex-model",
            isolation_evidence="fork_turns=none",
            execution_generation=worker.get("execution_generation"),
            fencing_token=worker.get("fencing_token"),
        ).to_dict()],
    }), encoding="utf-8")
    WorkerObservationStore(tmp_path).save(WorkerObservationRecord(
        schema_version="1.0",
        action_message_id=action["message_id"],
        worker_id=worker["worker_id"],
        execution_generation=worker["execution_generation"],
        fencing_token=worker["fencing_token"],
        observed_at="2026-09-29T00:00:00+00:00",
        native_status="timed_out",
        wait_attempt=1,
        owner_known=True,
        native_worker_handle="codex-native-timeout",
    ))
    coordinator_path.write_text("{}", encoding="utf-8")

    finalized = runner.invoke(
        main,
        [
            # 故意传 Worker 私有 outcome_path；Finalizer 必须重绑到当前
            # Action 的共享 outcomes，而不能把私有业务文件当宿主证据。
            "dev-loop", "--finalize-result", str(tmp_path / worker["outcome_path"]),
            "--coordinator-result", str(coordinator_path),
            "--output-result", str(result_path),
            "--project-root", str(tmp_path),
        ],
    )
    assert finalized.exit_code == 0, finalized.output
    failure_result = json.loads(result_path.read_text(encoding="utf-8"))

    ticked = runner.invoke(
        main,
        [
            "dev-loop", "--tick", "--result", str(result_path),
            "--project-root", str(tmp_path),
        ],
    )
    assert ticked.exit_code == 0, ticked.output
    next_action = json.loads(ticked.output.strip().splitlines()[-1])
    assert next_action["action"] == "resource_wait", next_action
    assert next_action["reason_code"] == "HOST_WORKER_TIMEOUT"
    assert next_action.get("active_action_message_id") == action["message_id"], next_action
    assert next_action["extensions"]["ae"]["execution_control"][
        "disposition"
    ] == "WAIT_RESOURCE"
    journal = OutcomeJournal(tmp_path).load(action["message_id"])
    assert journal is not None
    assert journal["status"] == "worker_failed"
    assert journal["result"]["spawn_error_code"] == "HOST_WORKER_TIMEOUT"
    with SQLiteEventStore(tmp_path / ".ae-state" / "events.db") as events:
        stream = events.load_stream(action["thread_id"])
        active = events.load_action_snapshot(action["thread_id"])
    assert active is not None
    assert active["message_id"] == action["message_id"]
    assert sum(event.event_type.value == "ActionIssued" for event in stream) == 1
    assert "ResultAccepted" not in {event.event_type.value for event in stream}
    compact = _compact_host_action(next_action, tmp_path)
    assert compact["active_action_message_id"] == action["message_id"]
    assert failure_result["causation_id"] == action["message_id"]

    exhausted_result = dict(failure_result)
    exhausted_result["message_id"] = "worker-timeout-exhausted-result"
    exhausted_result["spawn_retry_attempt"] = 2
    exhausted_path = tmp_path / "worker-timeout-exhausted.json"
    exhausted_path.write_text(
        json.dumps(exhausted_result, ensure_ascii=False), encoding="utf-8"
    )
    exhausted = runner.invoke(
        main,
        [
            "dev-loop", "--tick", "--result", str(exhausted_path),
            "--project-root", str(tmp_path),
        ],
    )
    assert exhausted.exit_code == 0, exhausted.output
    exhausted_response = json.loads(exhausted.output.strip().splitlines()[-1])
    assert exhausted_response["action"] == "error"
    assert exhausted_response["error_code"] == "HOST_WORKER_TIMEOUT_EXHAUSTED"
    status = runner.invoke(
        main,
        ["dev-loop", "--status", "--project-root", str(tmp_path)],
    )
    assert status.exit_code == 0, status.output
    status_body = json.loads(status.output.strip().splitlines()[-1])
    assert status_body["active_action"]["message_id"] == action["message_id"]
    scenario_evidence.assert_true(
        "timeout_routed",
        next_action["reason_code"] == "HOST_WORKER_TIMEOUT"
        and journal["result"]["spawn_error_code"] == "HOST_WORKER_TIMEOUT",
    )
    scenario_evidence.assert_true(
        "action_preserved",
        active["message_id"] == action["message_id"]
        and status_body["active_action"]["message_id"] == action["message_id"]
        and exhausted_response["error_code"] == "HOST_WORKER_TIMEOUT_EXHAUSTED",
    )


@pytest.mark.loop_scenario(id="R13", level="L2", evidence=["public_failure_chain", "action_preserved"])
def test_public_cli_business_test_failure_uses_same_action_failure_path(
    tmp_path: Path, scenario_evidence,
) -> None:
    """Worker 测试失败由宿主确定性导流，不改 outcome 且不伪装成功。"""

    (tmp_path / "pyproject.toml").write_text(
        "[project]\nname='public-cli-business-failure-e2e'\n",
        encoding="utf-8",
    )
    (tmp_path / "src").mkdir()
    (tmp_path / "tests").mkdir()
    runner = CliRunner()
    initialized = runner.invoke(
        main,
        ["dev-loop", "--init", "实现失败事实回写", "--project-root", str(tmp_path)],
    )
    assert initialized.exit_code == 0, initialized.output
    action = json.loads(initialized.output.strip().splitlines()[-1])

    adapter = adapter_for(HostPlatform.CODEX)
    profile = adapter.profile(
        detected=adapter.capabilities,
        authorized=adapter.capabilities,
    )
    mapped = adapter.map_action(action, profile=profile).payload
    worker = mapped["host_execution"]["workers"][0]
    private_path = tmp_path / worker["outcome_path"]
    private_path.parent.mkdir(parents=True, exist_ok=True)
    private_business = {
        "worker_id": worker["worker_id"],
        "status": "completed",
        "payload": {
            "batch_id": "B1",
            "files_changed": ["src/VoiceResult.tsx"],
            "test_results": {"passed": 14, "failed": 1, "errors": 0, "total": 15},
            "red_evidence": ["VoiceResult 使用了错误的 API 字段"],
        },
        "summary": "Developer 发现真实业务测试失败",
    }
    private_path.write_text(
        json.dumps(private_business, ensure_ascii=False), encoding="utf-8"
    )

    recorded = runner.invoke(
        main,
        [
            "dev-loop", "--record-worker-outcome",
            "--worker-id", worker["worker_id"],
            "--worker-status", "completed",
            "--native-worker-handle", "native-business-failure",
            "--actual-model", "gpt-5.6-sol",
            "--isolation-evidence", "fork_turns=none",
            "--project-root", str(tmp_path),
        ],
    )
    assert recorded.exit_code == 0, recorded.output
    assert json.loads(private_path.read_text(encoding="utf-8")) == private_business
    outcomes_path = tmp_path / mapped["host_execution"]["work_files"]["outcomes"]
    recorded_outcome = json.loads(outcomes_path.read_text(encoding="utf-8"))["outcomes"][0]
    assert recorded_outcome["status"] == "failed"
    assert recorded_outcome["payload"] == private_business["payload"]

    coordinator_path = tmp_path / mapped["host_execution"]["work_files"]["coordinator_result"]
    result_path = tmp_path / mapped["host_execution"]["work_files"]["result"]
    coordinator_path.parent.mkdir(parents=True, exist_ok=True)
    coordinator_path.write_text("{}", encoding="utf-8")
    finalized = runner.invoke(
        main,
        [
            "dev-loop", "--finalize-result", str(outcomes_path),
            "--coordinator-result", str(coordinator_path),
            "--output-result", str(result_path),
            "--project-root", str(tmp_path),
        ],
    )
    assert finalized.exit_code == 0, finalized.output
    failure_result = json.loads(result_path.read_text(encoding="utf-8"))
    assert failure_result["spawned"] is False
    assert failure_result["spawn_error_code"] == "HOST_WORKER_FAILED"
    assert "test_results" not in failure_result

    ticked = runner.invoke(
        main,
        [
            "dev-loop", "--tick", "--result", str(result_path),
            "--project-root", str(tmp_path),
        ],
    )
    assert ticked.exit_code == 0, ticked.output
    next_action = json.loads(ticked.output.strip().splitlines()[-1])
    assert next_action["action"] == "resource_wait", next_action
    assert next_action["reason_code"] == "HOST_WORKER_FAILED"
    assert next_action["active_action_message_id"] == action["message_id"]
    assert next_action["extensions"]["ae"]["execution_control"][
        "disposition"
    ] == "WAIT_RESOURCE"
    assert next_action["extensions"]["ae"]["execution_control"][
        "reason_code"
    ] == "HOST_WORKER_FAILED"
    journal = OutcomeJournal(tmp_path).load(action["message_id"])
    assert journal is not None
    assert journal["status"] == "worker_failed"
    assert journal["result"]["spawn_error_code"] == "HOST_WORKER_FAILED"
    with SQLiteEventStore(tmp_path / ".ae-state" / "events.db") as events:
        stream = events.load_stream(action["thread_id"])
        active = events.load_action_snapshot(action["thread_id"])
    assert active is not None
    assert active["message_id"] == action["message_id"]
    assert sum(event.event_type.value == "ActionIssued" for event in stream) == 1
    assert "ResultAccepted" not in {event.event_type.value for event in stream}
    scenario_evidence.assert_true(
        "public_failure_chain",
        recorded_outcome["status"] == "failed"
        and failure_result["spawn_error_code"] == "HOST_WORKER_FAILED"
        and next_action["reason_code"] == "HOST_WORKER_FAILED",
    )
    scenario_evidence.assert_true(
        "action_preserved",
        active["message_id"] == action["message_id"]
        and sum(event.event_type.value == "ActionIssued" for event in stream) == 1
        and "ResultAccepted" not in {event.event_type.value for event in stream},
    )


@pytest.mark.parametrize(
    ("error_code", "resource"),
    [
        ("HOST_AGENT_CAPACITY", "agent_slot"),
        ("HOST_WORKER_OWNER_LOST", "worker_ownership"),
    ],
)
@pytest.mark.loop_scenario(id="R14", level="L2", evidence=["resource_wait", "action_and_attestation_safe"])
def test_public_cli_host_resource_failure_keeps_same_action_without_worker_result(
    tmp_path: Path,
    error_code: str,
    resource: str,
    scenario_evidence,
) -> None:
    """宿主资源/所有权异常时，公开 CLI 只能等待，不能伪造 Worker 结果。"""

    (tmp_path / "pyproject.toml").write_text(
        "[project]\nname='public-cli-resource-e2e'\n", encoding="utf-8"
    )
    (tmp_path / "src").mkdir()
    (tmp_path / "tests").mkdir()
    runner = CliRunner()
    initialized = runner.invoke(
        main,
        ["dev-loop", "--init", "验证容量耗尽处置", "--project-root", str(tmp_path)],
    )
    assert initialized.exit_code == 0, initialized.output
    action = json.loads(initialized.output.strip().splitlines()[-1])
    assert isinstance(action.get("spawn"), dict)

    result_file = tmp_path / "capacity-result.json"
    result_file.write_text(json.dumps({
        "schema_version": "1.1",
        "message_type": "result",
        "message_id": f"{error_code.lower()}-result-1",
        "thread_id": action["thread_id"],
        "tick": action["tick"],
        "stage": action["stage"],
        "causation_id": action["message_id"],
        "correlation_id": action["correlation_id"],
        "extensions": {},
        "spawned": False,
        "spawn_error_code": error_code,
        "spawn_error": "宿主 Worker 资源或所有权暂时不可用",
    }, ensure_ascii=False), encoding="utf-8")

    ticked = runner.invoke(
        main,
        [
            "dev-loop", "--tick", "--result", str(result_file),
            "--project-root", str(tmp_path),
        ],
    )

    assert ticked.exit_code == 0, ticked.output
    waiting = json.loads(ticked.output.strip().splitlines()[-1])
    assert waiting["action"] == "resource_wait"
    assert waiting["reason_code"] == error_code
    assert waiting["resource"] == resource
    assert waiting["active_action_message_id"] == action["message_id"]
    assert "worker_attestations" not in waiting
    control = waiting["extensions"]["ae"]["execution_control"]
    assert control["disposition"] == "WAIT_RESOURCE"
    assert control["reason_code"] == error_code
    assert OutcomeJournal(tmp_path).load(action["message_id"]) is None

    status = runner.invoke(
        main,
        ["dev-loop", "--status", "--project-root", str(tmp_path)],
    )
    assert status.exit_code == 0, status.output
    summary = json.loads(status.output.strip().splitlines()[-1])
    assert summary["active_action"]["message_id"] == action["message_id"]
    with SQLiteEventStore(tmp_path / ".ae-state" / "events.db") as events:
        stream = events.load_stream(action["thread_id"])
    assert sum(event.event_type.value == "ActionIssued" for event in stream) == 1
    assert "ResultAccepted" not in {event.event_type.value for event in stream}
    scenario_evidence.assert_true(
        "resource_wait",
        waiting["action"] == "resource_wait"
        and waiting["reason_code"] == error_code
        and waiting["resource"] == resource
        and control["disposition"] == "WAIT_RESOURCE",
    )
    scenario_evidence.assert_true(
        "action_and_attestation_safe",
        waiting["active_action_message_id"] == action["message_id"]
        and summary["active_action"]["message_id"] == action["message_id"]
        and "worker_attestations" not in waiting
        and "ResultAccepted" not in {event.event_type.value for event in stream},
    )


def test_public_cli_repair_reuses_active_action_until_tick(
    tmp_path: Path,
) -> None:
    """公开 CLI 的 repair 必须修复同一 Action，再由 tick 推进。"""

    (tmp_path / "pyproject.toml").write_text(
        "[project]\nname='public-cli-repair-e2e'\n", encoding="utf-8"
    )
    (tmp_path / "src").mkdir()
    design = _design_doc(tmp_path)
    runner = CliRunner()

    initialized = runner.invoke(
        main,
        [
            "dev-loop", "--init", "按设计实现音色克隆页面",
            "--design-doc", str(design), "--project-root", str(tmp_path),
        ],
    )
    assert initialized.exit_code == 0, initialized.output
    initial_action = json.loads(initialized.output.strip().splitlines()[-1])
    assert initial_action["stage"] == "gap_scan"

    work_files = initial_action["host_execution"]["work_files"]
    coordinator = tmp_path / work_files["coordinator_result"]
    result_file = tmp_path / work_files["result"]
    coordinator.parent.mkdir(parents=True, exist_ok=True)
    coordinator.write_text(json.dumps({
        "gaps": [],
        "section_findings": [{
            "section_ref": "§unknown",
            "verdict": "clear",
            "evidence": ["错误引用，必须由 Core 要求修复"],
        }],
    }, ensure_ascii=False), encoding="utf-8")
    rejected = runner.invoke(
        main,
        [
            "dev-loop", "--finalize-result", str(coordinator),
            "--output-result", str(result_file), "--project-root", str(tmp_path),
        ],
    )
    assert rejected.exit_code == 0, rejected.output
    repair = json.loads(rejected.output.strip().splitlines()[-1])
    assert repair["message_id"] == initial_action["message_id"]
    assert repair["result_rejection"]["repair_required"] is True
    assert not result_file.exists()

    coordinator.write_text(json.dumps({
        "gaps": [],
        "section_findings": [{
            "section_ref": "§C1",
            "verdict": "clear",
            "evidence": ["已修复为当前设计章节的规范引用"],
        }],
    }, ensure_ascii=False), encoding="utf-8")
    repaired = runner.invoke(
        main,
        [
            "dev-loop", "--finalize-result", str(coordinator),
            "--output-result", str(result_file), "--project-root", str(tmp_path),
        ],
    )
    assert repaired.exit_code == 0, repaired.output
    assert result_file.is_file()
    canonical_result = json.loads(result_file.read_text(encoding="utf-8"))
    assert canonical_result["causation_id"] == initial_action["message_id"]

    validated = runner.invoke(
        main,
        [
            "dev-loop", "--validate-result", str(result_file),
            "--project-root", str(tmp_path),
        ],
    )
    assert validated.exit_code == 0, validated.output

    ticked = runner.invoke(
        main,
        [
            "dev-loop", "--tick", "--result", str(result_file),
            "--project-root", str(tmp_path),
        ],
    )
    assert ticked.exit_code == 0, ticked.output
    next_action = json.loads(ticked.output.strip().splitlines()[-1])
    assert next_action["action"] != "error"
    assert next_action["message_id"] != initial_action["message_id"]
    assert not result_file.exists()

    with SQLiteEventStore(tmp_path / ".ae-state" / "events.db") as events:
        event_types = [
            event.event_type.value
            for event in events.load_stream(initial_action["thread_id"])
        ]
    assert "ResultAccepted" in event_types
    assert "ActionIssued" in event_types
    journal = OutcomeJournal(tmp_path).load(initial_action["message_id"])
    assert journal is not None
    assert journal["status"] == "accepted"
    assert journal["rejection_history"]


@pytest.mark.loop_scenario(
    id="R06",
    level="L2",
    evidence=[
        "outcomes_preserved",
        "accepted_once_no_spawn",
        "same_action_event_bound",
    ],
)
def test_public_cli_architect_result_repair_keeps_worker_outcomes_and_hides_spawn(
    tmp_path: Path, scenario_evidence,
) -> None:
    """Architect 结果被拒绝后，新 CLI 进程须从 EventStore 恢复并原地修复。"""

    (tmp_path / "pyproject.toml").write_text(
        "[project]\nname='public-cli-architect-repair-e2e'\n",
        encoding="utf-8",
    )
    (tmp_path / "src").mkdir()
    (tmp_path / "tests").mkdir()
    design = _design_doc(tmp_path)
    environment = build_test_subprocess_env({
        "AE_HOST_PLATFORM": "codex",
        "CODEX_THREAD_ID": "public-cli-architect-repair",
        "CODEX_SESSION_ID": "public-cli-architect-repair",
        "PYTHONPATH": str(Path(__file__).parents[1]),
    })

    def invoke(*arguments: str) -> dict:
        completed = subprocess.run(
            [
                sys.executable,
                "-c",
                "from auto_engineering.cli import main; main()",
                "dev-loop",
                *arguments,
                "--project-root",
                str(tmp_path),
            ],
            cwd=tmp_path,
            env=environment,
            capture_output=True,
            text=True,
            check=False,
            timeout=60,
        )
        assert completed.returncode == 0, completed.stderr or completed.stdout
        lines = [line for line in completed.stdout.splitlines() if line.strip()]
        return json.loads(lines[-1])

    action = invoke(
        "--init", "按设计实现音色克隆页面", "--design-doc", str(design),
    )
    assert action["stage"] == "gap_scan"
    gap_work = action["host_execution"]["work_files"]
    gap_coordinator = tmp_path / gap_work["coordinator_result"]
    gap_result = tmp_path / gap_work["result"]
    gap_coordinator.parent.mkdir(parents=True, exist_ok=True)
    gap_coordinator.write_text(json.dumps({
        "gaps": [],
        "section_findings": [{
            "section_ref": "§C1",
            "verdict": "clear",
            "evidence": ["上传契约明确且可验证。"],
        }],
    }, ensure_ascii=False), encoding="utf-8")
    invoke(
        "--finalize-result", str(gap_coordinator),
        "--output-result", str(gap_result),
    )
    invoke("--validate-result", str(gap_result))
    action = invoke("--tick", "--result", str(gap_result))
    assert action["stage"] == "architect"
    action_message_id = action["message_id"]
    worker = action["host_execution"]["workers"][0]
    work_files = action["host_execution"]["work_files"]

    # 该计划故意使用不存在的 plate key，触发确定性 Architect 校验失败；
    # Worker outcome 本身合法，修复只应改 Coordinator payload。
    invalid_payload = {
        "plan": (
            "按原设计完成全部组件的实现、测试、审查、契约验证、"
            "类型检查和最终构建验收，并保留完整可重放的审计证据。"
        ),
        "batch_plan": [{
            "batch_id": "B1",
            "batch_title": "错误 plate key 计划",
            "component": "上传",
            "plate_keys": ["不存在的 plate"],
            "design_sections": ["B1", "C1"],
            "tasks": [{
                "id": "B1-T1",
                "description": "实现上传组件",
                "file_targets": ["src/upload.py"],
            }],
        }],
        "file_list": ["src/upload.py"],
        "contracts": {},
    }
    private_outcome = tmp_path / worker["outcome_path"]
    private_outcome.parent.mkdir(parents=True, exist_ok=True)
    private_outcome.write_text(json.dumps({
        "worker_id": worker["worker_id"],
        "status": "completed",
        "payload": invalid_payload,
        "summary": "Architect 产出待修复计划",
    }, ensure_ascii=False), encoding="utf-8")
    invoke(
        "--record-worker-outcome",
        "--worker-id", worker["worker_id"],
        "--worker-status", "completed",
        "--native-worker-handle", "architect-repair-native",
        "--actual-model", "gpt-5.6-sol",
        "--isolation-evidence", "fork_turns=none",
    )

    outcomes = tmp_path / work_files["outcomes"]
    coordinator = tmp_path / work_files["coordinator_result"]
    result = tmp_path / work_files["result"]
    coordinator.parent.mkdir(parents=True, exist_ok=True)
    coordinator.write_text(json.dumps(invalid_payload, ensure_ascii=False), encoding="utf-8")
    invoke(
        "--finalize-result", str(outcomes),
        "--coordinator-result", str(coordinator),
        "--output-result", str(result),
    )
    invoke("--validate-result", str(result))

    repaired = invoke("--tick", "--result", str(result))
    assert repaired["action"] == "architect"
    assert repaired["message_id"] == action_message_id
    assert repaired["result_rejection"]["error_code"] == "ARCHITECT_PLAN_INVALID"
    assert repaired["host_execution"]["recovery"]["status"] == (
        "worker_outcomes_committed"
    )
    assert repaired["host_execution"]["recovery"]["spawn_permitted"] is False
    assert "spawn" not in repaired

    with SQLiteEventStore(tmp_path / ".ae-state" / "events.db") as events:
        stream = events.load_stream(action["thread_id"])
    assert sum(event.event_type.value == "ActionIssued" for event in stream) == 2
    assert sum(event.event_type.value == "ResultAccepted" for event in stream) == 1
    rejected = OutcomeJournal(tmp_path).load(action_message_id)
    assert rejected is not None
    assert rejected["status"] == "rejected"
    assert rejected["rejection"]["error_code"] == "ARCHITECT_PLAN_INVALID"
    rejection_events = [
        event for event in stream
        if event.event_type.value == "ResultRejectionRecorded"
        and event.causation_id == action_message_id
    ]
    assert len(rejection_events) == 1
    assert rejection_events[0].to_dict()["payload"]["candidate_sha256"] == (
        rejected["rejection"]["candidate_sha256"]
    )
    worker_outcomes_before_repair = deepcopy(rejected["outcomes"])

    # 只修复 Coordinator 计划；Worker outcome 保持原样，不重新派生 Worker。
    corrected_payload = deepcopy(invalid_payload)
    corrected_payload["batch_plan"] = [{
        "batch_id": "B1",
        "batch_title": "上传组件实现",
        "component": "上传",
        "plate_keys": ["上传"],
        "design_sections": ["C1"],
        "design_item_refs": ["C1-1"],
        "description": "按上传设计条目实现上传组件并提供验证。",
        "tasks": [{
            "id": "B1-T1",
            "description": "实现上传组件并覆盖上传契约测试",
            "kind": "implementation",
            "module_ref": "上传",
            "file_targets": ["src/upload.py"],
            "depends_on": [],
        }],
    }]
    corrected_payload["file_list"] = ["src/upload.py"]
    coordinator.write_text(
        json.dumps(corrected_payload, ensure_ascii=False), encoding="utf-8",
    )
    corrected_result = invoke(
        "--finalize-result", str(outcomes),
        "--coordinator-result", str(coordinator),
        "--output-result", str(result),
    )
    assert corrected_result["causation_id"] == action_message_id
    invoke("--validate-result", str(result))

    continued = invoke("--tick", "--result", str(result))
    assert continued["action"] == "developer"
    assert continued["message_id"] != action_message_id
    assert continued["extensions"]["ae"]["execution_control"][
        "disposition"
    ] == "CONTINUE"
    assert not result.exists()

    with SQLiteEventStore(tmp_path / ".ae-state" / "events.db") as events:
        stream = events.load_stream(action["thread_id"])
    assert sum(event.event_type.value == "ActionIssued" for event in stream) == 3
    assert sum(event.event_type.value == "ResultAccepted" for event in stream) == 2
    assert sum(
        event.event_type.value == "ResultAccepted"
        and event.causation_id == action_message_id
        for event in stream
    ) == 1
    accepted = OutcomeJournal(tmp_path).load(action_message_id)
    assert accepted is not None
    assert accepted["status"] == "accepted"
    assert accepted["rejection_history"]
    assert accepted["outcomes"] == worker_outcomes_before_repair
    scenario_evidence.assert_true(
        "outcomes_preserved",
        accepted["outcomes"] == worker_outcomes_before_repair,
    )
    scenario_evidence.assert_true(
        "accepted_once_no_spawn",
        repaired["host_execution"]["recovery"]["spawn_permitted"] is False
        and "spawn" not in repaired
        and sum(
            event.event_type.value == "ResultAccepted"
            and event.causation_id == action_message_id
            for event in stream
        ) == 1,
    )
    scenario_evidence.assert_true(
        "same_action_event_bound",
        len(rejection_events) == 1
        and rejection_events[0].causation_id == action_message_id
        and accepted["result"]["causation_id"] == action_message_id,
    )


def test_public_cli_architect_subset_plan_is_rejected_before_result_commit(
    tmp_path: Path,
) -> None:
    """公开 CLI 不得把完整 Worker 计划静默缩成 Coordinator 子集。"""

    (tmp_path / "pyproject.toml").write_text(
        "[project]\nname='public-cli-architect-coverage-e2e'\n",
        encoding="utf-8",
    )
    (tmp_path / "src").mkdir()
    (tmp_path / "tests").mkdir()
    design = _design_doc(tmp_path)
    runner = CliRunner()
    host_env = {
        "AE_HOST_PLATFORM": "codex",
        "CODEX_THREAD_ID": "public-cli-architect-coverage",
        "CODEX_SESSION_ID": "public-cli-architect-coverage",
    }

    design.write_text(
        "## B1 音色克隆\n\n"
        "### C1 上传\n明确上传契约。\n\n"
        "### C2 播放\n明确播放契约。\n",
        encoding="utf-8",
    )

    def invoke(*arguments: str) -> dict:
        completed = runner.invoke(
            main,
            ["dev-loop", *arguments, "--project-root", str(tmp_path)],
            env=host_env,
        )
        assert completed.exit_code == 0, completed.output
        return json.loads(completed.output.strip().splitlines()[-1])

    action = invoke(
        "--init", "按设计实现音色克隆页面", "--design-doc", str(design),
    )
    gap_work = action["host_execution"]["work_files"]
    gap_coordinator = tmp_path / gap_work["coordinator_result"]
    gap_result = tmp_path / gap_work["result"]
    gap_coordinator.parent.mkdir(parents=True, exist_ok=True)
    gap_coordinator.write_text(json.dumps({
        "gaps": [],
        "section_findings": [{
            "section_ref": "§C1",
            "verdict": "clear",
            "evidence": ["上传契约明确且可验证。"],
        }, {
            "section_ref": "§C2",
            "verdict": "clear",
            "evidence": ["播放契约明确且可验证。"],
        }],
    }, ensure_ascii=False), encoding="utf-8")
    invoke(
        "--finalize-result", str(gap_coordinator), "--output-result", str(gap_result),
    )
    invoke("--validate-result", str(gap_result))
    architect_action = invoke("--tick", "--result", str(gap_result))
    worker = architect_action["host_execution"]["workers"][0]
    work_files = architect_action["host_execution"]["work_files"]

    full_plan = {
        "plan": (
            "按原设计完成全部组件的实现、测试、审查、契约验证、类型检查、"
            "最终构建验收，并保留完整可重放的 Worker 与 Coordinator 审计证据。"
        ),
        "batch_plan": [
            {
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
            },
            {
                "batch_id": "B2",
                "component": "播放",
                "design_item_refs": ["C2-1"],
                "tasks": [{
                    "id": "B2-T1",
                    "description": "实现播放组件",
                    "kind": "implementation",
                    "module_ref": "播放",
                    "file_targets": ["src/player.py"],
                    "depends_on": [],
                }],
            },
        ],
        "file_list": ["src/upload.py", "src/player.py"],
        "contracts": {},
    }
    outcome_path = tmp_path / worker["outcome_path"]
    outcome_path.parent.mkdir(parents=True, exist_ok=True)
    outcome_path.write_text(json.dumps({
        "worker_id": worker["worker_id"],
        "status": "completed",
        "payload": full_plan,
        "summary": "Worker 完成完整 Architect 计划",
    }, ensure_ascii=False), encoding="utf-8")
    invoke(
        "--record-worker-outcome",
        "--worker-id", worker["worker_id"],
        "--worker-status", "completed",
        "--native-worker-handle", "architect-coverage-native",
        "--actual-model", "gpt-5.6-sol",
        "--isolation-evidence", "fork_turns=none",
    )

    coordinator = tmp_path / work_files["coordinator_result"]
    result = tmp_path / work_files["result"]
    coordinator.parent.mkdir(parents=True, exist_ok=True)
    coordinator.write_text(json.dumps({
        **full_plan,
        "batch_plan": [full_plan["batch_plan"][0]],
        "file_list": ["src/upload.py"],
    }, ensure_ascii=False), encoding="utf-8")
    rejected = invoke(
        "--finalize-result", str(tmp_path / work_files["outcomes"]),
        "--coordinator-result", str(coordinator), "--output-result", str(result),
    )

    assert not result.exists()
    assert rejected["result_rejection"]["error_code"] == "HOST_EVIDENCE_INVALID"
    assert "ARCHITECT_RESULT_COVERAGE_LOSS" in (
        rejected["result_rejection"]["violations"]
    )
    assert rejected["message_id"] == architect_action["message_id"]
    assert "workers" not in rejected["host_execution"]
    assert rejected["host_execution"]["recovery"]["spawn_permitted"] is False

    coordinator.write_text(
        json.dumps({
            "plan": full_plan["plan"],
            "file_list": full_plan["file_list"],
            "contracts": {},
        }, ensure_ascii=False),
        encoding="utf-8",
    )
    missing_plan = invoke(
        "--finalize-result", str(tmp_path / work_files["outcomes"]),
        "--coordinator-result", str(coordinator), "--output-result", str(result),
    )
    assert missing_plan["result_rejection"]["error_code"] == (
        "HOST_EVIDENCE_INVALID"
    )
    assert "ARCHITECT_RESULT_COVERAGE_LOSS" in (
        missing_plan["result_rejection"]["violations"]
    )

    resumed = runner.invoke(
        main,
        [
            "dev-loop", "--resume", architect_action["thread_id"],
            "--project-root", str(tmp_path),
        ],
        env=host_env,
    )
    assert resumed.exit_code == 0, resumed.output
    resumed_action = json.loads(resumed.output.strip().splitlines()[-1])
    assert resumed_action["message_id"] == architect_action["message_id"]
    assert "workers" not in resumed_action["host_execution"]
    assert resumed_action["host_execution"]["recovery"]["spawn_permitted"] is False

    submitted_outcomes = json.loads(
        (tmp_path / work_files["outcomes"]).read_text(encoding="utf-8")
    )
    submitted_outcomes["outcomes"][0]["payload"]["batch_plan"][0]["tasks"][0][
        "description"
    ] = "Coordinator repair 不能替换已提交 Worker outcome"
    (tmp_path / work_files["outcomes"]).write_text(
        json.dumps(submitted_outcomes, ensure_ascii=False), encoding="utf-8"
    )
    coordinator.write_text(json.dumps(full_plan, ensure_ascii=False), encoding="utf-8")
    repaired_result = invoke(
        "--finalize-result", str(tmp_path / work_files["outcomes"]),
        "--coordinator-result", str(coordinator), "--output-result", str(result),
    )
    assert repaired_result["causation_id"] == architect_action["message_id"]
    coverage = repaired_result["extensions"]["architect_plan_coverage"]
    assert coverage["batch_ids"] == ["B1", "B2"]
    assert coverage["task_ids"] == ["B1-T1", "B2-T1"]
    assert coverage == architect_plan_manifest(full_plan["batch_plan"])
    committed = OutcomeJournal(tmp_path).load(architect_action["message_id"])
    assert committed is not None
    assert committed["outcomes"][0]["native_worker_handle"] == (
        "architect-coverage-native"
    )

    validation = invoke("--validate-result", str(result))
    assert validation["action"] == "validation_passed"
    assert validation["causation_id"] == architect_action["message_id"]
    next_action = invoke("--tick", "--result", str(result))
    assert next_action["stage"] == "developer"
    assert next_action["message_id"] != architect_action["message_id"]
    with SQLiteEventStore(tmp_path / ".ae-state" / "events.db") as events:
        stream = events.load_stream(architect_action["thread_id"])
        accepted = [
            event for event in stream
            if event.event_type.value == "ResultAccepted"
            and event.causation_id == architect_action["message_id"]
        ]
        projection = events.load_projection(architect_action["thread_id"])
    assert len(accepted) == 1
    assert projection is not None
    assert projection.architecture_baseline is not None
    assert projection.architecture_baseline["batch_plan"] == (
        full_plan["batch_plan"]
    )
    assert projection.architecture_baseline["architect_plan_coverage"] == coverage


@pytest.mark.loop_scenario(id="R01", level="L2", evidence=["missing_worker_outcome", "active_action_stable"])
def test_public_cli_multi_worker_partial_completion_requires_all_outcomes(
    tmp_path: Path, scenario_evidence,
) -> None:
    """三 Worker Action 必须逐项回写，部分完成不得提交或推进。"""

    (tmp_path / "pyproject.toml").write_text(
        "[project]\nname='public-cli-multi-worker-e2e'\n", encoding="utf-8"
    )
    (tmp_path / "src").mkdir()
    (tmp_path / "tests").mkdir()

    from tests.host_runtime.trajectory_runner import HostTrajectoryRunner

    state_dir = tmp_path / ".ae-state"
    state_dir.mkdir()
    with SQLiteEventStore(state_dir / "events.db") as events:
        guardrail = MagicMock()
        guardrail.check.return_value = MagicMock(action="pass")
        core = TickOrchestrator(
            tmp_path,
            event_store=events,
            guardrail=guardrail,
            gate_runner=lambda names, root: {
                name: MagicMock(passed=True, message="ok") for name in names
            },
        )
        action = core.init("验证多 Worker 公开交接")
        trajectory = HostTrajectoryRunner(
            tmp_path,
            HostPlatform.CODEX,
            core=core,
            event_store=events,
        )

        action = trajectory.run(action, workers=[lambda invocation: {
            "plan": (
                "按原设计完成两个组件的实现、测试、审查、契约验证、"
                "类型检查和最终构建验收，并保留完整可重放的审计证据。"
            ),
            "batch_plan": [
                {
                    "batch_id": "B1", "component": "Foo",
                    "tasks": [{
                        "id": "B1-T1", "description": "实现 Foo",
                        "file_targets": ["src/foo.py"],
                    }],
                },
                {
                    "batch_id": "B2", "component": "Bar",
                    "tasks": [{
                        "id": "B2-T1", "description": "实现 Bar",
                        "file_targets": ["src/bar.py"],
                    }],
                },
            ],
            "file_list": ["src/foo.py", "src/bar.py"], "contracts": {},
        }]).next_action
        architect_events = {
            event.event_type.value
            for event in events.load_stream(action["thread_id"])
        }
        assert {
            "ResultEvidenceRecorded",
            "ArchitectureBaselineAccepted",
            "ArchitecturePlanActivated",
        } <= architect_events
        for batch_id, component in (("B1", "Foo"), ("B2", "Bar")):
            action = trajectory.run(action, workers=[lambda invocation, batch=batch_id, name=component: {
                "batch_id": batch,
                "task_ids": [f"{batch}-T1"],
                "files_changed": [f"src/{name.lower()}.py"],
                "commit_hash": "",
                "test_results": {"passed": 1, "failed": 0, "total": 1},
                "red_evidence": [],
            }]).next_action
            action = trajectory.run(action, workers=[lambda invocation: {
                "verdict": "APPROVE",
                "findings": [],
                "critic_feedback": "验证通过",
            }]).next_action
            action = trajectory.run(action, workers=[lambda invocation, name=component: {
                "component": name,
                "coverage_map": [{
                    "design_item": f"{name}-1", "status": "IMPLEMENTED",
                    "file": f"src/{name.lower()}.py", "line": 1, "note": "",
                }],
                "missing_count": 0,
                "diverged_count": 0,
            }]).next_action

        assert action["stage"] == "plate_deep_audit"
        assert action["spawn"]["count"] == 3

    runner = CliRunner()
    resumed = runner.invoke(
        main,
        [
            "dev-loop", "--resume", action["thread_id"],
            "--project-root", str(tmp_path),
        ],
    )
    assert resumed.exit_code == 0, resumed.output
    mapped_action = json.loads(resumed.output.strip().splitlines()[-1])
    workers = mapped_action["host_execution"]["workers"]
    work_files = mapped_action["host_execution"]["work_files"]
    assert len(workers) == 3

    def write_business_artifact(worker: dict) -> None:
        path = tmp_path / worker["outcome_path"]
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({
            "worker_id": worker["worker_id"],
            "status": "completed",
            "payload": {
                "plate": "(single)",
                "findings": [],
                "p0_count": 0,
                "p1_count": 0,
                "p2_count": 0,
                "cross_component_issues": [],
                "total_audited_files": 2,
            },
            "summary": f"{worker['worker_id']} completed",
        }, ensure_ascii=False), encoding="utf-8")

    write_business_artifact(workers[0])
    recorded = runner.invoke(
        main,
        [
            "dev-loop", "--record-worker-outcome",
            "--worker-id", workers[0]["worker_id"],
            "--worker-status", "completed",
            "--native-worker-handle", "native-plate-0",
            "--isolation-evidence", "fork_turns=none",
            "--project-root", str(tmp_path),
        ],
    )
    assert recorded.exit_code == 0, recorded.output

    outcomes_path = tmp_path / work_files["outcomes"]
    coordinator_path = tmp_path / work_files["coordinator_result"]
    result_path = tmp_path / work_files["result"]
    coordinator_path.parent.mkdir(parents=True, exist_ok=True)
    coordinator_path.write_text(json.dumps({
        "plate": "(single)", "findings": [],
        "p0_count": 0, "p1_count": 0, "p2_count": 0,
        "cross_component_issues": [], "total_audited_files": 2,
    }), encoding="utf-8")

    partial = runner.invoke(
        main,
        [
            "dev-loop", "--finalize-result", str(outcomes_path),
            "--coordinator-result", str(coordinator_path),
            "--output-result", str(result_path),
            "--project-root", str(tmp_path),
        ],
    )
    assert partial.exit_code == 0, partial.output
    partial_action = json.loads(partial.output.strip().splitlines()[-1])
    assert partial_action["message_id"] == action["message_id"]
    assert partial_action["result_rejection"]["repair_required"] is True
    assert not result_path.exists()
    partial_journal = OutcomeJournal(tmp_path).load(action["message_id"])
    assert partial_journal is not None
    assert partial_journal["status"] == "assembly_rejected"
    assert partial_journal["outcomes"]
    with SQLiteEventStore(state_dir / "events.db") as events:
        partial_stream = events.load_stream(action["thread_id"])
        partial_active = events.load_action_snapshot(action["thread_id"])
    assert partial_active is not None
    assert partial_active["message_id"] == action["message_id"]
    assert not any(
        event.event_type.value == "ResultAccepted"
        and event.causation_id == action["message_id"]
        for event in partial_stream
    )

    for index, worker in enumerate(workers[1:], start=1):
        write_business_artifact(worker)
        recorded = runner.invoke(
            main,
            [
                "dev-loop", "--record-worker-outcome",
                "--worker-id", worker["worker_id"],
                "--worker-status", "completed",
                "--native-worker-handle", f"native-plate-{index}",
                "--isolation-evidence", "fork_turns=none",
                "--project-root", str(tmp_path),
            ],
        )
        assert recorded.exit_code == 0, recorded.output

    finalized = runner.invoke(
        main,
        [
            "dev-loop", "--finalize-result", str(outcomes_path),
            "--coordinator-result", str(coordinator_path),
            "--output-result", str(result_path),
            "--project-root", str(tmp_path),
        ],
    )
    assert finalized.exit_code == 0, finalized.output
    assert result_path.is_file()

    validated = runner.invoke(
        main,
        [
            "dev-loop", "--validate-result", str(result_path),
            "--project-root", str(tmp_path),
        ],
    )
    assert validated.exit_code == 0, validated.output
    ticked = runner.invoke(
        main,
        [
            "dev-loop", "--tick", "--result", str(result_path),
            "--project-root", str(tmp_path),
        ],
    )
    assert ticked.exit_code == 0, ticked.output
    next_action = json.loads(ticked.output.strip().splitlines()[-1])
    assert next_action["stage"] == "system_deep_audit"
    assert next_action["message_id"] != action["message_id"]
    assert next_action["extensions"]["ae"]["execution_control"][
        "disposition"
    ] == "CONTINUE"
    accepted_journal = OutcomeJournal(tmp_path).load(action["message_id"])
    assert accepted_journal is not None
    assert accepted_journal["status"] == "accepted"
    assert len(accepted_journal["outcomes"]) == len(workers)
    assert accepted_journal["accepted_result_message_id"] == (
        accepted_journal["result"]["message_id"]
    )
    assert accepted_journal["result"]["causation_id"] == action["message_id"]
    with SQLiteEventStore(state_dir / "events.db") as events:
        accepted_stream = events.load_stream(action["thread_id"])
        active = events.load_action_snapshot(action["thread_id"])
    assert active is not None
    assert active["message_id"] == next_action["message_id"]
    assert sum(
        event.event_type.value == "ResultAccepted"
        and event.causation_id == action["message_id"]
        for event in accepted_stream
    ) == 1
    scenario_evidence.assert_true(
        "missing_worker_outcome",
        len(partial_journal["outcomes"]) < len(workers)
        and partial_action["result_rejection"]["repair_required"] is True,
    )
    scenario_evidence.assert_true(
        "active_action_stable",
        partial_active["message_id"] == action["message_id"]
        and not any(
            event.event_type.value == "ResultAccepted"
            and event.causation_id == action["message_id"]
            for event in partial_stream
        ),
    )


@pytest.mark.loop_scenario(id="R08", level="L2", evidence=["reaches_terminal", "event_store_replay"])
def test_public_cli_single_component_reaches_terminal_across_processes(
    tmp_path: Path, scenario_evidence,
) -> None:
    """公开入口必须能跨进程完成单组件黄金轨迹并进入 TERMINAL。"""

    (tmp_path / "package.json").write_text(json.dumps({
        "name": "public-cli-terminal-e2e",
        "scripts": {
            "test": "true",
            "lint": "true",
            "typecheck": "true",
            "build": "true",
        },
    }), encoding="utf-8")
    (tmp_path / "src").mkdir()
    (tmp_path / "tests").mkdir()
    design = _design_doc(tmp_path)
    environment = build_test_subprocess_env({
        "AE_HOST_PLATFORM": "codex",
        "CODEX_THREAD_ID": "public-terminal-e2e",
        "CODEX_SESSION_ID": "public-terminal-e2e",
        "PYTHONPATH": str(Path(__file__).parents[1]),
    })

    def invoke_cli(command: str, *arguments: str) -> dict:
        completed = subprocess.run(
            [
                sys.executable,
                "-c",
                "from auto_engineering.cli import main; main()",
                command,
                *arguments,
                "--project-root",
                str(tmp_path),
            ],
            cwd=tmp_path,
            env=environment,
            capture_output=True,
            text=True,
            check=False,
            timeout=60,
        )
        assert completed.returncode == 0, completed.stderr or completed.stdout
        if command == "status":
            return json.loads(completed.stdout)
        lines = [line for line in completed.stdout.splitlines() if line.strip()]
        return json.loads(lines[-1])

    def invoke(*arguments: str) -> dict:
        return invoke_cli("dev-loop", *arguments)

    gap_action = invoke(
        "--init", "按设计完成单组件实现", "--design-doc", str(design),
    )
    gap_work_files = gap_action["host_execution"]["work_files"]
    gap_coordinator = tmp_path / gap_work_files["coordinator_result"]
    gap_coordinator.parent.mkdir(parents=True, exist_ok=True)
    gap_coordinator.write_text(json.dumps({
        "gaps": [],
        "section_findings": [{
            "section_ref": "§C1",
            "verdict": "clear",
            "evidence": ["设计章节已给出可核验的上传契约。"],
        }],
    }, ensure_ascii=False), encoding="utf-8")
    gap_result = tmp_path / gap_work_files["result"]
    invoke(
        "--finalize-result", str(gap_coordinator),
        "--output-result", str(gap_result),
    )
    action = invoke("--tick", "--result", str(gap_result))
    lease_path = tmp_path / ".ae-state" / "host-runtime" / "active-lease.json"
    assert lease_path.is_file()

    # 每次 invoke 都是新的 Python 进程；恢复和后续阶段只能来自持久化 EventStore。
    action = invoke("--resume", action["thread_id"])
    assert action["stage"] == "architect"

    stages: list[str] = []
    component_repair_seen = False
    valid_component_payload: dict | None = None
    for attempt in range(12):
        if action.get("action") == "done":
            break
        stage = action["stage"]
        stages.append(stage)
        result_repair = isinstance(action.get("result_rejection"), dict)
        if result_repair:
            assert stage == "component_verifier"
            assert component_repair_seen is False
            assert "spawn" not in action
            assert action["host_execution"]["recovery"]["spawn_permitted"] is False
            component_repair_seen = True
            worker = None
            context = None
        else:
            workers = action["host_execution"]["workers"]
            assert len(workers) == 1, action
            worker = workers[0]
            prompt = (tmp_path / worker["prompt_ref"]).read_text(encoding="utf-8")
            context = json.loads(
                prompt.split(
                    "## 本次任务上下文（编排器注入，禁止自行虚构）", 1,
                )[1].split("```json", 1)[1].split("```", 1)[0]
            )

        if stage == "architect":
            payload = {
                "plan": (
                    "按原设计完成全部组件的实现、测试、审查、契约验证、"
                    "类型检查和最终构建验收，并保留完整可重放的审计证据。"
                ),
                "batch_plan": [{
                    "batch_id": "B1",
                    "component": "上传",
                    "design_item_refs": ["C1-1"],
                    "tasks": [{
                        "id": "B1-T1", "description": "实现上传",
                        "kind": "implementation", "module_ref": "§C1",
                        "file_targets": ["src/upload.py"], "depends_on": [],
                    }],
                }],
                "file_list": ["src/upload.py"],
                "contracts": {},
            }
        elif stage == "developer":
            # Guardrail 校验的是实际工作树快照，不能只在 JSON 中声称 files_changed。
            (tmp_path / "src" / "upload.py").write_text(
                "def upload() -> str:\n    return 'ok'\n", encoding="utf-8",
            )
            payload = {
                "batch_id": context["batch_id"],
                "task_ids": [task["id"] for task in context["tasks"]],
                "files_changed": ["src/upload.py"],
                "commit_hash": "",
                "test_results": {"passed": 1, "failed": 0, "total": 1},
                "red_evidence": [],
            }
        elif stage == "critic":
            payload = {
                "verdict": "APPROVE", "findings": [],
                "critic_feedback": "实现与设计契约一致。",
            }
        elif stage == "component_verifier":
            if result_repair:
                assert valid_component_payload is not None
                payload = deepcopy(valid_component_payload)
            else:
                payload = {
                    "component": context["component"],
                    "coverage_map": [{
                        "design_item": item["design_item"],
                        "status": "IMPLEMENTED",
                        "file": "src/upload.py",
                        "line": 1,
                        "note": "",
                    } for item in context["allowed_design_items"]],
                    "missing_count": 0,
                    "diverged_count": 0,
                }
                valid_component_payload = deepcopy(payload)
            if not result_repair and not component_repair_seen:
                payload["coverage_map"][0]["design_item"] = "not-in-current-batch"
        elif stage == "system_deep_audit":
            payload = {
                "findings": [], "p0_count": 0, "p1_count": 0,
                "p2_count": 0, "total_audited_files": 1,
                "design_docs_stale": False, "design_doc_suggestions": "",
                "missing_count": 0, "diverged_count": 0,
            }
        else:
            raise AssertionError(f"unexpected public golden stage: {stage}")

        if not result_repair:
            assert worker is not None
            outcome_path = tmp_path / worker["outcome_path"]
            outcome_path.parent.mkdir(parents=True, exist_ok=True)
            outcome_path.write_text(json.dumps({
                "worker_id": worker["worker_id"],
                "status": "completed",
                "payload": payload,
                "summary": f"{stage} completed",
            }, ensure_ascii=False), encoding="utf-8")
            invoke(
                "--record-worker-outcome", "--worker-id", worker["worker_id"],
                "--worker-status", "completed", "--native-worker-handle",
                f"native-{attempt}", "--isolation-evidence", "fork_turns=none",
            )

        work_files = action["host_execution"]["work_files"]
        outcomes = tmp_path / work_files["outcomes"]
        coordinator = tmp_path / work_files["coordinator_result"]
        result = tmp_path / work_files["result"]
        coordinator.parent.mkdir(parents=True, exist_ok=True)
        coordinator.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
        invoke(
            "--finalize-result", str(outcomes), "--coordinator-result", str(coordinator),
            "--output-result", str(result),
        )
        invoke("--validate-result", str(result))
        action = invoke("--tick", "--result", str(result))

    assert action["action"] == "done"
    assert action["verdict"] == "GOAL_ACHIEVED"
    assert action["extensions"]["ae"]["execution_control"][
        "disposition"
    ] == "TERMINAL"
    assert stages == [
        "architect", "developer", "critic", "component_verifier",
        "component_verifier",
        "system_deep_audit",
    ]
    with SQLiteEventStore(tmp_path / ".ae-state" / "events.db") as events:
        terminal_stream = events.load_stream(action["thread_id"])
        terminal_projection = events.load_projection(action["thread_id"])
    accepted_events = [
        event for event in terminal_stream
        if event.event_type.value == "ResultAccepted"
    ]
    assert accepted_events
    assert terminal_projection is not None
    # Core 从 EventStore 中已接受的 system audit 事实推导 done；不另写第二个终态状态。
    assert terminal_projection.current_stage == "system_deep_audit"
    assert any(event.event_type.value == "LoopCompleted" for event in terminal_stream)
    for event in accepted_events:
        journal = OutcomeJournal(tmp_path).load(event.causation_id)
        assert journal is not None
        assert journal["status"] == "accepted"
        assert journal["accepted_result_message_id"] == event.payload[
            "result_message_id"
        ]

    status = invoke("--status", "--format", "json")
    assert status["current_stage"] == "done"
    assert status["expected_stage"] == "done"
    terminal_lease = json.loads(lease_path.read_text(encoding="utf-8"))
    assert terminal_lease["disposition"] == "TERMINAL"
    assert terminal_lease["continuation_required"] is False
    # EventStore 是终态事实源；即使宿主租约被清理，查询也不能丢失完成状态。
    lease_path.unlink()
    status_without_lease = invoke("--status", "--format", "json")
    assert status_without_lease["current_stage"] == "done"
    generic_status = invoke_cli("status", "--format", "json")
    assert generic_status["stage"] == "done"
    scenario_evidence.assert_true(
        "reaches_terminal",
        action["action"] == "done"
        and action["extensions"]["ae"]["execution_control"]["disposition"]
        == "TERMINAL"
        and any(event.event_type.value == "LoopCompleted" for event in terminal_stream),
    )
    scenario_evidence.assert_true(
        "event_store_replay",
        terminal_projection.current_stage == "system_deep_audit"
        and status_without_lease["current_stage"] == "done"
        and generic_status["stage"] == "done",
    )


@pytest.mark.loop_scenario(id="R07", level="L2", evidence=["late_result_no_advance"])
def test_public_cli_late_result_is_audited_without_advancing_current_action(
    tmp_path: Path, scenario_evidence,
) -> None:
    """公开 CLI 收到未知旧 Result 时只审计，不推进当前 Action。"""

    (tmp_path / "pyproject.toml").write_text(
        "[project]\nname='public-cli-late-result-e2e'\n", encoding="utf-8"
    )
    (tmp_path / "src").mkdir()
    design = _design_doc(tmp_path)
    runner = CliRunner()

    initialized = runner.invoke(
        main,
        [
            "dev-loop", "--init", "按设计实现音色克隆页面",
            "--design-doc", str(design), "--project-root", str(tmp_path),
        ],
    )
    assert initialized.exit_code == 0, initialized.output
    initial_action = json.loads(initialized.output.strip().splitlines()[-1])
    work_files = initial_action["host_execution"]["work_files"]
    coordinator = tmp_path / work_files["coordinator_result"]
    result_file = tmp_path / work_files["result"]
    coordinator.parent.mkdir(parents=True, exist_ok=True)
    coordinator.write_text(json.dumps({
        "gaps": [],
        "section_findings": [{
            "section_ref": "§C1",
            "verdict": "clear",
            "evidence": ["已核对完整设计文档"],
        }],
    }, ensure_ascii=False), encoding="utf-8")
    finalized = runner.invoke(
        main,
        [
            "dev-loop", "--finalize-result", str(coordinator),
            "--output-result", str(result_file), "--project-root", str(tmp_path),
        ],
    )
    assert finalized.exit_code == 0, finalized.output
    accepted_result = json.loads(result_file.read_text(encoding="utf-8"))

    advanced = runner.invoke(
        main,
        [
            "dev-loop", "--tick", "--result", str(result_file),
            "--project-root", str(tmp_path),
        ],
    )
    assert advanced.exit_code == 0, advanced.output
    current_action = json.loads(advanced.output.strip().splitlines()[-1])
    assert current_action["message_id"] != initial_action["message_id"]

    late_result = dict(accepted_result)
    late_result["message_id"] = "late-result-message"
    late_result["causation_id"] = "late-action-message"
    late_path = tmp_path / "late-result.json"
    late_path.write_text(json.dumps(late_result), encoding="utf-8")
    late = runner.invoke(
        main,
        [
            "dev-loop", "--tick", "--result", str(late_path),
            "--project-root", str(tmp_path),
        ],
    )
    assert late.exit_code == 0, late.output
    error = json.loads(late.output.strip().splitlines()[-1])
    assert error["action"] == "error"
    assert error["error_code"] == "ACTION_NOT_ACTIVE"

    status = runner.invoke(
        main,
        ["dev-loop", "--status", "--project-root", str(tmp_path)],
    )
    assert status.exit_code == 0, status.output
    summary = json.loads(status.output.strip().splitlines()[-1])
    assert summary["active_action"]["message_id"] == current_action["message_id"]
    stale_files = list(
        (tmp_path / ".ae-state" / "host-runtime" / "stale-results").glob("*.json")
    )
    assert len(stale_files) == 1
    stale = json.loads(stale_files[0].read_text(encoding="utf-8"))
    assert stale["reason"] == "ACTION_NOT_ACTIVE"
    assert stale["causation_id"] == "late-action-message"
    with SQLiteEventStore(tmp_path / ".ae-state" / "events.db") as events:
        stream = events.load_stream(initial_action["thread_id"])
        active = events.load_action_snapshot(initial_action["thread_id"])
    assert active is not None
    assert active["message_id"] == current_action["message_id"]
    assert sum(event.event_type.value == "ResultAccepted" for event in stream) == 1
    assert OutcomeJournal(tmp_path).load(initial_action["message_id"])["status"] == (
        "accepted"
    )
    scenario_evidence.assert_true(
        "late_result_no_advance",
        stale["reason"] == "ACTION_NOT_ACTIVE"
        and stale["causation_id"] == "late-action-message"
        and active["message_id"] == current_action["message_id"]
        and sum(event.event_type.value == "ResultAccepted" for event in stream) == 1,
    )


def test_codex_and_claude_adapters_preserve_core_action_semantics(
    tmp_path: Path,
) -> None:
    """两个宿主只替换边界映射，不改变 Core Action/Worker 语义。"""

    (tmp_path / "pyproject.toml").write_text(
        "[project]\nname='dual-host-semantic-e2e'\n", encoding="utf-8"
    )
    (tmp_path / "src").mkdir()
    (tmp_path / "tests").mkdir()
    (tmp_path / ".ae-state").mkdir()
    with SQLiteEventStore(tmp_path / ".ae-state" / "events.db") as events:
        action = _core(tmp_path, events).init("验证双宿主边界等价")

    mapped: dict[HostPlatform, dict] = {}
    for platform in (HostPlatform.CODEX, HostPlatform.CLAUDE_CODE):
        adapter = adapter_for(platform)
        profile = adapter.profile(
            detected=adapter.capabilities,
            authorized=adapter.capabilities,
        )
        mapped[platform] = adapter.map_action(action, profile=profile).payload

    semantic_keys = (
        "message_id", "thread_id", "tick", "stage", "action", "spawn",
        "expected_format", "result_contract",
    )
    for key in semantic_keys:
        assert mapped[HostPlatform.CODEX].get(key) == mapped[HostPlatform.CLAUDE_CODE].get(key)

    codex_execution = mapped[HostPlatform.CODEX]["host_execution"]
    claude_execution = mapped[HostPlatform.CLAUDE_CODE]["host_execution"]
    assert codex_execution["platform"] == HostPlatform.CODEX.value
    assert claude_execution["platform"] == HostPlatform.CLAUDE_CODE.value
    assert codex_execution["workers"][0]["worker_id"] == claude_execution["workers"][0]["worker_id"]
    assert codex_execution["workers"][0]["prompt_ref"] == claude_execution["workers"][0]["prompt_ref"]
    assert codex_execution["workers"][0]["expected_isolation_evidence"] == "fork_turns=none"
    assert claude_execution["workers"][0]["expected_isolation_evidence"] == "fresh_context"
