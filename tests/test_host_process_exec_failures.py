"""宿主启动和进程身份落盘失败必须有界、 fail closed 并回收子进程。"""

from __future__ import annotations

import signal
import subprocess
from pathlib import Path
from typing import cast

import pytest

from auto_engineering.host import process_exec


class _Child:
    def __init__(self) -> None:
        self.pid = 24680
        self.returncode: int | None = None
        self.signals: list[int] = []

    def poll(self) -> int | None:
        return self.returncode

    def send_signal(self, signum: int) -> None:
        self.signals.append(signum)
        self.returncode = 0

    def wait(self, timeout: float) -> int:
        assert timeout == process_exec._TERMINATE_GRACE_SECONDS
        if self.returncode is None:
            self.returncode = 0
        return self.returncode

    def kill(self) -> None:
        self.returncode = -9


class _Listener:
    def __init__(self) -> None:
        self.closed = False

    def bind(self, address: str) -> None:
        Path(address).touch()

    def listen(self, _backlog: int) -> None:
        return None

    def settimeout(self, _timeout: float) -> None:
        return None

    def close(self) -> None:
        self.closed = True


def _patch_listener(monkeypatch: pytest.MonkeyPatch, listener: _Listener) -> None:
    monkeypatch.setattr(process_exec.socket, "socket", lambda *_args: listener)
    monkeypatch.setattr(process_exec.signal, "signal", lambda *_args: None)


def _main_args(tmp_path: Path) -> list[str]:
    marker_root = tmp_path / "markers"
    marker_root.mkdir()
    return [
        str(tmp_path / "host.identity"),
        str(tmp_path / "host-control.sock"),
        str(marker_root),
        "definitely-missing-host-command",
    ]


def test_identity_write_fails_closed_when_process_identity_is_unavailable(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    identity_path = tmp_path / "host.identity"
    monkeypatch.setattr(process_exec, "process_start_identity", lambda _pid: None)

    result = process_exec._write_identity(
        identity_path, cast(subprocess.Popen[bytes], _Child())
    )

    assert result is None
    assert not identity_path.exists()


def test_identity_write_rejects_symlink_without_changing_target(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    identity_path = tmp_path / "host.identity"
    target = tmp_path / "preserved.txt"
    target.write_text("keep", encoding="utf-8")
    identity_path.symlink_to(target)
    monkeypatch.setattr(
        process_exec, "process_start_identity", lambda _pid: "darwin:24680:1:2"
    )

    result = process_exec._write_identity(
        identity_path, cast(subprocess.Popen[bytes], _Child())
    )

    assert result is None
    assert target.read_text(encoding="utf-8") == "keep"
    assert identity_path.is_symlink()


def test_identity_write_maps_open_failure_to_unavailable(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    identity_path = tmp_path / "host.identity"
    original_open = Path.open
    monkeypatch.setattr(
        process_exec, "process_start_identity", lambda _pid: "darwin:24680:1:2"
    )

    def fail_identity_open(
        path: Path,
        mode: str = "r",
        buffering: int = -1,
        encoding: str | None = None,
        errors: str | None = None,
        newline: str | None = None,
    ):
        if path == identity_path:
            raise PermissionError("simulated identity file permission failure")
        return original_open(path, mode, buffering, encoding, errors, newline)

    monkeypatch.setattr(Path, "open", fail_identity_open)

    result = process_exec._write_identity(
        identity_path, cast(subprocess.Popen[bytes], _Child())
    )

    assert result is None
    assert not identity_path.exists()


def test_main_reports_host_launch_failure_and_removes_control_socket(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    listener = _Listener()
    _patch_listener(monkeypatch, listener)

    def fail_launch(*_args: object, **_kwargs: object) -> subprocess.Popen[bytes]:
        raise FileNotFoundError("simulated missing host executable")

    monkeypatch.setattr(process_exec.subprocess, "Popen", fail_launch)
    args = _main_args(tmp_path)
    control_socket = Path(args[1])

    result = process_exec.main(args)

    assert result == 127
    assert "HOST_PROCESS_LAUNCH_FAILED" in capsys.readouterr().err
    assert listener.closed
    assert not control_socket.exists()


def test_main_stops_child_if_identity_cannot_be_written(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    listener = _Listener()
    child = _Child()
    _patch_listener(monkeypatch, listener)
    monkeypatch.setattr(
        process_exec.subprocess, "Popen", lambda *_args, **_kwargs: child
    )
    monkeypatch.setattr(process_exec, "process_start_identity", lambda _pid: None)
    args = _main_args(tmp_path)
    control_socket = Path(args[1])

    result = process_exec.main(args)

    assert result == 75
    assert "HOST_PROCESS_IDENTITY_WRITE_FAILED" in capsys.readouterr().err
    assert child.signals == [signal.SIGTERM]
    assert child.poll() == 0
    assert listener.closed
    assert not control_socket.exists()


def test_main_stops_child_and_cleans_socket_when_accept_fails(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    listener = _Listener()
    child = _Child()
    _patch_listener(monkeypatch, listener)

    def fail_accept() -> tuple[object, None]:
        raise OSError("simulated control-channel failure")

    monkeypatch.setattr(listener, "accept", fail_accept, raising=False)
    monkeypatch.setattr(
        process_exec.subprocess, "Popen", lambda *_args, **_kwargs: child
    )
    monkeypatch.setattr(
        process_exec, "process_start_identity", lambda _pid: "darwin:24680:1:2"
    )
    args = _main_args(tmp_path)
    identity_path = Path(args[0])
    control_socket = Path(args[1])

    result = process_exec.main(args)

    assert result == 75
    assert "HOST_PROCESS_CONTROL_FAILED" in capsys.readouterr().err
    assert child.signals == [signal.SIGTERM]
    assert child.poll() == 0
    assert identity_path.is_file()
    assert listener.closed
    assert not control_socket.exists()


def test_main_rejects_resume_without_original_session_binding(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setenv("AE_HOST_ADAPTER_RESUME", "1")
    monkeypatch.setenv("AE_INVOCATION_PROJECT_ROOT", str(tmp_path))
    monkeypatch.delenv("AE_HOST_ADAPTER_SESSION_RUN_ID", raising=False)

    def unexpected_launch(*_args: object, **_kwargs: object) -> subprocess.Popen[bytes]:
        raise AssertionError("宿主未绑定原会话时不得启动子进程")

    monkeypatch.setattr(process_exec.subprocess, "Popen", unexpected_launch)
    args = _main_args(tmp_path)

    result = process_exec.main(args)

    assert result == 75
    assert "HOST_SESSION_BINDING_UNAVAILABLE" in capsys.readouterr().err
    assert not Path(args[1]).exists()
