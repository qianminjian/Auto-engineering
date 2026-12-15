"""宿主进程退出边界的回归测试。"""

from __future__ import annotations

import hashlib
import json
import os
import shlex
import signal
import subprocess
import sys
import time
from io import StringIO
from pathlib import Path

import pytest

from auto_engineering.host.action_mapper_contracts import worker_fencing_token
from auto_engineering.host.attempt_manifest import (
    attempt_manifest_path,
    read_attempt_segments,
)
from auto_engineering.host.runtime_driver import (
    HostRunLease,
    HostRunLeaseStore,
    fencing_token_for,
)
from tests.subprocess_env import build_test_subprocess_env


def _run_process_exit(main, argv: list[str], **kwargs) -> int:
    from auto_engineering.host.process_identity import process_start_identity

    project_root = Path(argv[argv.index("--project-root") + 1])
    lock_dir = project_root / ".ae-state/host-runtime/.adapter-lock"
    lock_dir.mkdir(parents=True, exist_ok=True)
    exited_host = subprocess.Popen([sys.executable, "-c", "pass"])
    exited_host.wait(timeout=5)
    (lock_dir / "owner.pid").write_text(str(os.getpid()), encoding="ascii")
    owner_identity = process_start_identity(os.getpid())
    assert owner_identity is not None
    (lock_dir / "owner.identity").write_text(owner_identity, encoding="ascii")
    (lock_dir / "host.pid").write_text(str(exited_host.pid), encoding="ascii")
    return main(argv, **kwargs)


def _save_lease(
    root: Path,
    *,
    session_id: str = "session-1",
    platform: str = "claude-code",
    disposition: str = "CONTINUE",
    continuation_required: bool = True,
    yield_allowed: bool = False,
) -> None:
    HostRunLeaseStore(root).save(HostRunLease(
        schema_version="1.0",
        thread_id="thread-1",
        action_message_id="action-1",
        platform=platform,
        host_session_id=session_id,
        build_id="build-1",
        disposition=disposition,
        continuation_required=continuation_required,
        yield_allowed=yield_allowed,
        fencing_token=fencing_token_for("action-1", session_id, 1),
    ))


def _write_result(path: Path, *, session_id: str = "session-1") -> None:
    path.write_text(json.dumps({
        "type": "result",
        "session_id": session_id,
        "is_error": True,
        "terminal_reason": "budget_exhausted",
        "stop_reason": "tool_use",
    }) + "\n", encoding="utf-8")


def test_process_exit_records_report_and_clears_continue_lease(tmp_path: Path) -> None:
    from auto_engineering.host.process_exit import main

    _save_lease(tmp_path)
    host_output = tmp_path / "host-stream.jsonl"
    _write_result(host_output)

    assert _run_process_exit(main, [
        "--project-root", str(tmp_path),
        "--host-output", str(host_output),
        "--exit-code", "1",
    ]) == 0

    assert HostRunLeaseStore(tmp_path).load() is None
    reports = list((tmp_path / ".ae-state/host-runtime/stop-reports").glob("*.json"))
    assert len(reports) == 1
    report = json.loads(reports[0].read_text(encoding="utf-8"))
    assert report["reason_code"] == "HOST_RUNTIME_PROTOCOL_ERROR"
    assert report["termination_category"] == "host_process_exited_with_continue"
    assert report["last_host_observation"]["event"] == "HostProcessExit"
    assert report["last_host_observation"]["reason"] == "budget_exhausted"


@pytest.mark.parametrize("failure_point", ["before_index_commit", "after_index_commit"])
def test_owner_proof_recovers_report_write_crash_windows(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    failure_point: str,
) -> None:
    from auto_engineering.host import stop_report_index
    from auto_engineering.host.process_exit import main
    from auto_engineering.host.stop_report import HostStopReportStore

    _save_lease(tmp_path)
    host_output = tmp_path / "host-stream.jsonl"
    _write_result(host_output)
    if failure_point == "before_index_commit":
        original_write_index = stop_report_index._write_index
        index_writes = 0

        def fail_final_index_write(index_path, index):
            nonlocal index_writes
            index_writes += 1
            if index_writes == 3:
                raise OSError("injected final Stop Report index failure")
            return original_write_index(index_path, index)

        monkeypatch.setattr(stop_report_index, "_write_index", fail_final_index_write)
        expected_error = "injected final Stop Report index failure"
    else:
        original_replace = os.replace
        report_replacements = 0

        def fail_final_report_replace(source, destination):
            nonlocal report_replacements
            if Path(destination).parent == tmp_path / ".ae-state/host-runtime/stop-reports":
                report_replacements += 1
                if report_replacements == 2:
                    raise OSError("injected final Stop Report replacement failure")
            return original_replace(source, destination)

        monkeypatch.setattr(stop_report_index.os, "replace", fail_final_report_replace)
        expected_error = "injected final Stop Report replacement failure"

    with pytest.raises(OSError, match=expected_error):
        _run_process_exit(main, [
            "--project-root", str(tmp_path),
            "--host-output", str(host_output),
            "--exit-code", "1",
        ])

    assert HostRunLeaseStore(tmp_path).load() is None
    reports = HostStopReportStore(tmp_path)
    assert reports.owner_termination_proven_for_action(
        thread_id="thread-1",
        action_message_id="action-1",
        execution_generation=1,
        current_session_id="session-1",
        expected_build_id="build-1",
        expected_owner_session_id="session-1",
        expected_platform="claude-code",
    )
    report_path = next(reports.root.glob("*.json"))
    expected_cleared = failure_point == "after_index_commit"
    assert json.loads(report_path.read_text(encoding="utf-8"))["lease_cleared"] is expected_cleared
    assert reports.latest_platform_for_action(
        thread_id="thread-1", action_message_id="action-1"
    ) == "claude-code"

    _save_lease(tmp_path)
    assert not reports.owner_termination_proven_for_action(
        thread_id="thread-1",
        action_message_id="action-1",
        execution_generation=1,
        current_session_id="session-1",
        expected_build_id="build-1",
        expected_owner_session_id="session-1",
        expected_platform="claude-code",
    )
    assert reports.latest_platform_for_action(
        thread_id="thread-1", action_message_id="action-1"
    ) is None


def test_process_exit_rejects_report_while_host_process_is_live(
    tmp_path: Path,
) -> None:
    """Coordinator 内部不能把仍活着的宿主会话报告成 HostProcessExit。"""

    from auto_engineering.host.process_exit import main

    _save_lease(tmp_path)
    host_output = tmp_path / "host-stream.jsonl"
    _write_result(host_output)
    lock_dir = tmp_path / ".ae-state/host-runtime/.adapter-lock"
    lock_dir.mkdir(parents=True)
    (lock_dir / "owner.pid").write_text(str(os.getppid()), encoding="ascii")
    (lock_dir / "host.pid").write_text(str(os.getpid()), encoding="ascii")

    assert main([
        "--project-root", str(tmp_path),
        "--host-output", str(host_output),
        "--exit-code", "75",
    ]) == 2

    assert HostRunLeaseStore(tmp_path).load() is not None
    assert not (tmp_path / ".ae-state/host-runtime/stop-reports").exists()


def test_process_exit_rejects_reused_adapter_pid(tmp_path: Path) -> None:
    """A live process at the old PID is not proof the adapter still owns the lock."""
    from auto_engineering.host.process_exit import _adapter_observed_host_exit

    lock_dir = tmp_path / ".ae-state/host-runtime/.adapter-lock"
    lock_dir.mkdir(parents=True)
    exited_host = subprocess.Popen([sys.executable, "-c", "pass"])
    exited_host.wait(timeout=5)
    adapter_pid = os.getpid()
    (lock_dir / "owner.pid").write_text(str(adapter_pid), encoding="ascii")
    (lock_dir / "owner.identity").write_text(
        f"reused:{adapter_pid}:not-the-original-process\n", encoding="ascii",
    )
    (lock_dir / "host.pid").write_text(str(exited_host.pid), encoding="ascii")

    assert not _adapter_observed_host_exit(tmp_path)


def test_auto_resume_process_exit_clears_wait_resource_lease_with_owner_proof(
    tmp_path: Path,
) -> None:
    from auto_engineering.host.process_exit import main
    from auto_engineering.host.stop_report import HostStopReportStore

    _save_lease(
        tmp_path,
        disposition="WAIT_RESOURCE",
        continuation_required=False,
        yield_allowed=True,
    )
    host_output = tmp_path / "host-stream.jsonl"
    host_output.write_text(
        json.dumps({"type": "result", "session_id": "session-1"}) + "\n",
        encoding="utf-8",
    )

    assert _run_process_exit(main, [
        "--project-root", str(tmp_path),
        "--host-output", str(host_output),
        "--exit-code", "0",
        "--preserve-lease",
    ]) == 0

    assert HostRunLeaseStore(tmp_path).load() is None
    reports = list(HostStopReportStore(tmp_path).root.glob("*.json"))
    assert len(reports) == 1
    report = json.loads(reports[0].read_text(encoding="utf-8"))
    assert report["disposition"] == "WAIT_RESOURCE"
    assert report["lease_cleared"] is True
    assert report["termination_category"] == "host_process_exited"
    assert HostStopReportStore(tmp_path).owner_termination_proven_for_action(
        thread_id="thread-1",
        action_message_id="action-1",
        execution_generation=1,
        current_session_id=None,
        expected_build_id="build-1",
        expected_owner_session_id="session-1",
        expected_platform="claude-code",
    )


def test_process_exit_classifies_provider_stream_idle_timeout(tmp_path: Path) -> None:
    """上游流空闲错误必须保留为稳定的宿主故障事实。"""

    from auto_engineering.host.process_exit import main

    _save_lease(tmp_path)
    host_output = tmp_path / "host-stream.jsonl"
    host_output.write_text(
        json.dumps({
            "type": "message",
            "is_api_error_message": True,
            "content": [{
                "type": "text",
                "text": "API Error: Stream idle timeout - no chunks received",
            }],
        }) + "\n" + json.dumps({
            "type": "result",
            "session_id": "session-1",
            "is_error": True,
            "terminal_reason": "api_error",
            "result": "API Error: Stream idle timeout - no chunks received",
        }) + "\n",
        encoding="utf-8",
    )

    assert _run_process_exit(main, [
        "--project-root", str(tmp_path),
        "--host-output", str(host_output),
        "--exit-code", "1",
    ]) == 0

    report = json.loads(next(
        (tmp_path / ".ae-state/host-runtime/stop-reports").glob("*.json")
    ).read_text(encoding="utf-8"))
    assert report["reason_code"] == "HOST_PROVIDER_STREAM_IDLE_TIMEOUT"
    assert report["last_host_observation"]["reason"] == (
        "HOST_PROVIDER_STREAM_IDLE_TIMEOUT"
    )


def test_process_exit_classifies_codex_usage_limit_without_worker_completion(
    tmp_path: Path,
) -> None:
    """原生 turn.failed 的额度错误应被标记为资源问题。"""

    from auto_engineering.host.process_exit import main

    _save_lease(tmp_path, platform="codex")
    host_output = tmp_path / "codex.jsonl"
    host_output.write_text("\n".join(json.dumps(item) for item in (
        {"type": "error", "message": "You've hit your usage limit. Try again later."},
        {"type": "turn.failed"},
    )) + "\n", encoding="utf-8")

    assert _run_process_exit(main, [
        "--project-root", str(tmp_path),
        "--host-output", str(host_output),
        "--exit-code", "1",
    ]) == 0

    report = json.loads(next(
        (tmp_path / ".ae-state/host-runtime/stop-reports").glob("*.json")
    ).read_text(encoding="utf-8"))
    assert report["reason_code"] == "HOST_PROVIDER_USAGE_LIMIT"
    assert report["last_host_observation"]["reason"] == "HOST_PROVIDER_USAGE_LIMIT"


def test_codex_usage_text_without_failed_turn_is_not_a_terminal_reason(
    tmp_path: Path,
) -> None:
    """普通文本提及额度时不能伪造宿主终止原因。"""

    from auto_engineering.host.process_exit import _stream_termination_reason

    host_output = tmp_path / "codex.jsonl"
    host_output.write_text(json.dumps({
        "type": "item.completed",
        "item": {"type": "agent_message", "text": "You've hit your usage limit"},
    }) + "\n", encoding="utf-8")
    assert _stream_termination_reason(host_output) is None


def test_codex_usage_error_must_immediately_precede_failed_turn(
    tmp_path: Path,
) -> None:
    """历史额度消息不能覆盖本轮其他失败。"""

    from auto_engineering.host.process_exit import _stream_termination_reason

    host_output = tmp_path / "codex.jsonl"
    host_output.write_text("\n".join(json.dumps(item) for item in (
        {"type": "error", "message": "You've hit your usage limit"},
        {"type": "item.completed"},
        {"type": "turn.failed"},
    )) + "\n", encoding="utf-8")
    assert _stream_termination_reason(host_output) is None


def test_process_exit_classifies_provider_stream_idle_timeout_from_stderr(
    tmp_path: Path,
) -> None:
    """stderr 不能绕过与 stdout 相同的上游错误归一化。"""

    from auto_engineering.host.process_exit import main

    _save_lease(tmp_path)
    host_output = tmp_path / "host-stream.jsonl"
    host_output.write_text("", encoding="utf-8")
    host_stderr = tmp_path / "host-stream.jsonl.stderr"
    host_stderr.write_text(
        "API Error: Stream idle timeout - no chunks received\n",
        encoding="utf-8",
    )

    assert _run_process_exit(main, [
        "--project-root", str(tmp_path),
        "--host-output", str(host_output),
        "--host-stderr", str(host_stderr),
        "--exit-code", "1",
        "--reason-code", "HOST_PROCESS_IDLE_TIMEOUT",
    ]) == 0

    report = json.loads(next(
        (tmp_path / ".ae-state/host-runtime/stop-reports").glob("*.json")
    ).read_text(encoding="utf-8"))
    assert report["reason_code"] == "HOST_PROVIDER_STREAM_IDLE_TIMEOUT"


