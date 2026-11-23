"""读取 PID 绑定的进程启动身份，防止 PID 复用误认宿主。"""

from __future__ import annotations

import argparse
import ctypes
import os
import sys
from pathlib import Path
from typing import Any


class _ProcBsdInfo(ctypes.Structure):
    """Darwin ``struct proc_bsdinfo`` 中用于启动身份的公开字段布局。"""

    _fields_ = [
        ("pbi_flags", ctypes.c_uint32),
        ("pbi_status", ctypes.c_uint32),
        ("pbi_xstatus", ctypes.c_uint32),
        ("pbi_pid", ctypes.c_uint32),
        ("pbi_ppid", ctypes.c_uint32),
        ("pbi_uid", ctypes.c_uint32),
        ("pbi_gid", ctypes.c_uint32),
        ("pbi_ruid", ctypes.c_uint32),
        ("pbi_rgid", ctypes.c_uint32),
        ("pbi_svuid", ctypes.c_uint32),
        ("pbi_svgid", ctypes.c_uint32),
        ("rfu_1", ctypes.c_uint32),
        ("pbi_comm", ctypes.c_char * 16),
        ("pbi_name", ctypes.c_char * 32),
        ("pbi_nfiles", ctypes.c_uint32),
        ("pbi_pgid", ctypes.c_uint32),
        ("pbi_pjobc", ctypes.c_uint32),
        ("e_tdev", ctypes.c_uint32),
        ("e_tpgid", ctypes.c_uint32),
        ("pbi_nice", ctypes.c_int32),
        ("pbi_start_tvsec", ctypes.c_uint64),
        ("pbi_start_tvusec", ctypes.c_uint64),
    ]


class _FileTime(ctypes.Structure):
    """Windows ``FILETIME`` 的 64 位进程创建时钟。"""

    _fields_ = [
        ("dwLowDateTime", ctypes.c_uint32),
        ("dwHighDateTime", ctypes.c_uint32),
    ]


def _linux_process_start_identity(pid: int, proc_root: Path = Path("/proc")) -> str | None:
    try:
        stat = (proc_root / str(pid) / "stat").read_text(encoding="ascii")
    except (OSError, UnicodeDecodeError):
        return None
    closing_paren = stat.rfind(")")
    if closing_paren < 0:
        return None
    fields = stat[closing_paren + 1 :].split()
    # /proc stat 的 starttime 是第 22 字段；comm 结束后 fields 从第 3 字段开始。
    if len(fields) <= 19 or not fields[19].isdecimal():
        return None
    return f"linux:{pid}:{fields[19]}"


def _darwin_process_start_identity(pid: int, libproc: Any | None = None) -> str | None:
    try:
        library = libproc or ctypes.CDLL("/usr/lib/libproc.dylib", use_errno=True)
        proc_pidinfo = library.proc_pidinfo
        proc_pidinfo.argtypes = [
            ctypes.c_int,
            ctypes.c_int,
            ctypes.c_uint64,
            ctypes.c_void_p,
            ctypes.c_int,
        ]
        proc_pidinfo.restype = ctypes.c_int
        info = _ProcBsdInfo()
        size = proc_pidinfo(pid, 3, 0, ctypes.byref(info), ctypes.sizeof(info))
    except (AttributeError, OSError, TypeError, ValueError):
        return None
    if size != ctypes.sizeof(info) or info.pbi_pid != pid:
        return None
    return f"darwin:{pid}:{info.pbi_start_tvsec}:{info.pbi_start_tvusec}"


