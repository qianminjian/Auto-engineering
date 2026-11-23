"""跨进程串行化宿主运行态小文件的变更。"""

from __future__ import annotations

import errno
import math
import os
import time
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Protocol, cast


class _WindowsLockApi(Protocol):
    LK_NBLCK: int
    LK_LOCK: int
    LK_UNLCK: int

    def locking(self, fd: int, mode: int, nbytes: int) -> None: ...


_LOCK_TIMEOUT_SECONDS = 5.0
_LOCK_POLL_SECONDS = 0.05


class HostRuntimeLockTimeout(TimeoutError):
    """宿主运行态锁在有界期限内未能取得。"""

    def __init__(self) -> None:
        super().__init__("HOST_RUNTIME_LOCK_TIMEOUT")


@contextmanager
def exclusive_file_lock(
    target: Path,
    *,
    timeout_seconds: float = _LOCK_TIMEOUT_SECONDS,
) -> Iterator[None]:
    """有限等待锁定稳定旁文件；进程退出时由 OS 自动释放。"""

    if (
        not isinstance(timeout_seconds, (int, float))
        or isinstance(timeout_seconds, bool)
        or not math.isfinite(timeout_seconds)
        or timeout_seconds <= 0
    ):
        raise ValueError("HOST_RUNTIME_LOCK_TIMEOUT_INVALID")
    deadline = time.monotonic() + timeout_seconds

    def wait_after_contention() -> None:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise HostRuntimeLockTimeout
        time.sleep(min(_LOCK_POLL_SECONDS, remaining))

    lock_path = target.with_name(f".{target.stem}.lock")
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    with lock_path.open("a+b") as handle:
        if os.name == "nt":
            import msvcrt as windows_lock

            lock_api = cast(_WindowsLockApi, windows_lock)

            handle.seek(0, os.SEEK_END)
            if handle.tell() == 0:
                handle.write(b"\0")
                handle.flush()
            while True:
                handle.seek(0)
                try:
                    lock_api.locking(handle.fileno(), lock_api.LK_NBLCK, 1)
                except OSError as exc:
                    if exc.errno not in {errno.EACCES, errno.EAGAIN}:
                        raise
                    wait_after_contention()
                else:
                    break
            try:
                yield
            finally:
                handle.seek(0)
                lock_api.locking(handle.fileno(), lock_api.LK_UNLCK, 1)
        else:
            import fcntl

            while True:
                try:
                    fcntl.flock(
                        handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB,
                    )
                except OSError as exc:
                    if exc.errno not in {errno.EACCES, errno.EAGAIN}:
                        raise
                    wait_after_contention()
                else:
                    break
            try:
                yield
            finally:
                fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
