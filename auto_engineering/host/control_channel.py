"""宿主私有停止通道。无 Unix 套接字时仅监听回环地址。"""

from __future__ import annotations

import json
import os
import secrets
import socket
from pathlib import Path


def open_control_socket() -> socket.socket:
    return socket.socket(getattr(socket, "AF_UNIX", socket.AF_INET), socket.SOCK_STREAM)


def bind_control(listener: socket.socket, path: Path) -> str | None:
    """在适配器的私有临时目录中独占创建控制入口。"""
    if hasattr(socket, "AF_UNIX"):
        listener.bind(str(path))
        try:
            os.chmod(path, 0o600)
        except OSError:
            path.unlink(missing_ok=True)
            raise
        return None
    listener.bind(("127.0.0.1", 0))
    nonce = secrets.token_hex(32)
    descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        with os.fdopen(descriptor, "w", encoding="ascii") as stream:
            json.dump([listener.getsockname()[1], nonce], stream)
    except OSError:
        path.unlink(missing_ok=True)
        raise
    return nonce


def connect_control(connection: socket.socket, path: Path) -> str | None:
    if hasattr(socket, "AF_UNIX"):
        connection.connect(str(path))
        return None
    if path.is_symlink() or not path.is_file() or path.stat().st_size > 256:
        raise OSError("HOST_CONTROL_ENDPOINT_INVALID")
    try:
        endpoint = json.loads(path.read_text(encoding="ascii"))
    except ValueError as exc:
        raise OSError("HOST_CONTROL_ENDPOINT_INVALID") from exc
    if (
        not isinstance(endpoint, list) or len(endpoint) != 2
        or type(endpoint[0]) is not int or not 1 <= endpoint[0] <= 65535
        or not isinstance(endpoint[1], str) or len(endpoint[1]) != 64
        or not endpoint[1].isascii()
    ):
        raise OSError("HOST_CONTROL_ENDPOINT_INVALID")
    connection.connect(("127.0.0.1", endpoint[0]))
    return str(endpoint[1])
