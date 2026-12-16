"""隔离验证适配器受控中断后的公开 CLI 同 Action 接续。"""

from __future__ import annotations

import json
import os
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest

from tests.subprocess_env import build_test_subprocess_env


@pytest.mark.skipif(os.name == "nt", reason="ae-host-run 是 POSIX 脚本")
def test_controlled_adapter_interrupt_recovers_recorded_worker_outcome(
    tmp_path: Path,
) -> None:
    """受控终止须形成退出证明，再由新会话复用已认证结果。"""

    project = tmp_path / "project"
    project.mkdir()
    (project / "pyproject.toml").write_text(
        "[project]\nname='adapter-controlled-recovery'\n", encoding="utf-8"
    )
    (project / "src").mkdir()
    (project / "tests").mkdir()

    host_driver = tmp_path / "fake_host_driver.py"
    host_driver.write_text(
        """import json
import subprocess
import sys
import time
from pathlib import Path

root = Path.cwd()
runner = sys.argv[1]
completed = subprocess.run(
    [runner, "dev-loop", "--init", "验证受控中断后的公开 CLI 恢复",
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
    "summary": "isolated worker completed before adapter interrupt",
}, ensure_ascii=False))
subprocess.run(
    [runner, "dev-loop", "--record-worker-outcome",
     "--worker-id", worker["worker_id"], "--worker-status", "completed",
     "--native-worker-handle", "controlled-native-handle",
     "--actual-model", "claude-sonnet-4",
     "--isolation-evidence", "fork_turns=none",
     "--project-root", str(root)],
    capture_output=True, text=True, check=True,
)
(root / "initial-action.json").write_text(json.dumps(action))
(root / "worker-recorded").write_text("ready")
while True:
    time.sleep(1)
""",
        encoding="utf-8",
    )

    repository = Path(__file__).parents[1]
    adapter = repository / "scripts" / "ae-host-run"
    runner = repository / "scripts" / "ae-run"
    process = subprocess.Popen(
        [
            sys.executable, "-c",
            "import os, signal, sys; signal.signal(signal.SIGTERM, signal.SIG_DFL); "
            "os.execv(sys.argv[1], sys.argv[1:])",
            str(adapter), "--project-root", str(project),
            "--output", str(project / "host-stream.jsonl"),
            "--auto-resume", "--max-resumes", "1",
            "--", sys.executable, str(host_driver), str(runner),
        ],
        cwd=project,
        env=build_test_subprocess_env({
            "AE_HOST_PLATFORM": "claude-code",
            "CLAUDE_CODE_SESSION_ID": "controlled-old-session",
        }),
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    try:
        deadline = time.monotonic() + 15
        while not (project / "worker-recorded").exists() and time.monotonic() < deadline:
            assert process.poll() is None, "适配器在 Worker 记录前已退出"
            time.sleep(0.05)
        assert (project / "worker-recorded").exists()
        original = json.loads((project / "initial-action.json").read_text())
        assert process.poll() is None

        process.send_signal(signal.SIGTERM)
        process.wait(timeout=35)
        assert process.returncode == 130
        bridge_result = json.loads(
            (project / "host-stream.jsonl.stop-report.json").read_text()
        )
        assert bridge_result["reason_code"] == "HOST_PROCESS_INTERRUPTED"
        assert bridge_result["lease_cleared"] is True
        report = json.loads(
            (project / bridge_result["stop_report_path"]).read_text()
        )
        assert report["reason_code"] == "HOST_PROCESS_INTERRUPTED"
        assert report["termination_category"] == "host_process_exited_with_continue"
        assert report["last_host_observation"]["event"] == "HostProcessExit"
        assert report["action_message_id"] == original["message_id"]
        assert report["thread_id"] == original["thread_id"]
        assert report["lease_cleared"] is True

        resumed = subprocess.run(
            [
                str(runner), "dev-loop", "--resume", original["thread_id"],
                "--project-root", str(project),
            ],
            cwd=project,
            env=build_test_subprocess_env({
                "AE_HOST_PLATFORM": "claude-code",
                "CLAUDE_CODE_SESSION_ID": "controlled-new-session",
            }),
            capture_output=True,
            text=True,
            check=True,
            timeout=15,
        )
        action = json.loads(resumed.stdout.strip().splitlines()[-1])
        assert action["message_id"] == original["message_id"]
        assert action["execution_generation"] == original["execution_generation"]
        assert action["host_execution"]["recovery"]["status"] == (
            "native_outcomes_ready"
        )
        assert action["host_execution"]["recovery"]["spawn_permitted"] is False
        assert "workers" not in action["host_execution"]
    finally:
        if process.poll() is None:
            process.send_signal(signal.SIGTERM)
            process.wait(timeout=35)
