"""Phase 85 T616/T617：真实异步 Worker 轨迹与迟到结果回放。"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path
from unittest.mock import MagicMock

import pytest
from click.testing import CliRunner

from auto_engineering.cli import main
from auto_engineering.host.execution_assembler import (
    HostExecutionAssembler,
    NativeWorkerOutcome,
)
from auto_engineering.host.outcome_journal import OutcomeJournal
from auto_engineering.loop.event_store import SQLiteEventStore
from auto_engineering.loop.tick_orchestrator import TickOrchestrator


def _action(tmp_path: Path) -> dict:
    from tests.test_host_execution_assembler import _action as build_action

    return build_action(tmp_path)


def test_wait_observation_does_not_fail_worker_before_async_outcome_arrives(
    tmp_path: Path,
) -> None:
    action = _action(tmp_path)
    outcome_path = tmp_path / action["spawn"]["invocations"][0]["outcome_path"]
    outcome_path.parent.mkdir(parents=True, exist_ok=True)
    script = (
        "import json,time; time.sleep(0.15); "
        "json.dump({'worker_id':'critic-0','status':'completed',"
        "'payload':{'verdict':'PASS'},'summary':'async complete'},"
        "open(" + repr(str(outcome_path)) + ",'w',encoding='utf-8'))"
    )
    process = subprocess.Popen([sys.executable, "-c", script])

    with pytest.raises(subprocess.TimeoutExpired):
        process.wait(timeout=0.01)
    assert process.poll() is None

    process.wait(timeout=2)
    from auto_engineering.host.worker_evidence_contracts import (
        WorkerOutcomeCollectionError,
    )

    with pytest.raises(
        WorkerOutcomeCollectionError,
        match="HOST_WORKER_ATTESTATION_MISSING:critic-0:private_business_artifact_only",
    ):
        HostExecutionAssembler(tmp_path).inspect_private_worker_artifacts(
            action=action,
        )


def test_async_worker_continues_through_core_tick_after_wait_observation(
    tmp_path: Path,
) -> None:
    """T616：等待观察不能脱离真实 Core/EventStore 纵向链。"""

    (tmp_path / "pyproject.toml").write_text(
        "[project]\nname='async-trajectory'\n", encoding="utf-8"
    )
    (tmp_path / "src").mkdir()
    (tmp_path / "tests").mkdir()
    guardrail = MagicMock()
    guardrail.check.return_value = MagicMock(action="pass")
    with SQLiteEventStore(tmp_path / "events.db") as events:
        core = TickOrchestrator(
            tmp_path,
            event_store=events,
            guardrail=guardrail,
            gate_runner=lambda names, root: {
                name: MagicMock(passed=True, message="ok") for name in names
            },
        )
        action = core.init("按原设计完成实现")
        assert action["stage"] == "architect"

        from auto_engineering.host import HostPlatform
        from auto_engineering.host.adapters import adapter_for

        adapter = adapter_for(HostPlatform.CODEX)
        mapped = adapter.map_action(
            action,
            profile=adapter.profile(
                detected=adapter.capabilities,
                authorized=adapter.capabilities,
            ),
        ).payload
        worker = mapped["host_execution"]["workers"][0]
        outcome_path = tmp_path / worker["outcome_path"]
        outcome_path.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "plan": (
                "按原设计完成实现、测试、审查、类型检查和构建验证，"
                "并保留跨宿主一致性、可恢复故障与最终验收的完整证据。"
            ),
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
        }
        script = (
            "import json,time; time.sleep(0.15); "
            "json.dump({"
            "'worker_id':'architect-0',"
            "'status':'completed','payload':" + repr(payload) + ","
            "'summary':'async complete'},"
            "open(" + repr(str(outcome_path)) + ",'w',encoding='utf-8'))"
        )
        process = subprocess.Popen([sys.executable, "-c", script])
        with pytest.raises(subprocess.TimeoutExpired):
            process.wait(timeout=0.01)
        assert process.poll() is None
        process.wait(timeout=2)

        native_path = tmp_path / worker["native_result_path"]
        native_path.parent.mkdir(parents=True, exist_ok=True)
        native_path.write_text(json.dumps(payload), encoding="utf-8")
        assembler = HostExecutionAssembler(tmp_path)
        recorded = assembler.record_worker_outcome(
            action=mapped,
            worker_id="architect-0",
            native_worker_handle="native-async",
            native_result_file=native_path,
            status="completed",
            actual_model="unreported",
            isolation_evidence=worker["expected_isolation_evidence"],
        )
        outcomes = [NativeWorkerOutcome(**recorded)]
        result = HostExecutionAssembler(tmp_path).finalize(
            action=mapped,
            outcomes=outcomes,
            coordinator_payload=payload,
        )
        next_action = core.tick_dict(result)
        OutcomeJournal(tmp_path).complete_from_core(result, next_action)

        assert next_action["action"] == "developer"
        assert next_action["stage"] == "developer"
        assert events.load_action_snapshot(action["thread_id"]) == next_action
        event_types = [event.event_type.value for event in events.load_stream(action["thread_id"])]
        assert "ResultAccepted" in event_types
        assert "ActionIssued" in event_types
        journal = json.loads(
            (tmp_path / ".ae-state/host-runtime/outcomes" / f"{action['message_id']}.json").read_text()
        )
        assert journal["status"] == "accepted"


@pytest.mark.loop_scenario(id="R02", level="L2", evidence=["running_worker_not_failed", "same_action_resumed"])
def test_public_cli_async_worker_trajectory_uses_current_action_artifacts(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    scenario_evidence,
) -> None:
    """L2 必须经过公开 CLI 完成等待、汇总、校验和 Tick。"""

    def last_json(output: str) -> dict[str, object]:
        lines = [line for line in output.splitlines() if line.strip()]
        return json.loads(lines[-1])

    (tmp_path / "package.json").write_text(
        json.dumps({
            "scripts": {
                "test": "true",
                "lint": "true",
                "typecheck": "true",
                "build": "true",
            }
        }),
        encoding="utf-8",
    )
    (tmp_path / "src").mkdir()
    (tmp_path / "tests").mkdir()
    monkeypatch.setenv("AE_HOST_PLATFORM", "codex")
    monkeypatch.setenv("CODEX_THREAD_ID", "l2-public-cli")
    monkeypatch.setenv("CODEX_SESSION_ID", "l2-public-cli")
    monkeypatch.setenv("AE_HOST_ACTION_VIEW", "compact")
    runner = CliRunner()

    initialized = runner.invoke(
        main,
        ["dev-loop", "--init", "按原设计完成实现", "--project-root", str(tmp_path)],
    )
    assert initialized.exit_code == 0, initialized.output
    action = last_json(initialized.output)
    assert action["stage"] == "architect"
    host_execution = action["host_execution"]
    assert isinstance(host_execution, dict)
    workers = host_execution["workers"]
    work_files = host_execution["work_files"]
    assert isinstance(workers, list) and len(workers) == 1
    assert isinstance(work_files, dict)
    worker = workers[0]
    assert isinstance(worker, dict)
    assert "record_worker_outcome" in worker
    assert "outcome_path" in worker
    assert "execution_generation" in worker
    assert "fencing_token" in worker
    assert "observation_path" in worker

    observed = runner.invoke(
        main,
        [
            "dev-loop", "--record-worker-observation",
            "--worker-id", str(worker["worker_id"]),
            "--observation-status", "running",
            "--observation-wait-attempt", "1",
            "--owner-known",
            "--observation-handle", "native-async-public",
            "--observed-at", "2026-09-02T09:00:00+00:00",
            "--project-root", str(tmp_path),
        ],
    )
    assert observed.exit_code == 0, observed.output
    observation_path = tmp_path / str(worker["observation_path"])
    observation = json.loads(observation_path.read_text(encoding="utf-8"))
    assert observation["native_status"] == "running"
    assert observation["wait_attempt"] == 1
    assert observation["owner_known"] is True
    scenario_evidence.assert_true(
        "running_worker_not_failed",
        observation["native_status"] == "running"
        and observation["owner_known"] is True,
    )

    uncertain = runner.invoke(
        main,
        [
            "dev-loop", "--record-worker-observation",
            "--worker-id", str(worker["worker_id"]),
            "--observation-status", "unknown",
            "--observation-wait-attempt", "3",
            "--owner-unknown",
            "--observed-at", "2026-09-02T09:15:00+00:00",
            "--project-root", str(tmp_path),
        ],
    )
    assert uncertain.exit_code == 0, uncertain.output
    uncertain_observation = json.loads(
        observation_path.read_text(encoding="utf-8")
    )
    assert uncertain_observation["native_status"] == "unknown"
    assert uncertain_observation["owner_known"] is False

    payload = {
        "plan": (
            "严格按照设计完成实现、测试、独立审查、类型检查和构建验证，"
            "并保留跨宿主一致性、可恢复故障与最终验收证据。"
        ),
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
    }
    outcome_path = tmp_path / str(worker["outcome_path"])
    outcome_path.parent.mkdir(parents=True, exist_ok=True)
    delayed_outcome = {
        "worker_id": worker["worker_id"],
        "status": "completed",
        "payload": payload,
        "summary": "async public CLI complete",
    }
    script = (
        "import json,time; time.sleep(0.15); "
        f"json.dump({delayed_outcome!r}, open({str(outcome_path)!r}, 'w', encoding='utf-8'))"
    )
    process = subprocess.Popen([sys.executable, "-c", script])
    with pytest.raises(subprocess.TimeoutExpired):
        process.wait(timeout=0.01)
    assert process.poll() is None
    process.wait(timeout=2)

    coordinator_path = tmp_path / str(work_files["coordinator_result"])
    result_path = tmp_path / str(work_files["result"])
    coordinator_path.parent.mkdir(parents=True, exist_ok=True)
    coordinator_path.write_text(json.dumps(payload), encoding="utf-8")

    recorded = runner.invoke(
        main,
        [
            "dev-loop", "--record-worker-outcome",
            "--worker-id", str(worker["worker_id"]),
            "--worker-status", "completed",
            "--native-worker-handle", "native-async-public",
            "--actual-model", "deterministic-host",
            "--isolation-evidence", "fork_turns=none",
            "--project-root", str(tmp_path),
        ],
    )
    assert recorded.exit_code == 0, recorded.output
    outcomes_path = tmp_path / str(work_files["outcomes"])
    assert json.loads(outcomes_path.read_text(encoding="utf-8"))["outcomes"][0][
        "native_worker_handle"
    ] == "native-async-public"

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
    finalized_payload = last_json(finalized.output)
    assert finalized_payload["causation_id"] == action["message_id"]

    validated = runner.invoke(
        main,
        ["dev-loop", "--validate-result", str(result_path), "--project-root", str(tmp_path)],
    )
    assert validated.exit_code == 0, validated.output

    ticked = runner.invoke(
        main,
        ["dev-loop", "--tick", "--result", str(result_path), "--project-root", str(tmp_path)],
    )
    assert ticked.exit_code == 0, ticked.output
    next_action = last_json(ticked.output)
    assert next_action["action"] == "developer"
    assert not outcome_path.exists()
    assert not result_path.parent.exists()
    assert next_action["extensions"]["ae"]["execution_control"][
        "disposition"
    ] == "CONTINUE"
    journal = OutcomeJournal(tmp_path).load(action["message_id"])
    assert journal is not None
    assert journal["status"] == "accepted"
    assert journal["accepted_result_message_id"] == finalized_payload["message_id"]
    with SQLiteEventStore(tmp_path / ".ae-state" / "events.db") as events:
        stream = events.load_stream(action["thread_id"])
        active = events.load_action_snapshot(action["thread_id"])
    assert active is not None
    assert active["message_id"] == next_action["message_id"]
    assert sum(event.event_type.value == "ResultAccepted" for event in stream) == 1
    assert sum(event.event_type.value == "ActionIssued" for event in stream) == 2
    scenario_evidence.assert_true(
        "same_action_resumed",
        finalized_payload["causation_id"] == action["message_id"]
        and journal["status"] == "accepted"
        and active["message_id"] == next_action["message_id"],
    )
