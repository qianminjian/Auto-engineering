"""隔离验证适配器自身被强制终止后的公开 CLI 恢复边界。"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

from auto_engineering.host.process_identity import process_is_running
from tests.subprocess_env import build_test_subprocess_env


def _wait_until(predicate, *, timeout: float = 15) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.05)
    return predicate()


@pytest.mark.skipif(os.name == "nt", reason="ae-host-run 是 POSIX 脚本")
def test_hard_killed_adapter_does_not_authorize_duplicate_worker(
    tmp_path: Path,
) -> None:
    """旧宿主随后退出仍不能凭失效适配器锁生成终止证明。"""

    project = tmp_path / "project"
    project.mkdir()
    (project / "pyproject.toml").write_text(
        "[project]\nname='adapter-hard-crash-owner'\n", encoding="utf-8"
    )
    (project / "src").mkdir()
    (project / "tests").mkdir()

    host_driver = tmp_path / "fake_host_driver.py"
    host_driver.write_text(
        """import json
import os
import subprocess
import sys
import time
from pathlib import Path

root = Path.cwd()
runner = sys.argv[1]
completed = subprocess.run(
    [runner, "dev-loop", "--init", "验证适配器自身硬终止后的所有权等待",
     "--project-root", str(root)],
    capture_output=True, text=True, check=True,
)
action = json.loads(completed.stdout.strip().splitlines()[-1])
(root / "initial-action.json").write_text(json.dumps(action))
(root / "host-pid").write_text(str(os.getpid()))
(root / "host-ready").write_text("ready")
deadline = time.monotonic() + 12
while not (root / "release-host").exists() and time.monotonic() < deadline:
    time.sleep(0.05)
if not (root / "release-host").exists():
    sys.exit(3)
print(json.dumps({"type": "result", "session_id": "old-owner-session",
                  "terminal_reason": "process_exit"}), flush=True)
(root / "host-exited").write_text("done")
""",
        encoding="utf-8",
    )

    repository = Path(__file__).parents[1]
    adapter = repository / "scripts" / "ae-host-run"
    runner = repository / "scripts" / "ae-run"
    process = subprocess.Popen(
        [
            str(adapter), "--project-root", str(project),
            "--output", str(project / "host-stream.jsonl"),
            "--auto-resume", "--max-resumes", "1",
            "--", sys.executable, str(host_driver), str(runner),
        ],
        cwd=project,
        env=build_test_subprocess_env({
            "AE_HOST_PLATFORM": "claude-code",
            "CLAUDE_CODE_SESSION_ID": "old-owner-session",
        }),
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    try:
        assert _wait_until(lambda: (project / "host-ready").exists())
        original = json.loads((project / "initial-action.json").read_text())
        host_pid = int((project / "host-pid").read_text())
        assert process.poll() is None
        assert process_is_running(host_pid) is True

        process.kill()
        assert process.wait(timeout=5) < 0
        assert process_is_running(host_pid) is True
        (project / "release-host").write_text("exit")
        assert _wait_until(lambda: (project / "host-exited").exists())
        assert _wait_until(lambda: process_is_running(host_pid) is False)

        resumed = subprocess.run(
            [
                str(runner), "dev-loop", "--resume", original["thread_id"],
                "--project-root", str(project),
            ],
            cwd=project,
            env=build_test_subprocess_env({
                "AE_HOST_PLATFORM": "claude-code",
                "CLAUDE_CODE_SESSION_ID": "new-owner-session",
            }),
            capture_output=True,
            text=True,
            check=True,
            timeout=15,
        )
        waiting = json.loads(resumed.stdout.strip().splitlines()[-1])
        assert waiting["action"] == "resource_wait"
        assert waiting["reason_code"] == "OWNER_SESSION_OWNERSHIP_UNCERTAIN"
        assert waiting["active_action_message_id"] == original["message_id"]
        assert waiting["host_execution"]["recovery"]["spawn_permitted"] is False
        assert "spawn" not in waiting
    finally:
        (project / "release-host").write_text("exit")
        if process.poll() is None:
            process.terminate()
            process.wait(timeout=5)