def test_process_exit_uses_bounded_fallback_when_host_output_is_not_json(
    tmp_path: Path,
) -> None:
    from auto_engineering.host.process_exit import main

    _save_lease(tmp_path)
    host_output = tmp_path / "host-stream.jsonl"
    host_output.write_text("host terminated before emitting a result\n", encoding="utf-8")

    assert _run_process_exit(main, [
        "--project-root", str(tmp_path),
        "--host-output", str(host_output),
        "--exit-code", "137",
    ]) == 0

    assert HostRunLeaseStore(tmp_path).load() is None
    report = json.loads(next(
        (tmp_path / ".ae-state/host-runtime/stop-reports").glob("*.json")
    ).read_text(encoding="utf-8"))
    assert report["last_host_observation"]["reason"] == "process_exit"


def test_process_exit_extracts_nested_time_limit_reason_and_resume_operation(
    tmp_path: Path,
) -> None:
    from auto_engineering.host.process_exit import main

    _save_lease(tmp_path)
    host_output = tmp_path / "host-stream.jsonl"
    host_output.write_text(
        "\n".join([
            json.dumps({
                "type": "item.completed",
                "item": {
                    "type": "agent_message",
                    "text": json.dumps({
                        "status": "failed",
                        "error_code": "TIME_LIMIT_EXCEEDED",
                    }),
                },
            }),
            json.dumps({"type": "turn.completed", "usage": {"output_tokens": 1}}),
        ]) + "\n",
        encoding="utf-8",
    )

    output = StringIO()
    assert _run_process_exit(main, [
        "--project-root", str(tmp_path),
        "--host-output", str(host_output),
        "--exit-code", "1",
    ], stdout=output) == 0

    response = json.loads(output.getvalue())
    assert response["next_operation"] == {
        "operation": "resume_active_action",
        "thread_id": "thread-1",
        "argv": ["dev-loop", "--resume", "thread-1"],
    }
    report_path = tmp_path / response["stop_report_path"]
    report = json.loads(report_path.read_text(encoding="utf-8"))
    assert report["last_host_observation"]["reason"] == "TIME_LIMIT_EXCEEDED"


def test_process_exit_rejects_result_session_mismatch_without_clearing_lease(
    tmp_path: Path,
) -> None:
    from auto_engineering.host.process_exit import main

    _save_lease(tmp_path, session_id="session-owner")
    host_output = tmp_path / "host-stream.jsonl"
    _write_result(host_output, session_id="session-other")

    assert _run_process_exit(main, [
        "--project-root", str(tmp_path),
        "--host-output", str(host_output),
        "--exit-code", "1",
    ]) == 2

    assert HostRunLeaseStore(tmp_path).load() is not None
    assert not (tmp_path / ".ae-state/host-runtime/stop-reports").exists()


def test_host_run_wrapper_preserves_exit_code_and_records_boundary(tmp_path: Path) -> None:
    _save_lease(tmp_path)
    host_output = tmp_path / "host-stream.jsonl"
    wrapper = Path(__file__).parents[1] / "scripts" / "ae-host-run"
    payload = json.dumps({
        "type": "result",
        "session_id": "session-1",
        "is_error": True,
        "terminal_reason": "budget_exhausted",
    })

    result = subprocess.run(
        [
            str(wrapper),
            "--project-root", str(tmp_path),
            "--output", str(host_output),
            "--", sys.executable, "-c", f"print({payload!r})",
        ],
        cwd=tmp_path,
        env=build_test_subprocess_env({"AE_HOST_PLATFORM": ""}),
        capture_output=True,
        text=True,
        check=False,
    )

    assert result.returncode == 0
    assert json.loads(host_output.read_text(encoding="utf-8"))["terminal_reason"] == (
        "budget_exhausted"
    )
    assert HostRunLeaseStore(tmp_path).load() is None
    assert list((tmp_path / ".ae-state/host-runtime/stop-reports").glob("*.json"))


def test_host_signal_exit_emits_a_stable_diagnostic(tmp_path: Path) -> None:
    """宿主子进程被信号终止时，适配器应把信号原因告诉调用者。"""

    _save_lease(tmp_path)
    wrapper = Path(__file__).parents[1] / "scripts" / "ae-host-run"
    result = subprocess.run(
        [
            str(wrapper),
            "--project-root", str(tmp_path),
            "--output", str(tmp_path / "host-stream.jsonl"),
            "--", sys.executable, "-c",
            "import os, signal; os.kill(os.getpid(), signal.SIGTERM)",
        ],
        cwd=tmp_path,
        env=build_test_subprocess_env({"AE_HOST_PLATFORM": ""}),
        capture_output=True,
        text=True,
        check=False,
        timeout=10,
    )

    assert result.returncode == 143
    assert "HOST_CHILD_SIGNAL_EXIT: SIGTERM" in result.stderr


def test_claude_wrapper_records_attempt_before_launch_and_binds_output(
    tmp_path: Path,
) -> None:
    host_output = tmp_path / "host-stream.jsonl"
    fake_claude = tmp_path / "claude"
    fake_claude.write_text(
        f"#!{sys.executable}\n"
        "import json, sys\n"
        "from pathlib import Path\n"
        "manifest = json.loads(Path(sys.argv[-1] + '.attempts.json').read_text())\n"
        "assert manifest['attempts'] == "
        "[{'index': 0, 'state': 'started', 'start': 0}]\n"
        "print(json.dumps({'type': 'result', 'total_cost_usd': 0.5, "
        "'usage': {'input_tokens': 1, 'cache_read_input_tokens': 0, "
        "'cache_creation_input_tokens': 0, 'output_tokens': 1}}))\n",
        encoding="utf-8",
    )
    fake_claude.chmod(0o755)
    wrapper = Path(__file__).parents[1] / "scripts" / "ae-host-run"

    result = subprocess.run(
        [
            str(wrapper), "--project-root", str(tmp_path),
            "--output", str(host_output), "--", str(fake_claude), str(host_output),
        ],
        cwd=tmp_path,
        env=build_test_subprocess_env(),
        capture_output=True,
        text=True,
        check=False,
        timeout=20,
    )

    assert result.returncode == 0, result.stderr
    segments = read_attempt_segments(host_output, attempt_manifest_path(host_output))
    assert len(segments) == 1
    assert json.loads(segments[0])["total_cost_usd"] == 0.5


def test_host_run_wrapper_resolves_relative_output_before_changing_project_root(
    tmp_path: Path,
) -> None:
    project = tmp_path / "project"
    project.mkdir()
    wrapper = Path(__file__).parents[1] / "scripts" / "ae-host-run"

    result = subprocess.run(
        [
            str(wrapper),
            "--project-root", "project",
            "--output", "host-stream.jsonl",
            "--", sys.executable, "-c", "print('ready')",
        ],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        check=False,
    )

    assert result.returncode == 0
    assert (tmp_path / "host-stream.jsonl").read_text(encoding="utf-8") == "ready\n"


def test_host_run_wrapper_exports_fixed_invocation_root(tmp_path: Path) -> None:
    wrapper = Path(__file__).parents[1] / "scripts" / "ae-host-run"
    host_output = tmp_path / "host-stream.jsonl"
    command = (
        "import json, os; print(json.dumps({\"root\": "
        "os.environ.get(\"AE_INVOCATION_PROJECT_ROOT\")}, ensure_ascii=False))"
    )

    result = subprocess.run(
        [
            str(wrapper),
            "--project-root", str(tmp_path),
            "--output", str(host_output),
            "--", sys.executable, "-c", command,
        ],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        check=False,
    )

    assert result.returncode == 0
    assert json.loads(host_output.read_text(encoding="utf-8"))["root"] == str(tmp_path)


def test_host_run_wrapper_closes_inherited_stdin_for_noninteractive_host(
    tmp_path: Path,
) -> None:
    """非交互宿主不能因外层打开 stdin 管道而等待附加 Prompt。"""

    wrapper = Path(__file__).parents[1] / "scripts" / "ae-host-run"
    host_output = tmp_path / "host-stream.jsonl"
    command = (
        "import json, sys; "
        "print(json.dumps({'stdin': sys.stdin.read()}, ensure_ascii=False))"
    )

    result = subprocess.run(
        [
            str(wrapper),
            "--project-root", str(tmp_path),
            "--output", str(host_output),
            "--", sys.executable, "-c", command,
        ],
        cwd=tmp_path,
        input="inherited-by-parent\n",
        capture_output=True,
        text=True,
        check=False,
    )

    assert result.returncode == 0, result.stderr
    assert json.loads(host_output.read_text(encoding="utf-8"))["stdin"] == ""


def test_host_run_wrapper_binds_claude_command_over_inherited_codex_signal(
    tmp_path: Path,
) -> None:
    """外层 Codex 环境不能覆盖边界内真实 Claude 命令的身份。"""

    _save_lease(tmp_path)
    wrapper = Path(__file__).parents[1] / "scripts" / "ae-host-run"
    host_output = tmp_path / "host-stream.jsonl"
    observed_platform = tmp_path / "observed-platform.txt"
    observed_action_view = tmp_path / "observed-action-view.txt"
    observed_background_tasks = tmp_path / "observed-background-tasks.txt"
    claude_command = tmp_path / "claude"
    claude_command.write_text(
        "#!/bin/sh\n"
        f"printf '%s\\n' \"$AE_HOST_PLATFORM\" > {shlex.quote(str(observed_platform))}\n"
        f"printf '%s\\n' \"$AE_HOST_ACTION_VIEW\" > {shlex.quote(str(observed_action_view))}\n"
        f"printf '%s\\n' \"$CLAUDE_CODE_DISABLE_BACKGROUND_TASKS\" > {shlex.quote(str(observed_background_tasks))}\n"
        "printf '%s\\n' '{\"type\":\"result\",\"session_id\":\"session-1\","
        "\"is_error\":true,\"terminal_reason\":\"budget_exhausted\"}'\n",
        encoding="utf-8",
    )
    claude_command.chmod(0o755)

    result = subprocess.run(
        [
            str(wrapper),
            "--project-root", str(tmp_path),
            "--output", str(host_output),
            "--", str(claude_command), "-p",
        ],
        cwd=tmp_path,
        env=build_test_subprocess_env({
            "CODEX_THREAD_ID": "outer-codex",
            "CODEX_SESSION_ID": "outer-codex-session",
            "AE_HOST_ACTION_VIEW": "",
            "CLAUDE_CODE_DISABLE_BACKGROUND_TASKS": "0",
        }),
        capture_output=True,
        text=True,
        check=False,
    )

    assert result.returncode == 0, result.stderr
    assert observed_platform.read_text(encoding="utf-8").strip() == "claude-code"
    assert observed_action_view.read_text(encoding="utf-8").strip() == "compact"
    assert observed_background_tasks.read_text(encoding="utf-8").strip() == "1"
    assert HostRunLeaseStore(tmp_path).load() is None


def test_host_run_wrapper_provisions_claude_session_for_standalone_cli(
    tmp_path: Path,
) -> None:
    """独立 claude CLI 没有内部 session 环境变量时，边界适配器必须补齐。"""

    wrapper = Path(__file__).parents[1] / "scripts" / "ae-host-run"
    host_output = tmp_path / "host-stream.jsonl"
    observed_session = tmp_path / "observed-session.txt"
    observed_arguments = tmp_path / "observed-arguments.txt"
    claude_command = tmp_path / "claude"
    claude_command.write_text(
        "#!/bin/sh\n"
        f"printf '%s\\n' \"$CLAUDE_CODE_SESSION_ID\" > {shlex.quote(str(observed_session))}\n"
        f"printf '%s\\n' \"$@\" > {shlex.quote(str(observed_arguments))}\n"
        "printf '%s\\n' '{\"type\":\"result\",\"session_id\":\"placeholder\","
        "\"is_error\":true,\"terminal_reason\":\"budget_exhausted\"}'\n",
        encoding="utf-8",
    )
    claude_command.chmod(0o755)

    result = subprocess.run(
        [
            str(wrapper),
            "--project-root", str(tmp_path),
            "--output", str(host_output),
            "--", str(claude_command), "-p",
        ],
        cwd=tmp_path,
        env=build_test_subprocess_env({
            "AE_HOST_PLATFORM": "",
            "CODEX_THREAD_ID": "outer-codex",
            "CODEX_SESSION_ID": "outer-codex-session",
            "CLAUDE_CODE_SESSION_ID": "",
            "CLAUDE_SESSION_ID": "",
        }),
        capture_output=True,
        text=True,
        check=False,
    )

    assert result.returncode == 0, result.stderr
    session_id = observed_session.read_text(encoding="utf-8").strip()
    assert session_id.startswith("ae-host-") or len(session_id) >= 16
    assert observed_arguments.read_text(encoding="utf-8").splitlines()[:2] == [
        "--session-id",
        session_id,
    ]


def test_host_run_wrapper_reuses_legacy_claude_session_environment(
    tmp_path: Path,
) -> None:
    wrapper = Path(__file__).parents[1] / "scripts" / "ae-host-run"
    observed_arguments = tmp_path / "observed-arguments.txt"
    claude_command = tmp_path / "claude"
    claude_command.write_text(
        "#!/bin/sh\n"
        f"printf '%s\\n' \"$@\" > {shlex.quote(str(observed_arguments))}\n"
        "printf '%s\\n' '{\"type\":\"result\",\"session_id\":\"placeholder\","
        "\"is_error\":true,\"terminal_reason\":\"budget_exhausted\"}'\n",
        encoding="utf-8",
    )
    claude_command.chmod(0o755)
    session_id = "2d7bc621-67cf-4f27-9d02-46dc50101012"

    result = subprocess.run(
        [
            str(wrapper), "--project-root", str(tmp_path),
            "--output", str(tmp_path / "host-stream.jsonl"),
            "--", str(claude_command), "-p",
        ],
        cwd=tmp_path,
        env=build_test_subprocess_env({
            "AE_HOST_PLATFORM": "",
            "CLAUDE_CODE_SESSION_ID": "",
            "CLAUDE_SESSION_ID": session_id,
        }),
        capture_output=True,
        text=True,
        check=False,
    )

    assert result.returncode == 0, result.stderr
    assert observed_arguments.read_text(encoding="utf-8").splitlines()[:2] == [
        "--session-id",
        session_id,
    ]


