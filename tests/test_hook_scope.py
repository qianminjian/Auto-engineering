"""从实际注册的入口验证普通项目不受 Loop 影响。"""
import json
import shlex
import subprocess
import sys
import tarfile
from pathlib import Path

import pytest

from scripts.build_release import build_archive

ROOT = Path(__file__).resolve().parents[1]
HOOKS = json.loads((ROOT / "hooks/hooks.json").read_text())["hooks"]


@pytest.fixture(scope="module")
def plugin(tmp_path_factory: pytest.TempPathFactory) -> Path:
    staging = tmp_path_factory.mktemp("scope")
    archive = build_archive(ROOT, staging / "release.tar.gz")
    install = staging / "plugin"
    with tarfile.open(archive) as package:
        package.extractall(install, filter="data")
    return install


@pytest.mark.parametrize("event", [*HOOKS, "Codex"])
def test_idle_hook_is_silent(tmp_path: Path, event: str, plugin: Path) -> None:
    installed = json.loads((plugin / "hooks/hooks.json").read_text())["hooks"]
    command = (
        [str(plugin / "hooks/codex-hook.sh"), "SessionStart"]
        if event == "Codex"
        else shlex.split(installed[event][0]["hooks"][0]["command"].replace(
            "${CLAUDE_PLUGIN_ROOT}", str(plugin),
        ))
    )
    result = subprocess.run(
        command, cwd=tmp_path, env={"PATH": "/usr/bin:/bin", "PLUGIN_ROOT": str(plugin)},
        input=json.dumps({"cwd": str(tmp_path), "session_id": "ordinary",
                          "tool_name": "Read", "tool_input": {"file_path": "README.md"}}),
        capture_output=True, text=True, timeout=10, check=True,
    )
    assert result.stdout == result.stderr == ""
    assert not list(tmp_path.iterdir())


def test_only_owner_guarded_until_completion_and_after_resume(tmp_path: Path, plugin: Path) -> None:
    from auto_engineering.host.host_run_lease import HostRunLease, HostRunLeaseStore

    runtime = tmp_path / ".ae-state/.ae-runtime/bin/python"
    runtime.parent.mkdir(parents=True)
    runtime.symlink_to(sys.executable)
    store = HostRunLeaseStore(tmp_path)
    command = shlex.split(HOOKS["PreToolUse"][0]["hooks"][0]["command"].replace(
        "${CLAUDE_PLUGIN_ROOT}", str(plugin),
    ))

    def read_event(session: str) -> str:
        return subprocess.run(
            command, cwd=tmp_path.parent, env={"PATH": "/usr/bin:/bin"},
            input=json.dumps({"cwd": str(tmp_path), "session_id": session,
                              "tool_name": "Bash", "tool_input": {"command": "rm -rf /"}}),
            capture_output=True, text=True, check=True, timeout=10,
        ).stdout

    assert read_event("owner") == ""
    for session in ("owner", "resumed"):
        store.save(HostRunLease(
            schema_version="1.0", thread_id="thread", action_message_id="action",
            platform="claude-code", host_session_id=session, build_id="build",
            disposition="CONTINUE", continuation_required=True, yield_allowed=False,
        ))
        assert read_event("ordinary") == ""
        assert json.loads(read_event(session))["decision"] == "block"
        snapshot = store.path.read_bytes()
        for field, value in (("platform", "codex"), ("disposition", "TERMINAL")):
            store.path.write_text(json.dumps({**json.loads(snapshot), field: value}))
            assert read_event(session) == ""
        store.path.write_bytes(snapshot)
        store.clear()
        assert read_event(session) == ""


def test_late_worker_requires_matching_owner_report(tmp_path: Path) -> None:
    from auto_engineering.host.host_run_lease import HostRunLease
    from auto_engineering.host.stop_report import HostStopReport, HostStopReportStore

    lease = HostRunLease(
        schema_version="1.0", thread_id="thread", action_message_id="action",
        platform="claude-code", host_session_id="owner", build_id="build",
        disposition="CONTINUE", continuation_required=True, yield_allowed=False,
    )
    HostStopReportStore(tmp_path).save(HostStopReport.from_lease(
        HostRunLease.from_dict(lease.to_dict()),
        event_name="SessionEnd", termination_category="interrupted",
        reason="interrupted", lease_cleared=True,
    ))
    for event, session in [
        ("PreToolUse", "owner"), ("SubagentStop", "other"), ("SubagentStop", "owner"),
    ]:
        result = subprocess.run(
            [sys.executable, "-ISB", str(ROOT / "hooks/scope.py"), "claude-code"],
            input=json.dumps({"cwd": str(tmp_path), "session_id": session,
                              "hook_event_name": event}),
            capture_output=True, text=True, check=True, timeout=10,
        )
        expected = str(tmp_path.resolve()) if (event, session) == ("SubagentStop", "owner") else ""
        assert result.stdout.strip() == expected
