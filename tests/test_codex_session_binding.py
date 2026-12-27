from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from auto_engineering.host import HostPlatform
from auto_engineering.host.codex_session_binding import (
    CodexAdapterSessionBindingStore,
    CodexSessionBindingError,
)
from auto_engineering.host.process_exec import main as process_exec_main
from auto_engineering.host.process_exec import resume_codex_command
from auto_engineering.host.runtime_driver import host_session_id_from_environ


def test_session_binding_returns_the_actual_codex_session_for_this_run(
    tmp_path: Path,
) -> None:
    store = CodexAdapterSessionBindingStore(tmp_path, "a" * 32)

    store.bind("codex-session-1")

    assert store.load() == "codex-session-1"


def test_repeated_start_cannot_replace_original_build(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    store = CodexAdapterSessionBindingStore(tmp_path, "3" * 32)
    identity = "auto_engineering.host.codex_session_binding.current_build_identity"
    monkeypatch.setattr(identity, lambda: "build-first")
    store.bind("same-session")
    original = store.path.read_bytes()
    store.bind("same-session")
    monkeypatch.setattr(identity, lambda: "build-second")
    with pytest.raises(CodexSessionBindingError, match="SESSION_BINDING_BUILD_MISMATCH"):
        store.bind("same-session")
    assert store.path.read_bytes() == original
    assert store.load(expected_build_id="build-first") == "same-session"


def test_legacy_record_cannot_claim_a_build_by_adding_a_field(tmp_path: Path) -> None:
    store = CodexAdapterSessionBindingStore(tmp_path, "4" * 32)
    store.bind("session")
    record = json.loads(store.path.read_text())
    record["schema_version"] = "1.0"
    store.path.write_text(json.dumps(record))
    assert store.load() == "session"
    with pytest.raises(CodexSessionBindingError, match="SESSION_BINDING_BUILD_MISMATCH"):
        store.load(expected_build_id=record["build_id"])


def test_session_binding_rejects_invalid_adapter_run_id(tmp_path: Path) -> None:
    with pytest.raises(CodexSessionBindingError, match="SESSION_BINDING_INVALID"):
        CodexAdapterSessionBindingStore(tmp_path, "not-a-random-run-id")


@pytest.mark.parametrize("session_id", ["", "\x00"])
def test_session_binding_rejects_invalid_codex_session_id(
    tmp_path: Path, session_id: str,
) -> None:
    with pytest.raises(CodexSessionBindingError, match="SESSION_BINDING_INVALID"):
        CodexAdapterSessionBindingStore(tmp_path, "a" * 32).bind(session_id)


def test_session_binding_rejects_a_different_session_for_the_same_run(
    tmp_path: Path,
) -> None:
    store = CodexAdapterSessionBindingStore(tmp_path, "b" * 32)
    store.bind("codex-session-1")

    with pytest.raises(CodexSessionBindingError, match="SESSION_BINDING_CONFLICT"):
        store.bind("codex-session-2")


def test_session_binding_rejects_a_malformed_or_stale_record(
    tmp_path: Path,
) -> None:
    store = CodexAdapterSessionBindingStore(tmp_path, "c" * 32)
    store.path.parent.mkdir(parents=True)
    store.path.write_text(
        json.dumps({
            "schema_version": "1.0",
            "project_root": str(tmp_path.resolve()),
            "adapter_run_id": "d" * 32,
            "session_id": "codex-session-1",
        }),
        encoding="utf-8",
    )

    with pytest.raises(CodexSessionBindingError, match="SESSION_BINDING_INVALID"):
        store.load()


def test_session_binding_rejects_corrupt_json(tmp_path: Path) -> None:
    store = CodexAdapterSessionBindingStore(tmp_path, "f" * 32)
    store.path.parent.mkdir(parents=True)
    store.path.write_text("not-json", encoding="utf-8")

    with pytest.raises(CodexSessionBindingError, match="SESSION_BINDING_INVALID"):
        store.load()


def test_session_binding_rejects_a_symlinked_binding_file(tmp_path: Path) -> None:
    store = CodexAdapterSessionBindingStore(tmp_path, "1" * 32)
    store.path.parent.mkdir(parents=True)
    target = tmp_path / "outside.json"
    target.write_text("{}", encoding="utf-8")
    store.path.symlink_to(target)

    with pytest.raises(CodexSessionBindingError, match="SESSION_BINDING_INVALID"):
        store.load()


def test_session_binding_reports_atomic_write_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    store = CodexAdapterSessionBindingStore(tmp_path, "2" * 32)

    def fail_link(_source: Path, _destination: Path) -> None:
        raise PermissionError("test-only write failure")

    monkeypatch.setattr("auto_engineering.host.codex_session_binding.os.link", fail_link)

    with pytest.raises(CodexSessionBindingError, match="SESSION_BINDING_WRITE_FAILED"):
        store.bind("codex-session-4")

    assert list(store.path.parent.glob(".codex-session-*")) == []


def test_session_binding_does_not_create_directories_through_symlink_escape(
    tmp_path: Path,
) -> None:
    outside = tmp_path.parent / f"{tmp_path.name}-outside"
    outside.mkdir()
    (tmp_path / ".ae-state").symlink_to(outside, target_is_directory=True)
    store = CodexAdapterSessionBindingStore(tmp_path, "d" * 32)

    with pytest.raises(CodexSessionBindingError, match="SESSION_BINDING_INVALID"):
        store.bind("codex-session-1")

    assert not (outside / "host-runtime").exists()


def test_host_session_lookup_uses_only_the_current_adapter_binding(
    tmp_path: Path,
) -> None:
    store = CodexAdapterSessionBindingStore(tmp_path, "e" * 32)
    store.bind("codex-session-2")

    assert host_session_id_from_environ(
        HostPlatform.CODEX,
        {
            "AE_HOST_ADAPTER_ACTIVE": "1",
            "AE_HOST_ADAPTER_SESSION_RUN_ID": "e" * 32,
        },
        project_root=tmp_path,
    ) == "codex-session-2"

    assert host_session_id_from_environ(
        HostPlatform.CODEX,
        {"AE_HOST_ADAPTER_ACTIVE": "1", "AE_HOST_ADAPTER_SESSION_RUN_ID": "f" * 32},
        project_root=tmp_path,
    ) is None


def test_codex_action_identity_uses_current_adapter_session_binding(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from auto_engineering.cli.host_action_identity import (
        bind_worker_execution_identity,
    )
    from auto_engineering.host.path_contract import worker_outcome_path

    run_id = "7" * 32
    CodexAdapterSessionBindingStore(tmp_path, run_id).bind("native-codex-session")
    monkeypatch.setenv("AE_HOST_PLATFORM", "codex")
    monkeypatch.setenv("AE_HOST_ADAPTER_ACTIVE", "1")
    monkeypatch.setenv("AE_HOST_ADAPTER_SESSION_RUN_ID", run_id)
    monkeypatch.delenv("CODEX_SESSION_ID", raising=False)
    action = {
        "message_id": "architect-action",
        "thread_id": "loop-thread",
        "spawn": {"invocations": [{
            "worker_id": "architect-0",
            "outcome_path": ".ae-state/host-runtime/worker-outcomes/old.json",
        }]},
    }

    bound = bind_worker_execution_identity(action, tmp_path)

    assert bound["execution_generation"] == 1
    assert bound["spawn"]["invocations"][0]["outcome_path"] == (
        worker_outcome_path("architect-action", "architect-0", 1)
    )


def test_bounded_resume_reuses_the_same_codex_session_and_original_prompt() -> None:
    command = [
        "/usr/bin/codex", "--config", "sandbox_workspace_write.network_access=true",
        "exec", "--json", "--sandbox", "workspace-write", "-C", "/tmp/project",
        "continue the active loop action",
    ]

    assert resume_codex_command(command, "codex-session-2") == [
        "/usr/bin/codex", "--config", "sandbox_workspace_write.network_access=true",
        "exec", "--sandbox", "workspace-write", "-C", "/tmp/project",
        "resume", "codex-session-2", "--json", "continue the active loop action",
    ]


def test_resume_keeps_exec_only_options_before_subcommand() -> None:
    options = ["--sandbox=workspace-write", "--add-dir", "/tmp/cache one", "--add-dir=/tmp/cache2"]
    command = ["codex", "exec", "--json", *options, "--", "--sandbox"]
    assert resume_codex_command(command, "session") == [
        "codex", "exec", *options, "resume", "session", "--json", "--", "--sandbox",
    ]


def test_bounded_resume_rejects_commands_without_codex_exec() -> None:
    with pytest.raises(ValueError, match="HOST_RESUME_COMMAND_INVALID"):
        resume_codex_command(["codex", "--version"], "codex-session-2")


def test_process_exec_resumes_with_the_bound_session_and_original_arguments(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    run_id = "9" * 32
    CodexAdapterSessionBindingStore(tmp_path, run_id).bind("codex-session-3")
    executable = tmp_path / "codex"
    args_path = tmp_path / "child-args"
    executable.write_text(
        "#!/bin/sh\nprintf '%s\\n' \"$@\" > \"$CAPTURE_ARGS\"\n",
        encoding="utf-8",
    )
    executable.chmod(0o755)
    marker_root = tmp_path / "markers"
    marker_root.mkdir()
    monkeypatch.setenv("AE_HOST_ADAPTER_RESUME", "1")
    monkeypatch.setenv("AE_HOST_ADAPTER_ACTIVE", "1")
    monkeypatch.setenv("AE_HOST_PLATFORM", "codex")
    monkeypatch.setenv("AE_HOST_ADAPTER_SESSION_RUN_ID", run_id)
    monkeypatch.setenv("AE_INVOCATION_PROJECT_ROOT", str(tmp_path))
    monkeypatch.setenv("CAPTURE_ARGS", str(args_path))
    control_socket = Path("/tmp") / f"ae-{os.getpid()}-{run_id[:6]}.sock"

    result = process_exec_main([
        str(tmp_path / "identity"), str(control_socket),
        str(marker_root), str(executable), "exec", "--json", "original prompt",
    ])

    assert result == 0
    assert args_path.read_text(encoding="utf-8").splitlines() == [
        "exec", "resume", "codex-session-3", "--json", "original prompt",
    ]
    assert not control_socket.exists()