def _windows_process_start_identity(pid: int, kernel32: Any | None = None) -> str | None:
    """读取 Windows 原生进程创建时间，并始终释放临时进程句柄。"""

    try:
        library = kernel32
        if library is None:
            win_dll = ctypes.__dict__.get("WinDLL")
            if not callable(win_dll):
                return None
            library = win_dll("kernel32", use_last_error=True)
        open_process = library.OpenProcess
        open_process.argtypes = [ctypes.c_uint32, ctypes.c_int, ctypes.c_uint32]
        open_process.restype = ctypes.c_void_p
        get_process_times = library.GetProcessTimes
        get_process_times.argtypes = [
            ctypes.c_void_p,
            ctypes.POINTER(_FileTime),
            ctypes.POINTER(_FileTime),
            ctypes.POINTER(_FileTime),
            ctypes.POINTER(_FileTime),
        ]
        get_process_times.restype = ctypes.c_int
        close_handle = library.CloseHandle
        close_handle.argtypes = [ctypes.c_void_p]
        close_handle.restype = ctypes.c_int
        # PROCESS_QUERY_LIMITED_INFORMATION：只查询进程元数据，不请求写入权限。
        handle = open_process(0x1000, False, pid)
        if not handle:
            return None
    except (AttributeError, OSError, TypeError, ValueError, ctypes.ArgumentError):
        return None

    identity: str | None = None
    closed = False
    try:
        creation_time = _FileTime()
        exit_time = _FileTime()
        kernel_time = _FileTime()
        user_time = _FileTime()
        if get_process_times(
            handle,
            ctypes.byref(creation_time),
            ctypes.byref(exit_time),
            ctypes.byref(kernel_time),
            ctypes.byref(user_time),
        ):
            creation_ticks = (
                creation_time.dwHighDateTime << 32
            ) | creation_time.dwLowDateTime
            if creation_ticks > 0:
                identity = f"windows:{pid}:{creation_ticks}"
    except (AttributeError, OSError, TypeError, ValueError, ctypes.ArgumentError):
        identity = None
    finally:
        try:
            closed = bool(close_handle(handle))
        except (AttributeError, OSError, TypeError, ValueError, ctypes.ArgumentError):
            closed = False
    return identity if closed else None


def _windows_process_is_running(pid: int, kernel32: Any | None = None) -> bool | None:
    """用只读进程句柄和零等待判断活性；无法确认时返回 ``None``。"""

    try:
        library = kernel32
        if library is None:
            win_dll = ctypes.__dict__.get("WinDLL")
            if not callable(win_dll):
                return None
            library = win_dll("kernel32", use_last_error=True)
        open_process = library.OpenProcess
        open_process.argtypes = [ctypes.c_uint32, ctypes.c_int, ctypes.c_uint32]
        open_process.restype = ctypes.c_void_p
        wait_for_single_object = library.WaitForSingleObject
        wait_for_single_object.argtypes = [ctypes.c_void_p, ctypes.c_uint32]
        wait_for_single_object.restype = ctypes.c_uint32
        close_handle = library.CloseHandle
        close_handle.argtypes = [ctypes.c_void_p]
        close_handle.restype = ctypes.c_int
        # SYNCHRONIZE 只授予等待权限；不请求 PROCESS_TERMINATE。
        handle = open_process(0x00100000, False, pid)
        if not handle:
            # ERROR_INVALID_PARAMETER 表示 PID 不存在；其他错误（如拒绝访问）不作猜测。
            try:
                get_last_error = (
                    ctypes.__dict__.get("get_last_error")
                    if kernel32 is None
                    else library.GetLastError
                )
                if not callable(get_last_error):
                    return None
                error = get_last_error()
            except (AttributeError, OSError, TypeError, ValueError):
                return None
            return False if error == 87 else None
    except (AttributeError, OSError, TypeError, ValueError, ctypes.ArgumentError):
        return None

    running: bool | None = None
    try:
        result = wait_for_single_object(handle, 0)
        if result == 0x00000000:  # WAIT_OBJECT_0: 进程已退出
            running = False
        elif result == 0x00000102:  # WAIT_TIMEOUT: 进程仍在运行
            running = True
    except (AttributeError, OSError, TypeError, ValueError, ctypes.ArgumentError):
        running = None
    try:
        closed = bool(close_handle(handle))
    except (AttributeError, OSError, TypeError, ValueError, ctypes.ArgumentError):
        closed = False
    return running if closed else None


def process_is_running(pid: int) -> bool | None:
    """返回进程活性；遇到权限或平台不确定性时返回 ``None``。"""

    if isinstance(pid, bool) or not isinstance(pid, int) or pid <= 0:
        return None
    if sys.platform == "win32":
        return _windows_process_is_running(pid)
    if sys.platform == "darwin" or sys.platform.startswith("linux"):
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return False
        except PermissionError:
            return True
        except OSError:
            return None
        return True
    return None


def process_start_identity(pid: int) -> str | None:
    """返回稳定的 PID+创建时间标识；无法可靠读取时返回 ``None``。"""

    if isinstance(pid, bool) or not isinstance(pid, int) or pid <= 0:
        return None
    if sys.platform == "darwin":
        return _darwin_process_start_identity(pid)
    if sys.platform.startswith("linux"):
        return _linux_process_start_identity(pid)
    if sys.platform == "win32":
        return _windows_process_start_identity(pid)
    return None


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("pid", type=int)
    args = parser.parse_args(argv)
    identity = process_start_identity(args.pid)
    if identity is None:
        parser.exit(75, "HOST_PROCESS_IDENTITY_UNAVAILABLE\n")
    print(identity)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())


__all__ = ["main", "process_is_running", "process_start_identity"]