def test_host_run_wrapper_rejects_explicit_platform_command_conflict(
    tmp_path: Path,
) -> None:
    wrapper = Path(__file__).parents[1] / "scripts" / "ae-host-run"
    claude_command = tmp_path / "claude"
    claude_command.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    claude_command.chmod(0o755)

    result = subprocess.run(
        [
            str(wrapper),
            "--project-root", str(tmp_path),
            "--output", str(tmp_path / "host-stream.jsonl"),
            "--", str(claude_command),
        ],
        cwd=tmp_path,
        env=build_test_subprocess_env({"AE_HOST_PLATFORM": "codex"}),
        capture_output=True,
        text=True,
        check=False,
    )

    assert result.returncode == 2
    assert "HOST_COMMAND_PLATFORM_MISMATCH" in result.stderr


def test_host_run_wrapper_marks_auto_resume_for_session_end_hook(
    tmp_path: Path,
) -> None:
    wrapper = Path(__file__).parents[1] / "scripts" / "ae-host-run"
    host_output = tmp_path / "host-stream.jsonl"
    command = (
        "import json, os; print(json.dumps({\"auto_resume\": "
        "os.environ.get(\"AE_HOST_ADAPTER_AUTO_RESUME\")}, ensure_ascii=False))"
    )

    result = subprocess.run(
        [
            str(wrapper),
            "--project-root", str(tmp_path),
            "--output", str(host_output),
            "--auto-resume", "--max-resumes", "1",
            "--", sys.executable, "-c", command,
        ],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        check=False,
    )

    assert result.returncode == 75
    assert json.loads(host_output.read_text(encoding="utf-8"))["auto_resume"] == "1"


def test_host_run_wrapper_rejects_disabled_slash_commands_with_loop_entry(
    tmp_path: Path,
) -> None:
    wrapper = Path(__file__).parents[1] / "scripts" / "ae-host-run"
    result = subprocess.run(
        [
            str(wrapper),
            "--project-root", str(tmp_path),
            "--output", str(tmp_path / "host-stream.jsonl"),
            "--", "claude", "-p", "--disable-slash-commands",
            "/auto-engineering:dev-loop \"不可执行\"",
        ],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        check=False,
    )

    assert result.returncode == 2
    assert "HOST_COMMAND_CONTRACT_INVALID" in result.stderr
    assert not (tmp_path / "host-stream.jsonl.adapter-active").exists()


def test_host_run_wrapper_rejects_nested_adapter_boundary(tmp_path: Path) -> None:
    wrapper = Path(__file__).parents[1] / "scripts" / "ae-host-run"
    result = subprocess.run(
        [
            str(wrapper),
            "--project-root", str(tmp_path),
            "--output", str(tmp_path / "host-stream.jsonl"),
            "--", sys.executable, "-c", "print('unreachable')",
        ],
        cwd=tmp_path,
        env=build_test_subprocess_env({"AE_HOST_ADAPTER_ACTIVE": "1"}),
        capture_output=True,
        text=True,
        check=False,
    )

    assert result.returncode == 75
    assert "禁止嵌套调用" in result.stderr


def test_host_run_wrapper_does_not_reclaim_lock_while_orphaned_host_is_live(
    tmp_path: Path,
) -> None:
    from auto_engineering.host.process_identity import process_start_identity

    wrapper = Path(__file__).parents[1] / "scripts" / "ae-host-run"
    lock_dir = tmp_path / ".ae-state/host-runtime/.adapter-lock"
    lock_dir.mkdir(parents=True)
    exited_owner = subprocess.Popen([sys.executable, "-c", "pass"])
    exited_owner.wait(timeout=5)
    (lock_dir / "owner.pid").write_text(str(exited_owner.pid), encoding="ascii")
    host_pid = os.getpid()
    host_identity = process_start_identity(host_pid)
    if host_identity is None:
        pytest.skip("当前平台无法读取进程启动身份")
    (lock_dir / "host.pid").write_text(str(host_pid), encoding="ascii")
    (lock_dir / "host.identity").write_text(host_identity, encoding="ascii")
    marker = tmp_path / "host-command-started"
    command = (
        "from pathlib import Path; "
        f"Path({str(marker)!r}).write_text('started', encoding='utf-8')"
    )

    result = subprocess.run(
        [
            str(wrapper),
            "--project-root", str(tmp_path),
            "--output", str(tmp_path / "host-stream.jsonl"),
            "--", sys.executable, "-c", command,
        ],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        check=False,
    )

    assert result.returncode == 75
    assert "仍在运行" in result.stderr
    assert not marker.exists()
    assert (lock_dir / "owner.pid").read_text(encoding="ascii") == str(exited_owner.pid)
    assert (lock_dir / "host.pid").read_text(encoding="ascii") == str(host_pid)


def test_host_run_wrapper_reclaims_lock_only_after_both_processes_exit(
    tmp_path: Path,
) -> None:
    wrapper = Path(__file__).parents[1] / "scripts" / "ae-host-run"
    lock_dir = tmp_path / ".ae-state/host-runtime/.adapter-lock"
    lock_dir.mkdir(parents=True)
    exited_owner = subprocess.Popen([sys.executable, "-c", "pass"])
    exited_owner.wait(timeout=5)
    exited_host = subprocess.Popen([sys.executable, "-c", "pass"])
    exited_host.wait(timeout=5)
    (lock_dir / "owner.pid").write_text(str(exited_owner.pid), encoding="ascii")
    (lock_dir / "host.pid").write_text(str(exited_host.pid), encoding="ascii")
    marker = tmp_path / "host-command-started"
    command = (
        "from pathlib import Path; "
        f"Path({str(marker)!r}).write_text('started', encoding='utf-8')"
    )

    subprocess.run(
        [
            str(wrapper),
            "--project-root", str(tmp_path),
            "--output", str(tmp_path / "host-stream.jsonl"),
            "--", sys.executable, "-c", command,
        ],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        check=False,
    )

    assert marker.read_text(encoding="utf-8") == "started"
    assert not lock_dir.exists()


@pytest.mark.parametrize("reused_process", ["owner", "host"])
def test_host_run_wrapper_reclaims_lock_when_recorded_pid_was_reused(
    tmp_path: Path, reused_process: str,
) -> None:
    from auto_engineering.host.process_identity import process_start_identity

    wrapper = Path(__file__).parents[1] / "scripts" / "ae-host-run"
    lock_dir = tmp_path / ".ae-state/host-runtime/.adapter-lock"
    lock_dir.mkdir(parents=True)
    reused_pid = os.getpid()
    actual_identity = process_start_identity(reused_pid)
    if actual_identity is None:
        pytest.skip("当前平台无法读取进程启动身份")
    reused_prefix = actual_identity.rsplit(":", 1)[0]
    exited_host = subprocess.Popen([sys.executable, "-c", "pass"])
    host_identity = process_start_identity(exited_host.pid)
    exited_host.wait(timeout=5)
    if host_identity is None:
        pytest.skip("当前平台无法读取进程启动身份")
    exited_owner = subprocess.Popen([sys.executable, "-c", "pass"])
    owner_pid = exited_owner.pid
    exited_owner.wait(timeout=5)
    if reused_process == "owner":
        (lock_dir / "owner.pid").write_text(str(reused_pid), encoding="ascii")
        (lock_dir / "owner.identity").write_text(
            f"{reused_prefix}:0\n", encoding="ascii",
        )
        (lock_dir / "host.pid").write_text(str(exited_host.pid), encoding="ascii")
        (lock_dir / "host.identity").write_text(host_identity, encoding="ascii")
    else:
        (lock_dir / "owner.pid").write_text(str(owner_pid), encoding="ascii")
        (lock_dir / "host.pid").write_text(str(reused_pid), encoding="ascii")
        (lock_dir / "host.identity").write_text(
            f"{reused_prefix}:0\n", encoding="ascii",
        )
    marker = tmp_path / "host-command-started"
    command = (
        "from pathlib import Path; "
        f"Path({str(marker)!r}).write_text('started', encoding='utf-8')"
    )

    result = subprocess.run(
        [
            str(wrapper),
            "--project-root", str(tmp_path),
            "--output", str(tmp_path / "host-stream.jsonl"),
            "--", sys.executable, "-c", command,
        ],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        check=False,
    )

    assert result.returncode == 0, result.stderr
    assert marker.read_text(encoding="utf-8") == "started"
    assert not lock_dir.exists()


@pytest.mark.parametrize("host_pid_value", [None, "not-a-pid"], ids=["missing", "invalid"])
def test_host_run_wrapper_preserves_lock_when_host_identity_is_unknown(
    tmp_path: Path, host_pid_value: str | None,
) -> None:
    wrapper = Path(__file__).parents[1] / "scripts" / "ae-host-run"
    lock_dir = tmp_path / ".ae-state/host-runtime/.adapter-lock"
    lock_dir.mkdir(parents=True)
    exited_owner = subprocess.Popen([sys.executable, "-c", "pass"])
    exited_owner.wait(timeout=5)
    owner_bytes = f"{exited_owner.pid}\n"
    (lock_dir / "owner.pid").write_text(owner_bytes, encoding="ascii")
    if host_pid_value is not None:
        (lock_dir / "host.pid").write_text(host_pid_value, encoding="ascii")

    result = subprocess.run(
        [
            str(wrapper),
            "--project-root", str(tmp_path),
            "--output", str(tmp_path / "host-stream.jsonl"),
            "--", sys.executable, "-c", "print('unreachable')",
        ],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        check=False,
    )

    assert result.returncode == 75
    assert "HOST_ADAPTER_OWNER_UNCERTAIN" in result.stderr
    assert (lock_dir / "owner.pid").read_text(encoding="ascii") == owner_bytes
    if host_pid_value is None:
        assert not (lock_dir / "host.pid").exists()
    else:
        assert (lock_dir / "host.pid").read_text(encoding="ascii") == host_pid_value


def test_host_run_wrapper_preserves_lock_when_live_owner_identity_is_missing(
    tmp_path: Path,
) -> None:
    wrapper = Path(__file__).parents[1] / "scripts" / "ae-host-run"
    lock_dir = tmp_path / ".ae-state/host-runtime/.adapter-lock"
    lock_dir.mkdir(parents=True)
    exited_host = subprocess.Popen([sys.executable, "-c", "pass"])
    exited_host.wait(timeout=5)
    owner_bytes = f"{os.getpid()}\n"
    host_bytes = f"{exited_host.pid}\n"
    (lock_dir / "owner.pid").write_text(owner_bytes, encoding="ascii")
    (lock_dir / "host.pid").write_text(host_bytes, encoding="ascii")

    result = subprocess.run(
        [
            str(wrapper),
            "--project-root", str(tmp_path),
            "--output", str(tmp_path / "host-stream.jsonl"),
            "--", sys.executable, "-c", "print('unreachable')",
        ],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        check=False,
    )

    assert result.returncode == 75
    assert "HOST_ADAPTER_OWNER_UNCERTAIN" in result.stderr
    assert (lock_dir / "owner.pid").read_text(encoding="ascii") == owner_bytes
    assert (lock_dir / "host.pid").read_text(encoding="ascii") == host_bytes


def test_host_run_wrapper_preserves_lock_when_live_identity_is_from_another_platform(
    tmp_path: Path,
) -> None:
    wrapper = Path(__file__).parents[1] / "scripts" / "ae-host-run"
    lock_dir = tmp_path / ".ae-state/host-runtime/.adapter-lock"
    lock_dir.mkdir(parents=True)
    exited_host = subprocess.Popen([sys.executable, "-c", "pass"])
    exited_host_pid = exited_host.pid
    exited_host.wait(timeout=5)
    owner_pid = os.getpid()
    (lock_dir / "owner.pid").write_text(str(owner_pid), encoding="ascii")
    (lock_dir / "owner.identity").write_text(
        f"windows:{owner_pid}:123456789\n", encoding="ascii",
    )
    (lock_dir / "host.pid").write_text(str(exited_host_pid), encoding="ascii")

    result = subprocess.run(
        [
            str(wrapper),
            "--project-root", str(tmp_path),
            "--output", str(tmp_path / "host-stream.jsonl"),
            "--", sys.executable, "-c", "print('unreachable')",
        ],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        check=False,
    )

    assert result.returncode == 75
    assert "HOST_ADAPTER_OWNER_UNCERTAIN" in result.stderr
    assert lock_dir.exists()


@pytest.mark.parametrize("recorded_process", ["owner", "host"])
def test_host_run_wrapper_preserves_lock_when_live_process_identity_is_malformed(
    tmp_path: Path, recorded_process: str,
) -> None:
    wrapper = Path(__file__).parents[1] / "scripts" / "ae-host-run"
    lock_dir = tmp_path / ".ae-state/host-runtime/.adapter-lock"
    lock_dir.mkdir(parents=True)
    exited = subprocess.Popen([sys.executable, "-c", "pass"])
    exited_pid = exited.pid
    exited.wait(timeout=5)
    live_pid = os.getpid()
    if recorded_process == "owner":
        (lock_dir / "owner.pid").write_text(str(live_pid), encoding="ascii")
        (lock_dir / "owner.identity").write_text("not-a-process-identity\n", encoding="ascii")
        (lock_dir / "host.pid").write_text(str(exited_pid), encoding="ascii")
    else:
        (lock_dir / "owner.pid").write_text(str(exited_pid), encoding="ascii")
        (lock_dir / "host.pid").write_text(str(live_pid), encoding="ascii")
        (lock_dir / "host.identity").write_text("not-a-process-identity\n", encoding="ascii")

    result = subprocess.run(
        [
            str(wrapper),
            "--project-root", str(tmp_path),
            "--output", str(tmp_path / "host-stream.jsonl"),
            "--", sys.executable, "-c", "print('unreachable')",
        ],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        check=False,
    )

    assert result.returncode == 75
    assert "HOST_ADAPTER_OWNER_UNCERTAIN" in result.stderr
    assert lock_dir.exists()


