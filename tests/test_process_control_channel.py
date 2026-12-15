"""验证 watchdog 通过宿主父进程控制通道停止原生子进程。"""

from __future__ import annotations

import json
import os
import signal
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import pytest

import auto_engineering.host.process_control as process_control
from auto_engineering.host.process_control import main as process_control_main
from tests.subprocess_env import build_test_subprocess_env


@pytest.mark.parametrize("without_unix", [False, True])
def test_stop_request_is_identity_bound_and_parent_owned(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, without_unix: bool,
) -> None:
    launch = ["-m", "auto_engineering.host.process_exec"]
    if without_unix:
        monkeypatch.delattr(socket, "AF_UNIX", raising=False)
        launch = ["-c", (
            "import socket; del socket.AF_UNIX; "
            "from auto_engineering.host.process_exec import main; raise SystemExit(main())"
        )]
    identity_path = tmp_path / "host.identity"
    with tempfile.TemporaryDirectory(prefix="ae-pc-", dir="/tmp") as control_dir:
        control_socket = Path(control_dir) / "host.sock"
        controller = subprocess.Popen(
            [
                sys.executable,
                *launch,
                str(identity_path),
                str(control_socket),
                str(tmp_path),
                sys.executable,
                "-c",
                "import time; time.sleep(30)",
            ],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
            text=True,
        )
        try:
            def identity_is_ready() -> bool:
                try:
                    lines = identity_path.read_text(encoding="ascii").splitlines()
                    return len(lines) == 2 and bool(lines[0]) and bool(lines[1])
                except (OSError, UnicodeDecodeError):
                    return False

            deadline = time.monotonic() + 5
            while time.monotonic() < deadline:
                if controller.poll() is not None:
                    stderr = controller.stderr.read() if controller.stderr else ""
                    raise AssertionError(f"宿主控制器提前退出：{stderr}")
                if identity_is_ready() and control_socket.exists():
                    break
                time.sleep(0.02)
            assert identity_is_ready()
            assert control_socket.exists()

            identity_lines = identity_path.read_text(encoding="ascii").splitlines()
            assert len(identity_lines) == 2
            host_pid = int(identity_lines[0])
            host_identity = identity_lines[1]
            assert host_pid != controller.pid
            if without_unix:
                port, _ = json.loads(control_socket.read_text(encoding="ascii"))
                with socket.create_connection(("127.0.0.1", port), timeout=2) as client:
                    request = {"expected_identity": host_identity, "marker": "invalid.marker"}
                    client.sendall(json.dumps(request).encode() + b"\n")
                    assert client.recv(1) == b""
                assert not (tmp_path / "invalid.marker").exists()
                assert controller.poll() is None

            assert process_control_main(
                [
                    "terminate",
                    "--control-socket",
                    str(control_socket),
                    "--expected-identity",
                    "wrong-identity",
                    "--marker",
                    str(tmp_path / "wrong.marker"),
                ]
            ) == 75
            assert controller.poll() is None
            controller.send_signal(signal.SIGTERM)
            time.sleep(0.05)
            assert controller.poll() is None

            marker = tmp_path / "stop.marker"
            assert process_control_main(
                [
                    "terminate",
                    "--control-socket",
                    str(control_socket),
                    "--expected-identity",
                    host_identity,
                    "--marker",
                    str(marker),
                ]
            ) == 0
            assert controller.wait(timeout=5) == 143
            assert marker.is_file()
        finally:
            if controller.poll() is None:
                controller.kill()
                controller.wait(timeout=5)
        assert not control_socket.exists()


def test_stop_request_uses_one_timeout_budget_for_connect_and_response(
    monkeypatch,
    tmp_path: Path,
) -> None:
    timeouts: list[float] = []

    class UnresponsiveSocket:
        def __enter__(self):
            return self

        def __exit__(self, *_args: object) -> None:
            return None

        def settimeout(self, timeout: float) -> None:
            timeouts.append(timeout)

        def connect(self, _path: str) -> None:
            return None

        def sendall(self, _payload: bytes) -> None:
            return None

        def recv(self, _size: int) -> bytes:
            raise TimeoutError

    clock = iter((100.0, 108.0))
    monkeypatch.setattr(process_control, "open_control_socket", UnresponsiveSocket)
    monkeypatch.setattr(process_control.time, "monotonic", lambda: next(clock))

    assert not process_control._request_stop(
        tmp_path / "host.sock",
        expected_identity="darwin:123:1:2",
        marker=tmp_path / "stop.marker",
    )
    assert timeouts == [12.0, 4.0]


