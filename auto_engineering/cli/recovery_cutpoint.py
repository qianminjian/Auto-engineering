"""只读观察设计驱动恢复的受控中断候选。"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from auto_engineering.build_identity import current_build_identity
from auto_engineering.host import HostPlatform, detect_host
from auto_engineering.host.host_run_lease import HostRunLeaseError, HostRunLeaseStore
from auto_engineering.host.outcome_file import OutcomeFileError, parse_outcomes_document
from auto_engineering.host.runtime_driver import host_session_id_from_environ
from auto_engineering.host.worker_evidence import native_outcomes_are_ready


def observe_recovery_cutpoint(
    root: Path,
    action: Mapping[str, Any],
    events: Any,
) -> dict[str, Any]:
    """返回可复核的候选；任何不确定性都返回未就绪。"""

    def not_ready(reason: str) -> dict[str, Any]:
        return {"ready": False, "reason_code": reason}

    thread_id = action.get("thread_id")
    message_id = action.get("message_id")
    generation = action.get("execution_generation", 1)
    if not isinstance(thread_id, str) or not isinstance(message_id, str):
        return not_ready("ACTION_IDENTITY_INVALID")
    spawn = action.get("spawn")
    if not isinstance(spawn, Mapping):
        return not_ready("NO_WORKER_ACTION")
    invocations = spawn.get("invocations")
    if not isinstance(invocations, list) or not invocations:
        return not_ready("EXPECTED_WORKERS_MISSING")
    worker_ids = [
        item.get("worker_id") for item in invocations if isinstance(item, Mapping)
    ]
    if len(worker_ids) != len(invocations) or any(
        not isinstance(item, str) or not item for item in worker_ids
    ) or len(set(worker_ids)) != len(worker_ids):
        return not_ready("EXPECTED_WORKERS_INVALID")

    detection = detect_host()
    if detection.platform is HostPlatform.UNKNOWN:
        return not_ready("HOST_PLATFORM_UNKNOWN")
    session_id = host_session_id_from_environ(detection.platform, project_root=root)
    if not session_id:
        return not_ready("HOST_SESSION_MISSING")
    build_id = current_build_identity()
    lease_store = HostRunLeaseStore(root)
    try:
        if lease_store.path.is_symlink():
            return not_ready("LEASE_INVALID")
        lease = lease_store.load()
    except HostRunLeaseError:
        return not_ready("LEASE_INVALID")
    if lease is None:
        return not_ready("LEASE_MISSING")
    if not (
        lease.disposition == "CONTINUE"
        and lease.thread_id == thread_id
        and lease.action_message_id == message_id
        and lease.execution_generation == generation
        and lease.platform == detection.platform.value
        and lease.host_session_id == session_id
        and lease.build_id == build_id
    ):
        return not_ready("LEASE_IDENTITY_MISMATCH")

    host = action.get("host_execution")
    work_files = host.get("work_files") if isinstance(host, Mapping) else None
    outcomes_ref = work_files.get("outcomes") if isinstance(work_files, Mapping) else None
    if not isinstance(outcomes_ref, str) or not outcomes_ref:
        return not_ready("OUTCOMES_REF_MISSING")
    try:
        relative_outcomes = Path(outcomes_ref)
        if relative_outcomes.is_absolute() or ".." in relative_outcomes.parts:
            return not_ready("OUTCOMES_REF_INVALID")
        project_root = root.resolve()
        outcomes_path = project_root / relative_outcomes
        if (
            not outcomes_path.resolve().is_relative_to(project_root)
            or any(
                (project_root.joinpath(*relative_outcomes.parts[:index])).is_symlink()
                for index in range(1, len(relative_outcomes.parts) + 1)
            )
        ):
            return not_ready("OUTCOMES_INVALID")
        raw = outcomes_path.read_bytes()
        items = parse_outcomes_document(json.loads(raw))
    except (OSError, ValueError, TypeError, OutcomeFileError):
        return not_ready("OUTCOMES_INCOMPLETE")
    if not native_outcomes_are_ready(action=action, outcome_items=items):
        return not_ready("OUTCOMES_INCOMPLETE")

    before = events.load_action_snapshot(thread_id)
    if not isinstance(before, Mapping) or before.get("message_id") != message_id:
        return not_ready("ACTION_CHANGED")
    if any(
        event.event_type.value == "ResultAccepted" and event.causation_id == message_id
        for event in events.load_stream(thread_id)
    ):
        return not_ready("RESULT_ACCEPTED")
    digest = hashlib.sha256(raw).hexdigest()
    try:
        unchanged = (
            events.load_action_snapshot(thread_id) == before
            and lease_store.load() == lease
            and hashlib.sha256(outcomes_path.read_bytes()).hexdigest() == digest
        )
    except (HostRunLeaseError, OSError):
        unchanged = False
    if not unchanged:
        return not_ready("OBSERVATION_CHANGED")
    return {
        "ready": True,
        "project_root": str(root.resolve()),
        "build_id": build_id,
        "platform": detection.platform.value,
        "host_session_id": session_id,
        "thread_id": thread_id,
        "action_message_id": message_id,
        "execution_generation": generation,
        "fencing_token": lease.fencing_token,
        "worker_ids": worker_ids,
        "outcomes_sha256": digest,
    }


__all__ = ["observe_recovery_cutpoint"]
