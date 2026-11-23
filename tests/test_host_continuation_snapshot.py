"""宿主首次启动后才产生租约时的有界续驱动回归。"""

from __future__ import annotations

import json
import shlex
import subprocess
import sys
from pathlib import Path

from auto_engineering.host.host_run_lease import HostRunLease, fencing_token_for
from tests.subprocess_env import build_test_subprocess_env


def test_auto_resume_uses_lease_created_during_first_host_attempt(
    tmp_path: Path,
) -> None:
    """新项目启动前没有 lease，也必须能安全恢复运行中产生的同一 Action。"""

    source_wrapper = Path(__file__).parents[1] / "scripts" / "ae-host-run"
    real_runner = Path(__file__).parents[1] / "scripts" / "ae-run"
    plugin_scripts = tmp_path / "plugin" / "scripts"
    plugin_scripts.mkdir(parents=True)
    wrapper = plugin_scripts / "ae-host-run"
    wrapper.write_text(source_wrapper.read_text(encoding="utf-8"), encoding="utf-8")
    wrapper.chmod(0o755)

    session_id = "session-first-run"
    lease = HostRunLease(
        schema_version="1.0",
        thread_id="thread-1",
        action_message_id="action-1",
        platform="claude-code",
        host_session_id=session_id,
        build_id="build-1",
        disposition="CONTINUE",
        continuation_required=True,
        yield_allowed=False,
        execution_generation=1,
        fencing_token=fencing_token_for("action-1", session_id, 1),
    )
    lease_path = tmp_path / ".ae-state/host-runtime/active-lease.json"
    host_count = tmp_path / "host-count"
    status_count = tmp_path / "status-count"
    resumed_lease_observation = tmp_path / "resumed-lease-observation"
    continue_status = json.dumps({
        "thread_id": "thread-1",
        "active_action": {
            "message_id": "action-1",
            "execution_generation": 1,
            "extensions": {"ae": {"execution_control": {"disposition": "CONTINUE"}}},
        },
        "runtime_identity": {
            "status": "match",
            "action_build_id": "build-1",
            "current_build_id": "build-1",
        },
        "next_operation": {
            "operation": "resume_active_action",
            "thread_id": "thread-1",
        },
    })
    terminal_status = json.dumps({
        "thread_id": "thread-1",
        "active_action": {},
        "next_operation": {"operation": "terminal"},
    })
    bundled_runner = plugin_scripts / "ae-run"
    bundled_runner.write_text(
        "#!/bin/sh\n"
        "set -u\n"
        f"REAL_RUNNER={shlex.quote(str(real_runner))}\n"
        f"STATE={shlex.quote(str(status_count))}\n"
        "if [ \"${1:-}\" = \"dev-loop\" ] && [ \"${2:-}\" = \"--status\" ]; then\n"
        "  count=$(cat \"$STATE\" 2>/dev/null || printf '0')\n"
        "  count=$((count + 1))\n"
        "  printf '%s' \"$count\" > \"$STATE\"\n"
        "  if [ \"$count\" -eq 1 ]; then\n"
        f"    printf '%s\\n' {shlex.quote(continue_status)}\n"
        "  else\n"
        f"    printf '%s\\n' {shlex.quote(terminal_status)}\n"
        "  fi\n"
        "  exit 0\n"
        "fi\n"
        "exec \"$REAL_RUNNER\" \"$@\"\n",
        encoding="utf-8",
    )
    bundled_runner.chmod(0o755)

    host_command = (
        "from pathlib import Path; import json; "
        f"lease=Path({str(lease_path)!r}); lease.parent.mkdir(parents=True, exist_ok=True); "
        f"count=Path({str(host_count)!r}); n=int(count.read_text()) if count.exists() else 0; "
        "\nif n == 0:\n"
        f"    lease.write_text({json.dumps(json.dumps(lease.to_dict()))}, encoding='utf-8')\n"
        "else:\n"
        f"    Path({str(resumed_lease_observation)!r}).write_text(str(lease.is_file()).lower())\n"
        "count.write_text(str(n+1)); "
        f"print(json.dumps({{'type':'result','session_id':{session_id!r},'terminal_reason':'process_exit'}}))"
    )
    host_output = tmp_path / "host-stream.jsonl"

    result = subprocess.run(
        [
            str(wrapper),
            "--project-root", str(tmp_path),
            "--output", str(host_output),
            "--auto-resume", "--max-resumes", "1",
            "--", sys.executable, "-c", host_command,
        ],
        cwd=tmp_path,
        env=build_test_subprocess_env(),
        capture_output=True,
        text=True,
        check=False,
        timeout=12,
    )

    assert result.returncode == 0, result.stderr
    assert host_count.read_text(encoding="utf-8") == "2"
    assert status_count.read_text(encoding="utf-8") == "2"
    assert resumed_lease_observation.read_text(encoding="utf-8") == "true"
    assert len(host_output.read_text(encoding="utf-8").splitlines()) == 2


def test_auto_resume_rejects_symlinked_lease_before_host_launch(
    tmp_path: Path,
) -> None:
    source_wrapper = Path(__file__).parents[1] / "scripts" / "ae-host-run"
    real_runner = Path(__file__).parents[1] / "scripts" / "ae-run"
    plugin_scripts = tmp_path / "plugin" / "scripts"
    plugin_scripts.mkdir(parents=True)
    wrapper = plugin_scripts / "ae-host-run"
    wrapper.write_text(source_wrapper.read_text(encoding="utf-8"), encoding="utf-8")
    wrapper.chmod(0o755)
    bundled_runner = plugin_scripts / "ae-run"
    bundled_runner.write_text(
        "#!/bin/sh\nexec " + shlex.quote(str(real_runner)) + ' "$@"\n',
        encoding="utf-8",
    )
    bundled_runner.chmod(0o755)

    lease_target = tmp_path / "outside-lease.json"
    lease_target.write_text("{}", encoding="utf-8")
    lease_path = tmp_path / ".ae-state/host-runtime/active-lease.json"
    lease_path.parent.mkdir(parents=True)
    lease_path.symlink_to(lease_target)
    host_started = tmp_path / "host-started"
    host_command = (
        "from pathlib import Path; "
        f"Path({str(host_started)!r}).touch()"
    )

    result = subprocess.run(
        [
            str(wrapper),
            "--project-root", str(tmp_path),
            "--output", str(tmp_path / "host-stream.jsonl"),
            "--auto-resume",
            "--", sys.executable, "-c", host_command,
        ],
        cwd=tmp_path,
        env=build_test_subprocess_env(),
        capture_output=True,
        text=True,
        check=False,
        timeout=12,
    )

    assert result.returncode == 75, result.stderr
    assert not host_started.exists()
