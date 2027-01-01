"""候选发布真跑必须在宿主启动前核验并保存实际 Build Identity。"""

from __future__ import annotations

import json
import os
import re
import shlex
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from tests.subprocess_env import build_test_subprocess_env


def _prepare_adapter(
    tmp_path: Path,
    *,
    runtime_bin_dir: str = "bin",
) -> tuple[Path, Path, Path]:
    plugin_root = tmp_path / "plugin"
    scripts = plugin_root / "scripts"
    scripts.mkdir(parents=True)
    source = Path(__file__).parents[1] / "scripts" / "ae-host-run"
    wrapper = scripts / "ae-host-run"
    shutil.copyfile(source, wrapper)
    wrapper.chmod(0o755)
    runner = scripts / "ae-run"
    runtime_python_line = (
        f"'PYTHONPATH={shlex.quote(str(Path(__file__).parents[1]))}"
        f"${{PYTHONPATH:+:$PYTHONPATH}} exec {shlex.quote(sys.executable)} \"$@\"' "
    )
    runtime_python = f".ae-state/.ae-runtime/{runtime_bin_dir}/python"
    if runtime_bin_dir == "Scripts":
        runtime_python += ".exe"
    runner.write_text(
        "#!/bin/sh\n"
        "if [ \"${1:-}\" = --run-module ] && [ \"${3:-}\" = --help ]; then\n"
        f"  mkdir -p .ae-state/.ae-runtime/{runtime_bin_dir}\n"
        f"  printf '%s\\n' '#!/bin/sh' {runtime_python_line}"
        f" > {runtime_python}\n"
        f"  chmod +x {runtime_python}\n"
        "  exit 0\n"
        "fi\n"
        "if [ \"${1:-}\" = build-info ]; then\n"
        "  printf called > build-info-called\n"
        "  mkdir -p .ae-state/.ae-runtime\n"
        "  shift\n"
        "  [ \"${1:-}\" = --expect-build-id ] || exit 2\n"
        "  expected=${2:-}\n"
        "  printf '{\"version\":\"5.8.0\",\"build_id\":\"%s\",' \"$FAKE_BUILD_ID\"\n"
        "  printf '\"source_kind\":\"packaged\",\"content_sha256\":\"%064d\"}\\n' 0\n"
        "  [ \"$expected\" = \"$FAKE_BUILD_ID\" ] || exit 2\n"
        "fi\n"
        "if [ \"${1:-}\" = --run-module ] && [ \"${2:-}\" = auto_engineering.host.process_exit ]; then\n"
        "  printf '%s\\n' \"$@\" > process-exit-args\n"
        "fi\n"
        "if [ \"${1:-}\" = --run-module ]; then\n"
        "  shift\n"
        f"  PYTHONPATH={shlex.quote(str(Path(__file__).parents[1]))}"
        f"${{PYTHONPATH:+:$PYTHONPATH}} exec {shlex.quote(sys.executable)}"
        " -m \"$@\"\n"
        "fi\n"
        "exit 0\n",
        encoding="utf-8",
    )
    runner.chmod(0o755)
    host = tmp_path / "fake-host"
    host.write_text(
        "#!/bin/sh\n"
        "test -s .ae-state/product-evidence/build-identity.json || exit 42\n"
        "test -s .ae-state/product-evidence/project-start.json || exit 43\n"
        "printf '%s' \"$AE_PRODUCT_RUN_NONCE\" > host-run-nonce\n"
        "printf '%s' \"${AE_REQUIRED_BUILD_ID:-missing}\" > host-required-build-id\n"
        "printf started > host-started\n",
        encoding="utf-8",
    )
    host.chmod(0o755)
    return wrapper, host, tmp_path


def test_host_termination_paths_use_the_identity_checked_boundary() -> None:
    source = (Path(__file__).parents[1] / "scripts" / "ae-host-run").read_text(
        encoding="utf-8"
    )
    terminate = source.split("terminate_host() {", 1)[1].split("\n}\n", 1)[0]

    assert "kill -TERM" not in terminate
    assert "kill -KILL" not in terminate
    assert "auto_engineering.host.process_control" in terminate
    assert "HOST_IDENTITY" in terminate
    assert "HOST_CONTROL_SOCKET" in terminate
    assert "--control-socket" in terminate
    assert 'if [ -z "$target_identity" ] || [ -z "${HOST_CONTROL_SOCKET:-}" ]' in terminate
    assert "return 75" in terminate