def test_host_run_wrapper_rejects_nested_adapter_with_filtered_environment(
    tmp_path: Path,
) -> None:
    _save_lease(tmp_path)
    wrapper = Path(__file__).parents[1] / "scripts" / "ae-host-run"
    output = tmp_path / "host-stream.jsonl"
    nested_command = (
        "import os, subprocess; "
        f"subprocess.run(['env', '-u', 'AE_HOST_ADAPTER_ACTIVE', {str(wrapper)!r}, "
        f"'--project-root', {str(tmp_path)!r}, '--output', {str(output)!r}, "
        f"'--', {sys.executable!r}, '-c', \"print('unreachable')\"], check=False)"
    )

    result = subprocess.run(
        [
            str(wrapper),
            "--project-root", str(tmp_path),
            "--output", str(output),
            "--", sys.executable, "-c", nested_command,
        ],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        check=False,
        timeout=8,
    )

    assert result.returncode == 0
    assert "同一输出路径已有宿主边界适配器运行" in result.stderr
    assert not output.with_name(output.name + ".adapter-active").exists()
    assert HostRunLeaseStore(tmp_path).load() is None


def test_host_run_wrapper_rejects_nested_adapter_with_different_output_path(
    tmp_path: Path,
) -> None:
    wrapper = Path(__file__).parents[1] / "scripts" / "ae-host-run"
    outer_output = tmp_path / "outer.jsonl"
    inner_output = tmp_path / "inner.jsonl"
    nested_command = (
        "import os, subprocess; os.environ.pop('AE_HOST_ADAPTER_ACTIVE', None); "
        f"subprocess.run([{str(wrapper)!r}, '--project-root', {str(tmp_path)!r}, "
        f"'--output', {str(inner_output)!r}, '--', {sys.executable!r}, '-c', "
        "\"print('unreachable')\"], check=False)"
    )

    result = subprocess.run(
        [
            str(wrapper),
            "--project-root", str(tmp_path),
            "--output", str(outer_output),
            "--", sys.executable, "-c", nested_command,
        ],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        check=False,
        timeout=8,
    )

    assert result.returncode == 0
    assert "同一项目已有宿主边界适配器运行" in result.stderr
    assert not inner_output.exists()


def test_host_run_wrapper_bounds_host_runtime_and_records_timeout(
    tmp_path: Path,
) -> None:
    _save_lease(tmp_path)
    host_output = tmp_path / "host-stream.jsonl"
    wrapper = Path(__file__).parents[1] / "scripts" / "ae-host-run"

    result = subprocess.run(
        [
            str(wrapper),
            "--project-root", str(tmp_path),
            "--output", str(host_output),
            "--max-runtime-seconds", "1",
            "--", sys.executable, "-c", "import time; time.sleep(5)",
        ],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        check=False,
        timeout=4,
    )

    assert result.returncode != 0
    assert HostRunLeaseStore(tmp_path).load() is None
    reports = list((tmp_path / ".ae-state/host-runtime/stop-reports").glob("*.json"))
    assert len(reports) == 1
    report = json.loads(reports[0].read_text(encoding="utf-8"))
    assert report["reason_code"] == "HOST_PROCESS_TIMEOUT"


def test_host_run_wrapper_uses_monotonic_clock_for_total_runtime() -> None:
    wrapper = Path(__file__).parents[1] / "scripts" / "ae-host-run"
    source = wrapper.read_text(encoding="utf-8")

    assert "RUN_STARTED_MONOTONIC=" in source
    assert '"$RUN_STARTED_MONOTONIC"' in source
    assert "$(date +%s) - RUN_STARTED_AT" not in source


def test_host_run_wrapper_preserves_stderr_as_separate_evidence(
    tmp_path: Path,
) -> None:
    wrapper = Path(__file__).parents[1] / "scripts" / "ae-host-run"
    host_output = tmp_path / "host-stream.jsonl"
    result = subprocess.run(
        [
            str(wrapper),
            "--project-root", str(tmp_path),
            "--output", str(host_output),
            "--", sys.executable, "-c",
            "import sys; print('API Error: Stream idle timeout', file=sys.stderr); print('{}')",
        ],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        check=False,
        timeout=8,
    )

    assert result.returncode == 0, result.stderr
    assert host_output.read_text(encoding="utf-8").strip() == "{}"
    assert host_output.with_name(host_output.name + ".stderr").read_text(
        encoding="utf-8"
    ).strip() == "API Error: Stream idle timeout"


def test_host_run_wrapper_bounds_host_idle_time_and_records_idle_timeout(
    tmp_path: Path,
) -> None:
    _save_lease(tmp_path)
    host_output = tmp_path / "host-stream.jsonl"
    wrapper = Path(__file__).parents[1] / "scripts" / "ae-host-run"

    result = subprocess.run(
        [
            str(wrapper),
            "--project-root", str(tmp_path),
            "--output", str(host_output),
            "--max-idle-seconds", "1",
            "--", sys.executable, "-c", "import time; time.sleep(5)",
        ],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        check=False,
        timeout=4,
    )

    assert result.returncode != 0
    assert HostRunLeaseStore(tmp_path).load() is None
    reports = list((tmp_path / ".ae-state/host-runtime/stop-reports").glob("*.json"))
    assert len(reports) == 1
    report = json.loads(reports[0].read_text(encoding="utf-8"))
    assert report["reason_code"] == "HOST_PROCESS_IDLE_TIMEOUT"


def test_claude_lease_without_worker_observation_is_idle_bounded(
    tmp_path: Path,
) -> None:
    _save_lease(tmp_path)
    host_output = tmp_path / "claude-stream.jsonl"
    fake_claude = tmp_path / "claude"
    fake_claude.write_text(
        f"#!{sys.executable}\nimport time\ntime.sleep(15)\n",
        encoding="utf-8",
    )
    fake_claude.chmod(0o755)
    wrapper = Path(__file__).parents[1] / "scripts" / "ae-host-run"

    result = subprocess.run(
        [
            str(wrapper),
            "--project-root",
            str(tmp_path),
            "--output",
            str(host_output),
            "--max-idle-seconds",
            "1",
            "--",
            str(fake_claude),
            "-p",
        ],
        cwd=tmp_path,
        env=build_test_subprocess_env({"AE_HOST_PLATFORM": "claude-code"}),
        capture_output=True,
        text=True,
        check=False,
        timeout=10,
    )

    assert result.returncode == 143, result.stderr
    assert HostRunLeaseStore(tmp_path).load() is None
    reports = list((tmp_path / ".ae-state/host-runtime/stop-reports").glob("*.json"))
    assert len(reports) == 1
    report = json.loads(reports[0].read_text(encoding="utf-8"))
    assert report["reason_code"] == "HOST_PROCESS_IDLE_TIMEOUT"
    manifest = json.loads(
        attempt_manifest_path(host_output).read_text(encoding="utf-8")
    )
    assert manifest["attempts"][0]["state"] == "finished"
    assert manifest["attempts"][0]["exit_code"] == 143


def test_host_run_wrapper_does_not_treat_thinking_tokens_as_progress(
    tmp_path: Path,
) -> None:
    """传输层 thinking 心跳不能让没有语义进展的宿主绕过 idle 上限。"""

    _save_lease(tmp_path)
    host_output = tmp_path / "host-stream.jsonl"
    wrapper = Path(__file__).parents[1] / "scripts" / "ae-host-run"
    command = (
        "import json, time; "
        "[print(json.dumps({'type':'system','subtype':'thinking_tokens'}), flush=True) "
        "or time.sleep(0.2) for _ in range(12)]; time.sleep(5)"
    )

    result = subprocess.run(
        [
            str(wrapper),
            "--project-root", str(tmp_path),
            "--output", str(host_output),
            "--max-idle-seconds", "1",
            "--", sys.executable, "-c", command,
        ],
        cwd=tmp_path,
        env=build_test_subprocess_env({"AE_HOST_PLATFORM": ""}),
        capture_output=True,
        text=True,
        check=False,
        timeout=6,
    )

    assert result.returncode != 0
    report = json.loads(next(
        (tmp_path / ".ae-state/host-runtime/stop-reports").glob("*.json")
    ).read_text(encoding="utf-8"))
    assert report["reason_code"] == "HOST_PROCESS_IDLE_TIMEOUT"


def test_host_run_wrapper_does_not_treat_repeated_tool_calls_as_progress(
    tmp_path: Path,
) -> None:
    """重复工具调用不能在 Core 状态不变时绕过 idle 上限。"""

    _save_lease(tmp_path)
    host_output = tmp_path / "host-stream.jsonl"
    wrapper = Path(__file__).parents[1] / "scripts" / "ae-host-run"
    command = (
        "import json, time; "
        "event={'type':'assistant','message':{'content':[{'type':'tool_use',"
        "'name':'Bash'}]}}; "
        "[print(json.dumps(event), flush=True) or time.sleep(0.2) for _ in range(12)]; "
        "time.sleep(5)"
    )

    result = subprocess.run(
        [
            str(wrapper),
            "--project-root", str(tmp_path),
            "--output", str(host_output),
            "--max-idle-seconds", "1",
            "--max-runtime-seconds", "4",
            "--", sys.executable, "-c", command,
        ],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        check=False,
        timeout=6,
    )

    assert result.returncode != 0
    report = json.loads(next(
        (tmp_path / ".ae-state/host-runtime/stop-reports").glob("*.json")
    ).read_text(encoding="utf-8"))
    assert report["reason_code"] == "HOST_PROCESS_IDLE_TIMEOUT"


def test_host_run_wrapper_does_not_treat_repeated_terminal_stream_as_progress(
    tmp_path: Path,
) -> None:
    """重复 result/turn.completed 不能在没有新事实时绕过 idle 上限。"""

    _save_lease(tmp_path)
    host_output = tmp_path / "host-stream.jsonl"
    wrapper = Path(__file__).parents[1] / "scripts" / "ae-host-run"
    command = (
        "import json, time; "
        "event={'type':'result','session_id':'session-1',"
        "'is_error':True,'terminal_reason':'budget_exhausted'}; "
        "[print(json.dumps(event), flush=True) or time.sleep(0.2) for _ in range(12)]; "
        "time.sleep(5)"
    )

    result = subprocess.run(
        [
            str(wrapper),
            "--project-root", str(tmp_path),
            "--output", str(host_output),
            "--max-idle-seconds", "1",
            "--max-runtime-seconds", "4",
            "--", sys.executable, "-c", command,
        ],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        check=False,
        timeout=6,
    )

    assert result.returncode != 0
    report = json.loads(next(
        (tmp_path / ".ae-state/host-runtime/stop-reports").glob("*.json")
    ).read_text(encoding="utf-8"))
    assert report["reason_code"] == "HOST_PROCESS_IDLE_TIMEOUT"


def test_host_run_wrapper_does_not_treat_unknown_stream_noise_as_progress(
    tmp_path: Path,
) -> None:
    """未知事件和非结构化噪声不能伪装成宿主语义进展。"""

    _save_lease(tmp_path)
    host_output = tmp_path / "host-stream.jsonl"
    wrapper = Path(__file__).parents[1] / "scripts" / "ae-host-run"
    command = (
        "import json, time; "
        "[print(json.dumps({'type':'unknown_heartbeat'}), flush=True) or "
        "time.sleep(.2) for _ in range(12)]; time.sleep(5)"
    )

    result = subprocess.run(
        [
            str(wrapper),
            "--project-root", str(tmp_path),
            "--output", str(host_output),
            "--max-idle-seconds", "1",
            "--", sys.executable, "-c", command,
        ],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        check=False,
        timeout=6,
    )

    assert result.returncode != 0
    report = json.loads(next(
        (tmp_path / ".ae-state/host-runtime/stop-reports").glob("*.json")
    ).read_text(encoding="utf-8"))
    assert report["reason_code"] == "HOST_PROCESS_IDLE_TIMEOUT"


def test_host_run_wrapper_records_user_interrupt_before_exiting(
    tmp_path: Path,
) -> None:
    """用户中断不能留下没有 Stop Report 的 active Action。"""

    _save_lease(tmp_path)
    host_output = tmp_path / "host-stream.jsonl"
    wrapper = Path(__file__).parents[1] / "scripts" / "ae-host-run"
    process = subprocess.Popen(
        [
            str(wrapper),
            "--project-root", str(tmp_path),
            "--output", str(host_output),
            "--", sys.executable, "-c", "import time; time.sleep(30)",
        ],
        cwd=tmp_path,
        env=build_test_subprocess_env(),
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        start_new_session=True,
    )
    host_pid_path = tmp_path / ".ae-state/host-runtime/.adapter-lock/host.pid"
    deadline = time.monotonic() + 45
    while (
        not host_pid_path.is_file()
        and process.poll() is None
        and time.monotonic() < deadline
    ):
        time.sleep(0.01)
    if not host_pid_path.is_file():
        os.killpg(process.pid, signal.SIGINT)
        stdout, stderr = process.communicate(timeout=8)
        pytest.fail(f"宿主未进入可中断运行阶段：{stdout}\n{stderr}")
    os.killpg(process.pid, signal.SIGINT)
    stdout, stderr = process.communicate(timeout=8)

    assert process.returncode == 130, (stdout, stderr)
    reports = list((tmp_path / ".ae-state/host-runtime/stop-reports").glob("*.json"))
    assert len(reports) == 1
    report = json.loads(reports[0].read_text(encoding="utf-8"))
    assert report["reason_code"] == "HOST_PROCESS_INTERRUPTED"
    assert report["lease_cleared"] is True


