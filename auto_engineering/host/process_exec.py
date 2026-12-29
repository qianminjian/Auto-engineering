"""以父进程句柄托管宿主，并提供身份绑定的本地停止通道。"""

from __future__ import annotations

import argparse
import hmac
import json
import os
import signal
import socket
import stat
import subprocess
import sys
import uuid
from pathlib import Path

from auto_engineering.host.control_channel import bind_control, open_control_socket
from auto_engineering.host.process_identity import process_start_identity

_MAX_CONTROL_MESSAGE_BYTES = 4096
_TERMINATE_GRACE_SECONDS = 5.0


def resume_codex_command(command: list[str], session_id: str) -> list[str]:
    """把同一 Codex exec 命令改为恢复指定会话，保留原参数和原始提示。"""

    if not command or not session_id or "\x00" in session_id:
        raise ValueError("HOST_RESUME_COMMAND_INVALID")
    exec_positions = [index for index, value in enumerate(command[1:], start=1)
                      if value == "exec"]
    if len(exec_positions) != 1:
        raise ValueError("HOST_RESUME_COMMAND_INVALID")
    position = exec_positions[0]
    if position + 1 < len(command) and command[position + 1] == "resume":
        raise ValueError("HOST_RESUME_COMMAND_INVALID")
    # Codex 只在 exec 层解析沙箱和目录选项，放在 resume 后会在读取会话前退出。
    parent = command[:position + 1]
    child = []
    index = position + 1
    while index < len(command):
        value = command[index]
        if value == "--":
            child.extend(command[index:])
            break
        option, equals, _ = value.partition("=")
        if option in {"--sandbox", "-s", "--cd", "-C", "--add-dir", "--color"}:
            parent.append(value)
            if not equals:
                index += 1
                if index >= len(command):
                    raise ValueError("HOST_RESUME_COMMAND_INVALID")
                parent.append(command[index])
        else:
            child.append(value)
        index += 1
    return [*parent, "resume", session_id, *child]


def _write_identity(path: Path, child: subprocess.Popen[bytes]) -> str | None:
    identity = process_start_identity(child.pid)
    if identity is None or path.is_symlink() or path.exists():
        return None
    try:
        with path.open("x", encoding="ascii") as stream:
            stream.write(f"{child.pid}\n{identity}\n")
            stream.flush()
            os.fsync(stream.fileno())
    except OSError:
        return None
    return identity


def _claude_stream_command(command: list[str]) -> tuple[list[str], bytes]:
    """仅转换受控恢复的首次 Claude 命令，原样传递末尾的插件提示。"""
    if (
        len(command) < 7 or Path(command[0]).name not in {"claude", "claude-code"}
        or command[1] != "--session-id" or "-p" not in command
        or "--input-format" in command or "--resume" in command
        or not command[-1].startswith("/auto-engineering:dev-loop ")
        or not any(command[i:i+2] == ["--output-format", "stream-json"] for i in range(len(command)))
    ):
        return command, b""
    message = {"type": "user", "message": {"role": "user", "content": command[-1]}}
    # 提示已移入标准输入，保留分隔符会让新增选项被当作提示文本。
    options = command[:-2] if command[-2] == "--" else command[:-1]
    return [*options, "--input-format", "stream-json"], (
        json.dumps(message, ensure_ascii=False) + "\n"
    ).encode()


def _stop_child(child: subprocess.Popen[bytes]) -> bool:
    """由真实父进程用 Popen 句柄终止并回收宿主子进程。"""

    if child.poll() is not None:
        return True
    # 只有受控 Claude 尝试持有输入管道。给宿主一次写出原生费用回执的机会。
    stream = getattr(child, "stdin", None)
    if stream is not None and not stream.closed:
        request = {"type": "control_request", "request_id": str(uuid.uuid4()),
                   "request": {"subtype": "interrupt"}}
        try:
            data = (json.dumps(request) + "\n").encode()
            if os.write(stream.fileno(), data) != len(data):
                raise OSError("partial control request")
            stream.close()
            child.wait(timeout=1.5)
            return True
        except (OSError, subprocess.TimeoutExpired):
            print("宿主未确认原生中断，改用进程终止", file=sys.stderr)
        finally:
            stream.close()
    try:
        child.send_signal(signal.SIGTERM)
    except ProcessLookupError:
        return child.poll() is not None
    try:
        child.wait(timeout=_TERMINATE_GRACE_SECONDS)
        return True
    except subprocess.TimeoutExpired:
        try:
            child.kill()
            child.wait(timeout=_TERMINATE_GRACE_SECONDS)
        except (OSError, subprocess.TimeoutExpired):
            return child.poll() is not None
        return child.poll() is not None