def test_hard_crashed_controller_does_not_prove_host_child_termination(
    tmp_path: Path,
) -> None:
    """控制器硬退出后，仍存活的宿主不能被误当成已停止。"""

    from auto_engineering.host.process_identity import process_start_identity

    identity_path = tmp_path / "host.identity"
    with tempfile.TemporaryDirectory(prefix="ae-hard-crash-", dir="/tmp") as control_dir:
        control_socket = Path(control_dir) / "host.sock"
        controller = subprocess.Popen(
            [
                sys.executable,
                "-m",
                "auto_engineering.host.process_exec",
                str(identity_path),
                str(control_socket),
                str(tmp_path),
                sys.executable,
                "-c",
                "import time; time.sleep(30)",
            ],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
            text=True,
        )
        host_pid: int | None = None
        host_identity: str | None = None
        try:
            deadline = time.monotonic() + 5
            while time.monotonic() < deadline:
                if controller.poll() is not None:
                    stderr = controller.stderr.read() if controller.stderr else ""
                    raise AssertionError(f"宿主控制器提前退出：{stderr}")
                try:
                    fields = identity_path.read_text(encoding="ascii").splitlines()
                except (OSError, UnicodeDecodeError):
                    fields = []
                if len(fields) == 2 and control_socket.exists():
                    host_pid = int(fields[0])
                    host_identity = fields[1]
                    break
                time.sleep(0.02)
            assert host_pid is not None
            assert host_identity is not None
            assert process_start_identity(host_pid) == host_identity

            controller.kill()
            controller.wait(timeout=5)

            # 父控制器已被强制终止，但它无法回收该子进程；故不能把无
            # Stop Report/控制通道误当成 Owner 终止证明。
            assert process_start_identity(host_pid) == host_identity
            assert control_socket.exists()
            assert process_control_main(
                [
                    "terminate",
                    "--control-socket",
                    str(control_socket),
                    "--expected-identity",
                    host_identity,
                    "--marker",
                    str(tmp_path / "stale-stop.marker"),
                ]
            ) == 75
            assert process_start_identity(host_pid) == host_identity
            if (
                host_pid is not None
                and host_identity is not None
                and process_start_identity(host_pid) == host_identity
            ):
                os.kill(host_pid, signal.SIGTERM)
                deadline = time.monotonic() + 5
                while time.monotonic() < deadline:
                    if process_start_identity(host_pid) != host_identity:
                        break
                    time.sleep(0.02)
                if process_start_identity(host_pid) == host_identity:
                    os.kill(host_pid, signal.SIGKILL)
        finally:
            if controller.poll() is None:
                controller.kill()
                controller.wait(timeout=5)


def test_adapter_stops_and_keeps_lock_when_controller_dies_with_live_host(
    tmp_path: Path,
) -> None:
    """控制器意外退出且宿主仍活时，适配器应有界退出并保留锁。"""

    from auto_engineering.host.process_identity import process_start_identity
    from tests.test_host_process_exit import _save_lease

    _save_lease(tmp_path)
    wrapper = Path(__file__).parents[1] / "scripts" / "ae-host-run"
    host_output = tmp_path / "host-stream.jsonl"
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
    lock_dir = tmp_path / ".ae-state/host-runtime/.adapter-lock"
    host_pid_path = lock_dir / "host.pid"
    host_identity_path = lock_dir / "host.identity"
    host_pid: int | None = None
    host_identity: str | None = None
    controller_pid: int | None = None
    try:
        deadline = time.monotonic() + 45
        while time.monotonic() < deadline and process.poll() is None:
            try:
                host_pid = int(host_pid_path.read_text(encoding="ascii").strip())
                host_identity = host_identity_path.read_text(encoding="ascii").strip()
            except (OSError, ValueError):
                time.sleep(0.05)
                continue
            if process_start_identity(host_pid) == host_identity:
                break
            time.sleep(0.05)
        assert host_pid is not None
        assert host_identity is not None
        assert process_start_identity(host_pid) == host_identity

        controller_query = subprocess.run(
            ["ps", "-o", "ppid=", "-p", str(host_pid)],
            capture_output=True,
            text=True,
            check=True,
        )
        controller_pid = int(controller_query.stdout.strip())
        assert controller_pid != process.pid
        os.kill(controller_pid, signal.SIGKILL)
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline and process_start_identity(controller_pid) is not None:
            time.sleep(0.02)
        assert process_start_identity(controller_pid) is None
        assert process_start_identity(host_pid) == host_identity

        try:
            exit_code = process.wait(timeout=5)
        except subprocess.TimeoutExpired as exc:
            inspected_pids = [process.pid]
            if controller_pid is not None:
                inspected_pids.append(controller_pid)
            if host_pid is not None:
                inspected_pids.append(host_pid)
            process_snapshot = subprocess.run(
                ["ps", "-axo", "pid=,ppid=,state=,command="],
                capture_output=True,
                text=True,
                check=False,
            )
            relevant_processes = [
                line.strip()
                for line in process_snapshot.stdout.splitlines()
                if str(tmp_path) in line
                or "auto_engineering.host.process_control" in line
            ]
            raise AssertionError(
                "适配器在收到 SIGTERM 后未退出；"
                f"wrapper={process.pid}, controller={controller_pid}, host={host_pid}; "
                f"进程现场：{' | '.join(relevant_processes)}"
            ) from exc
        assert exit_code == 75
        assert (lock_dir / "host.pid").is_file()
        assert (lock_dir / "host.identity").read_text(encoding="ascii").strip() == host_identity
        assert process_start_identity(host_pid) == host_identity
        assert not (tmp_path / ".ae-state/host-runtime/stop-reports").exists()

        marker = tmp_path / "second-host-started"
        second_host = subprocess.run(
            [
                str(wrapper),
                "--project-root", str(tmp_path),
                "--output", str(tmp_path / "second-host-stream.jsonl"),
                "--", sys.executable, "-c",
                f"from pathlib import Path; Path({str(marker)!r}).touch()",
            ],
            cwd=tmp_path,
            env=build_test_subprocess_env(),
            capture_output=True,
            text=True,
            check=False,
            timeout=10,
        )
        assert second_host.returncode == 75, second_host.stderr
        assert "仍在运行" in second_host.stderr
        assert not marker.exists()
    finally:
        if process.poll() is None:
            process.kill()
            process.wait(timeout=5)
        if (
            host_pid is not None
            and host_identity is not None
            and process_start_identity(host_pid) == host_identity
        ):
            os.kill(host_pid, signal.SIGTERM)
            deadline = time.monotonic() + 5
            while time.monotonic() < deadline:
                if process_start_identity(host_pid) != host_identity:
                    break
                time.sleep(0.02)
            if process_start_identity(host_pid) == host_identity:
                os.kill(host_pid, signal.SIGKILL)
        stdout, stderr = process.communicate(timeout=5)
        assert "HOST_ADAPTER_STATE_PRESERVED" in stderr, stdout
