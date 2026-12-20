"""受控恢复试验的一次性适配器停止控制器。"""

from __future__ import annotations

import argparse
import json
import os
import signal
import subprocess
import sys
import time
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any, Protocol


class OwnedAdapter(Protocol):
    """调用者启动并保留句柄的适配器。"""

    def poll(self) -> int | None: ...

    def send_signal(self, signum: int) -> None: ...

    def wait(self, timeout: float) -> int: ...


def _read_json_object(path: Path) -> dict[str, Any] | None:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    return value if isinstance(value, dict) else None


def attempt_recovery_interrupt(
    *,
    process: OwnedAdapter,
    candidate: Mapping[str, Any],
    observe: Callable[[], Mapping[str, Any]],
    project_root: Path,
    adapter_output: Path,
    timeout: float = 35.0,
) -> dict[str, Any]:
    """二次核对同一候选后至多发一次信号，并校验正式退出报告。"""

    def missed(reason: str) -> dict[str, Any]:
        return {"status": "missed", "reason_code": reason}

    if candidate.get("ready") is not True or process.poll() is not None:
        return missed("CUTPOINT_UNAVAILABLE")
    try:
        current = observe()
    except (OSError, ValueError, subprocess.SubprocessError):
        return missed("CUTPOINT_OBSERVATION_FAILED")
    if dict(current) != dict(candidate) or current.get("ready") is not True:
        return missed("CUTPOINT_CHANGED")
    if process.poll() is not None:
        return missed("ADAPTER_ALREADY_EXITED")
    root = project_root.resolve()
    if candidate.get("project_root") != str(root):
        return missed("PROJECT_ROOT_MISMATCH")
    output = adapter_output.resolve()
    if not output.is_relative_to(root):
        return missed("ADAPTER_OUTPUT_OUTSIDE_PROJECT")

    try:
        process.send_signal(signal.SIGTERM)
        returncode = process.wait(timeout=timeout)
    except ProcessLookupError:
        return missed("ADAPTER_ALREADY_EXITED")
    except subprocess.TimeoutExpired:
        return {"status": "unconfirmed", "reason_code": "ADAPTER_STOP_TIMEOUT"}
    if returncode != 130:
        return {"status": "unconfirmed", "reason_code": "ADAPTER_EXIT_UNEXPECTED"}

    bridge = _read_json_object(Path(str(output) + ".stop-report.json"))
    if not isinstance(bridge, dict):
        return {"status": "unconfirmed", "reason_code": "STOP_REPORT_MISSING"}
    ref = bridge.get("stop_report_path")
    if (
        bridge.get("reason_code") != "HOST_PROCESS_INTERRUPTED"
        or bridge.get("lease_cleared") is not True
        or not isinstance(ref, str)
        or not ref
        or Path(ref).is_absolute()
        or ".." in Path(ref).parts
    ):
        return {"status": "unconfirmed", "reason_code": "STOP_REPORT_INVALID"}
    report_path = root / ref
    if not report_path.resolve().is_relative_to(root) or report_path.is_symlink():
        return {"status": "unconfirmed", "reason_code": "STOP_REPORT_INVALID"}
    report = _read_json_object(report_path)
    observation = report.get("last_host_observation") if isinstance(report, dict) else None
    if not (
        isinstance(report, dict)
        and report.get("reason_code") == "HOST_PROCESS_INTERRUPTED"
        and report.get("termination_category") == "host_process_exited_with_continue"
        and report.get("thread_id") == candidate.get("thread_id")
        and report.get("action_message_id") == candidate.get("action_message_id")
        and report.get("lease_cleared") is True
        and isinstance(observation, dict)
        and observation.get("event") == "HostProcessExit"
    ):
        return {"status": "unconfirmed", "reason_code": "STOP_REPORT_UNBOUND"}
    return {
        "status": "stop_confirmed",
        "thread_id": candidate["thread_id"],
        "action_message_id": candidate["action_message_id"],
        "stop_report_path": str(report_path),
    }


def run_recovery_feasibility(
    *,
    process: OwnedAdapter,
    observe: Callable[[], Mapping[str, Any]],
    expected_build_id: str,
    expected_platform: str,
    project_root: Path,
    adapter_output: Path,
    observation_timeout: float,
    poll_interval: float = 2.0,
    progress: Callable[[str], None] | None = None,
) -> dict[str, Any]:
    """仅在目标宿主的 Architect 切点就绪时尝试一次中断。"""

    if observation_timeout <= 0 or poll_interval <= 0:
        raise ValueError("OBSERVATION_TIMEOUT_INVALID")
    deadline = time.monotonic() + observation_timeout
    next_heartbeat = time.monotonic() + 60
    while time.monotonic() < deadline:
        exit_code = process.poll()
        if exit_code is not None:
            return {
                "status": "missed", "reason_code": "ADAPTER_EXITED_BEFORE_CUTPOINT",
                "adapter_exit_code": exit_code,
            }
        try:
            snapshot = observe()
        except (OSError, ValueError, subprocess.SubprocessError):
            snapshot = {}
        action = snapshot.get("active_action")
        candidate = snapshot.get("recovery_cutpoint")
        if (
            isinstance(action, Mapping)
            and action.get("stage") == "architect"
            and isinstance(candidate, Mapping)
            and candidate.get("ready") is True
            and candidate.get("build_id") == expected_build_id
            and candidate.get("platform") == expected_platform
            and candidate.get("project_root") == str(project_root.resolve())
        ):
            def reobserve() -> Mapping[str, Any]:
                refreshed = observe()
                refreshed_action = refreshed.get("active_action")
                if not isinstance(refreshed_action, Mapping) or (
                    refreshed_action.get("stage") != "architect"
                ):
                    return {"ready": False}
                value = refreshed.get("recovery_cutpoint")
                return value if isinstance(value, Mapping) else {"ready": False}

            return attempt_recovery_interrupt(
                process=process,
                candidate=candidate,
                observe=reobserve,
                project_root=project_root,
                adapter_output=adapter_output,
            )
        now = time.monotonic()
        if progress is not None and now >= next_heartbeat:
            progress("仍在等待目标 Architect 切点，当前未发送停止信号。")
            next_heartbeat = now + 60
        time.sleep(min(poll_interval, max(0.0, deadline - now)))
    return {"status": "missed", "reason_code": "CUTPOINT_NOT_REACHED"}


