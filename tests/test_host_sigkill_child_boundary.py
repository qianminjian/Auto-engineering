"""隔离验证宿主子进程硬终止时的适配器交接。"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from auto_engineering.host.runtime_driver import (
    HostRunLease,
    HostRunLeaseStore,
    fencing_token_for,
)
from tests.subprocess_env import build_test_subprocess_env


@pytest.mark.skipif(os.name == "nt", reason="POSIX 子进程 SIGKILL 验证")
def test_sigkill_child_records_owner_observed_exit_without_success(
    tmp_path: Path,
) -> None:
    HostRunLeaseStore(tmp_path).save(
        HostRunLease(
            schema_version="1.0",
            thread_id="thread-1",
            action_message_id="action-1",
            platform="claude-code",
            host_session_id="session-1",
            build_id="build-1",
            disposition="CONTINUE",
            continuation_required=True,
            yield_allowed=False,
            fencing_token=fencing_token_for("action-1", "session-1", 1),
        )
    )
    wrapper = Path(__file__).parents[1] / "scripts" / "ae-host-run"
    result = subprocess.run(
        [
            str(wrapper),
            "--project-root",
            str(tmp_path),
            "--output",
            str(tmp_path / "host-stream.jsonl"),
            "--",
            sys.executable,
            "-c",
            "import os, signal; os.kill(os.getpid(), signal.SIGKILL)",
        ],
        cwd=tmp_path,
        env=build_test_subprocess_env({"AE_HOST_PLATFORM": ""}),
        capture_output=True,
        text=True,
        check=False,
        timeout=15,
    )

    assert result.returncode == 137
    assert "HOST_CHILD_SIGNAL_EXIT: SIGKILL" in result.stderr
    reports = list((tmp_path / ".ae-state/host-runtime/stop-reports").glob("*.json"))
    assert len(reports) == 1
    report = json.loads(reports[0].read_text(encoding="utf-8"))
    assert report["reason_code"] == "HOST_RUNTIME_PROTOCOL_ERROR"
    assert report["termination_category"] == "host_process_exited_with_continue"
    assert report["last_host_observation"]["event"] == "HostProcessExit"
    assert report["last_host_observation"]["reason"] == "process_exit"
    assert HostRunLeaseStore(tmp_path).load() is None
