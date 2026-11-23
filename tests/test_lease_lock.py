"""Host lease 跨进程文件锁的各平台协议回归。"""

from __future__ import annotations

import errno
import multiprocessing
import sys
import threading
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest


def _hold_lease_lock_until_released(
    target: str, acquired: Any, release: Any,
) -> None:
    from auto_engineering.host.lease_lock import exclusive_file_lock

    with exclusive_file_lock(Path(target)):
        acquired.set()
        if not release.wait(timeout=10):
            raise TimeoutError("parent did not release the test lock")


def test_separate_processes_serialize_on_the_same_lease_lock(tmp_path: Path) -> None:
    from auto_engineering.host.lease_lock import exclusive_file_lock

    context = multiprocessing.get_context("spawn")
    acquired = context.Event()
    release = context.Event()
    target = tmp_path / "active-lease.json"
    holder = context.Process(
        target=_hold_lease_lock_until_released,
        args=(str(target), acquired, release),
    )
    contender_started = threading.Event()
    contender_acquired = threading.Event()

    def contend_for_lock() -> None:
        contender_started.set()
        with exclusive_file_lock(target):
            contender_acquired.set()

    contender = threading.Thread(target=contend_for_lock, daemon=True)
    holder.start()
    try:
        assert acquired.wait(timeout=10)
        contender.start()
        assert contender_started.wait(timeout=5)
        remained_blocked = not contender_acquired.wait(timeout=0.25)
    finally:
        release.set()
        holder.join(timeout=10)
        if holder.is_alive():
            holder.terminate()
            holder.join(timeout=5)
        if contender.ident is not None:
            contender.join(timeout=5)

    assert holder.exitcode == 0
    assert remained_blocked
    assert contender_acquired.is_set()
    assert not contender.is_alive()


def test_windows_lease_lock_uses_stable_byte_and_releases_after_context(
    tmp_path: Path, monkeypatch,
) -> None:
    from auto_engineering.host import lease_lock

    calls: list[tuple[int, int, int]] = []
    lock_api = SimpleNamespace(
        LK_LOCK=1,
        LK_UNLCK=2,
        LK_NBLCK=3,
        locking=lambda fd, mode, count: calls.append((fd, mode, count)),
    )
    monkeypatch.setattr(
        lease_lock, "os", SimpleNamespace(name="nt", SEEK_END=2),
    )
    monkeypatch.setitem(sys.modules, "msvcrt", lock_api)
    target = tmp_path / "lease.json"

    with lease_lock.exclusive_file_lock(target):
        assert len(calls) == 1
        assert calls == [(calls[0][0], lock_api.LK_NBLCK, 1)]
        assert (tmp_path / ".lease.lock").read_bytes() == b"\0"

    assert calls[0][0] == calls[1][0]
    assert [call[1:] for call in calls] == [
        (lock_api.LK_NBLCK, 1),
        (lock_api.LK_UNLCK, 1),
    ]


def test_windows_lock_retries_until_the_competing_process_releases(
    tmp_path: Path, monkeypatch,
) -> None:
    from auto_engineering.host import lease_lock

    calls: list[int] = []
    sleeps: list[float] = []
    contention_failures = 11

    def locking(_fd: int, mode: int, _count: int) -> None:
        calls.append(mode)
        if mode == lock_api.LK_NBLCK and calls.count(mode) <= contention_failures:
            raise OSError(errno.EACCES, "byte is locked by another process")

    lock_api = SimpleNamespace(
        LK_LOCK=1,
        LK_UNLCK=2,
        LK_NBLCK=3,
        locking=locking,
    )
    monkeypatch.setattr(
        lease_lock, "os", SimpleNamespace(name="nt", SEEK_END=2),
    )
    monkeypatch.setattr(
        lease_lock,
        "time",
        SimpleNamespace(monotonic=lambda: 0.0, sleep=sleeps.append),
        raising=False,
    )
    monkeypatch.setitem(sys.modules, "msvcrt", lock_api)

    with lease_lock.exclusive_file_lock(tmp_path / "lease.json"):
        assert calls == [lock_api.LK_NBLCK] * (contention_failures + 1)

    assert calls == [lock_api.LK_NBLCK] * (contention_failures + 1) + [
        lock_api.LK_UNLCK,
    ]
    assert sleeps == [lease_lock._LOCK_POLL_SECONDS] * contention_failures


