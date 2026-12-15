"""通过宿主父进程的私有通道提交身份绑定的停止请求。"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import time
from pathlib import Path

from auto_engineering.host.control_channel import connect_control, open_control_socket
from auto_engineering.host.process_identity import (
    process_is_running,
    process_start_identity,
)

_CONTROL_TIMEOUT_SECONDS = 12.0
_MAX_RESPONSE_BYTES = 4096


def _alive(pid: int) -> bool:
    """只查询进程是否存活，不向目标进程发送信号。"""

    if sys.platform == "win32":
        # 无法确认时保守视为仍在运行，避免 watchdog 因权限问题误判宿主退出。
        return process_is_running(pid) is not False

    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    try:
        state = subprocess.run(
            ["ps", "-o", "state=", "-p", str(pid)],
            capture_output=True,
            text=True,
            check=False,
        ).stdout.strip()
    except OSError:
        return True
    return bool(state) and not state.startswith("Z")


def _identity_matches(pid: int, expected_identity: str) -> bool | None:
    """返回身份匹配、已不匹配，或当前无法确定。"""

    actual = process_start_identity(pid)
    if actual is not None:
        return actual == expected_identity
    return False if not _alive(pid) else None


def _expected_process_alive(pid: int, expected_identity: str) -> bool:
    """拒绝身份不匹配；身份暂不可读时只继续观察，不自行发信号。"""

    if not expected_identity:
        return False
    identity_status = _identity_matches(pid, expected_identity)
    if identity_status is False:
        return False
    # 身份读取暂时不可用时，继续观察并把停止请求交给持有真实 Popen 句柄的
    # 父进程复核；watchdog 本身绝不因“进程还活着”直接向该 PID 发信号。
    return identity_status is True or _alive(pid)


def _request_stop(
    control_socket: Path,
    *,
    expected_identity: str,
    marker: Path,
) -> bool:
    if not expected_identity or control_socket.is_symlink():
        return False
    deadline = time.monotonic() + _CONTROL_TIMEOUT_SECONDS
    request = {
        "expected_identity": expected_identity,
        "marker": marker.name,
    }
    try:
        with open_control_socket() as connection:
            connection.settimeout(_CONTROL_TIMEOUT_SECONDS)
            nonce = connect_control(connection, control_socket)
            if nonce is not None:
                request["nonce"] = nonce
            connection.sendall(
                json.dumps(request, separators=(",", ":")).encode("utf-8") + b"\n"
            )
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return False
            connection.settimeout(remaining)
            chunks = bytearray()
            while len(chunks) <= _MAX_RESPONSE_BYTES:
                chunk = connection.recv(min(1024, _MAX_RESPONSE_BYTES + 1 - len(chunks)))
                if not chunk:
                    break
                chunks.extend(chunk)
                if b"\n" in chunk:
                    break
    except (OSError, TimeoutError):
        return False
    if len(chunks) > _MAX_RESPONSE_BYTES:
        return False
    try:
        response = json.loads(bytes(chunks).split(b"\n", 1)[0])
    except (UnicodeDecodeError, ValueError):
        return False
    return (
        isinstance(response, dict)
        and response.get("stopped") is True
        and "error" not in response
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    subparsers = parser.add_subparsers(dest="operation", required=True)
    terminate = subparsers.add_parser("terminate")
    terminate.add_argument("--control-socket", type=Path, required=True)
    terminate.add_argument("--expected-identity", required=True)
    terminate.add_argument("--marker", type=Path, required=True)
    args = parser.parse_args(argv)
    if _request_stop(
        args.control_socket,
        expected_identity=args.expected_identity,
        marker=args.marker,
    ):
        return 0
    print("HOST_PROCESS_TERMINATION_UNVERIFIED: 身份不匹配或宿主未能确认退出", file=sys.stderr)
    return 75


if __name__ == "__main__":
    raise SystemExit(main())


__all__ = ["_alive", "_expected_process_alive", "_identity_matches", "_request_stop", "main"]
