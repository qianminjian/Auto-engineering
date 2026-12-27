"""三场景宿主输出原文与声明的内容绑定；不签发产品验收结论。"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path, PurePosixPath
from typing import Any

from auto_engineering.host.attempt_manifest import (
    AttemptManifestError,
    attempt_manifest_path,
    read_attempt_segments,
)
from auto_engineering.host.codex_session_binding import (
    CodexAdapterSessionBindingStore,
    CodexSessionBindingError,
)
from auto_engineering.host.run_chain_validation import validate_two_run_chain
from auto_engineering.host.usage_attestation import (
    HostUsageAttestationError,
    read_claude_stream_usage,
)
from auto_engineering.host.worker_observation import (
    WorkerObservationContractError,
    WorkerObservationRecord,
)


class L3HostOutputError(ValueError):
    """原始宿主流缺失、改写或与场景身份冲突。"""


def _relative_output(root: Path, relative: str) -> Path:
    path = PurePosixPath(relative)
    if (
        not relative or path.is_absolute() or ".." in path.parts
        or "\\" in relative or path.as_posix() != relative
    ):
        raise L3HostOutputError("L3_HOST_OUTPUT_PATH_INVALID")
    source = root / relative
    if source.is_symlink() or not source.is_file() or not source.resolve().is_relative_to(root):
        raise L3HostOutputError("L3_HOST_OUTPUT_MISSING")
    return source


def _verified_output_bytes(source: Path, entry: dict[str, Any]) -> bytes:
    """每次解析都校验本次读取的原文，避免两轮复核使用不同内容。"""
    raw = source.read_bytes()
    if (
        not raw or isinstance(entry["bytes"], bool)
        or entry["bytes"] != len(raw)
        or entry["sha256"] != hashlib.sha256(raw).hexdigest()
    ):
        raise L3HostOutputError("L3_HOST_OUTPUT_DIGEST_MISMATCH")
    return raw


def _codex_jsonl(raw: bytes, *, completed: bool) -> tuple[str, ...]:
    try:
        lines = [json.loads(line) for line in raw.splitlines()]
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise L3HostOutputError("L3_CODEX_OUTPUT_INVALID") from exc
    if not lines or any(not isinstance(item, dict) for item in lines):
        raise L3HostOutputError("L3_CODEX_OUTPUT_INVALID")
    session_ids: list[str] = []
    in_turn = False
    last_type = None
    for event in lines:
        kind = event.get("type")
        if not isinstance(kind, str) or not kind:
            raise L3HostOutputError("L3_CODEX_OUTPUT_INVALID")
        if kind == "thread.started":
            if session_ids and last_type != "turn.completed":
                raise L3HostOutputError("L3_CODEX_OUTPUT_NOT_TERMINAL")
            session_id = event.get("thread_id")
            if not isinstance(session_id, str) or not session_id.strip() or session_id in session_ids:
                raise L3HostOutputError("L3_CODEX_OUTPUT_INVALID")
            session_ids.append(session_id)
            last_type = kind
            continue
        if not session_ids:
            raise L3HostOutputError("L3_CODEX_OUTPUT_INVALID")
        last_type = kind
        if kind == "turn.started":
            if in_turn:
                raise L3HostOutputError("L3_CODEX_TURN_SEQUENCE_INVALID")
            in_turn = True
            continue
        if kind == "turn.failed":
            raise L3HostOutputError("L3_CODEX_TURN_FAILED")
        if kind != "turn.completed":
            continue
        if not in_turn:
            raise L3HostOutputError("L3_CODEX_TURN_SEQUENCE_INVALID")
        in_turn = False
        usage = event.get("usage")
        if not isinstance(usage, dict) or any(
            isinstance(usage.get(key), bool)
            or not isinstance(usage.get(key), int)
            or usage[key] < 0
            for key in ("input_tokens", "output_tokens")
        ):
            raise L3HostOutputError("L3_CODEX_USAGE_MISSING")
    # 仅受控恢复的第一次运行允许在末轮执行中断开。
    if last_type != "turn.completed" and (completed or not in_turn):
        raise L3HostOutputError("L3_CODEX_OUTPUT_NOT_TERMINAL")
    return tuple(session_ids)


def _codex_hook_bindings(
    root: Path, expected_sessions: list[str], expected_build_id: str,
) -> None:
    parent = root / ".ae-state/host-runtime/codex-session-bindings"
    if parent.is_symlink() or not parent.is_dir():
        raise L3HostOutputError("L3_CODEX_SESSION_BINDING_MISSING")
    try:
        files = list(parent.glob("*.json"))
        observed = [
            CodexAdapterSessionBindingStore(root, path.stem).load(
                expected_build_id=expected_build_id,
            )
            for path in files
        ]
    except (OSError, CodexSessionBindingError) as exc:
        raise L3HostOutputError("L3_CODEX_SESSION_BINDING_INVALID") from exc
    if (
        len(observed) != len(expected_sessions)
        or len(set(observed)) != len(observed)
        or set(observed) != set(expected_sessions)
    ):
        raise L3HostOutputError("L3_CODEX_SESSION_BINDING_MISMATCH")


def _codex_spawn_handles(
    raw: bytes, *, root: Path | None = None, wanted: set[str] | None = None,
) -> tuple[str, ...]:
    """从原生 JSONL 逐个配对 spawn_agent 开始/完成事件。"""

    try:
        events = [json.loads(line) for line in raw.splitlines()]
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise L3HostOutputError("L3_CODEX_SPAWN_INVALID") from exc
    pending: set[str] = set()
    in_turn = False
    handles: list[str] = []
    parent: object = None
    spawns: list[tuple[object, object, str]] = []
    for event in events:
        if not isinstance(event, dict):
            raise L3HostOutputError("L3_CODEX_SPAWN_INVALID")
        if event.get("type") == "thread.started":
            parent = event.get("thread_id")
            if pending or not isinstance(parent, str) or not parent.strip():
                raise L3HostOutputError("L3_CODEX_SPAWN_INVALID")
            in_turn = False
            continue
        if event.get("type") in ("turn.started", "turn.completed", "turn.failed"):
            if pending:
                raise L3HostOutputError("L3_CODEX_SPAWN_INVALID")
            in_turn = event["type"] == "turn.started"
            continue
        item = event.get("item")
        if not isinstance(item, dict) or (
            item.get("type") != "collab_tool_call"
            or item.get("tool") != "spawn_agent"
        ):
            continue
        item_id = item.get("id")
        if (
            not in_turn or parent is None
            or not isinstance(item_id, str) or not item_id
            or ("sender_thread_id" in item and item["sender_thread_id"] != parent)
        ):
            raise L3HostOutputError("L3_CODEX_SPAWN_INVALID")
        if event.get("type") == "item.started":
            if item_id in pending:
                raise L3HostOutputError("L3_CODEX_SPAWN_INVALID")
            pending.add(item_id)
        elif event.get("type") == "item.completed":
            receivers = item.get("receiver_thread_ids")
            if (
                item_id not in pending or item.get("status") != "completed"
                or not isinstance(receivers, list) or len(receivers) != 1
                or not isinstance(receivers[0], str) or not receivers[0]
            ):
                raise L3HostOutputError("L3_CODEX_SPAWN_INVALID")
            pending.remove(item_id)
            handles.append(receivers[0])
            spawns.append((parent, item.get("sender_thread_id"), receivers[0]))
    if pending or len(handles) != len(set(handles)):
        raise L3HostOutputError("L3_CODEX_SPAWN_INVALID")
    if root is not None and wanted and set(handles) != wanted:
        from scripts.codex_spawn_identity import resolve_handles

        return resolve_handles(root, spawns, wanted)
    return tuple(handles)


def _claude_agent_handles(
    raw: bytes, *, known_handles: frozenset[str] = frozenset(),
) -> tuple[str, ...]:
    """只把 Agent 首次启动计为新 Worker；SendMessage 可接续已知句柄。"""

    try:
        events = [json.loads(line) for line in raw.splitlines()]
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise L3HostOutputError("L3_CLAUDE_AGENT_INVALID") from exc
    agent_calls: set[str] = set()
    calls: dict[str, tuple[str, str | None]] = {}
    used_calls: set[str] = set()
    handles: list[str] = []
    seen_handles = set(known_handles)
    for event in events:
        if not isinstance(event, dict):
            raise L3HostOutputError("L3_CLAUDE_AGENT_INVALID")
        message = event.get("message")
        content = message.get("content") if isinstance(message, dict) else None
        if event.get("type") == "assistant" and isinstance(content, list):
            for block in content:
                if not isinstance(block, dict) or block.get("type") != "tool_use":
                    continue
                name = block.get("name")
                if name not in {"Agent", "SendMessage"}:
                    continue
                call_id = block.get("id")
                if not isinstance(call_id, str) or not call_id or call_id in calls:
                    raise L3HostOutputError("L3_CLAUDE_AGENT_INVALID")
                target: str | None = None
                if name == "SendMessage":
                    supplied = block.get("input")
                    if isinstance(supplied, dict):
                        recipient = supplied.get("recipient")
                        to = supplied.get("to")
                        if recipient is not None and to is not None and recipient != to:
                            raise L3HostOutputError("L3_CLAUDE_AGENT_INVALID")
                        value = recipient if recipient is not None else to
                        target = value if isinstance(value, str) else None
                else:
                    agent_calls.add(call_id)
                calls[call_id] = (name, target)
        if event.get("type") == "system" and event.get("subtype") == "task_started":
            handle = event.get("task_id")
            call_id = event.get("tool_use_id")
            if (
                not isinstance(handle, str) or not handle
                or not isinstance(call_id, str) or not call_id
                or call_id in used_calls
            ):
                raise L3HostOutputError("L3_CLAUDE_AGENT_INVALID")
            call = calls.get(call_id)
            if call is None:
                raise L3HostOutputError("L3_CLAUDE_AGENT_MISMATCH")
            name, target = call
            if name == "Agent":
                if handle in seen_handles:
                    raise L3HostOutputError("L3_CLAUDE_AGENT_INVALID")
                handles.append(handle)
                seen_handles.add(handle)
            elif handle not in seen_handles or target != handle:
                raise L3HostOutputError("L3_CLAUDE_AGENT_MISMATCH")
            used_calls.add(call_id)
    if not agent_calls.issubset(used_calls):
        raise L3HostOutputError("L3_CLAUDE_AGENT_MISMATCH")
    return tuple(handles)


def _verified_worker_handles(root: Path, canary: dict[str, Any]) -> dict[str, str]:
    summary = canary.get("worker_observations")
    records = summary.get("records") if isinstance(summary, dict) else None
    if not isinstance(records, list) or not records:
        raise L3HostOutputError("L3_CODEX_WORKER_HANDLES_MISSING")
    handles: dict[str, str] = {}
    for item in records:
        relative = item.get("path") if isinstance(item, dict) else None
        if not isinstance(relative, str):
            raise L3HostOutputError("L3_CODEX_WORKER_HANDLES_INVALID")
        raw = _relative_output(root, relative).read_bytes()
        try:
            record = WorkerObservationRecord.from_dict(
                json.loads(raw.decode("utf-8")),
            )
        except (UnicodeDecodeError, json.JSONDecodeError,
                WorkerObservationContractError) as exc:
            raise L3HostOutputError("L3_CODEX_WORKER_HANDLES_INVALID") from exc
        if (
            item.get("sha256") != hashlib.sha256(raw).hexdigest()
            or item.get("action_message_id") != record.action_message_id
            or item.get("worker_id") != record.worker_id
            or not record.native_worker_handle
            or record.native_worker_handle in handles
        ):
            raise L3HostOutputError("L3_CODEX_WORKER_HANDLES_INVALID")
        handles[record.native_worker_handle] = record.action_message_id
    return handles


def validate_worker_launch_provenance(
    manifest: dict[str, Any], *, roots: dict[str, Path], host: str,
    normal_canary: dict[str, Any], recovery_canary: dict[str, Any],
    recovery_action_id: str,
) -> None:
    """每个宿主原生启动必须对应受验 Worker，恢复不重复启动原 Worker。"""

    normal = _verified_worker_handles(roots["normal"], normal_canary)
    recovery = _verified_worker_handles(
        roots["controlled_recovery"], recovery_canary,
    )
    first = {handle for handle, action in recovery.items()
             if action == recovery_action_id}
    if len(first) != 1:
        raise L3HostOutputError("L3_CODEX_RECOVERY_SPAWN_MISSING")
    expected: dict[str, list[set[str]]] = {
        "normal": [set(normal)],
        "structure_rejection": [set()],
        "controlled_recovery": [first, set(recovery) - first],
    }
    scenarios = manifest["scenarios"]
    for name, groups in expected.items():
        entries = scenarios[name]["host_outputs"]
        known_handles: frozenset[str] = frozenset()
        for entry, wanted in zip(entries, groups, strict=True):
            source = _relative_output(roots[name], entry["path"])
            raw = _verified_output_bytes(source, entry)
            observed = (
                _codex_spawn_handles(raw, root=roots[name], wanted=wanted)
                if host == "codex" else _claude_agent_handles(
                    raw, known_handles=known_handles,
                )
            )
            if len(observed) != len(wanted) or set(observed) != wanted:
                code = ("L3_CODEX_SPAWN_MISMATCH" if host == "codex"
                        else "L3_CLAUDE_AGENT_MISMATCH")
                raise L3HostOutputError(code)
            known_handles = known_handles.union(observed)


def claude_attempt_digest(source: Path) -> str:
    """仅从已核验输出的同目录读取普通文件。"""
    attempt = attempt_manifest_path(source)
    if attempt.is_symlink() or not attempt.is_file():
        raise L3HostOutputError("L3_HOST_ATTEMPT_MANIFEST_INVALID")
    return hashlib.sha256(attempt.read_bytes()).hexdigest()


def validate_l3_host_outputs(
    manifest: dict[str, Any], *, roots: dict[str, Path], expected_build_id: str,
) -> dict[str, list[dict[str, Any]]]:
    """重读所有原始输出；CLI 证据不能代替桌面 Hook 事实。"""

    host = manifest.get("host")
    if host not in {"codex", "claude-code"} or set(roots) != {
        "normal", "structure_rejection", "controlled_recovery",
    }:
        raise L3HostOutputError("L3_HOST_OUTPUT_CONTEXT_INVALID")
    scenarios = manifest.get("scenarios")
    if not isinstance(scenarios, dict):
        raise L3HostOutputError("L3_HOST_OUTPUT_CONTEXT_INVALID")
    try:
        chain = validate_two_run_chain(
            roots["controlled_recovery"], expected_build_id=expected_build_id,
        )
    except (OSError, ValueError, KeyError) as exc:
        raise L3HostOutputError("L3_HOST_OUTPUT_RUN_CHAIN_INVALID") from exc
    fields = {"path", "sha256", "bytes", "source"}
    if host == "claude-code":
        fields.add("attempt_sha256")
    result: dict[str, list[dict[str, Any]]] = {}
    verified_sessions: set[str] = set()
    for name in ("normal", "structure_rejection", "controlled_recovery"):
        root = roots[name].resolve()
        item = scenarios.get(name)
        entries = item.get("host_outputs") if isinstance(item, dict) else None
        expected_count = 2 if name == "controlled_recovery" else 1
        if not isinstance(entries, list) or len(entries) != expected_count:
            raise L3HostOutputError("L3_HOST_OUTPUTS_INCOMPLETE")
        paths: list[str] = []
        codex_sessions: list[str] = []
        verified: list[dict[str, Any]] = []
        for index, entry in enumerate(entries):
            if not isinstance(entry, dict) or set(entry) != fields:
                raise L3HostOutputError("L3_HOST_OUTPUT_CLAIM_INVALID")
            relative = entry["path"]
            if not isinstance(relative, str):
                raise L3HostOutputError("L3_HOST_OUTPUT_CLAIM_INVALID")
            source = _relative_output(root, relative)
            raw = _verified_output_bytes(source, entry)
            expected_source = (
                "codex-cli-jsonl" if host == "codex" else "claude-cli-stream"
            )
            if entry["source"] != expected_source:
                raise L3HostOutputError("L3_HOST_OUTPUT_SOURCE_INVALID")
            if host == "codex":
                codex_sessions.extend(_codex_jsonl(
                    raw, completed=name != "controlled_recovery" or index == 1,
                ))
            else:
                attempt = attempt_manifest_path(source)
                if entry["attempt_sha256"] != claude_attempt_digest(source):
                    raise L3HostOutputError("L3_HOST_ATTEMPT_DIGEST_MISMATCH")
                try:
                    read_attempt_segments(source, attempt)
                except AttemptManifestError as exc:
                    raise L3HostOutputError(str(exc)) from exc
                try:
                    read_claude_stream_usage(
                        source, attempt_manifest_path=attempt,
                    )
                except HostUsageAttestationError as exc:
                    raise L3HostOutputError(str(exc)) from exc
            paths.append(relative)
            verified.append(dict(entry))
        if len(set(paths)) != len(paths):
            raise L3HostOutputError("L3_HOST_OUTPUT_REUSED")
        if name == "controlled_recovery" and paths != chain["host_outputs"]:
            raise L3HostOutputError("L3_HOST_OUTPUT_RUN_CHAIN_MISMATCH")
        if host == "codex":
            _codex_hook_bindings(root, codex_sessions, expected_build_id)
            if not verified_sessions.isdisjoint(codex_sessions):
                raise L3HostOutputError("L3_CODEX_SESSION_REUSED")
            verified_sessions.update(codex_sessions)
        result[name] = verified
    return result