def test_short_host_does_not_depend_on_late_controller_lookup(tmp_path: Path) -> None:
    wrapper, host, project = _prepare_adapter(tmp_path)
    runner = wrapper.with_name("ae-run")
    runner.write_text(runner.read_text().replace(
        "#!/bin/sh\n",
        '#!/bin/sh\nif [ "${2:-}" = auto_engineering.host.process_identity ] '
        '&& [ -e .ae-state/product-evidence/project-start.json ]; then '
        'sleep 0.5; if [ -e host-started ]; then exit 75; fi; fi\n',
        1,
    ))
    result = subprocess.run(
        [str(wrapper), "--project-root", str(project), "--output", str(project / "out"),
         "--expect-build-id", "candidate-build", "--", str(host)],
        cwd=project, env=build_test_subprocess_env({"FAKE_BUILD_ID": "candidate-build"}),
        capture_output=True, text=True, timeout=30,
    )
    assert result.returncode == 0, result.stderr
    assert (project / ".ae-state/product-evidence/adapter-run.json").is_file()


def test_expected_build_identity_is_saved_before_host_launch(tmp_path: Path) -> None:
    wrapper, host, project = _prepare_adapter(tmp_path)
    output = project / "host-output.jsonl"

    result = subprocess.run(
        [
            str(wrapper),
            "--project-root", str(project),
            "--output", str(output),
            "--expect-build-id", "candidate-build",
            "--", str(host),
        ],
        cwd=project,
        env=build_test_subprocess_env({"FAKE_BUILD_ID": "candidate-build"}),
        capture_output=True,
        text=True,
        check=False,
    )

    identity_path = project / ".ae-state/product-evidence/build-identity.json"
    assert result.returncode == 0, result.stderr
    assert (project / "host-started").read_text(encoding="utf-8") == "started"
    assert (project / "host-required-build-id").read_text(encoding="utf-8") == "candidate-build"
    assert json.loads(identity_path.read_text(encoding="utf-8")) == {
        "version": "5.8.0",
        "build_id": "candidate-build",
        "source_kind": "packaged",
        "content_sha256": "0" * 64,
    }
    project_start = json.loads(
        (project / ".ae-state/product-evidence/project-start.json").read_text(
            encoding="utf-8"
        )
    )
    run_receipt = json.loads(
        (project / ".ae-state/product-evidence/adapter-run.json").read_text(
            encoding="utf-8"
        )
    )
    assert project_start["state_root_preexisting"] is False
    assert isinstance(project_start["captured_at_epoch"], int)
    assert project_start["schema_version"] == "2.0"
    assert len(project_start["run_nonce"]) == 32
    assert (project / "host-run-nonce").read_text() == project_start["run_nonce"]
    assert run_receipt["schema_version"] == "1.0"
    assert run_receipt["run_nonce"] == project_start["run_nonce"]
    assert run_receipt["started_at_epoch"] == project_start["captured_at_epoch"]
    assert run_receipt["finished_at_epoch"] >= run_receipt["started_at_epoch"]
    assert run_receipt["exit_code"] == 0


def test_host_stderr_capture_failure_cannot_finish_as_success(tmp_path: Path) -> None:
    wrapper, host, project = _prepare_adapter(tmp_path)
    output = project / "host-output.jsonl"
    host.write_text(
        host.read_text(encoding="utf-8")
        + "mv host-output.jsonl.stderr preserved-stderr\n"
        + "mkdir host-output.jsonl.stderr\n"
        + "printf 'host warning\\n' >&2\n",
        encoding="utf-8",
    )

    result = subprocess.run(
        [
            str(wrapper),
            "--project-root", str(project),
            "--output", str(output),
            "--expect-build-id", "candidate-build",
            "--", str(host),
        ],
        cwd=project,
        env=build_test_subprocess_env({"FAKE_BUILD_ID": "candidate-build"}),
        capture_output=True,
        text=True,
        check=False,
        timeout=20,
    )

    assert (project / "host-started").exists()
    assert result.returncode == 75
    assert "HOST_STDERR_CAPTURE_FAILED" in result.stderr
    receipt = project / ".ae-state/product-evidence/adapter-run.json"
    if receipt.exists():
        assert json.loads(receipt.read_text(encoding="utf-8"))["exit_code"] != 0


