"""隔离进程验证适配器退出事实与公开 CLI 同 Action 恢复的交接。"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from auto_engineering.loop.event_store import SQLiteEventStore
from tests.subprocess_env import build_test_subprocess_env


@pytest.mark.skipif(os.name == "nt", reason="ae-host-run 是 POSIX 脚本")
def test_adapter_resumes_public_cli_action_after_worker_outcome_is_recorded(
    tmp_path: Path,
) -> None:
    """宿主退出后只接续同一 Action，不重复签发 Worker。"""

    project = tmp_path / "project"
    project.mkdir()
    (project / "pyproject.toml").write_text(
        "[project]\nname='host-adapter-cli-handoff'\n", encoding="utf-8"
    )
    (project / "src").mkdir()
    (project / "tests").mkdir()

    host_driver = tmp_path / "fake_host_driver.py"
    host_driver.write_text(
        """import json
import subprocess
import sys
from pathlib import Path

root = Path.cwd()
runner = sys.argv[1]
attempt_file = root / "host-attempt"
attempt = int(attempt_file.read_text()) if attempt_file.exists() else 0
attempt_file.write_text(str(attempt + 1))
if attempt == 0:
    completed = subprocess.run(
        [runner, "dev-loop", "--init", "验证适配器与公开 CLI 的恢复交接",
         "--project-root", str(root)],
        capture_output=True, text=True, check=True,
    )
    action = json.loads(completed.stdout.strip().splitlines()[-1])
    worker = action["host_execution"]["workers"][0]
    private_outcome = root / worker["outcome_path"]
    private_outcome.parent.mkdir(parents=True, exist_ok=True)
    private_outcome.write_text(json.dumps({
        "worker_id": worker["worker_id"],
        "status": "completed",
        "payload": {
            "plan": "按设计完成实现",
            "batch_plan": [{
                "batch_id": "B1", "component": "core",
                "tasks": [{"id": "B1-T1", "description": "实现核心",
                           "file_targets": ["src/core.py"]}],
            }],
            "file_list": ["src/core.py"],
            "contracts": {},
        },
        "summary": "isolated fake host completed before exit",
    }, ensure_ascii=False))
    subprocess.run(
        [runner, "dev-loop", "--record-worker-outcome",
         "--worker-id", worker["worker_id"], "--worker-status", "completed",
         "--native-worker-handle", "fake-native-handle",
         "--actual-model", "claude-sonnet-4",
         "--isolation-evidence", "fork_turns=none",
         "--project-root", str(root)],
        capture_output=True, text=True, check=True,
    )
    (root / "initial-action.json").write_text(json.dumps(action))
else:
    initial = json.loads((root / "initial-action.json").read_text())
    completed = subprocess.run(
        [runner, "dev-loop", "--resume", initial["thread_id"],
         "--project-root", str(root)],
        capture_output=True, text=True, check=True,
    )
    resumed = json.loads(completed.stdout.strip().splitlines()[-1])
    (root / "resumed-action.json").write_text(json.dumps(resumed))
print(json.dumps({"type": "result", "session_id": "handoff-session",
                  "terminal_reason": "process_exit"}), flush=True)
""",
        encoding="utf-8",
    )

    repository = Path(__file__).parents[1]
    adapter = repository / "scripts" / "ae-host-run"
    runner = repository / "scripts" / "ae-run"
    result = subprocess.run(
        [
            str(adapter), "--project-root", str(project),
            "--output", str(project / "host-stream.jsonl"),
            "--auto-resume", "--max-resumes", "1",
            "--", sys.executable, str(host_driver), str(runner),
        ],
        cwd=project,
        env=build_test_subprocess_env({
            "AE_HOST_PLATFORM": "claude-code",
            "CLAUDE_CODE_SESSION_ID": "handoff-session",
        }),
        capture_output=True,
        text=True,
        check=False,
        timeout=30,
    )

    assert (project / "host-attempt").read_text() == "2", result.stderr
    original = json.loads((project / "initial-action.json").read_text())
    resumed = json.loads((project / "resumed-action.json").read_text())
    assert resumed["message_id"] == original["message_id"]
    assert resumed["execution_generation"] == original["execution_generation"]
    assert resumed["host_execution"]["recovery"]["spawn_permitted"] is False
    assert "workers" not in resumed["host_execution"]
    assert resumed["host_execution"]["recovery"]["status"] == (
        "native_outcomes_ready"
    )
    stop_reports = [
        json.loads(path.read_text(encoding="utf-8"))
        for path in (project / ".ae-state/host-runtime/stop-reports").glob("*.json")
    ]
    assert any(
        report.get("action_message_id") == original["message_id"]
        and report.get("lease_cleared") is True
        and report.get("termination_category") == "host_process_exited_with_continue"
        and report.get("last_host_observation", {}).get("event") == "HostProcessExit"
        for report in stop_reports
    )
    with SQLiteEventStore(project / ".ae-state" / "events.db") as events:
        stream = events.load_stream(original["thread_id"])
    assert sum(event.event_type.value == "ActionIssued" for event in stream) == 1
    assert not any(event.event_type.value == "ResultAccepted" for event in stream)
    assert result.returncode == 75  # 恢复后的 Action 仍未终态，有界停止。