def test_claude_wrapper_preserves_output_and_attempt_when_user_interrupts(
    tmp_path: Path,
) -> None:
    _save_lease(tmp_path)
    host_output = tmp_path / "claude-stream.jsonl"
    fake_claude = tmp_path / "claude"
    started_marker = tmp_path / "claude-started"
    event = json.dumps(
        {"type": "system", "subtype": "init", "session_id": "session-1"}
    )
    fake_claude.write_text(
        f"#!{sys.executable}\n"
        "import time\n"
        "from pathlib import Path\n"
        "import sys\n"
        f"print({event!r}, flush=True)\n"
        "print('captured stderr evidence', file=sys.stderr, flush=True)\n"
        f"Path({str(started_marker)!r}).write_text('started')\n"
        "time.sleep(30)\n",
        encoding="utf-8",
    )
    fake_claude.chmod(0o755)
    wrapper = Path(__file__).parents[1] / "scripts" / "ae-host-run"
    process = subprocess.Popen(
        [
            str(wrapper),
            "--project-root",
            str(tmp_path),
            "--output",
            str(host_output),
            "--",
            str(fake_claude),
        ],
        cwd=tmp_path,
        env=build_test_subprocess_env({"AE_HOST_PLATFORM": "claude-code"}),
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        start_new_session=True,
    )
    deadline = time.monotonic() + 10
    while (
        not started_marker.exists()
        and process.poll() is None
        and time.monotonic() < deadline
    ):
        time.sleep(0.01)
    if not started_marker.exists():
        os.killpg(process.pid, signal.SIGINT)
        stdout, stderr = process.communicate(timeout=8)
        pytest.fail(f"Claude 模拟宿主未启动：{stdout}\n{stderr}")

    os.killpg(process.pid, signal.SIGINT)
    stdout, stderr = process.communicate(timeout=8)

    assert process.returncode == 130, (stdout, stderr)
    assert host_output.read_text(encoding="utf-8") == event + "\n"
    assert "captured stderr evidence\n" in Path(
        f"{host_output}.stderr"
    ).read_text(encoding="utf-8")
    manifest = json.loads(
        attempt_manifest_path(host_output).read_text(encoding="utf-8")
    )
    assert manifest["attempts"] == [
        {
            "index": 0,
            "state": "finished",
            "start": 0,
            "end": len((event + "\n").encode()),
            "sha256": hashlib.sha256((event + "\n").encode()).hexdigest(),
            "exit_code": 130,
        }
    ]
    segments = read_attempt_segments(host_output, attempt_manifest_path(host_output))
    assert segments == ((event + "\n").encode(),)
    reports = list((tmp_path / ".ae-state/host-runtime/stop-reports").glob("*.json"))
    assert len(reports) == 1
    report = json.loads(reports[0].read_text(encoding="utf-8"))
    assert report["reason_code"] == "HOST_PROCESS_INTERRUPTED"
    assert report["lease_cleared"] is True


def test_host_run_wrapper_treats_action_state_activity_as_liveness(
    tmp_path: Path,
) -> None:
    """原生 Worker 静默时，Action-scoped 状态变化不能被误判为 idle。"""

    _save_lease(tmp_path)
    host_output = tmp_path / "host-stream.jsonl"
    wrapper = Path(__file__).parents[1] / "scripts" / "ae-host-run"
    activity = tmp_path / ".ae-state/host-runtime/worker-outcomes/activity.json"
    activity.parent.mkdir(parents=True, exist_ok=True)
    command = (
        "from pathlib import Path; import time; "
        f"p=Path({str(activity)!r}); time.sleep(0.5); "
        "p.write_text('worker-progress'); time.sleep(0.8)"
    )

    result = subprocess.run(
        [
            str(wrapper),
            "--project-root", str(tmp_path),
            "--output", str(host_output),
            "--max-idle-seconds", "1",
            "--", sys.executable, "-c", command,
        ],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        check=False,
        timeout=5,
    )

    assert result.returncode == 0, result.stderr
    report = json.loads(next(
        (tmp_path / ".ae-state/host-runtime/stop-reports").glob("*.json")
    ).read_text(encoding="utf-8"))
    assert report["reason_code"] == "HOST_RUNTIME_PROTOCOL_ERROR"


def test_host_run_wrapper_allows_idle_during_current_claude_native_call(
    tmp_path: Path,
) -> None:
    """同步 Claude Agent 等待期间，running observation 不是宿主失活。"""

    _save_lease(tmp_path)
    wrapper = Path(__file__).parents[1] / "scripts" / "ae-host-run"
    host_output = tmp_path / "host-stream.jsonl"
    claude_command = tmp_path / "claude"
    host_fencing_token = fencing_token_for("action-1", "session-1", 1)
    worker_token = worker_fencing_token("action-1", "developer-0", 1)
    claude_command.write_text(
        "#!/bin/sh\n"
        "sleep 0.2\n"
        "mkdir -p .ae-state/host-runtime/worker-observations\n"
        f"printf '%s' '{{\"action_message_id\":\"action-1\","
        f"\"worker_id\":\"developer-0\",\"execution_generation\":1,"
        f"\"host_fencing_token\":\"{host_fencing_token}\","
        f"\"fencing_token\":\"{worker_token}\","
        "\"native_status\":\"running\","
        "\"observed_at\":\"' > "
        ".ae-state/host-runtime/worker-observations/current.json\n"
        "date -u +%Y-%m-%dT%H:%M:%S.%N%z | tr -d '\\n' >> "
        ".ae-state/host-runtime/worker-observations/current.json\n"
        "printf '%s\\n' '\"}' >> "
        ".ae-state/host-runtime/worker-observations/current.json\n"
        "sleep 4\n"
        "printf '%s\\n' '{\"type\":\"result\",\"session_id\":\"session-1\","
        "\"is_error\":true,\"terminal_reason\":\"budget_exhausted\"}'\n",
        encoding="utf-8",
    )
    claude_command.chmod(0o755)

    result = subprocess.run(
        [
            str(wrapper),
            "--project-root", str(tmp_path),
            "--output", str(host_output),
            "--max-idle-seconds", "1",
            "--", str(claude_command), "-p",
        ],
        cwd=tmp_path,
        env=build_test_subprocess_env({"AE_HOST_PLATFORM": ""}),
        capture_output=True,
        text=True,
        check=False,
            timeout=8,
    )

    assert result.returncode == 0, result.stderr
    assert not host_output.with_name(host_output.name + ".idle-timeout").exists()


def test_host_run_wrapper_allows_delayed_first_claude_native_observation(
    tmp_path: Path,
) -> None:
    """首次 native running observation 延迟到达时，启动竞态不能误触发 idle。"""

    _save_lease(tmp_path)
    wrapper = Path(__file__).parents[1] / "scripts" / "ae-host-run"
    host_output = tmp_path / "host-stream.jsonl"
    claude_command = tmp_path / "claude"
    fencing_token = fencing_token_for("action-1", "session-1", 1)
    worker_token = worker_fencing_token("action-1", "developer-0", 1)
    claude_command.write_text(
        "#!/bin/sh\n"
        "sleep 1.5\n"
        "mkdir -p .ae-state/host-runtime/worker-observations\n"
        f"printf '%s' '{{\"action_message_id\":\"action-1\","
        f"\"worker_id\":\"developer-0\",\"execution_generation\":1,"
        f"\"host_fencing_token\":\"{fencing_token}\","
        f"\"fencing_token\":\"{worker_token}\","
        "\"native_status\":\"running\","
        "\"observed_at\":\"' > "
        ".ae-state/host-runtime/worker-observations/current.json\n"
        "date -u +%Y-%m-%dT%H:%M:%S.%N%z | tr -d '\\n' >> "
        ".ae-state/host-runtime/worker-observations/current.json\n"
        "printf '%s\n' '\"}' >> "
        ".ae-state/host-runtime/worker-observations/current.json\n"
        "sleep 0.5\n"
        "printf '%s\n' '{\"type\":\"result\",\"session_id\":\"session-1\","
        "\"is_error\":true,\"terminal_reason\":\"budget_exhausted\"}'\n",
        encoding="utf-8",
    )
    claude_command.chmod(0o755)

    result = subprocess.run(
        [
            str(wrapper),
            "--project-root", str(tmp_path),
            "--output", str(host_output),
            "--max-idle-seconds", "1",
            "--", str(claude_command), "-p",
        ],
        cwd=tmp_path,
        env=build_test_subprocess_env({"AE_HOST_PLATFORM": ""}),
        capture_output=True,
        text=True,
        check=False,
        timeout=6,
    )

    assert result.returncode == 0, result.stderr
    assert not host_output.with_name(host_output.name + ".idle-timeout").exists()


def test_host_run_wrapper_does_not_allow_mismatched_fencing_observation(
    tmp_path: Path,
) -> None:
    """旧会话或伪造的 fencing observation 不能绕过 idle。"""

    _save_lease(tmp_path)
    wrapper = Path(__file__).parents[1] / "scripts" / "ae-host-run"
    host_output = tmp_path / "host-stream.jsonl"
    command = (
        "from datetime import datetime, timezone; from pathlib import Path; "
        "import time; "
        "p=Path('.ae-state/host-runtime/worker-observations/current.json'); "
        "p.parent.mkdir(parents=True, exist_ok=True); "
        "p.write_text('{\"action_message_id\":\"action-1\","
        "\"execution_generation\":1,"
        "\"fencing_token\":\"'+'0'*64+'\","
        "\"native_status\":\"running\",\"observed_at\":\"' + "
        "datetime.now(timezone.utc).isoformat() + '\"}'); "
        "time.sleep(5)"
    )

    result = subprocess.run(
        [
            str(wrapper),
            "--project-root", str(tmp_path),
            "--output", str(host_output),
            "--max-idle-seconds", "1",
            "--", sys.executable, "-c", command,
        ],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        check=False,
        timeout=6,
    )

    assert result.returncode != 0
    report = json.loads(next(
        (tmp_path / ".ae-state/host-runtime/stop-reports").glob("*.json")
    ).read_text(encoding="utf-8"))
    assert report["reason_code"] == "HOST_PROCESS_IDLE_TIMEOUT"


def test_host_run_wrapper_does_not_allow_repeated_mismatched_observations(
    tmp_path: Path,
) -> None:
    """连续改写错误 fencing observation 不能把伪造流量变成 liveness。"""

    _save_lease(tmp_path)
    wrapper = Path(__file__).parents[1] / "scripts" / "ae-host-run"
    host_output = tmp_path / "host-stream.jsonl"
    command = (
        "from datetime import datetime, timezone; from pathlib import Path; "
        "import time, json; "
        "p=Path('.ae-state/host-runtime/worker-observations/current.json'); "
        "p.parent.mkdir(parents=True, exist_ok=True); "
        "[(p.write_text(json.dumps({'action_message_id':'action-1',"
        "'execution_generation':1,'fencing_token':'0'*64,"
        "'native_status':'running','observed_at':datetime.now(timezone.utc).isoformat()})),"
        "time.sleep(0.3)) for _ in range(20)]"
    )

    result = subprocess.run(
        [
            str(wrapper),
            "--project-root", str(tmp_path),
            "--output", str(host_output),
            "--max-idle-seconds", "1",
            "--", sys.executable, "-c", command,
        ],
        cwd=tmp_path,
        env=build_test_subprocess_env({"AE_HOST_PLATFORM": ""}),
        capture_output=True,
        text=True,
        check=False,
        timeout=8,
    )

    assert result.returncode != 0
    report = json.loads(next(
        (tmp_path / ".ae-state/host-runtime/stop-reports").glob("*.json")
    ).read_text(encoding="utf-8"))
    assert report["reason_code"] == "HOST_PROCESS_IDLE_TIMEOUT"


def test_host_run_wrapper_does_not_allow_repeated_native_result_rewrites(
    tmp_path: Path,
) -> None:
    """反复改写原始 native result 不能替代提交后的 Worker 事实。"""

    _save_lease(tmp_path)
    wrapper = Path(__file__).parents[1] / "scripts" / "ae-host-run"
    host_output = tmp_path / "host-stream.jsonl"
    command = (
        "from pathlib import Path; import time; "
        "p=Path('.ae-state/host-runtime/native-results/current.json'); "
        "p.parent.mkdir(parents=True, exist_ok=True); "
        "[(p.write_text('{\"candidate\":'+str(i)+'}'), time.sleep(0.3)) "
        "for i in range(20)]"
    )

    result = subprocess.run(
        [
            str(wrapper),
            "--project-root", str(tmp_path),
            "--output", str(host_output),
            "--max-idle-seconds", "1",
            "--", sys.executable, "-c", command,
        ],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        check=False,
        timeout=8,
    )

    assert result.returncode != 0
    report = json.loads(next(
        (tmp_path / ".ae-state/host-runtime/stop-reports").glob("*.json")
    ).read_text(encoding="utf-8"))
    assert report["reason_code"] == "HOST_PROCESS_IDLE_TIMEOUT"


def test_host_run_wrapper_does_not_allow_stale_native_observation_forever(
    tmp_path: Path,
) -> None:
    """丢失 PostToolUse 时，过期 running observation 不能永久绕过 idle。"""

    _save_lease(tmp_path)
    wrapper = Path(__file__).parents[1] / "scripts" / "ae-host-run"
    host_output = tmp_path / "host-stream.jsonl"
    command = (
        "from pathlib import Path; import time; "
        "p=Path('.ae-state/host-runtime/worker-observations/current.json'); "
        "p.parent.mkdir(parents=True, exist_ok=True); "
        "p.write_text('{\"action_message_id\":\"action-1\","
        "\"execution_generation\":1,\"native_status\":\"running\","
        "\"observed_at\":\"2000-01-01T00:00:00+00:00\"}'); "
        "time.sleep(5)"
    )

    result = subprocess.run(
        [
            str(wrapper),
            "--project-root", str(tmp_path),
            "--output", str(host_output),
            "--max-idle-seconds", "1",
            "--", sys.executable, "-c", command,
        ],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        check=False,
        timeout=6,
    )

    assert result.returncode != 0
    report = json.loads(next(
        (tmp_path / ".ae-state/host-runtime/stop-reports").glob("*.json")
    ).read_text(encoding="utf-8"))
    assert report["reason_code"] == "HOST_PROCESS_IDLE_TIMEOUT"


