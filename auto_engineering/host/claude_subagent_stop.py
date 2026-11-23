"""Claude SubagentStop 早到时的 Action-bound 暂存与精确关联。"""

from __future__ import annotations

import hashlib
import json
import os
import tempfile
from collections.abc import Mapping
from contextlib import suppress
from pathlib import Path

from auto_engineering.host import HostPlatform
from auto_engineering.host.worker_native_result_parser import load_native_worker_json


def _record_path(
    root: Path,
    *,
    platform: str,
    session_id: str,
    action_message_id: str,
    generation: int,
    native_worker_handle: str,
) -> Path:
    identity = json.dumps(
        [platform, session_id, action_message_id, generation, native_worker_handle],
        ensure_ascii=True,
        separators=(",", ":"),
    )
    digest = hashlib.sha256(identity.encode("utf-8")).hexdigest()
    return root / ".ae-state" / "host-runtime" / "pending-subagent-stops" / f"{digest}.json"


def record_pending_subagent_stop(
    project_root: Path,
    *,
    platform: str,
    session_id: str,
    action_message_id: str,
    build_id: str,
    execution_generation: int,
    host_fencing_token: str,
    native_worker_handle: str,
) -> bool:
    """暂存 SubagentStop，不推断 Worker，也不记录业务 outcome。"""

    from auto_engineering.host.lease_lock import exclusive_file_lock
    from auto_engineering.host.runtime_driver import HostRunLeaseStore

    root = project_root.resolve()
    fields = {
        "schema_version": "1.0",
        "platform": platform,
        "session_id": session_id,
        "action_message_id": action_message_id,
        "build_id": build_id,
        "execution_generation": execution_generation,
        "host_fencing_token": host_fencing_token,
        "native_worker_handle": native_worker_handle,
    }
    if (
        platform != HostPlatform.CLAUDE_CODE.value
        or not all(isinstance(fields[key], str) and fields[key] for key in (
            "session_id", "action_message_id", "build_id", "host_fencing_token",
            "native_worker_handle",
        ))
        or not isinstance(execution_generation, int)
        or isinstance(execution_generation, bool)
        or execution_generation < 1
    ):
        return False
    lease_store = HostRunLeaseStore(root)
    path = _record_path(
        root,
        platform=platform,
        session_id=session_id,
        action_message_id=action_message_id,
        generation=execution_generation,
        native_worker_handle=native_worker_handle,
    )
    try:
        with exclusive_file_lock(lease_store.path):
            lease = lease_store.load()
            if (
                lease is None
                or lease.disposition != "CONTINUE"
                or lease.platform != platform
                or lease.host_session_id != session_id
                or lease.action_message_id != action_message_id
                or lease.build_id != build_id
                or lease.execution_generation != execution_generation
                or lease.fencing_token != host_fencing_token
            ):
                return False
            path.parent.mkdir(parents=True, exist_ok=True)
            if path.exists():
                try:
                    return load_native_worker_json(path.read_text(encoding="utf-8")) == fields
                except (OSError, UnicodeDecodeError, ValueError):
                    return False
            descriptor, temporary = tempfile.mkstemp(
                prefix=f".{path.name}.", suffix=".tmp", dir=path.parent,
            )
            try:
                with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
                    json.dump(fields, stream, ensure_ascii=True, separators=(",", ":"))
                    stream.write("\n")
                os.replace(temporary, path)
            except (OSError, TypeError, ValueError):
                with suppress(OSError):
                    os.unlink(temporary)
                return False
    except (OSError, TypeError, ValueError):
        return False
    return True


def reconcile_pending_subagent_stop(
    project_root: Path,
    *,
    platform: str,
    session_id: str,
    action_message_id: str,
    build_id: str,
    worker: Mapping[str, object],
    native_worker_handle: str,
) -> bool:
    """仅在当前租约与 Worker 身份完全吻合时落成终态观察。"""

    from auto_engineering.host.action_mapper_contracts import worker_fencing_token
    from auto_engineering.host.runtime_driver import HostRunLeaseStore
    from auto_engineering.host.subagent_stop_observation import (
        record_subagent_stop_observation,
    )

    root = project_root.resolve()
    lease = HostRunLeaseStore(root).load()
    worker_id = worker.get("worker_id")
    generation = worker.get("execution_generation")
    worker_fence = worker.get("fencing_token")
    if (
        lease is None
        or lease.disposition != "CONTINUE"
        or lease.platform != platform
        or lease.host_session_id != session_id
        or lease.action_message_id != action_message_id
        or lease.build_id != build_id
        or not isinstance(generation, int)
        or isinstance(generation, bool)
        or generation != lease.execution_generation
        or not isinstance(worker_id, str)
        or not isinstance(worker_fence, str)
        or worker_fence != worker_fencing_token(action_message_id, worker_id, generation)
    ):
        return False
    path = _record_path(
        root,
        platform=platform,
        session_id=session_id,
        action_message_id=action_message_id,
        generation=generation,
        native_worker_handle=native_worker_handle,
    )
    try:
        record = load_native_worker_json(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, ValueError):
        return False
    if not isinstance(record, Mapping) or record != {
        "schema_version": "1.0",
        "platform": platform,
        "session_id": session_id,
        "action_message_id": action_message_id,
        "build_id": build_id,
        "execution_generation": generation,
        "host_fencing_token": lease.fencing_token,
        "native_worker_handle": native_worker_handle,
    }:
        return False
    return record_subagent_stop_observation(
        root,
        platform=platform,
        session_id=session_id,
        action_message_id=action_message_id,
        worker=worker,
        native_worker_handle=native_worker_handle,
    )
