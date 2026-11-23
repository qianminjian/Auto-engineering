"""宿主进程身份必须绑定 PID 的真实创建时间。"""

from __future__ import annotations

import ctypes
import json
import subprocess
import sys
import tempfile
from pathlib import Path
from types import SimpleNamespace

import pytest

import auto_engineering.host.process_exec as process_exec
import auto_engineering.host.process_identity as process_identity
from auto_engineering.host.process_exec import main as process_exec_main


def test_linux_identity_reads_starttime_after_comm_with_spaces_and_parentheses(
    tmp_path: Path,
) -> None:
    proc_root = tmp_path / "proc"
    process_dir = proc_root / "321"
    process_dir.mkdir(parents=True)
    fields = ["S", "1"] + ["0"] * 17 + ["987654"]
    (process_dir / "stat").write_text(
        f"321 (host process ) with spaces) {' '.join(fields)}\n",
        encoding="ascii",
    )

    assert process_identity._linux_process_start_identity(321, proc_root) == (
        "linux:321:987654"
    )


def test_linux_identity_rejects_missing_or_malformed_process_stat(tmp_path: Path) -> None:
    proc_root = tmp_path / "proc"
    (proc_root / "321").mkdir(parents=True)
    assert process_identity._linux_process_start_identity(321, proc_root) is None
    (proc_root / "321" / "stat").write_text("321 (broken) S 1\n", encoding="ascii")
    assert process_identity._linux_process_start_identity(321, proc_root) is None


def test_linux_identity_rejects_stat_without_closing_parenthesis(
    tmp_path: Path,
) -> None:
    process_dir = tmp_path / "proc" / "321"
    process_dir.mkdir(parents=True)
    (process_dir / "stat").write_text("321 malformed stat", encoding="ascii")

    assert process_identity._linux_process_start_identity(321, tmp_path / "proc") is None


def test_darwin_identity_reads_matching_pid_and_start_time() -> None:
    class ProcPidInfo:
        argtypes: object
        restype: object

        def __call__(
            self,
            pid: int,
            _flavor: int,
            _argument: int,
            info_pointer: object,
            _size: int,
        ) -> int:
            info = ctypes.cast(
                info_pointer,
                ctypes.POINTER(process_identity._ProcBsdInfo),
            ).contents
            info.pbi_pid = pid
            info.pbi_start_tvsec = 123
            info.pbi_start_tvusec = 456
            return ctypes.sizeof(info)

    library = SimpleNamespace(proc_pidinfo=ProcPidInfo())

    assert process_identity._darwin_process_start_identity(321, library) == (
        "darwin:321:123:456"
    )


@pytest.mark.parametrize(("returned_pid", "returned_size"), [(654, None), (321, 0)])
def test_darwin_identity_rejects_mismatched_process_info(
    returned_pid: int,
    returned_size: int | None,
) -> None:
    class ProcPidInfo:
        argtypes: object
        restype: object

        def __call__(self, pid, _flavor, _argument, info_pointer, _size):
            info = ctypes.cast(
                info_pointer,
                ctypes.POINTER(process_identity._ProcBsdInfo),
            ).contents
            info.pbi_pid = returned_pid
            return ctypes.sizeof(info) if returned_size is None else returned_size

    library = SimpleNamespace(proc_pidinfo=ProcPidInfo())

    assert process_identity._darwin_process_start_identity(321, library) is None


def test_darwin_identity_fails_closed_when_libproc_symbol_is_missing() -> None:
    assert process_identity._darwin_process_start_identity(
        321, SimpleNamespace()
    ) is None


def test_windows_identity_uses_process_creation_filetime(monkeypatch) -> None:
    requested: list[tuple[int, bool, int]] = []
    closed: list[int] = []
    loader_calls: list[tuple[str, bool]] = []

    def open_process(access: int, inherit: bool, pid: int) -> int:
        requested.append((access, inherit, pid))
        return 0x1234

    def get_process_times(
        handle: int, creation_pointer: object, *_: object,
    ) -> int:
        assert handle == 0x1234
        creation = ctypes.cast(
            creation_pointer, ctypes.POINTER(process_identity._FileTime),
        ).contents
        creation.dwLowDateTime = 0x89ABCDEF
        creation.dwHighDateTime = 0x01234567
        return 1

    def close_handle(handle: int) -> int:
        closed.append(handle)
        return 1

    kernel32 = SimpleNamespace(
        OpenProcess=open_process,
        GetProcessTimes=get_process_times,
        CloseHandle=close_handle,
    )
    monkeypatch.setitem(
        ctypes.__dict__,
        "WinDLL",
        lambda name, use_last_error: (
            loader_calls.append((name, use_last_error)) or kernel32
        ),
    )

    identity = process_identity._windows_process_start_identity(321)

    assert identity == "windows:321:81985529216486895"
    assert loader_calls == [("kernel32", True)]
    assert requested == [(0x1000, False, 321)]
    assert closed == [0x1234]


