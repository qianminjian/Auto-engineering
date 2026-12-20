"""只为已绑定的 Codex 终态观察采集原生子会话正文，不授予完成资格。"""
from __future__ import annotations

import json
import logging
import os
from datetime import datetime, timedelta
from pathlib import Path
from uuid import UUID

from auto_engineering.host.action_mapper_contracts import worker_fencing_token
from auto_engineering.host.host_run_lease import HostRunLeaseStore
from auto_engineering.host.lease_lock import exclusive_file_lock
from auto_engineering.host.native_result_capture import capture_bound_native_result
from auto_engineering.host.path_contract import worker_native_result_path, worker_outcome_path
from auto_engineering.host.worker_native_result_parser import load_native_worker_json
from auto_engineering.host.worker_observation import WorkerObservationRecord


def _read_reply(path: Path, project: Path, parent: str, handle: str, ref: str) -> str | None:
    with path.open(encoding="utf-8") as stream:
        first = json.loads(stream.readline(2_000_000))
        meta = first.get("payload") if isinstance(first, dict) else None
        if (
            not isinstance(meta, dict) or first.get("type") != "session_meta"
            or meta.get("parent_thread_id") != parent or meta.get("thread_source") != "subagent"
            or meta.get("agent_path") != handle or meta.get("cwd") != str(project)
            or not isinstance(meta.get("id"), str)
            or not path.name.endswith(f"-{UUID(meta['id'])}.jsonl")
        ):
            return None
        reply = None
        bound = False
        for line in stream:
            event = json.loads(line)
            data = event.get("payload") if isinstance(event, dict) else None
            if not isinstance(data, dict):
                continue
            if event.get("type") == "session_meta":
                return None
            if (
                event.get("type") == "response_item" and data.get("type") == "custom_tool_call"
                and data.get("name") in {"exec", "apply_patch"} and data.get("status") == "completed"
                and isinstance(data.get("input"), str) and ref in data["input"]
            ):
                bound = True
            if event.get("type") == "event_msg" and data.get("type") == "task_complete":
                if reply is not None or not bound or not isinstance(data.get("last_agent_message"), str):
                    return None
                reply = data["last_agent_message"]
        return reply


def capture_completed_rollout(project: Path, record: WorkerObservationRecord) -> None:
    """只在原生结果缺失时补充宿主原文；无证明时仍由正式验收拒绝。"""
    action, worker, generation = record.action_message_id, record.worker_id, record.execution_generation
    handle = record.native_worker_handle
    store = HostRunLeaseStore(project)
    try:
        lease = store.load()
        if (
            lease is None or lease.platform != "codex" or lease.disposition != "CONTINUE"
            or not handle or record.native_status != "completed" or not record.owner_known
            or lease.action_message_id != action or lease.execution_generation != generation
            or lease.fencing_token != record.host_fencing_token
            or record.fencing_token != worker_fencing_token(action, worker, generation)
        ):
            return
        native = worker_native_result_path(action, worker, generation)
        ref = worker_outcome_path(action, worker, generation)
        private = project / ref
        if (project / native).exists() or private.resolve() != private or not private.is_file():
            return
        home = Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex").expanduser().resolve()
        if home.is_relative_to(project):
            return
        day = datetime.fromisoformat(record.observed_at).astimezone().date()
        reply = None
        for date in (day, day - timedelta(days=1)):
            folder = home / "sessions" / date.strftime("%Y/%m/%d")
            if folder.resolve() != folder:
                return
            for path in folder.glob("rollout-*.jsonl"):
                if path.is_symlink() or not path.is_file():
                    continue
                try:
                    message = _read_reply(path, project, lease.host_session_id, handle, ref)
                except (OSError, ValueError):
                    # 其他会话可能正在写入；不使用不完整的记录。
                    continue
                if message is not None:
                    if reply is not None:
                        return
                    reply = message
        if not reply:
            return
        body = load_native_worker_json(reply)
        original = private.read_bytes()
        if (
            not isinstance(body, dict) or body.get("worker_id") != worker
            or body.get("status") != "completed"
            or set(body) != {"worker_id", "status", "payload", "summary"}
            or not isinstance(body["payload"], dict) or not isinstance(body["summary"], str)
            or json.dumps(body, sort_keys=True, allow_nan=False) != json.dumps(
                load_native_worker_json(original.decode()), sort_keys=True, allow_nan=False,
            )
        ):
            return
        with exclusive_file_lock(store.path):
            if store.load() == lease and private.resolve() == private and private.read_bytes() == original:
                capture_bound_native_result(
                    project, action_message_id=action, worker_id=worker, execution_generation=generation,
                    fencing_token=record.fencing_token, native_result_ref=native, raw_envelope=reply.encode(),
                )
    except (OSError, RuntimeError, ValueError, OverflowError) as exc:
        logging.getLogger(__name__).warning("codex_rollout_unavailable error=%s", type(exc).__name__)