def test_host_run_wrapper_ignores_repeated_identical_work_file_writes(
    tmp_path: Path,
) -> None:
    """重复覆盖同一 Result 不能伪装成 Action 进展。"""

    _save_lease(tmp_path)
    wrapper = Path(__file__).parents[1] / "scripts" / "ae-host-run"
    host_output = tmp_path / "host-stream.jsonl"
    command = (
        "from pathlib import Path; import time; "
        "p=Path('.ae-state/host-runtime/work/current/result.json'); "
        "p.parent.mkdir(parents=True, exist_ok=True); "
        "[(p.write_text('{\"same\":true}'), time.sleep(0.6)) for _ in range(6)]"
    )

    result = subprocess.run(
        [
            str(wrapper),
            "--project-root", str(tmp_path),
            "--output", str(host_output),
            "--max-idle-seconds", "1",
            "--", sys.executable, "-c", command,
        ],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        check=False,
        timeout=6,
    )

    assert result.returncode != 0
    report = json.loads(next(
        (tmp_path / ".ae-state/host-runtime/stop-reports").glob("*.json")
    ).read_text(encoding="utf-8"))
    assert report["reason_code"] == "HOST_PROCESS_IDLE_TIMEOUT"


def test_host_run_wrapper_ignores_changing_unsubmitted_work_file_writes(
    tmp_path: Path,
) -> None:
    """不断改写未提交候选 Result 不能伪装成宿主语义进展。"""

    _save_lease(tmp_path)
    host_output = tmp_path / "host-stream.jsonl"
    wrapper = Path(__file__).parents[1] / "scripts" / "ae-host-run"
    command = (
        "from pathlib import Path; import time; "
        "p=Path('.ae-state/host-runtime/work/current/result.json'); "
        "p.parent.mkdir(parents=True, exist_ok=True); "
        "[(p.write_text('{\"candidate\":'+str(i)+'}'), time.sleep(0.3)) "
        "for i in range(20)]"
    )

    result = subprocess.run(
        [
            str(wrapper),
            "--project-root", str(tmp_path),
            "--output", str(host_output),
            "--max-idle-seconds", "1",
            "--", sys.executable, "-c", command,
        ],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        check=False,
        timeout=8,
    )

    assert result.returncode != 0
    report = json.loads(next(
        (tmp_path / ".ae-state/host-runtime/stop-reports").glob("*.json")
    ).read_text(encoding="utf-8"))
    assert report["reason_code"] == "HOST_PROCESS_IDLE_TIMEOUT"


def test_host_run_wrapper_ignores_active_lease_rewrites_for_liveness(
    tmp_path: Path,
) -> None:
    """租约身份重写不能把没有业务进展的宿主伪装成活跃。"""

    _save_lease(tmp_path)
    wrapper = Path(__file__).parents[1] / "scripts" / "ae-host-run"
    host_output = tmp_path / "host-stream.jsonl"
    lease_path = tmp_path / ".ae-state/host-runtime/active-lease.json"
    command = (
        "from pathlib import Path; import json, time; "
        f"p=Path({str(lease_path)!r}); "
        "base={'schema_version':'1.0','thread_id':'thread-1',"
        "'action_message_id':'action-1','platform':'claude-code',"
        "'host_session_id':'session-1','build_id':'build-1',"
        "'disposition':'CONTINUE','continuation_required':True,"
        "'yield_allowed':False,'execution_generation':1,"
        "'fencing_token':__import__('hashlib').sha256("
        "b'action-1:session-1:1').hexdigest()}; "
        "[(base.__setitem__('build_id','build-'+str(i % 2)),"
        "p.write_text(json.dumps(base)), time.sleep(0.3)) for i in range(20)]"
    )

    result = subprocess.run(
        [
            str(wrapper),
            "--project-root", str(tmp_path),
            "--output", str(host_output),
            "--max-idle-seconds", "1",
            "--", sys.executable, "-c", command,
        ],
        cwd=tmp_path,
        env=build_test_subprocess_env({"AE_HOST_PLATFORM": ""}),
        capture_output=True,
        text=True,
        check=False,
        timeout=10,
    )

    assert result.returncode != 0
    report = json.loads(next(
        (tmp_path / ".ae-state/host-runtime/stop-reports").glob("*.json")
    ).read_text(encoding="utf-8"))
    assert report["reason_code"] == "HOST_PROCESS_IDLE_TIMEOUT"


def test_host_run_wrapper_ignores_unrelated_state_activity_for_liveness(
    tmp_path: Path,
) -> None:
    """非 Action 状态变化不能把真正失活的宿主伪装成活跃。"""

    _save_lease(tmp_path)
    host_output = tmp_path / "host-stream.jsonl"
    wrapper = Path(__file__).parents[1] / "scripts" / "ae-host-run"
    unrelated = tmp_path / ".ae-state" / "offload" / "activity.json"
    unrelated.parent.mkdir(parents=True, exist_ok=True)
    command = (
        "from pathlib import Path; import time; "
        f"p=Path({str(unrelated)!r}); time.sleep(0.5); "
        "p.write_text('unrelated-progress'); time.sleep(1.1)"
    )

    result = subprocess.run(
        [
            str(wrapper),
            "--project-root", str(tmp_path),
            "--output", str(host_output),
            "--max-idle-seconds", "1",
            "--", sys.executable, "-c", command,
        ],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        check=False,
        timeout=5,
    )

    assert result.returncode != 0
    report = json.loads(next(
        (tmp_path / ".ae-state/host-runtime/stop-reports").glob("*.json")
    ).read_text(encoding="utf-8"))
    assert report["reason_code"] == "HOST_PROCESS_IDLE_TIMEOUT"


def test_host_run_wrapper_ignores_legacy_checkpoint_writes_for_liveness(
    tmp_path: Path,
) -> None:
    """新 EventStore 运行中，遗留 checkpoint 改写不能延长宿主等待。"""

    _save_lease(tmp_path)
    wrapper = Path(__file__).parents[1] / "scripts" / "ae-host-run"
    host_output = tmp_path / "host-stream.jsonl"
    command = (
        "from pathlib import Path; import time; "
        "p=Path('.ae-state/checkpoints.db'); "
        "p.parent.mkdir(parents=True, exist_ok=True); "
        "[(p.write_bytes(str(i).encode()), time.sleep(0.3)) for i in range(12)]"
    )

    result = subprocess.run(
        [
            str(wrapper),
            "--project-root", str(tmp_path),
            "--output", str(host_output),
            "--max-idle-seconds", "1",
            "--", sys.executable, "-c", command,
        ],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        check=False,
        timeout=8,
    )

    assert result.returncode != 0
    report = json.loads(next(
        (tmp_path / ".ae-state/host-runtime/stop-reports").glob("*.json")
    ).read_text(encoding="utf-8"))
    assert report["reason_code"] == "HOST_PROCESS_IDLE_TIMEOUT"


def test_host_run_wrapper_ignores_event_store_touch_for_liveness(
    tmp_path: Path,
) -> None:
    """只 touch EventStore 文件而不提交事件，不能延长宿主等待。"""

    _save_lease(tmp_path)
    from auto_engineering.loop.event_store import SQLiteEventStore

    with SQLiteEventStore(tmp_path / ".ae-state" / "events.db"):
        pass
    wrapper = Path(__file__).parents[1] / "scripts" / "ae-host-run"
    host_output = tmp_path / "host-stream.jsonl"
    command = (
        "from pathlib import Path; import os, time; "
        "p=Path('.ae-state/events.db'); "
        "p.parent.mkdir(parents=True, exist_ok=True); "
        "[(os.utime(p, None), time.sleep(0.3)) for _ in range(12)]"
    )

    result = subprocess.run(
        [
            str(wrapper),
            "--project-root", str(tmp_path),
            "--output", str(host_output),
            "--max-idle-seconds", "1",
            "--", sys.executable, "-c", command,
        ],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        check=False,
        timeout=8,
    )

    assert result.returncode != 0
    report = json.loads(next(
        (tmp_path / ".ae-state/host-runtime/stop-reports").glob("*.json")
    ).read_text(encoding="utf-8"))
    assert report["reason_code"] == "HOST_PROCESS_IDLE_TIMEOUT"


def test_host_run_wrapper_treats_committed_event_store_fact_as_liveness(
    tmp_path: Path,
) -> None:
    """已提交 EventStore 事实可以延长观察，数据库 touch 本身不行。"""

    _save_lease(tmp_path)
    from auto_engineering.loop.event_store import SQLiteEventStore

    event_store_path = tmp_path / ".ae-state" / "events.db"
    with SQLiteEventStore(event_store_path):
        pass
    wrapper = Path(__file__).parents[1] / "scripts" / "ae-host-run"
    host_output = tmp_path / "host-stream.jsonl"
    repository_root = Path(__file__).parents[1]
    command = (
        "import sys, time; "
        f"sys.path.insert(0, {str(repository_root)!r}); "
        "from auto_engineering.loop.event_store import SQLiteEventStore; "
        "from auto_engineering.loop.events import LoopEvent, LoopEventType; "
        f"store=SQLiteEventStore({str(event_store_path)!r}); time.sleep(0.5); "
        "store.append([LoopEvent.create(thread_id='thread-1', "
        "sequence=store.next_sequence('thread-1'), "
        "event_type=LoopEventType.TELEMETRY_RECORDED, "
        "payload={'kind':'host-progress'}, correlation_id='correlation-1')]); "
        "store.close(); time.sleep(0.8)"
    )

    result = subprocess.run(
        [
            str(wrapper),
            "--project-root", str(tmp_path),
            "--output", str(host_output),
            "--max-idle-seconds", "1",
            "--", sys.executable, "-c", command,
        ],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        check=False,
        timeout=6,
    )

    assert result.returncode == 0, result.stderr
    report = json.loads(next(
        (tmp_path / ".ae-state/host-runtime/stop-reports").glob("*.json")
    ).read_text(encoding="utf-8"))
    assert report["reason_code"] == "HOST_RUNTIME_PROTOCOL_ERROR"


def test_host_run_wrapper_ignores_event_store_facts_from_another_thread(
    tmp_path: Path,
) -> None:
    _save_lease(tmp_path)
    from auto_engineering.loop.event_store import SQLiteEventStore

    event_store_path = tmp_path / ".ae-state" / "events.db"
    with SQLiteEventStore(event_store_path):
        pass
    wrapper = Path(__file__).parents[1] / "scripts" / "ae-host-run"
    host_output = tmp_path / "host-stream.jsonl"
    repository_root = Path(__file__).parents[1]
    command = (
        "import sys, time; "
        f"sys.path.insert(0, {str(repository_root)!r}); "
        "from auto_engineering.loop.event_store import SQLiteEventStore; "
        "from auto_engineering.loop.events import LoopEvent, LoopEventType; "
        f"store=SQLiteEventStore({str(event_store_path)!r}); "
        "[(store.append([LoopEvent.create(thread_id='unrelated-thread', "
        "sequence=i - 1, event_type=LoopEventType.TELEMETRY_RECORDED, "
        "payload={'kind':'unrelated-progress'}, correlation_id=str(i))]), "
        "time.sleep(0.4)) for i in range(1, 9)]; store.close()"
    )

    result = subprocess.run(
        [
            str(wrapper),
            "--project-root", str(tmp_path),
            "--output", str(host_output),
            "--max-idle-seconds", "1",
            "--", sys.executable, "-c", command,
        ],
        cwd=tmp_path,
        env=build_test_subprocess_env({"AE_HOST_PLATFORM": ""}),
        capture_output=True,
        text=True,
        check=False,
        timeout=8,
    )

    assert result.returncode != 0
    report = json.loads(next(
        (tmp_path / ".ae-state/host-runtime/stop-reports").glob("*.json")
    ).read_text(encoding="utf-8"))
    assert report["reason_code"] == "HOST_PROCESS_IDLE_TIMEOUT", result.stderr


def test_host_run_wrapper_forces_exit_when_host_ignores_term(
    tmp_path: Path,
) -> None:
    """watchdog 触发后，拒绝 TERM 的宿主也不能让适配器永久挂起。"""
    _save_lease(tmp_path)
    host_output = tmp_path / "host-stream.jsonl"
    wrapper = Path(__file__).parents[1] / "scripts" / "ae-host-run"
    command = (
        "import signal, time; signal.signal(signal.SIGTERM, signal.SIG_IGN); "
        "time.sleep(30)"
    )

    result = subprocess.run(
        [
            str(wrapper),
            "--project-root", str(tmp_path),
            "--output", str(host_output),
            "--max-idle-seconds", "1",
            "--", sys.executable, "-c", command,
        ],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        check=False,
        timeout=9,
    )

    assert result.returncode != 0
    assert HostRunLeaseStore(tmp_path).load() is None
    report = json.loads(next(
        (tmp_path / ".ae-state/host-runtime/stop-reports").glob("*.json")
    ).read_text(encoding="utf-8"))
    assert report["reason_code"] == "HOST_PROCESS_IDLE_TIMEOUT"


def test_host_run_wrapper_bounds_repeated_protocol_refusals_without_resuming(
    tmp_path: Path,
) -> None:
    """结果修复耗尽后的重复 Hook 拒绝必须熔断，而不是进入反馈死循环。"""

    _save_lease(tmp_path)
    wrapper = Path(__file__).parents[1] / "scripts" / "ae-host-run"
    host_output = tmp_path / "host-stream.jsonl"
    command = (
        "import json, time; "
        "refusal=json.dumps({'type':'user','message':{'content':["
        "{'type':'tool_result','is_error':True,'content':"
        "'Blocked by hook; diagnostic=fixture-private-marker-do-not-print'}]}}); "
        "[print(refusal, flush=True) or time.sleep(0.2) for _ in range(20)]"
    )

    result = subprocess.run(
        [
            str(wrapper),
            "--project-root", str(tmp_path),
            "--output", str(host_output),
            "--auto-resume", "--max-protocol-refusals", "2",
            "--max-idle-seconds", "10",
            "--", sys.executable, "-c", command,
        ],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        check=False,
        timeout=8,
    )

    assert result.returncode == 75
    assert HostRunLeaseStore(tmp_path).load() is not None
    reports = list((tmp_path / ".ae-state/host-runtime/stop-reports").glob("*.json"))
    assert len(reports) == 1
    report = json.loads(reports[0].read_text(encoding="utf-8"))
    assert report["reason_code"] == "HOST_PROTOCOL_RETRY_EXHAUSTED"
    assert "有界次数" in result.stderr
    assert "HOST_PROTOCOL_REFUSALS: hook_blocked=" in result.stderr
    assert "fixture-private-marker-do-not-print" not in result.stderr


