"""Windows 主机必须运行的原生进程身份与文件锁验收。"""

from __future__ import annotations

import os
import re
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import pytest

from auto_engineering.host.host_run_lease import HostRunLease, HostRunLeaseStore
from auto_engineering.host.lease_lock import exclusive_file_lock
from auto_engineering.host.process_identity import process_start_identity

pytestmark = pytest.mark.skipif(os.name != "nt", reason="仅在 Windows CI 验收原生 API")


def test_current_process_identity_uses_windows_creation_time() -> None:
    pid = os.getpid()

    first = process_start_identity(pid)
    second = process_start_identity(pid)

    assert first is not None
    assert re.fullmatch(rf"windows:{pid}:\d+", first)
    assert second == first


def test_process_exec_launches_child_with_native_windows_controls() -> None:
    with tempfile.TemporaryDirectory(prefix="ae-win-") as temporary:
        root = Path(temporary)
        identity_path = root / "host.identity"
        control_socket = root / "host.sock"
        result = subprocess.run(
            [
                sys.executable,
                "-m",
                "auto_engineering.host.process_exec",
                str(identity_path),
                str(control_socket),
                str(root),
                sys.executable,
                "-c",
                "pass",
            ],
            capture_output=True,
            text=True,
            timeout=20,
            check=False,
        )
        assert result.returncode == 0, result.stderr
        identity = identity_path.read_text(encoding="ascii").splitlines()
        assert not control_socket.exists()

    assert len(identity) == 2
    assert identity[1].startswith(f"windows:{identity[0]}:")


def test_native_file_lock_can_be_acquired_and_released(tmp_path: Path) -> None:
    target = tmp_path / "active-lease.json"
    lock_path = tmp_path / ".active-lease.lock"

    with exclusive_file_lock(target):
        # Windows 强制字节锁应禁止通过第二个句柄读取锁定区域。
        with pytest.raises(PermissionError):
            lock_path.read_bytes()
    assert lock_path.read_bytes() == b"\0"

    # 再次取得同一把锁，证明前一次正常释放。
    with exclusive_file_lock(target):
        with pytest.raises(PermissionError):
            lock_path.read_bytes()
    assert lock_path.read_bytes() == b"\0"


def test_native_file_lock_serializes_two_windows_processes(tmp_path: Path) -> None:
    target = tmp_path / "active-lease.json"
    ready = tmp_path / "holder-ready"
    release = tmp_path / "release-holder"
    contender_ready = tmp_path / "contender-ready"
    acquired = tmp_path / "contender-acquired"
    holder_code = """
import sys
import time
from pathlib import Path
from auto_engineering.host.lease_lock import exclusive_file_lock

target, ready, release = map(Path, sys.argv[1:])
with exclusive_file_lock(target):
    ready.write_text("ready", encoding="ascii")
    deadline = time.monotonic() + 25
    while not release.exists() and time.monotonic() < deadline:
        time.sleep(0.02)
    if not release.exists():
        raise SystemExit(3)
"""
    contender_code = """
import sys
from pathlib import Path
from auto_engineering.host.lease_lock import exclusive_file_lock

target, ready, acquired = map(Path, sys.argv[1:])
ready.write_text("ready", encoding="ascii")
with exclusive_file_lock(target):
    acquired.write_text("acquired", encoding="ascii")
"""
    holder = subprocess.Popen(
        [sys.executable, "-c", holder_code, str(target), str(ready), str(release)],
        cwd=Path(__file__).resolve().parents[1],
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
    )
    contender: subprocess.Popen[str] | None = None
    try:
        deadline = time.monotonic() + 10
        while not ready.exists() and holder.poll() is None and time.monotonic() < deadline:
            time.sleep(0.02)
        assert ready.exists(), "锁持有进程未在时限内就绪"
        contender = subprocess.Popen(
            [sys.executable, "-c", contender_code, str(target),
             str(contender_ready), str(acquired)],
            cwd=Path(__file__).resolve().parents[1],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
        )
        deadline = time.monotonic() + 10
        while (not contender_ready.exists() and contender.poll() is None
               and time.monotonic() < deadline):
            time.sleep(0.02)
        assert contender_ready.exists(), "竞争进程未在时限内就绪"
        time.sleep(0.2)
        assert contender.poll() is None
        assert not acquired.exists()
        release.write_text("release", encoding="ascii")
        _, holder_error = holder.communicate(timeout=5)
        _, contender_error = contender.communicate(timeout=5)
        assert holder.returncode == 0, holder_error
        assert contender.returncode == 0, contender_error
        assert acquired.read_text(encoding="ascii") == "acquired"
    finally:
        release.write_text("release", encoding="ascii")
        for process in (holder, contender):
            if process is not None and process.poll() is None:
                process.terminate()
                process.communicate(timeout=5)

def test_host_run_lease_store_round_trips_with_native_windows_lock(
    tmp_path: Path,
) -> None:
    store = HostRunLeaseStore(tmp_path)
    lease = HostRunLease(
        schema_version="1.0",
        thread_id="thread-windows",
        action_message_id="action-windows",
        platform="codex",
        host_session_id="session-windows",
        build_id="test-build",
        disposition="CONTINUE",
        continuation_required=True,
        yield_allowed=False,
        execution_generation=4,
    )

    store.save(lease)

    restored = store.load()
    assert restored is not None
    assert restored == HostRunLease.from_dict(lease.to_dict())
    assert restored.execution_generation == 4
    assert restored.disposition == "CONTINUE"
    assert restored.fencing_token == lease.to_dict()["fencing_token"]
