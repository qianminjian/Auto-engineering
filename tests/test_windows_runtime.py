"""Windows 主机必须运行的原生进程身份与文件锁验收。"""

from __future__ import annotations

import os
import re
import subprocess
import sys
import tempfile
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
    assert len(identity) == 2
    assert identity[1].startswith(f"windows:{identity[0]}:")
    assert not control_socket.exists()


def test_native_file_lock_can_be_acquired_and_released(tmp_path: Path) -> None:
    target = tmp_path / "active-lease.json"
    lock_path = tmp_path / ".active-lease.lock"

    with exclusive_file_lock(target):
        assert lock_path.read_bytes() == b"\0"

    # 再次取得同一把锁，证明前一次正常释放。
    with exclusive_file_lock(target):
        assert lock_path.read_bytes() == b"\0"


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