def test_windows_identity_fails_closed_when_process_time_query_fails() -> None:
    closed: list[int] = []
    kernel32 = SimpleNamespace(
        OpenProcess=lambda *_: 0x1234,
        GetProcessTimes=lambda *_: 0,
        CloseHandle=lambda handle: closed.append(handle) or 1,
    )

    assert process_identity._windows_process_start_identity(321, kernel32) is None
    assert closed == [0x1234]


def test_windows_identity_closes_handle_when_process_time_query_raises() -> None:
    closed: list[int] = []

    def get_process_times(*_args: object) -> int:
        raise OSError("process metadata unavailable")

    kernel32 = SimpleNamespace(
        OpenProcess=lambda *_: 0x1234,
        GetProcessTimes=get_process_times,
        CloseHandle=lambda handle: closed.append(handle) or 1,
    )

    assert process_identity._windows_process_start_identity(321, kernel32) is None
    assert closed == [0x1234]


def test_windows_identity_fails_closed_when_handle_close_fails() -> None:
    kernel32 = SimpleNamespace(
        OpenProcess=lambda *_: 0x1234,
        GetProcessTimes=lambda *_: 1,
        CloseHandle=lambda *_: 0,
    )

    assert process_identity._windows_process_start_identity(321, kernel32) is None


def test_windows_identity_returns_none_when_process_cannot_be_opened() -> None:
    kernel32 = SimpleNamespace(
        OpenProcess=lambda *_: 0,
        GetProcessTimes=lambda *_: pytest.fail("must not query a missing handle"),
        CloseHandle=lambda *_: pytest.fail("must not close a missing handle"),
    )

    assert process_identity._windows_process_start_identity(321, kernel32) is None


def test_windows_identity_returns_none_when_native_loader_is_unavailable(
    monkeypatch,
) -> None:
    monkeypatch.delitem(ctypes.__dict__, "WinDLL", raising=False)

    assert process_identity._windows_process_start_identity(321) is None


def test_windows_identity_fails_closed_when_native_api_is_incomplete() -> None:
    kernel32 = SimpleNamespace(OpenProcess=lambda *_: 0x1234)

    assert process_identity._windows_process_start_identity(321, kernel32) is None


def test_windows_identity_returns_none_when_handle_close_raises() -> None:
    def close_handle(_handle: int) -> int:
        raise OSError("handle cleanup failed")

    kernel32 = SimpleNamespace(
        OpenProcess=lambda *_: 0x1234,
        GetProcessTimes=lambda *_: 1,
        CloseHandle=close_handle,
    )

    assert process_identity._windows_process_start_identity(321, kernel32) is None


@pytest.mark.parametrize(
    ("wait_result", "expected"),
    [(0, False), (0x102, True), (0xFFFFFFFF, None)],
)
def test_windows_liveness_uses_zero_timeout_process_handle(
    wait_result: int, expected: bool | None,
) -> None:
    calls: list[tuple[object, ...]] = []
    closed: list[int] = []
    kernel32 = SimpleNamespace(
        OpenProcess=lambda access, inherit, pid: calls.append(
            ("open", access, inherit, pid)
        ) or 0x1234,
        WaitForSingleObject=lambda handle, timeout: calls.append(
            ("wait", handle, timeout)
        ) or wait_result,
        CloseHandle=lambda handle: closed.append(handle) or 1,
    )

    assert process_identity._windows_process_is_running(321, kernel32) is expected
    assert calls == [("open", 0x00100000, False, 321), ("wait", 0x1234, 0)]
    assert closed == [0x1234]


def test_windows_liveness_does_not_claim_exit_when_process_cannot_be_opened() -> None:
    kernel32 = SimpleNamespace(
        OpenProcess=lambda *_: 0,
        GetLastError=lambda: 5,
    )

    assert process_identity._windows_process_is_running(321, kernel32) is None