def test_windows_lock_does_not_retry_non_contention_errors(
    tmp_path: Path, monkeypatch,
) -> None:
    from auto_engineering.host import lease_lock

    calls: list[int] = []
    def locking(_fd: int, mode: int, _count: int) -> None:
        calls.append(mode)
        raise OSError(errno.EBADF, "bad fd")

    lock_api = SimpleNamespace(
        LK_LOCK=1,
        LK_UNLCK=2,
        LK_NBLCK=3,
        locking=locking,
    )
    monkeypatch.setattr(
        lease_lock, "os", SimpleNamespace(name="nt", SEEK_END=2),
    )
    sleeps: list[float] = []
    monkeypatch.setattr(
        lease_lock,
        "time",
        SimpleNamespace(monotonic=lambda: 0.0, sleep=sleeps.append),
        raising=False,
    )
    monkeypatch.setitem(sys.modules, "msvcrt", lock_api)

    with pytest.raises(OSError) as error:
        with lease_lock.exclusive_file_lock(tmp_path / "lease.json"):
            pytest.fail("bad file descriptor must not acquire the lock")

    assert error.value.errno == errno.EBADF
    assert calls == [lock_api.LK_NBLCK]
    assert sleeps == []


def test_posix_lock_contention_times_out_without_acquiring(
    tmp_path: Path, monkeypatch,
) -> None:
    from auto_engineering.host import lease_lock

    calls: list[tuple[int, int]] = []

    def flock(fd: int, operation: int) -> None:
        calls.append((fd, operation))
        if operation & lock_api.LOCK_EX:
            raise BlockingIOError(errno.EAGAIN, "lock busy")

    lock_api = SimpleNamespace(LOCK_EX=1, LOCK_NB=4, LOCK_UN=8, flock=flock)
    monkeypatch.setattr(lease_lock.os, "name", "posix")
    monkeypatch.setitem(sys.modules, "fcntl", lock_api)

    class FakeClock:
        now = 0.0

        def monotonic(self) -> float:
            return self.now

        def sleep(self, seconds: float) -> None:
            self.now += seconds

    clock = FakeClock()
    monkeypatch.setattr(lease_lock, "time", clock)

    with pytest.raises(lease_lock.HostRuntimeLockTimeout, match="HOST_RUNTIME_LOCK_TIMEOUT"):
        with lease_lock.exclusive_file_lock(
            tmp_path / "lease.json", timeout_seconds=0.12,
        ):
            pytest.fail("a contended lock must not be acquired")

    assert calls
    assert all(operation == lock_api.LOCK_EX | lock_api.LOCK_NB for _, operation in calls)


def test_windows_lock_contention_times_out_without_acquiring(
    tmp_path: Path, monkeypatch,
) -> None:
    from auto_engineering.host import lease_lock

    calls: list[int] = []
    lock_api = SimpleNamespace(LK_LOCK=1, LK_UNLCK=2, LK_NBLCK=3)

    def locking(_fd: int, mode: int, _count: int) -> None:
        calls.append(mode)
        if mode == lock_api.LK_NBLCK:
            raise OSError(errno.EACCES, "lock busy")

    lock_api.locking = locking
    monkeypatch.setattr(
        lease_lock, "os", SimpleNamespace(name="nt", SEEK_END=2),
    )

    class FakeClock:
        now = 0.0

        def monotonic(self) -> float:
            return self.now

        def sleep(self, seconds: float) -> None:
            self.now += seconds

    clock = FakeClock()
    monkeypatch.setattr(lease_lock, "time", clock)
    monkeypatch.setitem(sys.modules, "msvcrt", lock_api)

    with pytest.raises(lease_lock.HostRuntimeLockTimeout, match="HOST_RUNTIME_LOCK_TIMEOUT"):
        with lease_lock.exclusive_file_lock(
            tmp_path / "lease.json", timeout_seconds=0.12,
        ):
            pytest.fail("a contended lock must not be acquired")

    assert calls
    assert set(calls) == {lock_api.LK_NBLCK}


def test_lease_save_surfaces_lock_timeout_without_changing_existing_file(
    tmp_path: Path, monkeypatch,
) -> None:
    from auto_engineering.host import runtime_driver

    @contextmanager
    def timeout_lock(_target: Path):
        raise runtime_driver.lease_lock.HostRuntimeLockTimeout
        yield

    monkeypatch.setattr(runtime_driver.lease_lock, "exclusive_file_lock", timeout_lock)
    store = runtime_driver.HostRunLeaseStore(tmp_path)
    store.path.parent.mkdir(parents=True)
    original = b"existing lease bytes\n"
    store.path.write_bytes(original)
    lease = runtime_driver.HostRunLease(
        schema_version="1.0",
        thread_id="thread-1",
        action_message_id="action-1",
        platform="codex",
        host_session_id="session-1",
        build_id="build-1",
        disposition="CONTINUE",
        continuation_required=True,
        yield_allowed=False,
    )

    with pytest.raises(
        runtime_driver.HostRunLeaseError, match="HOST_RUNTIME_LOCK_TIMEOUT",
    ):
        store.save(lease)

    assert store.path.read_bytes() == original