def test_windows_shell_host_adapter_uses_scripts_runtime_interpreter(
    tmp_path: Path,
) -> None:
    wrapper, host, project = _prepare_adapter(tmp_path, runtime_bin_dir="Scripts")
    fake_bin = tmp_path / "fake-bin"
    fake_bin.mkdir()
    uname = fake_bin / "uname"
    uname.write_text("#!/bin/sh\nprintf '%s\\n' MSYS_NT\n", encoding="utf-8")
    uname.chmod(0o755)
    environment = build_test_subprocess_env({"FAKE_BUILD_ID": "candidate-build"})
    environment["PATH"] = f"{fake_bin}{os.pathsep}{environment['PATH']}"

    result = subprocess.run(
        [
            str(wrapper),
            "--project-root", str(project),
            "--output", str(project / "host-output.jsonl"),
            "--expect-build-id", "candidate-build",
            "--", str(host),
        ],
        cwd=project,
        env=environment,
        capture_output=True,
        text=True,
        check=False,
    )

    assert result.returncode == 0, result.stderr
    assert (project / "host-started").read_text(encoding="utf-8") == "started"
    assert (project / ".ae-state/.ae-runtime/Scripts/python.exe").is_file()


def test_codex_child_does_not_inherit_outer_codex_session_identity(
    tmp_path: Path,
) -> None:
    wrapper, _, project = _prepare_adapter(tmp_path)
    codex = project / "codex"
    codex.write_text(
        "#!/bin/sh\n"
        "printf '%s' \"${CODEX_SESSION_ID:-}\" > child-session-id\n"
        "printf '%s' \"${CODEX_THREAD_ID:-}\" > child-thread-id\n"
        "printf '%s' \"${CODEX_PLUGIN_ROOT:-}\" > child-plugin-root\n"
        "printf '%s' \"${CODEX_SANDBOX:-}\" > child-sandbox\n"
        "printf '%s' \"${AE_HOST_PLATFORM:-}\" > child-platform\n"
        "printf '%s' \"${AE_HOST_ADAPTER_SESSION_RUN_ID:-}\" > child-session-run-id\n",
        encoding="utf-8",
    )
    codex.chmod(0o755)

    result = subprocess.run(
        [
            str(wrapper),
            "--project-root", str(project),
            "--output", str(project / "host-output.jsonl"),
            "--expect-build-id", "candidate-build",
            "--", str(codex), "exec",
        ],
        cwd=project,
        env=build_test_subprocess_env({
            "FAKE_BUILD_ID": "candidate-build",
            "CODEX_SESSION_ID": "outer-session",
            "CODEX_THREAD_ID": "outer-thread",
            "CODEX_PLUGIN_ROOT": "outer-plugin",
            "CODEX_SANDBOX": "outer-sandbox",
        }),
        capture_output=True,
        text=True,
        check=False,
    )

    assert result.returncode == 0, result.stderr
    for name in ("session-id", "thread-id", "plugin-root", "sandbox"):
        assert (project / f"child-{name}").read_text(encoding="utf-8") == ""
    assert (project / "child-platform").read_text(encoding="utf-8") == "codex"
    run_id = (project / "child-session-run-id").read_text(encoding="utf-8")
    assert re.fullmatch(r"[0-9a-f]{32}", run_id)


def test_idle_watchdog_stops_the_host_through_its_parent_control_channel(
    tmp_path: Path,
) -> None:
    wrapper, _, project = _prepare_adapter(tmp_path)
    long_host = project / "long-host"
    long_host.write_text("#!/bin/sh\nprintf started > host-started\nsleep 30\n", encoding="utf-8")
    long_host.chmod(0o755)

    result = subprocess.run(
        [
            str(wrapper),
            "--project-root",
            str(project),
            "--output",
            str(project / "host-output.jsonl"),
            "--max-idle-seconds",
            "1",
            "--",
            str(long_host),
        ],
        cwd=project,
        env=build_test_subprocess_env({"FAKE_BUILD_ID": "candidate-build"}),
        capture_output=True,
        text=True,
        check=False,
        timeout=15,
    )

    assert result.returncode == 143, result.stderr
    assert (project / "host-started").is_file()
    process_exit_args = (project / "process-exit-args").read_text(encoding="utf-8")
    assert "HOST_PROCESS_IDLE_TIMEOUT" in process_exit_args


