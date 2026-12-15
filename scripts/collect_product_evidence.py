"""从真实项目事实流生成产品验收 evidence artifact；不执行宿主、不伪造事实。"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import re
import sqlite3
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from auto_engineering.host.action_mapper_contracts import worker_fencing_token
from auto_engineering.host.attempt_manifest import attempt_manifest_path
from auto_engineering.host.native_result_capture import (
    NativeResultCaptureError,
    validate_native_result_evidence,
)
from auto_engineering.host.outcome_journal import (
    OutcomeJournal,
    OutcomeJournalTransitionError,
)
from auto_engineering.host.outcome_repair_metrics import manual_reopen_count
from auto_engineering.host.path_contract import (
    action_key_for,
    worker_native_result_path,
)
from auto_engineering.host.run_chain_validation import (
    validate_two_run_chain,
    validate_two_run_event_binding,
)
from auto_engineering.host.stop_report import HOST_STOP_REASON_CODES

# `HOST_RUNTIME_PROTOCOL_ERROR` 是历史基础 Stop Report 错误码；集合同时允许
# 更具体但同样受控的宿主失败码，避免把错误事实重新降级成单一泛化码。
from auto_engineering.host.usage_attestation import (
    HostUsageAttestationError,
    read_claude_stream_usage,
)
from auto_engineering.host.worker_artifact_repair import (
    bound_native_result_path_is_valid,
)
from auto_engineering.host.worker_observation import (
    WorkerObservationContract,
    WorkerObservationContractError,
    WorkerObservationRecord,
    observation_relative_path,
)
from auto_engineering.loop.event_store import SQLiteEventStore
from auto_engineering.metrics.event_projection import usage_records_from_events
from auto_engineering.metrics.usage import UsageRecord
from scripts.business_gate_contract import (
    BusinessGateContractError,
    validate_business_gate_commands,
)
from scripts.canary_recovery import (
    CanaryRecoveryError,
    journal_recovery_candidates,
    validate_terminal_event_order,
)
from scripts.event_store_paths import (
    EventStorePathError,
    project_event_store_path,
)
from scripts.evidence_outputs import (
    prepare_evidence_output_paths,
    write_json_output,
)
from scripts.installation_registry import (
    InstallationRegistryError,
    probe_installed_plugin,
)
from scripts.product_acceptance import (
    DEFAULT_CLAUDE_COST_LIMIT_USD,
    ProductAcceptanceError,
    _event_stream_digest,
    _read_candidate_build_info,
    _read_design_decision_evidence,
    _validate_cost_limit,
)


class EvidenceCollectionError(ValueError):
    """项目事实不足以形成可校验产品证据。"""


_REQUIRED_BUSINESS_GATES = ("typecheck", "unit_test", "build")


def _read_business_evidence(
    path: Path,
    *,
    project_root: Path,
    build_id: str,
    content_sha256: str,
) -> dict[str, Any]:
    """读取并绑定独立业务验收报告；裸布尔值不再是验收事实。"""

    root = project_root.resolve()
    report_path = path.resolve()
    if not report_path.is_file() or not report_path.is_relative_to(root):
        raise EvidenceCollectionError("BUSINESS_EVIDENCE_MISSING")
    try:
        raw = report_path.read_bytes()
        payload = json.loads(raw.decode("utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise EvidenceCollectionError("BUSINESS_EVIDENCE_INVALID") from exc
    if (
        not isinstance(payload, dict)
        or payload.get("schema_version") != "1.0"
        or payload.get("build_id") != build_id
        or payload.get("final_verdict") != "pass"
    ):
        raise EvidenceCollectionError("BUSINESS_EVIDENCE_INVALID")

    gates = payload.get("gates")
    if not isinstance(gates, dict) or not set(_REQUIRED_BUSINESS_GATES).issubset(gates):
        raise EvidenceCollectionError("BUSINESS_GATE_INCOMPLETE")
    commands: dict[str, list[str]] = {}
    for name, item in gates.items():
        command = item.get("command") if isinstance(item, dict) else None
        if (
            name in _REQUIRED_BUSINESS_GATES
            and isinstance(command, list)
            and all(isinstance(part, str) for part in command)
        ):
            commands[name] = command
    try:
        validate_business_gate_commands(commands)
    except BusinessGateContractError as exc:
        raise EvidenceCollectionError(str(exc)) from exc
    gate_source = payload.get("gate_source")
    if gate_source != {
        "project": "auto-engineering",
        "build_id": build_id,
        "content_sha256": content_sha256,
    }:
        raise EvidenceCollectionError("BUSINESS_GATE_SOURCE_INVALID")
    normalized_gates: dict[str, dict[str, Any]] = {}
    for gate in _REQUIRED_BUSINESS_GATES:
        item = gates.get(gate)
        if not isinstance(item, dict):
            raise EvidenceCollectionError("BUSINESS_GATE_INVALID")
        command = item.get("command")
        evidence_path_value = item.get("evidence_path")
        exit_code = item.get("exit_code")
        expected_hash = item.get("evidence_sha256")
        if (
            item.get("status") != "pass"
            or not isinstance(command, list)
            or not command
            or not all(isinstance(part, str) and part for part in command)
            or exit_code != 0
            or not isinstance(evidence_path_value, str)
            or Path(evidence_path_value).is_absolute()
            or not isinstance(expected_hash, str)
        ):
            raise EvidenceCollectionError("BUSINESS_GATE_INVALID")
        evidence_path = (root / evidence_path_value).resolve()
        if not evidence_path.is_file() or not evidence_path.is_relative_to(root):
            raise EvidenceCollectionError("BUSINESS_GATE_EVIDENCE_MISSING")
        try:
            evidence_bytes = evidence_path.read_bytes()
        except OSError as exc:
            raise EvidenceCollectionError("BUSINESS_GATE_EVIDENCE_UNREADABLE") from exc
        actual_hash = hashlib.sha256(evidence_bytes).hexdigest()
        if actual_hash != expected_hash:
            raise EvidenceCollectionError("BUSINESS_GATE_EVIDENCE_MISMATCH")
        normalized_gates[gate] = {
            "status": "pass",
            "command": list(command),
            "exit_code": 0,
            "evidence_path": evidence_path.relative_to(root).as_posix(),
            "evidence_sha256": actual_hash,
            "evidence_bytes": len(evidence_bytes),
        }

    return {
        "schema_version": "1.0",
        "scenario_id": payload.get("scenario_id"),
        "build_id": build_id,
        "gate_source": gate_source,
        "gates": normalized_gates,
        "final_verdict": "pass",
        "source": {
            "path": report_path.relative_to(root).as_posix(),
            "sha256": hashlib.sha256(raw).hexdigest(),
            "bytes": len(raw),
        },
    }


def _read_loop_facts(project_root: Path) -> tuple[str, list[dict[str, Any]]]:
    try:
        database = project_event_store_path(project_root)
    except EventStorePathError as exc:
        raise EvidenceCollectionError(str(exc)) from exc
    try:
        with SQLiteEventStore(database, read_only=True) as event_store:
            threads = event_store.thread_ids()
            if len(threads) != 1:
                raise EvidenceCollectionError("EVENT_THREAD_INVALID")
            stream = event_store.load_stream(threads[0])
    except (OSError, sqlite3.Error, ValueError, RuntimeError) as exc:
        if isinstance(exc, EvidenceCollectionError):
            raise
        raise EvidenceCollectionError("EVENT_STORE_UNREADABLE") from exc
    return threads[0], [
        {
            "sequence": event.sequence,
            "thread_id": event.thread_id,
            "event_type": event.event_type.value,
            "causation_id": event.causation_id,
            "payload": event.to_dict()["payload"],
        }
        for event in stream
    ]


def _read_runtime_preflight(
    path: Path,
    *,
    project_root: Path,
    candidate: dict[str, str],
) -> dict[str, Any]:
    """读取真实宿主执行过的 build-info 输出；禁止由 archive 元数据代填。"""

    root = project_root.resolve()
    preflight_path = path.resolve()
    if not preflight_path.is_file() or not preflight_path.is_relative_to(root):
        raise EvidenceCollectionError("RUNTIME_PREFLIGHT_MISSING")
    try:
        raw = preflight_path.read_bytes()
        payload = json.loads(raw.decode("utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise EvidenceCollectionError("RUNTIME_PREFLIGHT_INVALID") from exc
    if (
        not isinstance(payload, dict)
        or payload.get("version") != candidate["version"]
        or payload.get("build_id") != candidate["build_id"]
        or payload.get("source_kind") != "packaged"
        or payload.get("content_sha256") != candidate["content_sha256"]
    ):
        raise EvidenceCollectionError("RUNTIME_PREFLIGHT_MISMATCH")
    return {
        "status": "pass",
        "version": candidate["version"],
        "build_id": candidate["build_id"],
        "content_sha256": candidate["content_sha256"],
        "source_kind": "packaged",
        "source": {
            "path": preflight_path.relative_to(root).as_posix(),
            "sha256": hashlib.sha256(raw).hexdigest(),
            "bytes": len(raw),
        },
    }


def _read_project_start_evidence(
    project_root: Path,
    *,
    runtime_preflight: dict[str, Any],
) -> dict[str, Any]:
    """读取适配器在首次 runner bootstrap 前捕获的新项目证明。"""

    root = project_root.resolve()
    relative_path = ".ae-state/product-evidence/project-start.json"
    state_root = root / ".ae-state"
    evidence_root = state_root / "product-evidence"
    path = root / relative_path
    if (
        state_root.is_symlink()
        or evidence_root.is_symlink()
        or path.is_symlink()
        or not path.is_file()
        or not path.resolve().is_relative_to(root)
    ):
        raise EvidenceCollectionError("PROJECT_START_EVIDENCE_MISSING")
    try:
        raw = path.read_bytes()
        payload = json.loads(raw.decode("utf-8"))
        identity_path = root / runtime_preflight["source"]["path"]
        identity_mtime = identity_path.stat().st_mtime
    except (OSError, UnicodeDecodeError, json.JSONDecodeError, KeyError, TypeError) as exc:
        raise EvidenceCollectionError("PROJECT_START_EVIDENCE_INVALID") from exc
    captured_at = payload.get("captured_at_epoch") if isinstance(payload, dict) else None
    run_nonce = payload.get("run_nonce") if isinstance(payload, dict) else None
    if (
        not isinstance(payload, dict)
        or set(payload) != {
            "schema_version", "state_root_preexisting", "captured_at_epoch",
            "run_nonce",
        }
        or payload.get("schema_version") != "2.0"
        or payload.get("state_root_preexisting") is not False
        or isinstance(captured_at, bool)
        or not isinstance(captured_at, int)
        or captured_at <= 0
        or captured_at > identity_mtime + 1
        or not isinstance(run_nonce, str)
        or re.fullmatch(r"[0-9a-f]{32}", run_nonce) is None
    ):
        raise EvidenceCollectionError("PROJECT_START_EVIDENCE_INVALID")
    receipt_relative_path = ".ae-state/product-evidence/adapter-run.json"
    receipt_path = root / receipt_relative_path
    interrupt_path = evidence_root / "adapter-interrupt.json"
    if not receipt_path.exists() and interrupt_path.is_file():
        try:
            chain = validate_two_run_chain(
                root, expected_build_id=runtime_preflight["build_id"],
            )
        except (OSError, ValueError, KeyError) as exc:
            raise EvidenceCollectionError("RUN_CHAIN_INVALID") from exc
        return {
            "path": relative_path,
            "sha256": hashlib.sha256(raw).hexdigest(),
            "bytes": len(raw),
            "run_chain": chain,
        }
    if (
        receipt_path.is_symlink()
        or not receipt_path.is_file()
        or not receipt_path.resolve().is_relative_to(root)
    ):
        raise EvidenceCollectionError("ADAPTER_RUN_RECEIPT_MISSING")
    try:
        receipt_raw = receipt_path.read_bytes()
        receipt = json.loads(receipt_raw.decode("utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise EvidenceCollectionError("ADAPTER_RUN_RECEIPT_INVALID") from exc
    finished_at = receipt.get("finished_at_epoch") if isinstance(receipt, dict) else None
    receipt_started_at = receipt.get("started_at_epoch") if isinstance(receipt, dict) else None
    exit_code = receipt.get("exit_code") if isinstance(receipt, dict) else None
    if (
        not isinstance(receipt, dict)
        or set(receipt) != {
            "schema_version", "run_nonce", "started_at_epoch",
            "finished_at_epoch", "exit_code",
        }
        or receipt.get("schema_version") != "1.0"
        or receipt.get("run_nonce") != run_nonce
        or isinstance(receipt_started_at, bool)
        or receipt_started_at != captured_at
        or isinstance(finished_at, bool)
        or not isinstance(finished_at, int)
        or finished_at < captured_at
        or isinstance(exit_code, bool)
        or not isinstance(exit_code, int)
        or exit_code != 0
    ):
        raise EvidenceCollectionError("ADAPTER_RUN_RECEIPT_INVALID")
    return {
        "path": relative_path,
        "sha256": hashlib.sha256(raw).hexdigest(),
        "bytes": len(raw),
        "run_receipt": {
            "path": receipt_relative_path,
            "sha256": hashlib.sha256(receipt_raw).hexdigest(),
            "bytes": len(receipt_raw),
        },
    }


def _action_facts(facts: list[dict[str, Any]]) -> list[dict[str, Any]]:
    actions = []
    for fact in facts:
        if fact["event_type"] != "ActionIssued":
            continue
        action = fact["payload"].get("action")
        if isinstance(action, dict) and isinstance(action.get("message_id"), str):
            actions.append(action)
    if not actions:
        raise EvidenceCollectionError("ACTION_FACTS_MISSING")
    return actions


def _unexpected_stop_report_count(
    project_root: Path, *, expected_recovery_report: str | None = None,
) -> int:
    """读取宿主边界写入的异常结束事实；损坏报告必须 fail-closed。"""

    reports_root = project_root / ".ae-state" / "host-runtime" / "stop-reports"
    if not reports_root.is_dir():
        return 0
    count = 0
    recognized = False
    for path in sorted(reports_root.glob("*.json")):
        try:
            report = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise EvidenceCollectionError("STOP_REPORT_INVALID") from exc
        if (
            not isinstance(report, dict)
            or report.get("reason_code") not in HOST_STOP_REASON_CODES
        ):
            raise EvidenceCollectionError("STOP_REPORT_INVALID")
        relative = path.relative_to(project_root).as_posix()
        if relative == expected_recovery_report:
            recognized = True
        else:
            count += 1
    if expected_recovery_report is not None and not recognized:
        raise EvidenceCollectionError("RUN_CHAIN_STOP_REPORT_MISSING")
    return count


def _native_result_manifest(
    project_root: Path,
    actions: list[dict[str, Any]],
    *,
    require_receipt: bool = False,
) -> list[dict[str, Any]]:
    """收集每个 Spawn Worker 的原生回包暂存事实。

    私有业务 outcome 只能证明 Worker 写过业务产物，不能证明 Host 取得并保留了
    原生句柄对应的回包。两者是不同证据边界；缺少后者时，产品证据必须停止，不能
    由 collector 把“没有发现异常”推断成“桥接完整”。
    """

    manifest: list[dict[str, Any]] = []
    for action in actions:
        spawn = action.get("spawn")
        if not isinstance(spawn, dict):
            continue
        host_execution = action.get("host_execution")
        workers = (
            host_execution.get("workers")
            if isinstance(host_execution, dict)
            else None
        )
        worker_by_id = {
            item.get("worker_id"): item
            for item in workers
            if isinstance(item, dict) and isinstance(item.get("worker_id"), str)
        } if isinstance(workers, list) else {}
        invocations = spawn.get("invocations")
        if not isinstance(invocations, list) or not invocations:
            raise EvidenceCollectionError("NATIVE_RESULT_EVIDENCE_MISSING")
        generation = action.get("execution_generation", 1)
        if (
            isinstance(generation, bool)
            or not isinstance(generation, int)
            or generation < 1
        ):
            raise EvidenceCollectionError("NATIVE_RESULT_EVIDENCE_INVALID")
        for invocation in invocations:
            if not isinstance(invocation, dict):
                raise EvidenceCollectionError("NATIVE_RESULT_EVIDENCE_INVALID")
            worker_id = invocation.get("worker_id")
            if not isinstance(worker_id, str) or not worker_id:
                raise EvidenceCollectionError("NATIVE_RESULT_EVIDENCE_INVALID")
            mapped_worker = worker_by_id.get(worker_id)
            if isinstance(mapped_worker, dict):
                relative = mapped_worker.get("native_result_path")
                native_generation = mapped_worker.get("execution_generation", generation)
            else:
                fallback = worker_native_result_path(
                    action["message_id"], worker_id, generation
                )
                relative, native_generation = _discover_native_result_path(
                    project_root,
                    message_id=action["message_id"],
                    worker_id=worker_id,
                    fallback=fallback,
                    fallback_generation=generation,
                )
            if not isinstance(relative, str) or not relative:
                raise EvidenceCollectionError("NATIVE_RESULT_EVIDENCE_MISSING")
            if not bound_native_result_path_is_valid(
                action=action,
                template=mapped_worker,
                worker_id=worker_id,
                native_ref=relative,
            ):
                raise EvidenceCollectionError(
                    "NATIVE_RESULT_EVIDENCE_BINDING_INVALID"
                )
            path = (project_root / relative).resolve()
            if (
                not path.is_file()
                or not path.is_relative_to(project_root)
            ):
                raise EvidenceCollectionError("NATIVE_RESULT_EVIDENCE_MISSING")
            try:
                raw = path.read_bytes()
                if not raw.strip():
                    raise EvidenceCollectionError("NATIVE_RESULT_EVIDENCE_INVALID")
                validate_native_result_evidence(
                    project_root,
                    action_message_id=action["message_id"],
                    worker_id=worker_id,
                    execution_generation=native_generation,
                    fencing_token=(
                        mapped_worker.get("fencing_token")
                        if isinstance(mapped_worker, dict)
                        else worker_fencing_token(
                            action["message_id"], worker_id, native_generation
                        )
                    ),
                    native_result_ref=relative,
                    raw_envelope=raw,
                    require_receipt=require_receipt,
                )
            except EvidenceCollectionError:
                raise
            except (OSError, NativeResultCaptureError) as exc:
                raise EvidenceCollectionError("NATIVE_RESULT_EVIDENCE_INVALID") from exc
            manifest.append({
                "action_message_id": action["message_id"],
                "worker_id": worker_id,
                "path": relative,
                "sha256": hashlib.sha256(raw).hexdigest(),
                "bytes": len(raw),
            })
    if not manifest:
        raise EvidenceCollectionError("NATIVE_RESULT_EVIDENCE_MISSING")
    return manifest


def _manual_protocol_repair_count(
    project_root: Path,
    actions: Sequence[dict[str, Any]],
) -> int:
    """统计 OutcomeJournal 明确记录的人工 assembly repair reopen。"""

    message_ids: list[str] = []
    for action in actions:
        message_id = action.get("message_id")
        if not isinstance(message_id, str) or not message_id:
            raise EvidenceCollectionError("OUTCOME_JOURNAL_ACTION_ID_INVALID")
        message_ids.append(message_id)
    try:
        return manual_reopen_count(OutcomeJournal(project_root), message_ids)
    except OutcomeJournalTransitionError as exc:
        raise EvidenceCollectionError(str(exc)) from exc


def _discover_native_result_path(
    project_root: Path,
    *,
    message_id: str,
    worker_id: str,
    fallback: str,
    fallback_generation: int,
) -> tuple[str, int]:
    """从 Action-scoped 私有目录发现 canonical Action 未携带的宿主路径。

    ``ActionIssued`` 只保存 Core canonical payload；宿主映射产生的
    ``host_execution.workers`` 不属于 EventStore 事实。路径合同仍由
    ``message_id + worker_id + generation`` 唯一约束，因此只接受同一 action
    key/worker 的数字 generation 文件，并选择最高代；不存在时回退到当前
    generation 的确定路径，让缺失事实继续 fail-closed。
    """

    native_root = (project_root / ".ae-state" / "host-runtime" / "native-results").resolve()
    safe_worker = "".join(
        char if char.isalnum() or char in {"-", "_"} else "_"
        for char in worker_id
    )
    prefix = f"{action_key_for(message_id)}-{safe_worker}-g"
    candidates: list[tuple[int, Path]] = []
    try:
        for path in native_root.glob(f"{prefix}*.json"):
            if path.parent != native_root or not path.is_file():
                continue
            suffix = path.stem[len(prefix):]
            if suffix.isdigit() and int(suffix) >= 1:
                candidates.append((int(suffix), path))
    except OSError as exc:
        raise EvidenceCollectionError("NATIVE_RESULT_EVIDENCE_UNREADABLE") from exc
    if not candidates:
        return fallback, fallback_generation
    generation, path = max(candidates, key=lambda item: item[0])
    return path.relative_to(project_root.resolve()).as_posix(), generation


def _runtime_build_id(action: dict[str, Any]) -> str | None:
    extensions = action.get("extensions")
    ae = extensions.get("ae") if isinstance(extensions, dict) else None
    revision = ae.get("runtime_revision") if isinstance(ae, dict) else None
    value = revision.get("engine_build_id") if isinstance(revision, dict) else None
    return value if isinstance(value, str) and value else None


def _validate_action_build_ids(
    actions: list[dict[str, Any]],
    expected_build_id: str,
    *,
    error_prefix: str,
) -> None:
    """Every Action must identify the candidate; matching peers cannot hide gaps."""
    for action in actions:
        action_build_id = _runtime_build_id(action)
        if action_build_id is None:
            raise EvidenceCollectionError(f"{error_prefix}_MISSING")
        if action_build_id != expected_build_id:
            raise EvidenceCollectionError(f"{error_prefix}_MISMATCH")


def _journal_recovery_candidates(
    root: Path,
    actions: list[dict[str, Any]],
    accepted_results: dict[str, tuple[str, int]],
    rejection_facts: dict[str, list[dict[str, Any]]],
) -> list[tuple[str, str, str]]:
    try:
        return journal_recovery_candidates(
            root, actions, accepted_results, rejection_facts,
        )
    except CanaryRecoveryError as exc:
        raise EvidenceCollectionError(str(exc)) from exc


def _read_canary_evidence(
    project_root: Path,
    *,
    build_id: str,
    host: str,
    reject_unexpected_stops: bool = False,
    profile: str = "legacy",
) -> dict[str, Any]:
    """从 Loop 事实推导阶段、恢复和真实宿主 Worker 观察，不读取 L4 报告。"""

    if profile not in {"legacy", "normal"}:
        raise EvidenceCollectionError("CANARY_PROFILE_INVALID")
    root = project_root.resolve()
    thread_id, facts = _read_loop_facts(root)
    try:
        validate_terminal_event_order([fact["event_type"] for fact in facts])
    except CanaryRecoveryError as exc:
        raise EvidenceCollectionError(str(exc)) from exc
    if reject_unexpected_stops and (
        any(fact["event_type"] == "LoopFailed" for fact in facts)
        or _unexpected_stop_report_count(root) > 0
    ):
        raise EvidenceCollectionError("CANARY_UNEXPECTED_STOP")
    actions = _action_facts(facts)
    accepted_results: dict[str, tuple[str, int]] = {}
    conflicting_result_ids: set[str] = set()
    rejection_facts: dict[str, list[dict[str, Any]]] = {}
    for fact in facts:
        if fact["event_type"] == "ResultRejectionRecorded":
            action_id = fact.get("causation_id")
            if isinstance(action_id, str):
                rejection_facts.setdefault(action_id, []).append(fact)
            continue
        if fact["event_type"] != "ResultAccepted":
            continue
        action_id = fact.get("causation_id")
        payload = fact.get("payload")
        result_id = payload.get("result_message_id") if isinstance(payload, dict) else None
        if not isinstance(action_id, str) or not action_id or not isinstance(result_id, str) or not result_id:
            continue
        sequence = fact.get("sequence")
        if not isinstance(sequence, int) or isinstance(sequence, bool):
            continue
        previous_result = accepted_results.get(action_id)
        if previous_result is not None and previous_result[0] != result_id:
            conflicting_result_ids.add(action_id)
        accepted_results[action_id] = (result_id, sequence)
    for action_id in conflicting_result_ids:
        accepted_results.pop(action_id, None)
    _validate_action_build_ids(
        actions, build_id, error_prefix="CANARY_BUILD_ID",
    )
    stages = sorted({
        stage
        for action in actions
        if isinstance(stage := action.get("stage"), str)
    })
    if not {"architect", "developer", "critic"}.issubset(stages):
        raise EvidenceCollectionError("CANARY_STAGES_INCOMPLETE")

    try:
        expected_contract = WorkerObservationContract.for_platform(host)
    except WorkerObservationContractError as exc:
        raise EvidenceCollectionError("CANARY_HOST_INVALID") from exc
    canary_native_result_manifest = _native_result_manifest(
        root, actions, require_receipt=profile == "normal",
    )
    native_results_by_identity = {
        (item.get("action_message_id"), item.get("worker_id")): item
        for item in canary_native_result_manifest
        if isinstance(item, dict)
    }
    worker_observations: list[dict[str, Any]] = []
    for action in actions:
        spawn = action.get("spawn")
        if not isinstance(spawn, dict):
            continue
        action_id = action.get("message_id")
        if not isinstance(action_id, str) or not action_id:
            raise EvidenceCollectionError("CANARY_WORKER_OBSERVATION_BINDING_INVALID")
        invocations = spawn.get("invocations")
        if not isinstance(invocations, list) or not invocations:
            raise EvidenceCollectionError("CANARY_WORKER_OBSERVATION_BINDING_INVALID")
        invocation_ids = [
            item.get("worker_id") for item in invocations if isinstance(item, dict)
        ]
        journal_path = root / ".ae-state" / "host-runtime" / "outcomes" / f"{action_id}.json"
        try:
            journal = json.loads(journal_path.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise EvidenceCollectionError("CANARY_WORKER_OUTCOME_BINDING_INVALID") from exc
        outcomes = journal.get("outcomes") if isinstance(journal, dict) else None
        if (
            not isinstance(journal, dict)
            or journal.get("status") != "accepted"
            or not isinstance(outcomes, list)
        ):
            raise EvidenceCollectionError("CANARY_WORKER_OUTCOME_BINDING_INVALID")
        worker_ids = [
            item.get("worker_id") for item in outcomes if isinstance(item, dict)
        ]
        if (
            len(invocation_ids) != len(invocations)
            or any(not isinstance(item, str) or not item for item in invocation_ids)
            or len(set(invocation_ids)) != len(invocation_ids)
            or len(worker_ids) != len(outcomes)
            or any(not isinstance(item, str) or not item for item in worker_ids)
            or len(set(worker_ids)) != len(worker_ids)
            or set(invocation_ids) != set(worker_ids)
            or len(outcomes) != len(invocation_ids)
        ):
            raise EvidenceCollectionError("CANARY_WORKER_OBSERVATION_BINDING_INVALID")
        for outcome in outcomes:
            worker_id = outcome.get("worker_id")
            generation = outcome.get("execution_generation")
            fence = outcome.get("fencing_token")
            native_handle = outcome.get("native_worker_handle")
            if (
                not isinstance(worker_id, str)
                or not isinstance(generation, int)
                or isinstance(generation, bool)
                or generation < 1
                or not isinstance(fence, str)
                or not fence
                or not isinstance(native_handle, str)
                or not native_handle
                or outcome.get("status") != "completed"
            ):
                raise EvidenceCollectionError("CANARY_WORKER_OUTCOME_BINDING_INVALID")
            try:
                expected_path = observation_relative_path(
                    action_id, worker_id, generation,
                ).as_posix()
            except (TypeError, WorkerObservationContractError) as exc:
                raise EvidenceCollectionError(
                    "CANARY_WORKER_OBSERVATION_BINDING_INVALID"
                ) from exc
            observation_file = (root / expected_path).resolve()
            if not observation_file.is_relative_to(root) or not observation_file.is_file():
                raise EvidenceCollectionError("CANARY_WORKER_OBSERVATION_MISSING")
            try:
                raw_observation = observation_file.read_bytes()
                parsed = json.loads(raw_observation.decode("utf-8"))
                record = WorkerObservationRecord.from_dict(parsed)
            except (OSError, UnicodeDecodeError, json.JSONDecodeError,
                    WorkerObservationContractError) as exc:
                raise EvidenceCollectionError(
                    "CANARY_WORKER_OBSERVATION_INVALID"
                ) from exc
            if (
                record.action_message_id != action_id
                or record.worker_id != worker_id
                or record.execution_generation != generation
                or record.fencing_token != fence
                or record.native_worker_handle != native_handle
                or record.native_status != "completed"
                or not record.owner_known
                or (host == "claude-code" and record.wait_attempt != 0)
            ):
                raise EvidenceCollectionError("CANARY_WORKER_OBSERVATION_BINDING_INVALID")
            native_manifest_item = native_results_by_identity.get((action_id, worker_id))
            if native_manifest_item is not None and native_manifest_item.get("path") != (
                worker_native_result_path(action_id, worker_id, generation)
            ):
                raise EvidenceCollectionError("CANARY_WORKER_NATIVE_RESULT_BINDING_INVALID")
            worker_observations.append({
                "action_message_id": action_id,
                "worker_id": worker_id,
                "execution_generation": generation,
                "fencing_token": fence,
                "path": expected_path,
                "sha256": hashlib.sha256(raw_observation).hexdigest(),
                "bytes": len(raw_observation),
                "native_status": record.native_status,
                "wait_attempt": record.wait_attempt,
            })
    if not worker_observations:
        raise EvidenceCollectionError("CANARY_WORKER_OBSERVATION_MISSING")
    wait_verified = host != "codex" or any(
        item["native_status"] == "completed"
        and item["wait_attempt"] >= (1 if profile == "normal" else 2)
        for item in worker_observations
    )
    if not wait_verified:
        raise EvidenceCollectionError("CANARY_WAIT_NOT_OBSERVED")

    candidates = _journal_recovery_candidates(
        root, actions, accepted_results, rejection_facts,
    )
    if not candidates and profile == "legacy":
        raise EvidenceCollectionError("CANARY_RECOVERY_MISSING")
    if len({item[0] for item in candidates}) != len(candidates):
        raise EvidenceCollectionError("CANARY_RECOVERY_EVENT_BINDING_INVALID")
    recovery_actions = [
        {
            "status": "verified",
            "method": method,
            "action_message_id": action_id,
            "result_causation_id": action_id,
            "projection_status": projection_status,
        }
        for action_id, method, projection_status in candidates
    ]
    try:
        database = project_event_store_path(root)
    except EventStorePathError as exc:
        raise EvidenceCollectionError(str(exc)) from exc
    with SQLiteEventStore(database, read_only=True) as event_store:
        signature = event_store.semantic_signature(thread_id)
        if profile == "normal":
            # 新版正常和恢复场景均需逐任务实测。宿主流的费用另行核验。
            _action_usage_receipts(
                usage_records=usage_records_from_events(event_store.load_stream(thread_id)),
                thread_id=thread_id,
                actions=actions,
                build_id=build_id,
            )
    if signature is None:
        raise EvidenceCollectionError("CANARY_EVENT_STORE_SIGNATURE_MISSING")
    return {
        "schema_version": "1.0",
        "status": "pass",
        "manual_protocol_repairs": _manual_protocol_repair_count(root, actions),
        "build_id": build_id,
        "stages": stages,
        "recovery_actions": recovery_actions,
        "worker_observations": {
            "mode": expected_contract.mode,
            "wait_verified": wait_verified,
            "records": worker_observations,
        },
        "native_result_manifest": canary_native_result_manifest,
        "source": {
            "kind": "event_store",
            "root": str(root),
            "thread_id": thread_id,
            "event_store_path": ".ae-state/events.db",
            "semantic_signature": list(signature),
        },
    }


def _usage_receipts(
    *,
    usage_records: Sequence[UsageRecord],
    thread_id: str,
    actions: list[dict[str, Any]],
    build_id: str,
    host: str,
    cost_usd: float | None,
) -> tuple[list[dict[str, Any]], dict[str, int | float | None]]:
    receipts, totals = _action_usage_receipts(
        usage_records=usage_records, thread_id=thread_id, actions=actions, build_id=build_id,
    )
    if host == "claude-code":
        if cost_usd is None:
            raise EvidenceCollectionError("CLAUDE_COST_EVIDENCE_MISSING")
        receipts[0]["usage"]["cost_usd"] = cost_usd
    totals["cost_usd"] = cost_usd
    return receipts, totals


def _action_usage_receipts(
    *,
    usage_records: Sequence[UsageRecord],
    thread_id: str,
    actions: list[dict[str, Any]],
    build_id: str,
) -> tuple[list[dict[str, Any]], dict[str, int | float | None]]:
    action_by_id = {action["message_id"]: action for action in actions}
    grouped: dict[tuple[str, str], list[UsageRecord]] = {}
    for record in usage_records:
        if record.thread_id == thread_id:
            if not record.action_message_id:
                grouped.setdefault(("", ""), []).append(record)
                continue
            if not record.host_context_id:
                raise EvidenceCollectionError("USAGE_CONTEXT_BINDING_MISSING")
            grouped.setdefault(
                (record.action_message_id, record.host_context_id), []
            ).append(record)
    if any(not action_id for action_id, _ in grouped):
        raise EvidenceCollectionError("USAGE_ACTION_BINDING_MISSING")
    if not grouped:
        raise EvidenceCollectionError("USAGE_MISSING")
    unknown_action_ids = {
        action_id for action_id, _ in grouped
        if action_id not in action_by_id
    }
    if unknown_action_ids:
        raise EvidenceCollectionError("USAGE_ACTION_UNKNOWN")
    required_action_ids = {
        action["message_id"] for action in actions
        if isinstance(action.get("spawn"), dict)
    }
    recorded_action_ids = {action_id for action_id, _ in grouped}
    if not required_action_ids.issubset(recorded_action_ids):
        raise EvidenceCollectionError("USAGE_ACTION_COVERAGE_INCOMPLETE")
    receipts: list[dict[str, Any]] = []
    input_total = 0
    cache_total = 0
    output_total = 0
    round_trip_total = 0
    context_total = 0
    for action in actions:
        action_id = action["message_id"]
        stage = action.get("stage")
        if not isinstance(stage, str) or not stage:
            raise EvidenceCollectionError("ACTION_STAGE_INVALID")
        context_records = [
            (context_id, records)
            for (record_action_id, context_id), records in grouped.items()
            if record_action_id == action_id
        ]
        for context_id, records in context_records:
            if any(
                record.input_units is None
                or record.cache_read_units is None
                or record.output_units is None
                or record.round_trips is None
                or record.estimated
                or record.usage_source in {"", "unsupported"}
                for record in records
            ):
                raise EvidenceCollectionError("USAGE_MEASUREMENT_INCOMPLETE")
            input_units = sum(int(record.input_units or 0) for record in records)
            cache_units = sum(int(record.cache_read_units or 0) for record in records)
            output_units = sum(int(record.output_units or 0) for record in records)
            round_trips = sum(int(record.round_trips or 0) for record in records)
            input_total += input_units
            cache_total += cache_units
            output_total += output_units
            round_trip_total += round_trips
            context_total += 1
            receipts.append({
                "action_message_id": action_id,
                "host_context_id": f"{context_id}:{action_id}",
                "provider_context_id": context_id,
                "stage": stage,
                "build_id": build_id,
                "status": "completed",
                "usage": {
                    "input_tokens": input_units,
                    "cached_input_tokens": cache_units,
                    "output_tokens": output_units,
                    "round_trips": round_trips,
                },
            })
    stages = {receipt["stage"] for receipt in receipts}
    if not {"architect", "developer", "critic"}.issubset(stages):
        raise EvidenceCollectionError("USAGE_STAGE_BINDING_INCOMPLETE")
    totals: dict[str, int | float | None] = {
        "input_tokens": input_total,
        "cached_input_tokens": cache_total,
        "output_tokens": output_total,
        "host_context_count": context_total,
        "round_trips": round_trip_total,
    }
    return receipts, totals


def collect_product_evidence(
    *,
    project_root: Path,
    host: str,
    archive: Path,
    runtime_root: Path,
    development_root: Path,
    canary_project_root: Path,
    source_ref: str | None = None,
    output: Path,
    evidence_output: Path,
    business_evidence: Path | None = None,
    validation_level: str = "L4",
    runtime_identity: Path | None = None,
    host_output: Path | None = None,
    max_claude_cost_usd: float = DEFAULT_CLAUDE_COST_LIMIT_USD,
) -> dict[str, Any]:
    try:
        output, evidence_output = prepare_evidence_output_paths(
            output, evidence_output
        )
    except FileExistsError as exc:
        raise EvidenceCollectionError("EVIDENCE_OUTPUT_ALREADY_EXISTS") from exc
    except ValueError as exc:
        raise EvidenceCollectionError(str(exc)) from exc
    if validation_level not in {"L3", "L4"}:
        raise EvidenceCollectionError("VALIDATION_LEVEL_INVALID")
    max_claude_cost_usd = _validate_cost_limit(max_claude_cost_usd)
    candidate = _read_candidate_build_info(archive)
    try:
        installation_registry = probe_installed_plugin(
            host,
            expected_build_id=candidate["build_id"],
            expected_content_sha256=candidate["content_sha256"],
        )
    except InstallationRegistryError as exc:
        raise EvidenceCollectionError(str(exc)) from exc
    project_root = project_root.resolve()
    if (
        validation_level == "L3"
        and canary_project_root.resolve() != project_root
    ):
        raise EvidenceCollectionError("L3_PROJECT_ROOT_MISMATCH")
    runtime_preflight = _read_runtime_preflight(
        runtime_identity or project_root / ".ae-state/product-evidence/build-identity.json",
        project_root=project_root,
        candidate=candidate,
    )
    project_start_evidence = _read_project_start_evidence(
        project_root,
        runtime_preflight=runtime_preflight,
    )
    thread_id, facts = _read_loop_facts(project_root)
    chain = project_start_evidence.get("run_chain")
    if isinstance(chain, dict):
        try:
            validate_two_run_event_binding(project_root, chain)
        except (OSError, ValueError, sqlite3.Error) as exc:
            raise EvidenceCollectionError("RUN_CHAIN_EVENT_BINDING_INVALID") from exc
    actions = _action_facts(facts)
    event_types = [fact["event_type"] for fact in facts]
    terminal = next(
        (action for action in reversed(actions) if action.get("action") == "done"),
        None,
    )
    if terminal is None:
        raise EvidenceCollectionError("TERMINAL_ACTION_MISSING")
    if "LoopCompleted" not in event_types or "ResultAccepted" not in event_types:
        raise EvidenceCollectionError("LOOP_COMPLETION_FACTS_INCOMPLETE")
    native_result_manifest = _native_result_manifest(project_root, actions)
    cost_usd: float | None = None
    host_usage_attestation: dict[str, Any] | None = None
    host_usage_attestations: list[dict[str, Any]] | None = None
    if host == "claude-code":
        if host_output is None:
            raise EvidenceCollectionError("CLAUDE_COST_EVIDENCE_MISSING")
        host_output = host_output.resolve()
        chain = project_start_evidence.get("run_chain")
        if isinstance(chain, dict):
            chain_outputs = chain.get("host_outputs")
            if not isinstance(chain_outputs, list) or len(chain_outputs) != 2 or (
                any(not isinstance(item, str) for item in chain_outputs)
            ):
                raise EvidenceCollectionError("RUN_CHAIN_INVALID")
            paths = [project_root / item for item in chain_outputs]
            if paths[-1].resolve() != host_output:
                raise EvidenceCollectionError("RUN_CHAIN_HOST_OUTPUT_MISMATCH")
        else:
            paths = [host_output]
        costs: list[float] = []
        attestations: list[dict[str, Any]] = []
        for path in paths:
            if not path.is_relative_to(project_root) or path.is_symlink():
                raise EvidenceCollectionError("CLAUDE_USAGE_ATTESTATION_PATH_INVALID")
            manifest_path = attempt_manifest_path(path)
            if not manifest_path.resolve().is_relative_to(project_root):
                raise EvidenceCollectionError("HOST_ATTEMPT_MANIFEST_INVALID")
            try:
                costs.append(read_claude_stream_usage(
                    path, attempt_manifest_path=manifest_path,
                ).cost_usd)
                raw_host_output = path.read_bytes()
                raw_manifest = manifest_path.read_bytes()
            except HostUsageAttestationError as exc:
                raise EvidenceCollectionError(str(exc)) from exc
            except (OSError, UnicodeDecodeError) as exc:
                raise EvidenceCollectionError(
                    "CLAUDE_USAGE_ATTESTATION_UNREADABLE"
                ) from exc
            attestations.append({
                "path": path.relative_to(project_root).as_posix(),
                "sha256": hashlib.sha256(raw_host_output).hexdigest(),
                "bytes": len(raw_host_output),
                "source": "claude-cli-result",
                "attempt_manifest": {
                    "path": manifest_path.relative_to(project_root).as_posix(),
                    "sha256": hashlib.sha256(raw_manifest).hexdigest(),
                    "bytes": len(raw_manifest),
                },
            })
        cost_usd = math.fsum(costs)
        if isinstance(chain, dict):
            host_usage_attestations = attestations
        else:
            host_usage_attestation = attestations[0]
    _validate_action_build_ids(
        actions,
        candidate["build_id"],
        error_prefix="RUNTIME_BUILD_ID",
    )
    business: dict[str, Any] | None = None
    design_decision_evidence: dict[str, Any] | None = None
    if validation_level == "L4":
        if business_evidence is None:
            raise EvidenceCollectionError("BUSINESS_EVIDENCE_MISSING")
        business = _read_business_evidence(
            business_evidence,
            project_root=project_root,
            build_id=candidate["build_id"],
            content_sha256=candidate["content_sha256"],
        )
        try:
            design_decision_evidence = _read_design_decision_evidence(project_root)
        except ProductAcceptanceError as exc:
            raise EvidenceCollectionError(str(exc)) from exc
    canary = _read_canary_evidence(
        canary_project_root,
        build_id=candidate["build_id"],
        host=host,
        reject_unexpected_stops=(
            validation_level == "L4"
            and canary_project_root.resolve() != project_root
        ),
    )
    spawned = [action for action in actions if isinstance(action.get("spawn"), dict)]
    for action in spawned:
        message_id = action.get("message_id")
        if not isinstance(message_id, str):
            raise EvidenceCollectionError("OUTCOME_JOURNAL_ACTION_ID_INVALID")
        try:
            journal = OutcomeJournal(project_root).path_for(message_id)
        except OutcomeJournalTransitionError as exc:
            raise EvidenceCollectionError(
                "OUTCOME_JOURNAL_ACTION_ID_INVALID"
            ) from exc
        if not journal.is_file() or json.loads(journal.read_text()).get("status") != "accepted":
            raise EvidenceCollectionError("OUTCOME_JOURNAL_INCOMPLETE")
    manual_protocol_repairs = _manual_protocol_repair_count(project_root, actions)
    try:
        database = project_event_store_path(project_root)
    except EventStorePathError as exc:
        raise EvidenceCollectionError(str(exc)) from exc
    try:
        with SQLiteEventStore(database, read_only=True) as event_store:
            usage_records = usage_records_from_events(
                event_store.load_stream(thread_id)
            )
            golden_signature = event_store.semantic_signature(thread_id)
    except (OSError, sqlite3.Error, ValueError, RuntimeError) as exc:
        raise EvidenceCollectionError("EVENT_STORE_UNREADABLE") from exc
    if golden_signature is None:
        raise EvidenceCollectionError("GOLDEN_EVENT_STORE_SIGNATURE_MISSING")
    receipts, usage = _usage_receipts(
        usage_records=usage_records,
        thread_id=thread_id,
        actions=actions,
        build_id=candidate["build_id"],
        host=host,
        cost_usd=cost_usd,
    )
    chain = project_start_evidence.get("run_chain")
    recovery_report = (
        chain["first_stop_report"]["path"] if isinstance(chain, dict) else None
    )
    unexpected_stop_count = int("LoopFailed" in event_types) + _unexpected_stop_report_count(
        project_root, expected_recovery_report=recovery_report,
    )
    if not isinstance(terminal.get("acceptance_summary"), dict):
        raise EvidenceCollectionError("TERMINAL_ACCEPTANCE_SUMMARY_MISSING")
    artifact: dict[str, Any] = {
        "schema_version": "1.3",
        "validation_level": validation_level,
        "host": host,
        "build_id": candidate["build_id"],
        "installed_build_id": candidate["build_id"],
        "build_identity_preflight": {
            **runtime_preflight,
        },
        "project_start_evidence": project_start_evidence,
        "installation_registry": installation_registry,
        "acceptance_policy": {
            "max_claude_cost_usd": max_claude_cost_usd,
        },
        "plugin_discovered": True,
        "runtime_root": str(runtime_root.resolve()),
        "event_types": sorted(set(event_types)),
        "event_store_source": {
            "root": str(project_root),
            "thread_id": thread_id,
            "event_store_path": ".ae-state/events.db",
            "semantic_signature": list(golden_signature),
            "stream_sha256": _event_stream_digest(facts),
        },
        "terminal_action": terminal,
        "canary": canary,
        "trajectory": {
            # 一个已校验的 adapter-run 回执代表一次用户启动；它不等于
            # 该次运行产生的多个宿主上下文/Worker 回执。
            "invocation_count": 2 if isinstance(chain, dict) else 1,
            "attempt_count": len(receipts),
            "host_context_count": usage["host_context_count"],
            "manual_protocol_repairs": manual_protocol_repairs,
            "unexpected_stops": unexpected_stop_count,
            "traceability_complete": True,
            "final_disposition": "TERMINAL",
        },
        "action_receipts": receipts,
        "attempt_receipts": receipts,
        "native_result_manifest": native_result_manifest,
        "machine_claims": {
            "usage_status": "complete",
            "unexpected_stops": unexpected_stop_count,
            "manual_protocol_repairs": manual_protocol_repairs,
            "traceability_complete": True,
        },
    }
    if business is not None:
        artifact["business_evidence"] = business
    if design_decision_evidence is not None:
        artifact["design_decision_evidence"] = design_decision_evidence
    if host_usage_attestation is not None:
        artifact["host_usage_attestation"] = host_usage_attestation
    if host_usage_attestations is not None:
        artifact["host_usage_attestations"] = host_usage_attestations
    try:
        write_json_output(output, artifact)
    except FileExistsError as exc:
        raise EvidenceCollectionError("EVIDENCE_OUTPUT_ALREADY_EXISTS") from exc
    digest = hashlib.sha256(output.read_bytes()).hexdigest()
    evidence = {
        "host": host,
        "validation_level": validation_level,
        "build_id": candidate["build_id"],
        "project_state": "fresh",
        "project_start_evidence": project_start_evidence,
        "semantic_enforcement": "full",
        "usage_status": "complete",
        "unexpected_stops": artifact["trajectory"]["unexpected_stops"],
        "manual_protocol_repairs": artifact["trajectory"]["manual_protocol_repairs"],
        "unapproved_changes": (
            design_decision_evidence["unapproved_changes"]
            if design_decision_evidence is not None else None
        ),
        "installation": {
            "status": "pass",
            "discovered": True,
            "runtime_root": str(runtime_root.resolve()),
            "development_root": str(development_root.resolve()),
            "source_isolated": True,
            "source_kind": "marketplace",
            "source_ref": installation_registry["marketplace_root"],
            "source_build_id": candidate["build_id"],
            "source_content_sha256": candidate["content_sha256"],
            "registry_evidence": installation_registry,
        },
        "usage": usage,
        "acceptance_policy": {
            "max_claude_cost_usd": max_claude_cost_usd,
        },
        "canary": {
            "status": canary["status"],
            "manual_protocol_repairs": canary["manual_protocol_repairs"],
            "stages": canary["stages"],
            "recovery_verified": bool(canary["recovery_actions"]),
            "recovery_actions": canary["recovery_actions"],
            "event_store_source": canary["source"],
            "worker_observations": canary["worker_observations"],
            "native_result_manifest": canary["native_result_manifest"],
        },
        "canary_source": canary,
        "evidence_artifact": {"path": output.name, "sha256": digest},
    }
    if business is not None:
        evidence["golden_project"] = {
            "status": "pass",
            "business_gates": sorted(business["gates"]),
            "final_verdict": "pass",
        }
    if host_usage_attestation is not None:
        evidence["host_usage_attestation"] = dict(host_usage_attestation)
    if host_usage_attestations is not None:
        evidence["host_usage_attestations"] = host_usage_attestations
    try:
        write_json_output(evidence_output, evidence)
    except FileExistsError as exc:
        raise EvidenceCollectionError("EVIDENCE_OUTPUT_ALREADY_EXISTS") from exc
    return evidence


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--project-root", type=Path, required=True)
    parser.add_argument("--host", choices=("codex", "claude-code"), required=True)
    parser.add_argument("--archive", type=Path, required=True)
    parser.add_argument("--runtime-root", type=Path, required=True)
    parser.add_argument("--development-root", type=Path, required=True)
    parser.add_argument(
        "--canary-project-root", type=Path, required=True,
        help="L3 必须与项目根相同；L4 使用独立 Canary 根，且需包含一次恢复事实",
    )
    parser.add_argument(
        "--source-ref",
        help="旧版兼容参数；来源事实改由宿主 Marketplace 当前登记核验",
    )
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--evidence-output", type=Path, required=True)
    parser.add_argument(
        "--failure-output", type=Path,
        help="可选的失败摘要 JSON 路径；只新建文件，不覆盖已有文件",
    )
    parser.add_argument(
        "--validation-level", choices=("L3", "L4"), default="L4",
        help="L3 只验证安装后 Loop Canary；L4 还必须提供业务验收报告",
    )
    parser.add_argument(
        "--business-evidence", type=Path,
        help="项目内结构化 L4 业务验收报告；必须绑定 Build 和 Gate 输出",
    )
    parser.add_argument(
        "--runtime-identity", type=Path,
        help="宿主实际执行 build-info --expect-build-id 后保存的 JSON 预检事实",
    )
    parser.add_argument(
        "--host-output", type=Path,
        help="宿主 stream-json 原始输出；Claude 必须用它提取真实成本",
    )
    parser.add_argument(
        "--max-claude-cost-usd",
        type=float,
        default=DEFAULT_CLAUDE_COST_LIMIT_USD,
        help="写入 evidence 的 Claude 成本策略；默认 2.0 美元",
    )
    args = parser.parse_args()
    if args.failure_output is not None and args.failure_output.resolve() in {
        args.output.resolve(), args.evidence_output.resolve()
    }:
        parser.error("--failure-output 必须与成功产物使用不同路径")
    try:
        collect_product_evidence(
            project_root=args.project_root,
            host=args.host,
            archive=args.archive,
            runtime_root=args.runtime_root,
            development_root=args.development_root,
            canary_project_root=args.canary_project_root,
            source_ref=args.source_ref,
            output=args.output,
            evidence_output=args.evidence_output,
            business_evidence=args.business_evidence,
            validation_level=args.validation_level,
            runtime_identity=args.runtime_identity,
            host_output=args.host_output,
            max_claude_cost_usd=args.max_claude_cost_usd,
        )
    except EvidenceCollectionError as exc:
        if str(exc) == "CANARY_RECOVERY_MISSING":
            message = (
                "产品证据采集失败（CANARY_RECOVERY_MISSING）：缺少符合 L3 要求的 "
                "Architect 同一 Action 修复记录；其他阶段的修复不计入本项证据。"
                "按验收规则，不得重跑同一提示词补证据；请保留本次项目现场。"
            )
        else:
            message = f"产品证据采集失败（{exc}）"
        if args.failure_output is not None:
            raw_error_code = str(exc)
            failure = {
                "error_code": (
                    raw_error_code
                    if re.fullmatch(r"[A-Z][A-Z0-9_]{1,79}", raw_error_code)
                    else "EVIDENCE_COLLECTION_FAILED"
                ),
                "host": args.host,
                "status": "failed",
                "validation_level": args.validation_level,
            }
            try:
                with args.failure_output.open("x", encoding="utf-8") as report:
                    json.dump(failure, report, ensure_ascii=False, sort_keys=True, indent=2)
                    report.write("\n")
            except OSError as write_error:
                message += f"（失败报告未写入：{type(write_error).__name__}）"
        parser.exit(2, f"{message}\n")
    print(args.evidence_output)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