def test_windows_liveness_fails_closed_when_handle_close_fails() -> None:
    kernel32 = SimpleNamespace(
        OpenProcess=lambda *_: 0x1234,
        WaitForSingleObject=lambda *_: 0x102,
        CloseHandle=lambda *_: 0,
    )

    assert process_identity._windows_process_is_running(321, kernel32) is None


def test_windows_liveness_fails_closed_when_handle_close_raises() -> None:
    def close_handle(_handle: int) -> int:
        raise OSError("handle cleanup failed")

    kernel32 = SimpleNamespace(
        OpenProcess=lambda *_: 0x1234,
        WaitForSingleObject=lambda *_: 0x102,
        CloseHandle=close_handle,
    )

    assert process_identity._windows_process_is_running(321, kernel32) is None


def test_windows_liveness_returns_unknown_when_native_loader_is_unavailable(
    monkeypatch,
) -> None:
    monkeypatch.delitem(ctypes.__dict__, "WinDLL", raising=False)

    assert process_identity._windows_process_is_running(321) is None


def test_windows_liveness_returns_unknown_when_last_error_api_is_missing(
    monkeypatch,
) -> None:
    kernel32 = SimpleNamespace(
        OpenProcess=lambda *_: 0,
        WaitForSingleObject=lambda *_: 0,
        CloseHandle=lambda *_: 1,
    )
    monkeypatch.setitem(ctypes.__dict__, "WinDLL", lambda *_args, **_kwargs: kernel32)
    monkeypatch.delitem(ctypes.__dict__, "get_last_error", raising=False)

    assert process_identity._windows_process_is_running(321) is None


def test_windows_liveness_returns_unknown_when_last_error_lookup_raises() -> None:
    kernel32 = SimpleNamespace(
        OpenProcess=lambda *_: 0,
        WaitForSingleObject=lambda *_: 0,
        CloseHandle=lambda *_: 1,
    )

    assert process_identity._windows_process_is_running(321, kernel32) is None


def test_windows_liveness_closes_handle_when_wait_query_raises() -> None:
    closed: list[int] = []

    def wait_for_single_object(*_args: object) -> int:
        raise OSError("wait query failed")

    kernel32 = SimpleNamespace(
        OpenProcess=lambda *_: 0x1234,
        WaitForSingleObject=wait_for_single_object,
        CloseHandle=lambda handle: closed.append(handle) or 1,
    )

    assert process_identity._windows_process_is_running(321, kernel32) is None
    assert closed == [0x1234]


def test_windows_liveness_recognizes_missing_pid_from_invalid_parameter() -> None:
    kernel32 = SimpleNamespace(
        OpenProcess=lambda *_: 0,
        GetLastError=lambda: 87,
        WaitForSingleObject=lambda *_: 0,
        CloseHandle=lambda *_: 1,
    )

    assert process_identity._windows_process_is_running(321, kernel32) is False


def test_process_identity_routes_windows_to_native_provider(monkeypatch) -> None:
    monkeypatch.setattr(process_identity.sys, "platform", "win32")
    monkeypatch.setattr(
        process_identity, "_windows_process_start_identity",
        lambda pid: f"windows:{pid}:42",
    )

    assert process_identity.process_start_identity(321) == "windows:321:42"


def test_process_liveness_routes_windows_to_native_provider(monkeypatch) -> None:
    monkeypatch.setattr(process_identity.sys, "platform", "win32")
    monkeypatch.setattr(process_identity, "_windows_process_is_running", lambda pid: pid == 321)

    assert process_identity.process_is_running(321) is True
    assert process_identity.process_is_running(654) is False
    assert process_identity.process_is_running(True) is None


@pytest.mark.parametrize(
    ("error", "expected"),
    [
        (None, True),
        (ProcessLookupError(), False),
        (PermissionError(), True),
        (OSError(), None),
    ],
    ids=("alive", "missing", "permission-limited", "unknown-error"),
)
def test_unix_process_liveness_maps_os_kill_results_conservatively(
    monkeypatch,
    error: OSError | None,
    expected: bool | None,
) -> None:
    monkeypatch.setattr(process_identity.sys, "platform", "darwin")

    def check_process(_pid: int, _signal: int) -> None:
        if error is not None:
            raise error

    monkeypatch.setattr(process_identity.os, "kill", check_process)

    assert process_identity.process_is_running(321) is expected