def test_existing_project_state_blocks_fresh_release_launch(tmp_path: Path) -> None:
    wrapper, host, project = _prepare_adapter(tmp_path)
    (project / ".ae-state").mkdir()

    result = subprocess.run(
        [
            str(wrapper),
            "--project-root", str(project),
            "--output", str(project / "host-output.jsonl"),
            "--expect-build-id", "candidate-build",
            "--", str(host),
        ],
        cwd=project,
        env=build_test_subprocess_env({"FAKE_BUILD_ID": "candidate-build"}),
        capture_output=True,
        text=True,
        check=False,
    )

    assert result.returncode == 75
    assert "PROJECT_STATE_NOT_FRESH" in result.stderr
    assert not (project / "build-info-called").exists()
    assert not (project / "host-started").exists()


@pytest.mark.parametrize("first_receipt", [True, False])
def test_explicit_resume_preserves_first_run_evidence(
    tmp_path: Path, first_receipt: bool,
) -> None:
    wrapper, host, project = _prepare_adapter(tmp_path)
    env = build_test_subprocess_env({"FAKE_BUILD_ID": "candidate-build"})
    first = subprocess.run(
        [str(wrapper), "--project-root", str(project),
         "--output", str(project / "first.jsonl"),
         "--expect-build-id", "candidate-build", "--", str(host)],
        cwd=project, env=env, capture_output=True, text=True, check=False,
    )
    assert first.returncode == 0, first.stderr
    evidence = project / ".ae-state/product-evidence"
    if not first_receipt:
        (evidence / "adapter-run.json").unlink()
    originals = {
        name: (evidence / name).read_bytes()
        for name in ("build-identity.json", "project-start.json")
    }
    if first_receipt:
        originals["adapter-run.json"] = (evidence / "adapter-run.json").read_bytes()
    (project / "host-started").unlink()

    second = subprocess.run(
        [str(wrapper), "--project-root", str(project),
         "--output", str(project / "second.jsonl"),
         "--expect-build-id", "candidate-build", "--resume-existing",
         "--", str(host)],
        cwd=project, env=env, capture_output=True, text=True, check=False,
    )

    if not first_receipt:
        assert second.returncode == 75
        assert "RUN_CHAIN_INVALID" in second.stderr
        assert not (project / "host-started").exists()
        assert {name: (evidence / name).read_bytes() for name in originals} == originals
        return
    assert second.returncode == 0, second.stderr
    assert (project / "host-started").is_file()
    assert {name: (evidence / name).read_bytes() for name in originals} == originals
    assert (evidence / "adapter-run.json").exists() is first_receipt
    resume_starts = list((evidence / "resume-runs").glob("*.start.json"))
    assert len(resume_starts) == 1
    resume_start = json.loads(resume_starts[0].read_text(encoding="utf-8"))
    assert resume_start["run_nonce"] != json.loads(originals["project-start.json"])["run_nonce"]
    assert (project / "host-run-nonce").read_text() == resume_start["run_nonce"]
    resume_finish = evidence / "resume-runs" / f"{resume_start['run_nonce']}.finish.json"
    assert json.loads(resume_finish.read_text(encoding="utf-8"))["exit_code"] == 0


def test_claude_resume_does_not_reopen_interrupt_input(tmp_path: Path) -> None:
    wrapper, host, project = _prepare_adapter(tmp_path)
    claude = project / "claude"
    shutil.copyfile(host, claude)
    claude.chmod(0o755)
    env = build_test_subprocess_env({"FAKE_BUILD_ID": "candidate-build"})
    for resume in (False, True):
        if resume:
            env["AE_CLAUDE_RECOVERY_STREAM"] = "1"
            with claude.open("a", encoding="utf-8") as script:
                script.write('case " $* " in *" --input-format stream-json "*) exit 42;; esac\n')
        result = subprocess.run(
            [str(wrapper), "--project-root", str(project),
             "--output", str(project / f"run-{resume}.jsonl"),
             "--expect-build-id", "candidate-build", *(["--resume-existing"] if resume else []),
             "--", str(claude), "-p", "--output-format", "stream-json",
             "--", "/auto-engineering:dev-loop 继续"],
            cwd=project, env=env, capture_output=True, text=True, timeout=20,
        )
        assert result.returncode == 0, result.stderr


