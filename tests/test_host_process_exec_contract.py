"""宿主进程恢复与本地停止通道必须拒绝不完整或越权输入。"""

from __future__ import annotations

import json
import os
import socket
import subprocess
from pathlib import Path
from typing import BinaryIO, cast

import pytest

from auto_engineering.host import process_exec


@pytest.mark.parametrize(
    ("command", "session_id"),
    [
        ([], "session"),
        (["codex", "exec"], ""),
        (["codex", "exec"], "bad\x00session"),
        (["codex", "--version"], "session"),
        (["codex", "exec", "--json", "exec"], "session"),
        (["codex", "exec", "resume", "old-session"], "session"),
    ],
)
def test_resume_command_rejects_invalid_command_or_session(
    command: list[str], session_id: str
) -> None:
    with pytest.raises(ValueError, match="HOST_RESUME_COMMAND_INVALID"):
        process_exec.resume_codex_command(command, session_id)


def _read_request_from_bytes(payload: bytes) -> dict[str, object] | None:
    reader, writer = socket.socketpair()
    try:
        writer.sendall(payload)
        writer.shutdown(socket.SHUT_WR)
        return process_exec._read_request(reader)
    finally:
        reader.close()
        writer.close()


@pytest.mark.parametrize("payload", [b"not json\n", b"[]\n", b"\xff\n"])
def test_control_request_rejects_malformed_or_non_object_json(payload: bytes) -> None:
    assert _read_request_from_bytes(payload) is None


def test_control_request_rejects_message_larger_than_limit() -> None:
    payload = b"x" * (process_exec._MAX_CONTROL_MESSAGE_BYTES + 1)

    assert _read_request_from_bytes(payload) is None


def test_control_request_accepts_one_json_object() -> None:
    assert _read_request_from_bytes(b'{"marker":"stop","expected_identity":"id"}\n') == {
        "marker": "stop",
        "expected_identity": "id",
    }


class _Child:
    stdin: BinaryIO | None = None

    def __init__(
        self,
        returncode: int | None = None,
        *,
        signal_error: OSError | None = None,
        wait_failures: tuple[BaseException, ...] = (),
        kill_error: OSError | None = None,
    ) -> None:
        self.returncode = returncode
        self.signal_error = signal_error
        self.wait_failures = list(wait_failures)
        self.kill_error = kill_error
        self.signals: list[int] = []
        self.wait_timeouts: list[float] = []
        self.killed = False

    def poll(self) -> int | None:
        return self.returncode

    def send_signal(self, signum: int) -> None:
        self.signals.append(signum)
        if self.signal_error is not None:
            self.returncode = 0
            raise self.signal_error

    def wait(self, timeout: float) -> int:
        self.wait_timeouts.append(timeout)
        if self.wait_failures:
            raise self.wait_failures.pop(0)
        if self.returncode is None:
            self.returncode = 0
        return self.returncode

    def kill(self) -> None:
        self.killed = True
        if self.kill_error is not None:
            raise self.kill_error
        self.returncode = -9


def test_claude_recovery_stream_preserves_prompt_and_only_changes_first_attempt() -> None:
    command = ["claude", "--session-id", "new", "-p", "--output-format", "stream-json",
               "/auto-engineering:dev-loop 测试\n第二行"]
    argv, data = process_exec._claude_stream_command(command)
    assert argv == [*command[:-1], "--input-format", "stream-json"]
    assert json.loads(data)["message"]["content"] == command[-1]
    assert data.count(b"\n") == 1
    separated = [*command[:-1], "--", command[-1]]
    assert process_exec._claude_stream_command(separated) == (argv, data)
    for other in (["codex", "exec"], ["claude", "--resume", *command[2:]], command[:-1]):
        assert process_exec._claude_stream_command(other) == (other, b"")


@pytest.mark.parametrize("case", ["success", "closed", "timeout"])
def test_claude_interrupt_waits_for_receipt_or_falls_back(case: str) -> None:
    child = _Child(wait_failures=(subprocess.TimeoutExpired("claude", 1),) if case == "timeout" else ())
    read_fd, write_fd = os.pipe()
    with os.fdopen(read_fd, "rb") as reader, os.fdopen(write_fd, "wb", buffering=0) as writer:
        child.stdin = writer
        if case == "closed":
            reader.close()
        assert process_exec._stop_child(cast(subprocess.Popen[bytes], child))
        if case != "closed":
            writer.close()
            assert json.loads(reader.read())["request"] == {"subtype": "interrupt"}
        assert len(child.signals) == (0 if case == "success" else 1)


def test_stop_child_returns_when_child_is_already_exited() -> None:
    child = _Child(returncode=0)

    assert process_exec._stop_child(cast(subprocess.Popen[bytes], child))
    assert child.signals == []


def test_stop_child_waits_after_sending_terminate() -> None:
    child = _Child()

    assert process_exec._stop_child(cast(subprocess.Popen[bytes], child))
    assert child.signals == [process_exec.signal.SIGTERM]
    assert child.wait_timeouts == [process_exec._TERMINATE_GRACE_SECONDS]