def test_host_run_wrapper_does_not_treat_nested_blocked_hook_as_protocol_refusal(
    tmp_path: Path,
) -> None:
    """普通 tool_result 对协议错误码的引用不能触发外层熔断。"""

    _save_lease(tmp_path)
    wrapper = Path(__file__).parents[1] / "scripts" / "ae-host-run"
    host_output = tmp_path / "host-stream.jsonl"
    payload = json.dumps({
        "type": "result",
        "session_id": "session-1",
        "is_error": True,
        "terminal_reason": "process_exit",
    })
    note = json.dumps({
        "type": "user",
        "message": {"content": [{
            "type": "tool_result",
            "is_error": False,
            "content": (
                "Hook contract note: NATIVE_LAUNCH_PROMPT_MISMATCH; "
                "nested Worker said Blocked by hook"
            ),
        }]},
    })
    command = (
        "import json, time; "
        f"note={note!r}; "
        "[print(note, flush=True) or time.sleep(0.2) for _ in range(4)]; "
        f"print({payload!r})"
    )

    result = subprocess.run(
        [
            str(wrapper),
            "--project-root", str(tmp_path),
            "--output", str(host_output),
            "--max-protocol-refusals", "2",
            "--max-idle-seconds", "10",
            "--", sys.executable, "-c", command,
        ],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        check=False,
        timeout=8,
    )

    assert result.returncode == 0
    assert "HOST_PROTOCOL_RETRY_EXHAUSTED" not in result.stderr
    records = [
        json.loads(line)
        for line in host_output.read_text(encoding="utf-8").splitlines()
        if line.startswith("{")
    ]
    assert records[-1]["terminal_reason"] == "process_exit"


def test_host_run_wrapper_bounds_repeated_coordinator_resume_polls(
    tmp_path: Path,
) -> None:
    """同一 Action 反复 resume 但没有消费 Worker 事实时必须停止放大。"""

    _save_lease(tmp_path)
    wrapper = Path(__file__).parents[1] / "scripts" / "ae-host-run"
    host_output = tmp_path / "host-stream.jsonl"
    command = (
        "import time; "
        "[print('dev-loop --resume 12345678-1234-1234-1234-123456789abc', flush=True) "
        "or time.sleep(0.2) for _ in range(10)]"
    )

    result = subprocess.run(
        [
            str(wrapper),
            "--project-root", str(tmp_path),
            "--output", str(host_output),
            "--auto-resume", "--max-coordinator-polls", "2",
            "--max-idle-seconds", "10",
            "--", sys.executable, "-c", command,
        ],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        check=False,
        timeout=8,
    )

    assert result.returncode == 75
    assert HostRunLeaseStore(tmp_path).load() is not None
    report = json.loads(next(
        (tmp_path / ".ae-state/host-runtime/stop-reports").glob("*.json")
    ).read_text(encoding="utf-8"))
    assert report["reason_code"] == "HOST_COORDINATOR_POLL_LIMIT"
    assert "Coordinator resume" in result.stderr


def test_host_run_wrapper_auto_resumes_only_for_continue_status(
    tmp_path: Path,
) -> None:
    _save_lease(tmp_path)
    source_wrapper = Path(__file__).parents[1] / "scripts" / "ae-host-run"
    real_runner = Path(__file__).parents[1] / "scripts" / "ae-run"
    plugin_scripts = tmp_path / "plugin" / "scripts"
    plugin_scripts.mkdir(parents=True)
    wrapper = plugin_scripts / "ae-host-run"
    wrapper.write_text(source_wrapper.read_text(encoding="utf-8"), encoding="utf-8")
    wrapper.chmod(0o755)
    runner_state = tmp_path / "runner-state"
    host_count = tmp_path / "host-count"
    bundled_runner = plugin_scripts / "ae-run"
    bundled_runner.write_text(
        "#!/bin/sh\n"
        "set -u\n"
        f"REAL_RUNNER={shlex.quote(str(real_runner))}\n"
        f"STATE={shlex.quote(str(runner_state))}\n"
        "if [ \"${1:-}\" = \"dev-loop\" ] && [ \"${2:-}\" = \"--status\" ]; then\n"
        "  count=$(cat \"$STATE\" 2>/dev/null || printf '0')\n"
        "  count=$((count + 1))\n"
        "  printf '%s' \"$count\" > \"$STATE\"\n"
        "  if [ \"$count\" -eq 1 ]; then\n"
        "    printf '%s\\n' "
        "'{\"thread_id\":\"thread-1\",\"active_action\":{\"message_id\":\"action-1\","
        "\"execution_generation\":1,\"extensions\":{\"ae\":{\"execution_control\":{"
        "\"disposition\":\"CONTINUE\"}}}},\"runtime_identity\":{\"status\":\"match\","
        "\"action_build_id\":\"build-1\",\"current_build_id\":\"build-1\"},"
        "\"next_operation\":{\"operation\":\"resume_active_action\","
        "\"thread_id\":\"thread-1\"}}'\n"
        "  else\n"
        "    printf '%s\\n' '{\"next_operation\":{\"operation\":\"terminal\"}}'\n"
        "  fi\n"
        "  exit 0\n"
        "fi\n"
        "if [ \"${1:-}\" = \"--run-module\" ] && [ \"${2:-}\" = \"auto_engineering.host.continuation_driver\" ]; then\n"
        "  case \" $* \" in *' --restore-lease-before-resume '*) exec \"$REAL_RUNNER\" \"$@\";; esac\n"
        "  case \" $* \" in *' --project-root '*) exit 91;; esac\n"
        "  count=$(cat \"$STATE\" 2>/dev/null || printf '0')\n"
        "  if [ \"$count\" -eq 1 ]; then printf '%s\\n' resume; else printf '%s\\n' stop; fi\n"
        "  exit 0\n"
        "fi\n"
        "exec \"$REAL_RUNNER\" \"$@\"\n",
        encoding="utf-8",
    )
    bundled_runner.chmod(0o755)
    override_marker = tmp_path / "override-runner-was-used"
    override_runner = tmp_path / "override-runner"
    override_runner.write_text(
        "#!/bin/sh\n"
        f"touch {shlex.quote(str(override_marker))}\n"
        "exit 99\n",
        encoding="utf-8",
    )
    override_runner.chmod(0o755)
    host_command = (
        "from pathlib import Path; import json; "
        f"p=Path({str(host_count)!r}); n=int(p.read_text()) if p.exists() else 0; "
        "p.write_text(str(n+1)); "
        "print(json.dumps({'type':'result','session_id':'session-1','terminal_reason':'process_exit'}))"
    )
    host_output = tmp_path / "host-stream.jsonl"

    result = subprocess.run(
        [
            str(wrapper),
            "--project-root", str(tmp_path),
            "--output", str(host_output),
            "--auto-resume", "--max-resumes", "2",
            "--", sys.executable, "-c", host_command,
        ],
        cwd=tmp_path,
        env=build_test_subprocess_env({"AE_HOST_RUNNER": str(override_runner)}),
        capture_output=True,
        text=True,
        check=False,
        timeout=8,
    )

    assert result.returncode == 0, result.stderr
    assert host_count.read_text(encoding="utf-8") == "2"
    assert len(host_output.read_text(encoding="utf-8").splitlines()) == 2
    assert not override_marker.exists()


def test_host_run_wrapper_does_not_resume_when_process_exit_proof_fails(
    tmp_path: Path,
) -> None:
    """退出事实未落盘时，即使状态快照像 CONTINUE 也不能启动新宿主。"""

    _save_lease(tmp_path)
    source_wrapper = Path(__file__).parents[1] / "scripts" / "ae-host-run"
    real_runner = Path(__file__).parents[1] / "scripts" / "ae-run"
    plugin_scripts = tmp_path / "plugin" / "scripts"
    plugin_scripts.mkdir(parents=True)
    wrapper = plugin_scripts / "ae-host-run"
    wrapper.write_text(source_wrapper.read_text(encoding="utf-8"), encoding="utf-8")
    wrapper.chmod(0o755)
    bundled_runner = plugin_scripts / "ae-run"
    bundled_runner.write_text(
        "#!/bin/sh\n"
        "set -u\n"
        f"REAL_RUNNER={shlex.quote(str(real_runner))}\n"
        "if [ \"${1:-}\" = \"--run-module\" ] && [ \"${2:-}\" = \"auto_engineering.host.process_exit\" ]; then\n"
        "  printf '%s\\n' 'STOP_REPORT_WRITE_FAILED' >&2\n"
        "  exit 2\n"
        "fi\n"
        "if [ \"${1:-}\" = \"dev-loop\" ] && [ \"${2:-}\" = \"--status\" ]; then\n"
        "  printf '%s\\n' '{\"thread_id\":\"thread-1\","
        "\"active_action\":{\"message_id\":\"action-1\"},"
        "\"next_operation\":{\"operation\":\"resume_active_action\","
        "\"thread_id\":\"thread-1\"}}'\n"
        "  exit 0\n"
        "fi\n"
        "if [ \"${1:-}\" = \"--run-module\" ] && [ \"${2:-}\" = \"auto_engineering.host.continuation_driver\" ]; then\n"
        "  printf '%s\\n' resume\n"
        "  exit 0\n"
        "fi\n"
        "exec \"$REAL_RUNNER\" \"$@\"\n",
        encoding="utf-8",
    )
    bundled_runner.chmod(0o755)
    host_count = tmp_path / "host-count"
    host_command = (
        "import json; from pathlib import Path; "
        f"p=Path({str(host_count)!r}); p.write_text(str(int(p.read_text())+1) if p.exists() else '1'); "
        "print(json.dumps({'type':'result','session_id':'session-1','is_error':True})); "
        "raise SystemExit(1)"
    )

    result = subprocess.run(
        [
            str(wrapper),
            "--project-root", str(tmp_path),
            "--output", str(tmp_path / "host-stream.jsonl"),
            "--auto-resume", "--max-resumes", "1",
            "--", sys.executable, "-c", host_command,
        ],
        cwd=tmp_path,
        env=build_test_subprocess_env(),
        capture_output=True,
        text=True,
        check=False,
        timeout=8,
    )

    assert result.returncode == 75, result.stderr
    assert host_count.read_text(encoding="utf-8") == "1"
    assert "退出事实未能落盘" in result.stderr


def test_host_run_wrapper_stops_after_codex_usage_limit(tmp_path: Path) -> None:
    """额度耗尽后不论旧 Action 是否仍是 CONTINUE，都不重开宿主。"""

    _save_lease(tmp_path, platform="codex")
    wrapper = Path(__file__).parents[1] / "scripts" / "ae-host-run"
    host_count = tmp_path / "host-count"
    host_command = (
        "import json; from pathlib import Path; "
        f"p=Path({str(host_count)!r}); "
        "p.write_text(str(int(p.read_text())+1) if p.exists() else '1'); "
        "print(json.dumps({'type':'error','message':\"You've hit your usage limit\"})); "
        "print(json.dumps({'type':'turn.failed'})); "
        "raise SystemExit(1)"
    )
    result = subprocess.run(
        [
            str(wrapper),
            "--project-root", str(tmp_path),
            "--output", str(tmp_path / "codex.jsonl"),
            "--auto-resume", "--max-resumes", "2",
            "--", sys.executable, "-c", host_command,
        ],
        cwd=tmp_path,
        env=build_test_subprocess_env(),
        capture_output=True,
        text=True,
        check=False,
        timeout=10,
    )

    assert result.returncode == 75, result.stderr
    assert host_count.read_text(encoding="utf-8") == "1"
    assert "额度已用完" in result.stderr
    report = json.loads((tmp_path / "codex.jsonl.stop-report.json").read_text())
    assert report["reason_code"] == "HOST_PROVIDER_USAGE_LIMIT"


def test_host_run_wrapper_does_not_resume_from_stale_snapshot_without_lease(
    tmp_path: Path,
) -> None:
    """退出桥发现租约已消失时，不得把旧快照当作本次退出证明。"""

    _save_lease(tmp_path)
    source_wrapper = Path(__file__).parents[1] / "scripts" / "ae-host-run"
    real_runner = Path(__file__).parents[1] / "scripts" / "ae-run"
    plugin_scripts = tmp_path / "plugin" / "scripts"
    plugin_scripts.mkdir(parents=True)
    wrapper = plugin_scripts / "ae-host-run"
    wrapper.write_text(source_wrapper.read_text(encoding="utf-8"), encoding="utf-8")
    wrapper.chmod(0o755)
    bundled_runner = plugin_scripts / "ae-run"
    bundled_runner.write_text(
        "#!/bin/sh\n"
        "set -u\n"
        f"REAL_RUNNER={shlex.quote(str(real_runner))}\n"
        f"ACTIVE_LEASE={shlex.quote(str(tmp_path / '.ae-state/host-runtime/active-lease.json'))}\n"
        "if [ \"${1:-}\" = \"--run-module\" ] && [ \"${2:-}\" = \"auto_engineering.host.process_exit\" ]; then\n"
        "  rm -f \"$ACTIVE_LEASE\"\n"
        "  printf '%s\\n' '{\"systemMessage\":\"Auto-Engineering 未发现活动宿主租约\"}'\n"
        "  exit 0\n"
        "fi\n"
        "if [ \"${1:-}\" = \"dev-loop\" ] && [ \"${2:-}\" = \"--status\" ]; then\n"
        "  printf '%s\\n' '{\"thread_id\":\"thread-1\","
        "\"active_action\":{\"message_id\":\"action-1\"},"
        "\"next_operation\":{\"operation\":\"resume_active_action\","
        "\"thread_id\":\"thread-1\"}}'\n"
        "  exit 0\n"
        "fi\n"
        "if [ \"${1:-}\" = \"--run-module\" ] && [ \"${2:-}\" = \"auto_engineering.host.continuation_driver\" ]; then\n"
        "  printf '%s\\n' resume\n"
        "  exit 0\n"
        "fi\n"
        "exec \"$REAL_RUNNER\" \"$@\"\n",
        encoding="utf-8",
    )
    bundled_runner.chmod(0o755)
    host_count = tmp_path / "host-count"
    host_command = (
        "import json; from pathlib import Path; "
        f"p=Path({str(host_count)!r}); p.write_text(str(int(p.read_text())+1) if p.exists() else '1'); "
        "print(json.dumps({'type':'result','session_id':'session-1'}))"
    )

    result = subprocess.run(
        [
            str(wrapper),
            "--project-root", str(tmp_path),
            "--output", str(tmp_path / "host-stream.jsonl"),
            "--auto-resume", "--max-resumes", "1",
            "--", sys.executable, "-c", host_command,
        ],
        cwd=tmp_path,
        env=build_test_subprocess_env(),
        capture_output=True,
        text=True,
        check=False,
        timeout=8,
    )

    assert host_count.read_text(encoding="utf-8") == "1"
    assert result.returncode == 75, result.stderr
    assert "退出回执与本次租约不匹配" in result.stderr


