"""Setup 环境恢复必须由当前 Profile 与 Gate 重新验证。"""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

from auto_engineering.cli.action_status import status_action_summary
from auto_engineering.cli.compact_action_view import compact_host_action
from auto_engineering.loop.project_setup_scope import project_setup_fingerprint
from auto_engineering.loop.tick_orchestrator import TickOrchestrator


class _EnvelopeOrchestrator(TickOrchestrator):
    def tick_dict(self, result: dict) -> dict:
        if "schema_version" not in result and self._active_action is not None:
            active = self._active_action
            result = {
                "schema_version": "1.1",
                "message_type": "result",
                "message_id": f"test-result-{active['tick']}",
                "thread_id": active["thread_id"],
                "tick": active["tick"],
                "stage": result.get("stage", active["stage"]),
                "causation_id": active["message_id"],
                "correlation_id": active["correlation_id"],
                "extensions": {},
                **result,
            }
        return super().tick_dict(result)


def test_setup_recovers_when_gates_pass_without_project_file_changes(
    tmp_path: Path,
) -> None:
    environment = {"ready": False}

    def gate_runner(gate_names, project_root):
        return {
            name: SimpleNamespace(
                passed=environment["ready"],
                message="available" if environment["ready"] else "tool unavailable",
                not_applicable=False,
                advisory=False,
            )
            for name in gate_names
        }

    orchestrator = _EnvelopeOrchestrator(
        project_root=tmp_path,
        gate_runner=gate_runner,
    )
    orchestrator.init("建立 Node 项目工程能力")
    (tmp_path / "src").mkdir()
    (tmp_path / "package-lock.json").write_text("{}", encoding="utf-8")
    (tmp_path / "package.json").write_text(
        json.dumps({"scripts": {"test": "vitest run"}}),
        encoding="utf-8",
    )
    fingerprint = project_setup_fingerprint(orchestrator)
    setup_result = {
        "stage": "project_setup",
        "result_type": "project_setup_completed",
        "artifacts": ["package.json", "package-lock.json", "src"],
    }

    for _ in range(3):
        waiting = orchestrator.tick_dict(dict(setup_result))

    assert waiting["action"] == "resource_wait"
    wait_message_id = waiting["message_id"]
    assert waiting["missing_capabilities"]
    assert status_action_summary(waiting)["missing_capabilities"] == (
        waiting["missing_capabilities"]
    )
    assert compact_host_action(waiting, tmp_path)["missing_capabilities"] == (
        waiting["missing_capabilities"]
    )
    assert waiting["setup_failure_streak"] == 3
    assert waiting["last_setup_failure_code"] == "PROJECT_SETUP_GATE_FAILED"
    assert status_action_summary(waiting)["last_setup_failure_code"] == (
        "PROJECT_SETUP_GATE_FAILED"
    )
    assert compact_host_action(waiting, tmp_path)["last_setup_failure_code"] == (
        "PROJECT_SETUP_GATE_FAILED"
    )
    assert "Core 每次都会重新探测 Profile 并运行门禁" in waiting["suggestion"]
    assert "只有项目输入实际发生变化才会重新验证" not in waiting["suggestion"]

    environment["ready"] = True
    assert project_setup_fingerprint(orchestrator) == fingerprint
    resumed = orchestrator.tick_dict(dict(setup_result))

    assert resumed["action"] == "architect"
    assert resumed["message_id"] != wait_message_id
    assert orchestrator._state.project_setup_failure_streak == 0
    assert orchestrator._state.project_setup_last_failure_code == ""