def _main() -> int:
    from auto_engineering.config.ae_config import AeConfig
    from auto_engineering.host.host_run_lease import (
        HostRunLeaseError,
        HostRunLeaseStore,
    )

    parser = argparse.ArgumentParser(description="真实宿主受控恢复切点试验")
    parser.add_argument("--project-root", type=Path, required=True)
    parser.add_argument("--plugin-root", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--expect-build-id", required=True)
    parser.add_argument("--host", choices=("claude-code", "codex"), required=True)
    parser.add_argument("--max-runtime-seconds", type=int, default=600)
    parser.add_argument("--observation-timeout", type=int, default=660)
    parser.add_argument("--max-idle-seconds", type=int, default=300)
    parser.add_argument("host_command", nargs=argparse.REMAINDER)
    args = parser.parse_args()
    command = args.host_command[1:] if args.host_command[:1] == ["--"] else args.host_command
    if not command or args.max_runtime_seconds <= 0 or (
        args.observation_timeout < args.max_runtime_seconds + 30
    ):
        parser.error("宿主命令不能为空，观察上限须至少比适配器运行上限多 30 秒")
    root = args.project_root.resolve()
    plugin = args.plugin_root.resolve()
    output = args.output.resolve()
    if not root.is_dir() or not output.is_relative_to(root):
        parser.error("项目根必须存在，输出文件必须位于该项目内")
    config = AeConfig(root)
    if config.load_error:
        parser.error("项目配置 ae.toml 无法解析，请修复后再进行恢复验收")
    disabled = [
        key for key in ("AE_METRICS", "AE_TOKEN_TRACKING")
        if config.get(key).strip() != "1"
    ]
    if disabled:
        parser.error(
            "恢复验收需要逐任务用量记录，请检查项目 ae.toml 和环境变量，启用"
            + "、".join(disabled)
        )
    adapter = plugin / "scripts" / "ae-host-run"
    runner = plugin / "scripts" / "ae-run"
    if not adapter.is_file() or not runner.is_file():
        parser.error("插件缺少适配器或 CLI runner")

    adapter_command = [
        str(adapter), "--project-root", str(root), "--output", str(output),
        "--expect-build-id", args.expect_build_id,
        "--max-runtime-seconds", str(args.max_runtime_seconds),
        "--max-idle-seconds", str(args.max_idle_seconds),
        "--max-coordinator-polls", "8", "--max-protocol-refusals", "2",
        "--auto-resume", "--max-resumes", "8", "--", *command,
    ]
    stdout_path = root / "adapter.stdout.txt"
    stderr_path = root / "adapter.stderr.txt"
    if stdout_path.exists() or stderr_path.exists():
        parser.error("适配器日志路径已存在；请使用新的独立项目目录")
    with stdout_path.open("x", encoding="utf-8") as stdout_file, stderr_path.open(
        "x", encoding="utf-8"
    ) as stderr_file:
        adapter_env = os.environ.copy()
        if args.host == "claude-code":
            adapter_env["AE_CLAUDE_RECOVERY_STREAM"] = "1"
        process = subprocess.Popen(
            adapter_command, cwd=root, env=adapter_env,
            stdin=subprocess.DEVNULL, stdout=stdout_file, stderr=stderr_file,
            text=True,
        )

    lease_store = HostRunLeaseStore(root)

    def observe() -> Mapping[str, Any]:
        try:
            lease = lease_store.load()
        except HostRunLeaseError:
            return {}
        if lease is None or lease.build_id != args.expect_build_id or (
            lease.platform != args.host
        ):
            return {}
        environment = os.environ.copy()
        environment["AE_HOST_PLATFORM"] = args.host
        environment.pop("CODEX_SESSION_ID", None)
        environment.pop("CLAUDE_CODE_SESSION_ID", None)
        environment.pop("CLAUDE_SESSION_ID", None)
        session_key = (
            "CLAUDE_CODE_SESSION_ID" if args.host == "claude-code"
            else "CODEX_SESSION_ID"
        )
        environment[session_key] = lease.host_session_id
        completed = subprocess.run(
            [str(runner), "dev-loop", "--status", "--format", "json",
             "--project-root", str(root)],
            cwd=root, env=environment, capture_output=True, text=True,
            timeout=15, check=False,
        )
        if completed.returncode != 0:
            return {}
        try:
            value = json.loads(completed.stdout.strip().splitlines()[-1])
        except (IndexError, json.JSONDecodeError):
            return {}
        return value if isinstance(value, dict) else {}

    result = run_recovery_feasibility(
        process=process, observe=observe,
        expected_build_id=args.expect_build_id, expected_platform=args.host,
        project_root=root, adapter_output=output,
        observation_timeout=args.observation_timeout,
        progress=lambda message: print(message, file=sys.stderr, flush=True),
    )
    if process.poll() is None:
        result["adapter_pid"] = process.pid
        result["adapter_still_running"] = True
    print(json.dumps(result, ensure_ascii=False), flush=True)
    return 0 if result.get("status") == "stop_confirmed" else 1


if __name__ == "__main__":
    raise SystemExit(_main())


__all__ = ["attempt_recovery_interrupt", "run_recovery_feasibility"]
