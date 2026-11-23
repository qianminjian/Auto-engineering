"""ProjectProfile 晚发现能力缺口时的 action 证据恢复回归。"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from click.testing import CliRunner

from auto_engineering.cli import main

pytestmark = pytest.mark.usefixtures("codex_host_context")


def _last_json_line(output: str) -> dict:
    lines = [line for line in output.strip().splitlines() if line.strip()]
    return json.loads(lines[-1])


def test_late_python_packaging_gap_preserves_committed_worker_outcome(
    tmp_path: Path,
) -> None:
    """晚发现打包缺口后修复环境，恢复同一 Action 且不重启已完成 Worker。"""
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "main.py").write_text("VALUE = 1\n", encoding="utf-8")
    (tmp_path / "tests").mkdir()
    pyproject = tmp_path / "pyproject.toml"
    pyproject.write_text(
        "[project]\nname='late-package-fixture'\nversion='0.1.0'\n"
        "[tool.pytest.ini_options]\ntestpaths=['tests']\n",
        encoding="utf-8",
    )
    runner = CliRunner()
    initialized = runner.invoke(
        main,
        ["dev-loop", "--init", "实现 Python 包", "--project-root", str(tmp_path)],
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
        "summary": "Architect 已完成设计",
    }), encoding="utf-8")
    recorded = runner.invoke(
        main,
        [
            "dev-loop", "--record-worker-outcome",
            "--worker-id", worker["worker_id"],
            "--worker-status", "completed",
            "--native-worker-handle", "codex-late-profile-worker",
            "--isolation-evidence", "fork_turns=none",
            "--project-root", str(tmp_path),
        ],
    )
    assert recorded.exit_code == 0, recorded.output
    outcomes_path = tmp_path / mapped["host_execution"]["work_files"]["outcomes"]
    committed_outcomes = outcomes_path.read_bytes()

    package = tmp_path / "src" / "late_package"
    package.mkdir()
    (package / "__init__.py").write_text("", encoding="utf-8")
    rejected = runner.invoke(
        main, ["dev-loop", "--status", "--project-root", str(tmp_path)],
    )
    assert rejected.exit_code == 0, rejected.output
    error = _last_json_line(rejected.output)
    assert error["error_code"] == "PROJECT_PROFILE_REVALIDATION_REQUIRED"
    assert error["active_action_message_id"] == action["message_id"]
    assert error["state_preserved"] is True
    assert outcomes_path.read_bytes() == committed_outcomes

    pyproject.write_text(
        "[project]\nname='late-package-fixture'\nversion='0.1.0'\n"
        "[build-system]\nrequires=['hatchling']\n"
        "build-backend='hatchling.build'\n"
        "[tool.hatch.build.targets.wheel]\npackages=['src/late_package']\n"
        "[tool.hatch.build.targets.sdist]\nexclude=['/.ae-state','/.ae-runtime',"
        "'/.venv','/dist','/build','/_scratch','/**/__pycache__']\n"
        "[tool.pytest.ini_options]\ntestpaths=['tests']\n",
        encoding="utf-8",
    )
    resumed = runner.invoke(
        main,
        [
            "dev-loop", "--resume", action["thread_id"],
            "--project-root", str(tmp_path),
        ],
    )
    assert resumed.exit_code == 0, resumed.output
    current = _last_json_line(resumed.output)
    assert current["message_id"] == action["message_id"]
    assert "spawn" not in current
    assert current["host_execution"]["recovery"]["spawn_permitted"] is False
    assert outcomes_path.read_bytes() == committed_outcomes


def test_owner_takeover_consumes_committed_worker_outcome_without_respawn(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """真实公开 CLI 恢复同一 Action，复用共享 outcome，不重启 Worker。"""
    from auto_engineering.host.stop_report import handle_host_session_end

    first_session = "codex-owner-before-takeover"
    second_session = "codex-owner-after-takeover"
    monkeypatch.setenv("AE_HOST_PLATFORM", "codex")
    monkeypatch.setenv("CODEX_THREAD_ID", first_session)
    monkeypatch.setenv("CODEX_SESSION_ID", first_session)

    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "main.py").write_text("VALUE = 1\n", encoding="utf-8")
    (tmp_path / "tests").mkdir()
    (tmp_path / "pyproject.toml").write_text(
        "[project]\nname='takeover-recovery-fixture'\nversion='0.1.0'\n"
        "[build-system]\nrequires=['hatchling']\nbuild-backend='hatchling.build'\n"
        "[tool.hatch.build.targets.wheel]\npackages=['src']\n"
        "[tool.hatch.build.targets.sdist]\nexclude=['/.ae-state','/.ae-runtime',"
        "'/.venv','/dist','/build','/_scratch','/**/__pycache__']\n"
        "[tool.pytest.ini_options]\ntestpaths=['tests']\n",
        encoding="utf-8",
    )
    runner = CliRunner()
    initialized = runner.invoke(
        main,
        ["dev-loop", "--init", "实现 package", "--project-root", str(tmp_path)],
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
        "payload": {"plan": "已完成设计"},
        "summary": "Architect 已完成",
    }), encoding="utf-8")
    recorded = runner.invoke(
        main,
        [
            "dev-loop", "--record-worker-outcome",
            "--worker-id", worker["worker_id"],
            "--worker-status", "completed",
            "--native-worker-handle", "codex-takeover-worker",
            "--isolation-evidence", "fork_turns=none",
            "--project-root", str(tmp_path),
        ],
    )
    assert recorded.exit_code == 0, recorded.output
    outcomes_path = tmp_path / mapped["host_execution"]["work_files"]["outcomes"]
    committed_outcomes = outcomes_path.read_bytes()

    ended = handle_host_session_end(
        tmp_path,
        {"hook_event_name": "HostProcessExit", "session_id": first_session},
    )
    assert ended["lease_cleared"] is True

    monkeypatch.setenv("CODEX_THREAD_ID", second_session)
    monkeypatch.setenv("CODEX_SESSION_ID", second_session)
    resumed = runner.invoke(
        main,
        ["dev-loop", "--resume", action["thread_id"], "--project-root", str(tmp_path)],
    )
    assert resumed.exit_code == 0, resumed.output
    current = _last_json_line(resumed.output)
    assert current["thread_id"] == action["thread_id"]
    assert current["message_id"] == action["message_id"]
    assert "spawn" not in current
    assert current["host_execution"]["recovery"]["spawn_permitted"] is False
    assert current["host_execution"]["recovery"]["status"] == "native_outcomes_ready"
    assert current["host_execution"]["recovery"]["outcomes_ref"] == mapped[
        "host_execution"
    ]["work_files"]["outcomes"]
    assert outcomes_path.read_bytes() == committed_outcomes