def test_process_liveness_returns_unknown_on_unsupported_platform(monkeypatch) -> None:
    monkeypatch.setattr(process_identity.sys, "platform", "freebsd")

    assert process_identity.process_is_running(321) is None


def test_process_identity_routes_linux_to_proc_provider(monkeypatch) -> None:
    monkeypatch.setattr(process_identity.sys, "platform", "linux")
    monkeypatch.setattr(
        process_identity,
        "_linux_process_start_identity",
        lambda pid: f"linux:{pid}:42",
    )

    assert process_identity.process_start_identity(321) == "linux:321:42"


def test_process_identity_returns_unknown_on_unsupported_platform(monkeypatch) -> None:
    monkeypatch.setattr(process_identity.sys, "platform", "freebsd")

    assert process_identity.process_start_identity(321) is None


def test_process_identity_cli_returns_unavailable_exit_code(monkeypatch) -> None:
    monkeypatch.setattr(process_identity, "process_start_identity", lambda _pid: None)

    with pytest.raises(SystemExit) as exit_error:
        process_identity.main(["321"])

    assert exit_error.value.code == 75


def test_process_identity_cli_prints_resolved_identity(monkeypatch, capsys) -> None:
    monkeypatch.setattr(
        process_identity,
        "process_start_identity",
        lambda pid: f"linux:{pid}:42",
    )

    assert process_identity.main(["321"]) == 0
    assert capsys.readouterr().out == "linux:321:42\n"


def test_process_identity_rejects_invalid_pid() -> None:
    assert process_identity.process_start_identity(0) is None
    assert process_identity.process_start_identity(True) is None


def test_process_exec_selects_platform_supported_signals_and_spawn_options() -> None:
    assert process_exec._signal_names("win32") == ("SIGINT", "SIGTERM")
    assert not process_exec._uses_posix_child_signal_reset("win32")
    assert process_exec._signal_names("darwin") == (
        "SIGHUP", "SIGINT", "SIGQUIT", "SIGTERM",
    )
    assert process_exec._uses_posix_child_signal_reset("darwin")


def test_process_exec_records_identity_before_replacing_it_with_host(
    tmp_path: Path,
) -> None:
    identity_path = tmp_path / "host.identity"
    with tempfile.TemporaryDirectory(prefix="ae-pi-", dir="/tmp") as control_dir:
        control_socket = Path(control_dir) / "host.sock"
        result = subprocess.run(
            [
                sys.executable,
                "-m",
                "auto_engineering.host.process_exec",
                str(identity_path),
                str(control_socket),
                str(tmp_path),
                sys.executable,
                "-c",
                "import json, os; print(json.dumps({'pid': os.getpid()}))",
            ],
            capture_output=True,
            text=True,
            check=False,
        )
        assert not control_socket.exists()

    assert result.returncode == 0, result.stderr
    identity_lines = identity_path.read_text(encoding="ascii").splitlines()
    recorded_pid = int(identity_lines[0])
    identity = identity_lines[1]
    emitted_pid = json.loads(result.stdout)["pid"]
    assert recorded_pid == emitted_pid
    assert identity.startswith(f"{sys.platform}:{recorded_pid}:")


def test_process_exec_refuses_to_overwrite_identity_file(tmp_path: Path) -> None:
    identity_path = tmp_path / "host.identity"
    control_socket = tmp_path / "host-control.sock"
    identity_path.write_text("existing\n", encoding="ascii")
    before = identity_path.read_bytes()

    assert process_exec_main(
        [
            str(identity_path),
            str(control_socket),
            str(tmp_path),
            sys.executable,
            "-c",
            "pass",
        ]
    ) == 75
    assert identity_path.read_bytes() == before


def test_process_exec_preserves_control_path_created_during_bind_race(
    tmp_path: Path, monkeypatch,
) -> None:
    identity_path = tmp_path / "host.identity"
    control_socket = tmp_path / "host-control.sock"
    competitor_bytes = b"owned by another process"

    class CompetingSocket:
        def bind(self, _: str) -> None:
            control_socket.write_bytes(competitor_bytes)
            raise OSError("address already in use")

        def close(self) -> None:
            return None

    monkeypatch.setattr(process_exec.socket, "socket", lambda *_: CompetingSocket())

    assert process_exec_main(
        [
            str(identity_path),
            str(control_socket),
            str(tmp_path),
            sys.executable,
            "-c",
            "pass",
        ]
    ) == 75
    assert control_socket.read_bytes() == competitor_bytes