def test_explicit_resume_rejects_mismatched_or_missing_evidence(tmp_path: Path) -> None:
    wrapper, host, project = _prepare_adapter(tmp_path)
    env = build_test_subprocess_env({"FAKE_BUILD_ID": "candidate-build"})
    first = subprocess.run(
        [str(wrapper), "--project-root", str(project),
         "--output", str(project / "first.jsonl"),
         "--expect-build-id", "candidate-build", "--", str(host)],
        cwd=project, env=env, capture_output=True, text=True, check=False,
    )
    assert first.returncode == 0, first.stderr
    (project / "host-started").unlink()

    mismatch = subprocess.run(
        [str(wrapper), "--project-root", str(project),
         "--output", str(project / "mismatch.jsonl"),
         "--expect-build-id", "other-build", "--resume-existing",
         "--", str(host)],
        cwd=project, env=env, capture_output=True, text=True, check=False,
    )
    assert mismatch.returncode == 75
    assert not (project / "host-started").exists()

    evidence = project / ".ae-state/product-evidence"
    (evidence / "project-start.json").unlink()
    missing = subprocess.run(
        [str(wrapper), "--project-root", str(project),
         "--output", str(project / "missing.jsonl"),
         "--expect-build-id", "candidate-build", "--resume-existing",
         "--", str(host)],
        cwd=project, env=env, capture_output=True, text=True, check=False,
    )
    assert missing.returncode == 75
    assert not (project / "host-started").exists()


@pytest.mark.parametrize("corrupt", ["project-start.json", "adapter-run.json"])
def test_explicit_resume_rejects_corrupt_first_run_evidence(
    tmp_path: Path, corrupt: str,
) -> None:
    wrapper, host, project = _prepare_adapter(tmp_path)
    env = build_test_subprocess_env({"FAKE_BUILD_ID": "candidate-build"})
    first = subprocess.run(
        [str(wrapper), "--project-root", str(project),
         "--output", str(project / "first.jsonl"),
         "--expect-build-id", "candidate-build", "--", str(host)],
        cwd=project, env=env, capture_output=True, text=True, check=False,
    )
    assert first.returncode == 0, first.stderr
    (project / "host-started").unlink()
    evidence_path = project / ".ae-state/product-evidence" / corrupt
    evidence_path.write_text("{}\n", encoding="utf-8")

    second = subprocess.run(
        [str(wrapper), "--project-root", str(project),
         "--output", str(project / "second.jsonl"),
         "--expect-build-id", "candidate-build", "--resume-existing",
         "--", str(host)],
        cwd=project, env=env, capture_output=True, text=True, check=False,
    )

    assert second.returncode == 75
    assert "RESUME_EVIDENCE_INVALID" in second.stderr
    assert not (project / "host-started").exists()
    assert evidence_path.read_text(encoding="utf-8") == "{}\n"


def test_claude_auto_resume_rejects_nonpersistent_session_before_launch(
    tmp_path: Path,
) -> None:
    wrapper, host, project = _prepare_adapter(tmp_path)
    claude = project / "claude"
    shutil.copyfile(host, claude)
    claude.chmod(0o755)

    result = subprocess.run(
        [
            str(wrapper),
            "--project-root", str(project),
            "--output", str(project / "host-output.jsonl"),
            "--auto-resume", "--",
            str(claude), "-p", "--no-session-persistence",
        ],
        cwd=project,
        env=build_test_subprocess_env({"FAKE_BUILD_ID": "candidate-build"}),
        capture_output=True,
        text=True,
        check=False,
    )

    assert result.returncode == 2
    assert "--no-session-persistence" in result.stderr
    assert not (project / "host-started").exists()