def _read_request(connection: socket.socket) -> dict[str, object] | None:
    chunks = bytearray()
    while len(chunks) <= _MAX_CONTROL_MESSAGE_BYTES:
        chunk = connection.recv(min(1024, _MAX_CONTROL_MESSAGE_BYTES + 1 - len(chunks)))
        if not chunk:
            break
        chunks.extend(chunk)
        if b"\n" in chunk:
            break
    if len(chunks) > _MAX_CONTROL_MESSAGE_BYTES:
        return None
    try:
        request = json.loads(bytes(chunks).split(b"\n", 1)[0])
    except (UnicodeDecodeError, ValueError):
        return None
    return request if isinstance(request, dict) else None


def _handle_request(
    connection: socket.socket,
    child: subprocess.Popen[bytes],
    identity: str,
    marker_root: Path,
    owned_markers: dict[str, tuple[int, int]],
    nonce: str | None = None,
) -> None:
    request = _read_request(connection)
    if nonce is not None:
        supplied = request.get("nonce") if request else None
        if not isinstance(supplied, str) or not supplied.isascii() or not hmac.compare_digest(
            supplied, nonce,
        ):
            return
    expected_identity = request.get("expected_identity") if request else None
    marker_name = request.get("marker") if request else None
    response: dict[str, object] = {"stopped": False}
    if expected_identity != identity:
        response["error"] = "identity_mismatch"
    elif (
        not isinstance(marker_name, str)
        or not marker_name
        or Path(marker_name).name != marker_name
    ):
        response["error"] = "marker_invalid"
    elif child.poll() is not None:
        response["stopped"] = True
    else:
        marker = marker_root / marker_name
        try:
            marker_stat = marker.lstat() if marker.is_symlink() or marker.exists() else None
            if marker_stat is not None:
                inode = (marker_stat.st_dev, marker_stat.st_ino)
                if (
                    not stat.S_ISREG(marker_stat.st_mode)
                    or owned_markers.get(marker_name) != inode
                ):
                    response["error"] = "marker_unsafe"
                else:
                    response["stopped"] = _stop_child(child)
            else:
                flags = os.O_CREAT | os.O_EXCL | os.O_WRONLY | getattr(os, "O_NOFOLLOW", 0)
                descriptor = os.open(marker, flags, 0o600)
                try:
                    created = os.fstat(descriptor)
                finally:
                    os.close(descriptor)
                current = marker.lstat()
                inode = (created.st_dev, created.st_ino)
                if not stat.S_ISREG(current.st_mode) or inode != (current.st_dev, current.st_ino):
                    response["error"] = "marker_unsafe"
                else:
                    owned_markers[marker_name] = inode
                    response["stopped"] = _stop_child(child)
        except FileExistsError:
            response["error"] = "marker_unsafe"
        except OSError:
            response["error"] = "stop_request_failed"
    try:
        connection.sendall(
            json.dumps(response, separators=(",", ":")).encode("utf-8") + b"\n"
        )
    except OSError:
        return


def _shell_exit_code(returncode: int) -> int:
    return 128 + -returncode if returncode < 0 else returncode


def _restore_child_signal_handlers() -> None:
    for signum in (signal.SIGHUP, signal.SIGINT, signal.SIGQUIT, signal.SIGTERM):
        signal.signal(signum, signal.SIG_DFL)


def _signal_names(platform: str) -> tuple[str, ...]:
    """返回宿主操作系统支持且由控制器接管的信号名。"""

    if platform == "win32":
        return ("SIGINT", "SIGTERM")
    return ("SIGHUP", "SIGINT", "SIGQUIT", "SIGTERM")