def test_stop_child_kills_when_grace_period_expires() -> None:
    child = _Child(
        wait_failures=(
            subprocess.TimeoutExpired("host", process_exec._TERMINATE_GRACE_SECONDS),
        )
    )

    assert process_exec._stop_child(cast(subprocess.Popen[bytes], child))
    assert child.killed
    assert child.wait_timeouts == [
        process_exec._TERMINATE_GRACE_SECONDS,
        process_exec._TERMINATE_GRACE_SECONDS,
    ]


def test_stop_child_fails_closed_when_kill_fails() -> None:
    child = _Child(
        wait_failures=(
            subprocess.TimeoutExpired("host", process_exec._TERMINATE_GRACE_SECONDS),
        ),
        kill_error=OSError("simulated kill failure"),
    )

    assert not process_exec._stop_child(cast(subprocess.Popen[bytes], child))


def test_stop_child_accepts_process_that_exits_during_signal() -> None:
    child = _Child(signal_error=ProcessLookupError())

    assert process_exec._stop_child(cast(subprocess.Popen[bytes], child))


def _handle_request(
    request: dict[str, object],
    child: _Child,
    marker_root: Path,
    *,
    owned_markers: dict[str, tuple[int, int]] | None = None,
) -> dict[str, object]:
    reader, writer = socket.socketpair()
    try:
        writer.sendall(json.dumps(request).encode("utf-8") + b"\n")
        registry = owned_markers if owned_markers is not None else {}
        process_exec._handle_request(
            reader,
            cast(subprocess.Popen[bytes], child),
            "expected-id",
            marker_root,
            registry,
        )
        response = writer.recv(1024)
        return json.loads(response)
    finally:
        reader.close()
        writer.close()


def test_stop_request_with_wrong_identity_does_not_touch_child_or_marker(
    tmp_path: Path,
) -> None:
    marker_root = tmp_path / "markers"
    marker_root.mkdir()
    child = _Child()

    response = _handle_request(
        {"expected_identity": "wrong-id", "marker": "stop.marker"},
        child,
        marker_root,
    )

    assert response == {"stopped": False, "error": "identity_mismatch"}
    assert child.poll() is None
    assert not (marker_root / "stop.marker").exists()


@pytest.mark.parametrize("marker_name", ["", "../stop.marker", "nested/stop.marker"])
def test_stop_request_rejects_marker_outside_marker_root(
    tmp_path: Path, marker_name: str
) -> None:
    marker_root = tmp_path / "markers"
    marker_root.mkdir()
    child = _Child()

    response = _handle_request(
        {"expected_identity": "expected-id", "marker": marker_name},
        child,
        marker_root,
    )

    assert response == {"stopped": False, "error": "marker_invalid"}
    assert child.poll() is None
    assert list(marker_root.iterdir()) == []


def test_stop_request_rejects_existing_marker_without_stopping_child(
    tmp_path: Path,
) -> None:
    marker_root = tmp_path / "markers"
    marker_root.mkdir()
    marker = marker_root / "stop.marker"
    marker.write_text("existing", encoding="utf-8")
    child = _Child()

    response = _handle_request(
        {"expected_identity": "expected-id", "marker": marker.name},
        child,
        marker_root,
    )

    assert response == {"stopped": False, "error": "marker_unsafe"}
    assert marker.read_text(encoding="utf-8") == "existing"
    assert child.poll() is None


def test_stop_request_retries_only_a_marker_owned_by_this_controller(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    marker_root = tmp_path / "markers"
    marker_root.mkdir()
    child = _Child()
    owned_markers: dict[str, tuple[int, int]] = {}
    stop_results = iter((False, True))
    monkeypatch.setattr(process_exec, "_stop_child", lambda _child: next(stop_results))
    request = {"expected_identity": "expected-id", "marker": "stop.marker"}

    first = _handle_request(request, child, marker_root, owned_markers=owned_markers)
    second = _handle_request(request, child, marker_root, owned_markers=owned_markers)

    assert first == {"stopped": False}
    assert second == {"stopped": True}
    assert owned_markers["stop.marker"]


def test_stop_request_reports_child_already_stopped(tmp_path: Path) -> None:
    marker_root = tmp_path / "markers"
    marker_root.mkdir()

    response = _handle_request(
        {"expected_identity": "expected-id", "marker": "stop.marker"},
        _Child(returncode=0),
        marker_root,
    )

    assert response == {"stopped": True}
    assert not (marker_root / "stop.marker").exists()


def test_stop_request_reports_marker_write_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    marker_root = tmp_path / "markers"
    marker_root.mkdir()
    marker = marker_root / "stop.marker"
    original_open = process_exec.os.open

    def fail_marker_open(path: str | os.PathLike[str], flags: int, mode: int = 0o777) -> int:
        if path == marker:
            raise OSError("simulated marker write failure")
        return original_open(path, flags, mode)

    monkeypatch.setattr(process_exec.os, "open", fail_marker_open)
    child = _Child()

    response = _handle_request(
        {"expected_identity": "expected-id", "marker": marker.name},
        child,
        marker_root,
    )

    assert response == {"stopped": False, "error": "stop_request_failed"}
    assert child.poll() is None
    assert child.signals == []


@pytest.mark.parametrize(("returncode", "shell_code"), [(0, 0), (7, 7), (-15, 143)])
def test_process_exit_code_uses_shell_signal_convention(
    returncode: int, shell_code: int
) -> None:
    assert process_exec._shell_exit_code(returncode) == shell_code
