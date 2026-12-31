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


@pytest.mark.parametrize("origin", ["cwd", "pythonpath", "plugin_root"])
@pytest.mark.parametrize("platform", ["codex", "claude-code"])
def test_active_hook_loads_installed_code_only(
    tmp_path: Path, plugin: Path, origin: str, platform: str,
) -> None:
    from auto_engineering.host.host_run_lease import HostRunLease, HostRunLeaseStore

    project = tmp_path / "project"
    runtime = project / ".ae-state/.ae-runtime/bin/python"
    runtime.parent.mkdir(parents=True)
    runtime.symlink_to(sys.executable)
    stale = project if origin == "cwd" else tmp_path / "old-install"
    package = stale / "auto_engineering"
    package.mkdir(parents=True)
    (package / "__init__.py").write_text("raise ImportError('stale package')")
    env = {"PATH": "/usr/bin:/bin"}
    if origin != "cwd":
        env[origin.upper()] = str(stale)
    HostRunLeaseStore(project).save(HostRunLease(
        schema_version="1.0", thread_id="thread", action_message_id="action",
        platform=platform, host_session_id="owner", build_id="build",
        disposition="CONTINUE", continuation_required=True, yield_allowed=False,
    ))
    command = (
        [str(plugin / "hooks/codex-hook.sh"), "PreToolUse"]
        if platform == "codex" else [str(plugin / "hooks/pre-tool.sh")]
    )
    for session in ("ordinary", "owner"):
        result = subprocess.run(
            command,
            cwd=project, env=env, text=True, capture_output=True, timeout=10,
            input=json.dumps({
                "hook_event_name": "PreToolUse", "cwd": str(project),
                "session_id": session, "tool_name": "Bash",
                "tool_input": {"command": "printf blocked > .ae-state/events.db"},
            }),
        )
        assert result.returncode == 0, result.stderr
        if session == "ordinary":
            assert result.stdout == result.stderr == ""
        elif platform == "claude-code":
            response = json.loads(result.stdout)
            assert response["decision"] == "block"
            assert response.get("reason_code") != "NATIVE_GUARD_INVALID"
        else:
            assert json.loads(result.stdout)["hookSpecificOutput"]["permissionDecision"] == "deny"
    assert not (package / "__pycache__").exists()


@pytest.mark.parametrize(("tool", "arguments", "reason"), [
    ("apply_patch", {"input": "*** Begin Patch\n*** Add File: ../tests/x\n+x\n*** End Patch"},
     "项目目录外"),
    ("Bash", {"command": "ae-run dev-loop --tick --result=.ae-state/host-runtime/work/a/outcomes.json"},
     "中间文件"),
])
def test_installed_codex_guard_only_blocks_the_active_session(
    tmp_path: Path, plugin: Path, tool: str, arguments: dict[str, str], reason: str,
) -> None:
    from auto_engineering.host.host_run_lease import HostRunLease, HostRunLeaseStore

    root = tmp_path / "project"
    runtime = root / ".ae-state/.ae-runtime/bin/python"
    runtime.parent.mkdir(parents=True)
    runtime.symlink_to(sys.executable)
    HostRunLeaseStore(root).save(HostRunLease(
        schema_version="1.0", thread_id="thread", action_message_id="action",
        platform="codex", host_session_id="owner", build_id="build",
        disposition="CONTINUE", continuation_required=True, yield_allowed=False,
    ))
    for session in ("ordinary", "owner"):
        result = subprocess.run(
            [str(plugin / "hooks/codex-hook.sh"), "PreToolUse"],
            cwd=root, env={"PATH": "/usr/bin:/bin"}, text=True, capture_output=True,
            check=True, timeout=10, input=json.dumps({
                "hook_event_name": "PreToolUse", "cwd": str(root),
                "session_id": session, "tool_name": tool, "tool_input": arguments,
            }),
        )
        assert result.stderr == ""
        if session == "owner":
            decision = json.loads(result.stdout)["hookSpecificOutput"]
            assert decision["permissionDecision"] == "deny"
            assert reason in decision["permissionDecisionReason"]
        else:
            assert result.stdout == ""


def test_codex_session_start_records_loaded_archive_build(tmp_path: Path, plugin: Path) -> None:
    from auto_engineering.host.codex_session_binding import CodexAdapterSessionBindingStore

    runtime = tmp_path / ".ae-state/.ae-runtime/bin/python"
    runtime.parent.mkdir(parents=True)
    runtime.symlink_to(sys.executable)
    run = "a" * 32
    result = subprocess.run(
        [str(plugin / "hooks/codex-hook.sh"), "SessionStart"], cwd=tmp_path,
        env={"PATH": "/usr/bin:/bin", "AE_HOST_ADAPTER_ACTIVE": "1",
             "AE_HOST_ADAPTER_SESSION_RUN_ID": run},
        input=json.dumps({"cwd": str(tmp_path), "session_id": "owner",
                          "hook_event_name": "SessionStart", "build_id": "untrusted"}),
        text=True, capture_output=True, check=True, timeout=10,
    )
    assert "已绑定" in result.stdout
    record = CodexAdapterSessionBindingStore(tmp_path, run)
    expected = json.loads((plugin / "build-info.json").read_text())["build_id"]
    assert json.loads(record.path.read_text())["build_id"] == expected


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