def _uses_posix_child_signal_reset(platform: str) -> bool:
    """Windows 没有 POSIX pre-exec 信号恢复阶段。"""

    return platform != "win32"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--controller-identity", type=Path)
    parser.add_argument("identity_path", type=Path)
    parser.add_argument("control_socket", type=Path)
    parser.add_argument("marker_root", type=Path)
    parser.add_argument("command", nargs=argparse.REMAINDER)
    args = parser.parse_args(argv)
    if not args.command or args.command == ["--"]:
        print("HOST_PROCESS_LAUNCH_CONTRACT_INVALID", file=sys.stderr)
        return 2
    if (
        args.identity_path.is_symlink()
        or args.identity_path.exists()
        or args.control_socket.is_symlink()
        or args.control_socket.exists()
        or not args.marker_root.is_dir()
        or args.marker_root.is_symlink()
    ):
        print("HOST_PROCESS_CONTROL_PATH_UNSAFE", file=sys.stderr)
        return 75

    if os.environ.get("AE_HOST_ADAPTER_RESUME") == "1":
        from auto_engineering.host.codex_session_binding import (
            CodexAdapterSessionBindingStore,
        )

        try:
            project_root = Path(os.environ["AE_INVOCATION_PROJECT_ROOT"])
            run_id = os.environ["AE_HOST_ADAPTER_SESSION_RUN_ID"]
            session_id = CodexAdapterSessionBindingStore(
                project_root, run_id
            ).load()
            args.command = resume_codex_command(args.command, session_id)
        except (KeyError, OSError, ValueError):
            print("HOST_SESSION_BINDING_UNAVAILABLE: 无法恢复原 Codex 会话", file=sys.stderr)
            return 75

    # 短任务可能在外层查 PID 前结束。先由控制器自己登记身份，再启动子进程。
    if args.controller_identity is not None:
        controller_pid = os.getpid()
        controller_identity = process_start_identity(controller_pid)
        if not controller_identity:
            print("HOST_ADAPTER_CONTROLLER_IDENTITY_UNAVAILABLE", file=sys.stderr)
            return 75
        try:
            with args.controller_identity.open("x", encoding="ascii") as stream:
                stream.write(f"{controller_pid}\n{controller_identity}\n")
        except OSError as exc:
            print(f"HOST_CONTROLLER_IDENTITY_WRITE_FAILED: {exc}", file=sys.stderr)
            return 75

    listener = open_control_socket()
    socket_bound = False
    try:
        nonce = bind_control(listener, args.control_socket)
        socket_bound = True
        listener.listen(4)
        listener.settimeout(0.1)
    except OSError as exc:
        listener.close()
        if socket_bound:
            args.control_socket.unlink(missing_ok=True)
        print(f"HOST_PROCESS_CONTROL_START_FAILED: {exc}", file=sys.stderr)
        return 75

    child: subprocess.Popen[bytes] | None = None
    owned_markers: dict[str, tuple[int, int]] = {}
    try:
        # 终端信号由外层适配器收口；控制器必须存活到它通过 socket 请求
        # 回收子进程。子宿主恢复默认处理，仍可正常响应用户中断。
        for name in _signal_names(sys.platform):
            signal.signal(getattr(signal, name), signal.SIG_IGN)
        try:
            if os.environ.pop("AE_CLAUDE_RECOVERY_STREAM", "") == "1" and sys.platform != "win32":
                command, message = _claude_stream_command(args.command)
            else:
                command, message = args.command, b""
            if message:
                child = subprocess.Popen(
                    command, stdin=subprocess.PIPE, bufsize=0,
                    preexec_fn=_restore_child_signal_handlers,
                )
                assert child.stdin is not None
                try:
                    os.set_blocking(child.stdin.fileno(), False)
                    if os.write(child.stdin.fileno(), message) != len(message):
                        raise OSError("incomplete prompt")
                except OSError:
                    child.stdin.close()
                    _stop_child(child)
                    print("宿主启动提示未完整送达", file=sys.stderr)
                    return 75
            elif _uses_posix_child_signal_reset(sys.platform):
                child = subprocess.Popen(
                    args.command,
                    preexec_fn=_restore_child_signal_handlers,
                )
            else:
                child = subprocess.Popen(args.command)
        except OSError as exc:
            print(f"HOST_PROCESS_LAUNCH_FAILED: {exc}", file=sys.stderr)
            return 127
        identity = _write_identity(args.identity_path, child)
        if identity is None:
            _stop_child(child)
            print("HOST_PROCESS_IDENTITY_WRITE_FAILED", file=sys.stderr)
            return 75
        while child.poll() is None:
            try:
                connection, _ = listener.accept()
            except TimeoutError:
                continue
            except OSError as exc:
                print(f"HOST_PROCESS_CONTROL_FAILED: {exc}", file=sys.stderr)
                _stop_child(child)
                return 75
            with connection:
                connection.settimeout(1.0)
                try:
                    _handle_request(
                        connection, child, identity, args.marker_root, owned_markers, nonce,
                    )
                except (ConnectionError, TimeoutError):
                    # 未完成的本机请求不能阻塞父进程或终止子进程。
                    print("HOST_CONTROL_REQUEST_INCOMPLETE", file=sys.stderr)
        returncode = child.wait()
        if returncode < 0:
            try:
                signal_name = signal.Signals(-returncode).name
            except ValueError:
                signal_name = f"UNKNOWN_{-returncode}"
            print(
                f"HOST_CHILD_SIGNAL_EXIT: {signal_name}",
                file=sys.stderr,
                flush=True,
            )
        return _shell_exit_code(returncode)
    finally:
        if child is not None and child.poll() is None:
            _stop_child(child)
        if child is not None and getattr(child, "stdin", None) is not None and child.stdin:
            child.stdin.close()
        listener.close()
        args.control_socket.unlink(missing_ok=True)


if __name__ == "__main__":
    raise SystemExit(main())


__all__ = ["main"]