def test_build_identity_mismatch_does_not_launch_host(tmp_path: Path) -> None:
    wrapper, host, project = _prepare_adapter(tmp_path)

    result = subprocess.run(
        [
            str(wrapper),
            "--project-root", str(project),
            "--output", str(project / "host-output.jsonl"),
            "--expect-build-id", "candidate-build",
            "--", str(host),
        ],
        cwd=project,
        env=build_test_subprocess_env({"FAKE_BUILD_ID": "different-build"}),
        capture_output=True,
        text=True,
        check=False,
    )

    assert result.returncode != 0
    assert not (project / "host-started").exists()
    assert not (project / ".ae-state/product-evidence/build-identity.json").exists()


def test_existing_build_identity_evidence_is_not_overwritten(tmp_path: Path) -> None:
    wrapper, host, project = _prepare_adapter(tmp_path)
    identity_path = project / ".ae-state/product-evidence/build-identity.json"
    identity_path.parent.mkdir(parents=True)
    identity_path.write_text('{"build_id":"older-run"}\n', encoding="utf-8")

    result = subprocess.run(
        [
            str(wrapper),
            "--project-root", str(project),
            "--output", str(project / "host-output.jsonl"),
            "--expect-build-id", "candidate-build",
            "--", str(host),
        ],
        cwd=project,
        env=build_test_subprocess_env({"FAKE_BUILD_ID": "candidate-build"}),
        capture_output=True,
        text=True,
        check=False,
    )

    assert result.returncode == 75
    assert "BUILD_IDENTITY_EVIDENCE_UNSAFE" in result.stderr
    assert not (project / "host-started").exists()
    assert identity_path.read_text(encoding="utf-8") == '{"build_id":"older-run"}\n'


def test_symlinked_preflight_directory_does_not_write_outside_project(
    tmp_path: Path,
) -> None:
    wrapper, host, project = _prepare_adapter(tmp_path)
    outside = tmp_path / "outside"
    outside.mkdir()
    state_root = project / ".ae-state"
    state_root.mkdir()
    (state_root / "product-evidence").symlink_to(outside, target_is_directory=True)

    result = subprocess.run(
        [
            str(wrapper),
            "--project-root", str(project),
            "--output", str(project / "host-output.jsonl"),
            "--expect-build-id", "candidate-build",
            "--", str(host),
        ],
        cwd=project,
        env=build_test_subprocess_env({"FAKE_BUILD_ID": "candidate-build"}),
        capture_output=True,
        text=True,
        check=False,
    )

    assert result.returncode == 75
    assert "BUILD_IDENTITY_EVIDENCE_UNSAFE" in result.stderr
    assert not (project / "host-started").exists()
    assert not (outside / "build-identity.json").exists()


@pytest.mark.parametrize("stream", ["stdout", "stderr", "attempts", "watchdog"])
@pytest.mark.parametrize("target_kind", ["file", "symlink"])
def test_host_output_refuses_existing_capture_path_without_overwriting(
    tmp_path: Path,
    stream: str,
    target_kind: str,
) -> None:
    wrapper, host, project = _prepare_adapter(tmp_path)
    output = project / "host-output.jsonl"
    if stream == "stdout":
        target = output
    elif stream == "stderr":
        target = Path(f"{output}.stderr")
    elif stream == "watchdog":
        target = Path(f"{output}.watchdog.jsonl")
    else:
        target = Path(f"{output}.attempts.json")
    outside = tmp_path / "existing-evidence.txt"
    outside.write_bytes(b"preserve prior evidence\n")
    if target_kind == "file":
        target.write_bytes(b"preserve prior evidence\n")
    else:
        target.symlink_to(outside)

    result = subprocess.run(
        [
            str(wrapper),
            "--project-root", str(project),
            "--output", str(output),
            "--", str(host),
        ],
        cwd=project,
        env=build_test_subprocess_env(),
        capture_output=True,
        text=True,
        check=False,
    )

    assert result.returncode == 75
    assert "HOST_OUTPUT_PATH_UNSAFE" in result.stderr
    assert not (project / "host-started").exists()
    assert outside.read_bytes() == b"preserve prior evidence\n"
    if target_kind == "file":
        assert target.read_bytes() == b"preserve prior evidence\n"
    else:
        assert target.is_symlink()