@pytest.mark.parametrize(
    "journal_record",
    [
        {
            "status": "protocol_failed",
            "failure_kind": "protocol",
            "action_message_id": "action-1",
        },
        {
            "status": "rejected",
            "action_message_id": "action-1",
            "repairable": False,
        },
    ],
    ids=["protocol-failure", "nonrepairable-result-rejection"],
)
def test_host_run_wrapper_reports_blocked_continue_as_incomplete(
    tmp_path: Path,
    journal_record: dict[str, object],
) -> None:
    """Active CONTINUE 被安全闸门拦住时应失败退出，且不能重启宿主。"""

    _save_lease(tmp_path)
    source_wrapper = Path(__file__).parents[1] / "scripts" / "ae-host-run"
    real_runner = Path(__file__).parents[1] / "scripts" / "ae-run"
    plugin_scripts = tmp_path / "plugin" / "scripts"
    plugin_scripts.mkdir(parents=True)
    wrapper = plugin_scripts / "ae-host-run"
    wrapper.write_text(source_wrapper.read_text(encoding="utf-8"), encoding="utf-8")
    wrapper.chmod(0o755)
    bundled_runner = plugin_scripts / "ae-run"
    bundled_runner.write_text(
        "#!/bin/sh\n"
        "set -u\n"
        f"REAL_RUNNER={shlex.quote(str(real_runner))}\n"
        "if [ \"${1:-}\" = \"dev-loop\" ] && [ \"${2:-}\" = \"--status\" ]; then\n"
        "  printf '%s\\n' '{\"thread_id\":\"thread-1\","
        "\"active_action\":\u007b\"message_id\":\"action-1\","
        "\"execution_generation\":1\u007d,"
        "\"runtime_identity\":\u007b\"status\":\"match\","
        "\"action_build_id\":\"build-1\",\"current_build_id\":\"build-1\"\u007d,"
        "\"next_operation\":\u007b\"operation\":\"resume_active_action\","
        "\"thread_id\":\"thread-1\"\u007d\u007d'\n"
        "  exit 0\n"
        "fi\n"
        "exec \"$REAL_RUNNER\" \"$@\"\n",
        encoding="utf-8",
    )
    bundled_runner.chmod(0o755)
    outcomes = tmp_path / ".ae-state/host-runtime/outcomes"
    outcomes.mkdir(parents=True)
    (outcomes / "action-1.json").write_text(
        json.dumps(journal_record), encoding="utf-8"
    )
    host_count = tmp_path / "host-count"
    host_command = (
        "from pathlib import Path; import json; "
        f"p=Path({str(host_count)!r}); p.write_text(str(int(p.read_text())+1) if p.exists() else '1'); "
        "print(json.dumps({'type':'result','session_id':'session-1','terminal_reason':'process_exit'}))"
    )
    result = subprocess.run(
        [str(wrapper), "--project-root", str(tmp_path), "--output",
         str(tmp_path / "host-stream.jsonl"), "--auto-resume", "--max-resumes", "2",
         "--", sys.executable, "-c", host_command],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        check=False,
        timeout=8,
    )

    assert result.returncode == 75, result.stderr
    assert host_count.read_text(encoding="utf-8") == "1"
    assert "未完成任务" in result.stderr


def test_host_run_wrapper_does_not_reset_runtime_budget_after_resume(
    tmp_path: Path,
) -> None:
    _save_lease(tmp_path)
    source_wrapper = Path(__file__).parents[1] / "scripts" / "ae-host-run"
    real_runner = Path(__file__).parents[1] / "scripts" / "ae-run"
    plugin_scripts = tmp_path / "plugin" / "scripts"
    plugin_scripts.mkdir(parents=True)
    wrapper = plugin_scripts / "ae-host-run"
    wrapper.write_text(source_wrapper.read_text(encoding="utf-8"), encoding="utf-8")
    wrapper.chmod(0o755)
    bundled_runner = plugin_scripts / "ae-run"
    bundled_runner.write_text(
        "#!/bin/sh\n"
        "set -u\n"
        f"REAL_RUNNER={shlex.quote(str(real_runner))}\n"
        "if [ \"${1:-}\" = \"dev-loop\" ] && [ \"${2:-}\" = \"--status\" ]; then\n"
        "  printf '%s\\n' "
        "'{\"thread_id\":\"thread-1\",\"active_action\":{\"message_id\":\"action-1\"},"
        "\"next_operation\":{\"operation\":\"resume_active_action\","
        "\"thread_id\":\"thread-1\"}}'\n"
        "  exit 0\n"
        "fi\n"
        "if [ \"${1:-}\" = \"--run-module\" ] && [ \"${2:-}\" = \"auto_engineering.host.continuation_driver\" ]; then\n"
        "  printf '%s\\n' resume\n"
        "  exit 0\n"
        "fi\n"
        "exec \"$REAL_RUNNER\" \"$@\"\n",
        encoding="utf-8",
    )
    bundled_runner.chmod(0o755)
    host_count = tmp_path / "host-count"
    host_command = (
        "import time; from pathlib import Path; "
        f"p=Path({str(host_count)!r}); n=int(p.read_text()) if p.exists() else 0; "
        "p.write_text(str(n+1)); time.sleep(10)"
    )
    result = subprocess.run(
        [
            str(wrapper),
            "--project-root", str(tmp_path),
            "--output", str(tmp_path / "host-stream.jsonl"),
            "--max-runtime-seconds", "3",
            "--max-idle-seconds", "100",
            "--auto-resume", "--max-resumes", "2",
            "--", sys.executable, "-c", host_command,
        ],
        cwd=tmp_path,
        env=build_test_subprocess_env(),
        capture_output=True,
        text=True,
        check=False,
        timeout=15,
    )

    assert result.returncode == 75
    assert host_count.read_text(encoding="utf-8") == "1"
    assert "总运行时上限" in result.stderr


def test_claude_auto_resume_reopens_the_existing_session(tmp_path: Path) -> None:
    """Claude续接必须 resume 已有 session，不能重复创建相同 session-id。"""
    _save_lease(tmp_path)
    source_wrapper = Path(__file__).parents[1] / "scripts" / "ae-host-run"
    real_runner = Path(__file__).parents[1] / "scripts" / "ae-run"
    plugin_scripts = tmp_path / "plugin" / "scripts"
    plugin_scripts.mkdir(parents=True)
    wrapper = plugin_scripts / "ae-host-run"
    wrapper.write_text(source_wrapper.read_text(encoding="utf-8"), encoding="utf-8")
    wrapper.chmod(0o755)

    runner_state = tmp_path / "runner-state"
    bundled_runner = plugin_scripts / "ae-run"
    bundled_runner.write_text(
        "#!/bin/sh\n"
        "set -u\n"
        f"REAL_RUNNER={shlex.quote(str(real_runner))}\n"
        f"STATE={shlex.quote(str(runner_state))}\n"
        "if [ \"${1:-}\" = \"dev-loop\" ] && [ \"${2:-}\" = \"--status\" ]; then\n"
        "  count=$(cat \"$STATE\" 2>/dev/null || printf '0')\n"
        "  count=$((count + 1))\n"
        "  printf '%s' \"$count\" > \"$STATE\"\n"
        "  if [ \"$count\" -eq 1 ]; then\n"
        "    printf '%s\\n' "
        "'{\"thread_id\":\"thread-1\",\"active_action\":{\"message_id\":\"action-1\","
        "\"execution_generation\":1,\"extensions\":{\"ae\":{\"execution_control\":{"
        "\"disposition\":\"CONTINUE\"}}}},\"runtime_identity\":{\"status\":\"match\","
        "\"action_build_id\":\"build-1\",\"current_build_id\":\"build-1\"},"
        "\"next_operation\":{\"operation\":\"resume_active_action\","
        "\"thread_id\":\"thread-1\"}}'\n"
        "  else\n"
        "    printf '%s\\n' '{\"next_operation\":{\"operation\":\"terminal\"}}'\n"
        "  fi\n"
        "  exit 0\n"
        "fi\n"
        "if [ \"${1:-}\" = \"--run-module\" ] && [ \"${2:-}\" = \"auto_engineering.host.continuation_driver\" ]; then\n"
        "  case \" $* \" in *' --restore-lease-before-resume '*) exec \"$REAL_RUNNER\" \"$@\";; esac\n"
        "  count=$(cat \"$STATE\" 2>/dev/null || printf '0')\n"
        "  lease_file=; previous=0\n"
        "  for argument in \"$@\"; do\n"
        "    if [ \"$previous\" -eq 1 ]; then lease_file=$argument; break; fi\n"
        "    if [ \"$argument\" = '--lease-file' ]; then previous=1; fi\n"
        "  done\n"
        "  if [ \"$count\" -eq 1 ]; then\n"
        "    if [ -f \"$lease_file\" ]; then printf '%s\\n' resume; else printf '%s\\n' blocked; fi\n"
        "  else printf '%s\\n' stop; fi\n"
        "  exit 0\n"
        "fi\n"
        "exec \"$REAL_RUNNER\" \"$@\"\n",
        encoding="utf-8",
    )
    bundled_runner.chmod(0o755)

    fake_claude = tmp_path / "claude"
    argument_log = tmp_path / "claude-arguments.jsonl"
    fake_claude.write_text(
        f"#!{sys.executable}\n"
        "import json, os, sys\n"
        "from pathlib import Path\n"
        f"Path({str(argument_log)!r}).open('a').write(json.dumps(sys.argv[1:]) + '\\n')\n"
        "print(json.dumps({\n"
        "    'type': 'result',\n"
        "    'session_id': os.environ.get('CLAUDE_CODE_SESSION_ID'),\n"
        "    'terminal_reason': 'process_exit',\n"
        "}))\n",
        encoding="utf-8",
    )
    fake_claude.chmod(0o755)

    result = subprocess.run(
        [
            str(wrapper), "--project-root", str(tmp_path),
            "--output", str(tmp_path / "host-stream.jsonl"),
            "--auto-resume", "--max-resumes", "1",
            "--", str(fake_claude), "-p", "continue-current-session",
        ],
        cwd=tmp_path,
        env=build_test_subprocess_env({"CLAUDE_CODE_SESSION_ID": "session-1"}),
        capture_output=True,
        text=True,
        check=False,
        timeout=20,
    )

    assert result.returncode == 0, result.stderr
    invocations = [json.loads(line) for line in argument_log.read_text().splitlines()]
    assert len(invocations) == 2
    assert invocations[0][0] == "--session-id"
    session_id = invocations[0][1]
    assert invocations[1][:2] == ["--resume", session_id]
    assert "--session-id" not in invocations[1]


def test_process_exit_can_record_missing_worker_handle_without_fake_result(
    tmp_path: Path,
) -> None:
    from auto_engineering.host.process_exit import main

    _save_lease(tmp_path)
    missing_output = tmp_path / "missing-host-stream.jsonl"

    assert _run_process_exit(main, [
        "--project-root", str(tmp_path),
        "--host-output", str(missing_output),
        "--exit-code", "75",
        "--reason-code", "HOST_WORKER_ATTESTATION_MISSING",
    ]) == 0

    assert HostRunLeaseStore(tmp_path).load() is None
    report = json.loads(next(
        (tmp_path / ".ae-state/host-runtime/stop-reports").glob("*.json")
    ).read_text(encoding="utf-8"))
    assert report["reason_code"] == "HOST_WORKER_ATTESTATION_MISSING"
    assert report["last_host_observation"]["reason"] == "process_exit"


def test_process_exit_can_preserve_continue_lease_for_auto_resume(
    tmp_path: Path,
) -> None:
    from auto_engineering.host.process_exit import main

    _save_lease(tmp_path)
    host_output = tmp_path / "host-stream.jsonl"
    _write_result(host_output)

    assert _run_process_exit(main, [
        "--project-root", str(tmp_path),
        "--host-output", str(host_output),
        "--exit-code", "1",
        "--preserve-lease",
    ]) == 0

    assert HostRunLeaseStore(tmp_path).load() is not None
    report = json.loads(next(
        (tmp_path / ".ae-state/host-runtime/stop-reports").glob("*.json")
    ).read_text(encoding="utf-8"))
    assert report["lease_cleared"] is False


def test_continuation_driver_rejects_stale_lease_for_different_action() -> None:
    from auto_engineering.host.continuation_driver import should_resume_host

    status = {
        "thread_id": "thread-current",
        "active_action": {"message_id": "action-current"},
        "next_operation": {
            "operation": "resume_active_action",
            "thread_id": "thread-current",
        },
    }
    stale_lease = {
        "thread_id": "thread-old",
        "action_message_id": "action-old",
        "disposition": "CONTINUE",
        "continuation_required": True,
        "yield_allowed": False,
    }

    assert should_resume_host(status, stale_lease) is False


def test_continuation_driver_requires_complete_action_identity() -> None:
    from auto_engineering.host.continuation_driver import should_resume_host

    status = {
        "thread_id": "thread-current",
        "active_action": {"message_id": "action-current"},
        "next_operation": {"operation": "resume_active_action"},
    }
    lease = {
        "thread_id": "thread-current",
        "action_message_id": "action-current",
        "disposition": "CONTINUE",
        "continuation_required": True,
        "yield_allowed": False,
    }

    assert should_resume_host(status, lease) is False
