"""验证宿主控制器仍存活；丢失时原子留下适配器故障标记。"""

from __future__ import annotations

import os
import sys
from pathlib import Path

from auto_engineering.host.process_control import _alive, _expected_process_alive


def controller_alive_or_record_loss(
    pid: int,
    expected_identity: str,
    marker: Path | None,
) -> bool:
    """控制器身份匹配且未退出时返回 True，否则记录失联并返回 False。"""

    if (
        expected_identity
        and _expected_process_alive(pid, expected_identity)
        and _alive(pid)
    ):
        return True
    if marker is None:
        print(
            "HOST_ADAPTER_CONTROLLER_MARKER_MISSING",
            file=sys.stderr,
            flush=True,
        )
        return False
    if marker.is_symlink():
        print(
            "HOST_ADAPTER_CONTROLLER_MARKER_UNSAFE",
            file=sys.stderr,
            flush=True,
        )
        return False
    if marker.exists():
        return False
    try:
        with marker.open("x", encoding="ascii") as stream:
            stream.write("HOST_ADAPTER_CONTROLLER_LOST\n")
            stream.flush()
            os.fsync(stream.fileno())
    except OSError:
        print(
            "HOST_ADAPTER_CONTROLLER_MARKER_WRITE_FAILED",
            file=sys.stderr,
            flush=True,
        )
        return False
    print(
        "HOST_ADAPTER_CONTROLLER_LOST: 控制器已退出，宿主仍由适配器锁保护。",
        file=sys.stderr,
        flush=True,
    )
    return False


__all__ = ["controller_alive_or_record_loss"]
