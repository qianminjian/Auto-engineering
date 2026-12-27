"""校验真实 Claude Code/Codex 产品验收证据，不执行或伪造宿主运行。"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import re
import sqlite3
import sys
import tarfile
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any, TypedDict, cast

# The validator is documented as a standalone command from an extracted
# Release tree.  Make that entrypoint independent of editable installs and
# the caller's current working directory.
_PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(_PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(_PROJECT_ROOT))

from auto_engineering.build_identity import validate_build_info  # noqa: E402
from auto_engineering.host.action_mapper_contracts import (  # noqa: E402
    worker_fencing_token,
)
from auto_engineering.host.native_result_capture import (  # noqa: E402
    NativeResultCaptureError,
    validate_native_result_evidence,
)
from auto_engineering.host.outcome_journal import (  # noqa: E402
    OutcomeJournal,
    OutcomeJournalTransitionError,
)
from auto_engineering.host.outcome_repair_metrics import (  # noqa: E402
    manual_reopen_count,
)
from auto_engineering.host.path_contract import worker_native_result_path  # noqa: E402
from auto_engineering.host.run_chain_validation import (  # noqa: E402
    validate_two_run_chain,
    validate_two_run_event_binding,
)
from auto_engineering.host.usage_attestation import (  # noqa: E402
    HostUsageAttestationError,
    read_claude_stream_usage,
)
from auto_engineering.host.worker_observation import (  # noqa: E402
    WorkerObservationContract,
    WorkerObservationContractError,
    WorkerObservationRecord,
    observation_relative_path,
)
from auto_engineering.loop.event_store import SQLiteEventStore  # noqa: E402
from auto_engineering.loop.result_rejection_contract import (  # noqa: E402
    is_valid_result_rejection_payload,
)
from auto_engineering.metrics.event_projection import (  # noqa: E402
    usage_records_from_events,
)
from auto_engineering.metrics.usage import UsageRecord  # noqa: E402
from scripts.business_gate_contract import (  # noqa: E402
    BusinessGateContractError,
    validate_business_gate_commands,
)
from scripts.canary_recovery import (  # noqa: E402
    CanaryRecoveryError,
    journal_recovery_candidates,
    validate_terminal_event_order,
)
from scripts.event_store_paths import (  # noqa: E402
    EventStorePathError,
    project_event_store_path,
)
from scripts.host_cli_signature import (  # noqa: E402
    expected_vendor_identity,
    expected_windows_publisher,
)
from scripts.installation_registry import (  # noqa: E402
    InstallationRegistryError,
    probe_installed_plugin,
)
from scripts.l3_scenario_binding import has_nested_project_roots  # noqa: E402
from scripts.release_archive import (  # noqa: E402
    ReleaseArchiveError,
    release_archive_content_digest,
)


class ProductAcceptanceError(ValueError):
    """产品证据不完整或不满足发布门禁。"""


class UsageEvidence(TypedDict):
    input_tokens: int | float
    cached_input_tokens: int | float
    output_tokens: int | float
    cost_usd: int | float | None


DEFAULT_CLAUDE_COST_LIMIT_USD = 2.0
_RECOVERY_METHOD_STATUS = {
    "coordinator_repair": "worker_outcomes_committed",
}


def _is_verified_recovery_action(value: Any) -> bool:
    if not isinstance(value, dict):
        return False
    method = value.get("method")
    return (
        value.get("status") == "verified"
        and isinstance(method, str)
        and method in _RECOVERY_METHOD_STATUS
        and value.get("projection_status") == _RECOVERY_METHOD_STATUS[method]
        and isinstance(value.get("action_message_id"), str)
        and bool(value.get("action_message_id"))
        and value.get("result_causation_id") == value.get("action_message_id")
    )


def _validate_cost_limit(value: float) -> float:
    if (
        isinstance(value, bool)
        or not isinstance(value, (int, float))
        or not math.isfinite(value)
        or value < 0
    ):
        raise ProductAcceptanceError("CLAUDE_COST_POLICY_INVALID")
    return float(value)


def _resolve_canary_root(canary_root: Path | None) -> Path:
    """只接受调用方显式提供的 Canary 根目录，不采信证据自报路径。"""

    if canary_root is None:
        raise ProductAcceptanceError("CANARY_ROOT_REQUIRED")
    return canary_root


def _validate_declared_cost_policy(
    payload: dict[str, Any],
    *,
    max_claude_cost_usd: float,
    required: bool = False,
) -> None:
    declared = payload.get("acceptance_policy")
    if declared is None:
        if required:
            raise ProductAcceptanceError("ACCEPTANCE_POLICY_MISSING")
        return
    declared_limit = declared.get("max_claude_cost_usd") if isinstance(declared, dict) else None
    if (
        not isinstance(declared, dict)
        or isinstance(declared_limit, bool)
        or not isinstance(declared_limit, (int, float))
        or not math.isfinite(declared_limit)
        or declared_limit < 0
        or declared_limit != max_claude_cost_usd
    ):
        raise ProductAcceptanceError("ACCEPTANCE_POLICY_MISMATCH")


def _read_candidate_build_info(archive: Path) -> dict[str, str]:
    """读取并重算候选 archive 身份，避免只信任包内 Build 声明。"""

    try:
        with tarfile.open(archive, "r:gz") as package:
            member = package.getmember("build-info.json")
            if not member.isfile():
                raise ProductAcceptanceError("CANDIDATE_BUILD_INFO_INVALID")
            stream = package.extractfile(member)
            if stream is None:
                raise ProductAcceptanceError("CANDIDATE_BUILD_INFO_INVALID")
            payload = json.loads(stream.read().decode("utf-8"))
            content_digest = release_archive_content_digest(package)
    except ProductAcceptanceError:
        raise
    except ReleaseArchiveError as exc:
        raise ProductAcceptanceError(str(exc)) from exc
    except (OSError, UnicodeDecodeError, json.JSONDecodeError, tarfile.TarError) as exc:
        raise ProductAcceptanceError("CANDIDATE_BUILD_INFO_INVALID") from exc
    try:
        identity = validate_build_info(payload)
    except ValueError as exc:
        raise ProductAcceptanceError("CANDIDATE_BUILD_INFO_INVALID") from exc
    if content_digest != identity["content_sha256"]:
        raise ProductAcceptanceError("CANDIDATE_BUILD_CONTENT_MISMATCH")
    return identity


def _number(value: Any, code: str) -> int | float:
    if (
        isinstance(value, bool)
        or not isinstance(value, (int, float))
        or not math.isfinite(value)
        or value < 0
    ):
        raise ProductAcceptanceError(code)
    return value


def _validate_source_file(
    source_root: Path,
    *,
    relative_path: str,
    expected_sha256: str,
    expected_bytes: Any,
    missing_code: str,
    mismatch_code: str,
) -> None:
    """重新读取内容寻址证据，不能只相信 artifact 中的 hash 声明。"""

    if (
        not relative_path
        or Path(relative_path).is_absolute()
        or isinstance(expected_bytes, bool)
        or not isinstance(expected_bytes, int)
        or expected_bytes <= 0
    ):
        raise ProductAcceptanceError(missing_code)
    root = source_root.resolve()
    path = (root / relative_path).resolve()
    if not path.is_file() or not path.is_relative_to(root):
        raise ProductAcceptanceError(missing_code)
    try:
        raw = path.read_bytes()
    except OSError as exc:
        raise ProductAcceptanceError(missing_code) from exc
    if len(raw) != expected_bytes or hashlib.sha256(raw).hexdigest() != expected_sha256:
        raise ProductAcceptanceError(mismatch_code)


def _validate_project_start_evidence(
    artifact: dict[str, Any],
    evidence: dict[str, Any],
    *,
    source_root: Path | None,
) -> None:
    """要求验收方从项目根重读宿主启动前捕获的新鲜状态证明。"""

    proof = artifact.get("project_start_evidence")
    if isinstance(proof, dict) and isinstance(proof.get("run_chain"), dict):
        if (
            source_root is None
            or evidence.get("project_start_evidence") != proof
            or proof.get("path") != ".ae-state/product-evidence/project-start.json"
            or "run_receipt" in proof
            or artifact.get("build_id") != evidence.get("build_id")
            or not isinstance(artifact.get("build_id"), str)
        ):
            raise ProductAcceptanceError("RUN_CHAIN_INVALID")
        try:
            actual = validate_two_run_chain(
                source_root, expected_build_id=artifact["build_id"],
            )
        except (OSError, ValueError) as exc:
            raise ProductAcceptanceError("RUN_CHAIN_INVALID") from exc
        if (
            proof["run_chain"] != actual
            or proof.get("sha256") != actual["project_start"]["sha256"]
            or proof.get("bytes") != actual["project_start"]["bytes"]
        ):
            raise ProductAcceptanceError("RUN_CHAIN_INVALID")
        return
    if (
        source_root is None
        or not isinstance(proof, dict)
        or evidence.get("project_start_evidence") != proof
        or proof.get("path") != ".ae-state/product-evidence/project-start.json"
        or not isinstance(proof.get("run_receipt"), dict)
        or proof.get("run_receipt", {}).get("path")
        != ".ae-state/product-evidence/adapter-run.json"
    ):
        raise ProductAcceptanceError("PROJECT_START_EVIDENCE_MISSING")
    proof_sha256 = proof.get("sha256")
    proof_bytes = proof.get("bytes")
    if (
        not isinstance(proof_sha256, str)
        or isinstance(proof_bytes, bool)
        or not isinstance(proof_bytes, int)
    ):
        raise ProductAcceptanceError("PROJECT_START_EVIDENCE_INVALID")
    root = source_root.resolve()
    state_root = root / ".ae-state"
    evidence_root = state_root / "product-evidence"
    proof_path = root / proof["path"]
    receipt_proof = proof["run_receipt"]
    receipt_path = root / receipt_proof["path"]
    if (
        state_root.is_symlink()
        or evidence_root.is_symlink()
        or proof_path.is_symlink()
        or receipt_path.is_symlink()
    ):
        raise ProductAcceptanceError("PROJECT_START_EVIDENCE_INVALID")
    _validate_source_file(
        root,
        relative_path=proof["path"],
        expected_sha256=proof_sha256,
        expected_bytes=proof_bytes,
        missing_code="PROJECT_START_EVIDENCE_MISSING",
        mismatch_code="PROJECT_START_EVIDENCE_MISMATCH",
    )
    _validate_source_file(
        root,
        relative_path=receipt_proof["path"],
        expected_sha256=receipt_proof.get("sha256"),
        expected_bytes=receipt_proof.get("bytes"),
        missing_code="ADAPTER_RUN_RECEIPT_MISSING",
        mismatch_code="ADAPTER_RUN_RECEIPT_MISMATCH",
    )
    try:
        payload = json.loads(proof_path.read_text(encoding="utf-8"))
        receipt = json.loads(receipt_path.read_text(encoding="utf-8"))
        identity = artifact.get("build_identity_preflight")
        identity_source = identity.get("source") if isinstance(identity, dict) else None
        identity_source_path = (
            identity_source.get("path")
            if isinstance(identity_source, dict)
            else None
        )
        identity_path = (
            root / identity_source_path
            if isinstance(identity_source_path, str)
            else None
        )
        identity_mtime = identity_path.stat().st_mtime if identity_path else None
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ProductAcceptanceError("PROJECT_START_EVIDENCE_INVALID") from exc
    captured_at = payload.get("captured_at_epoch") if isinstance(payload, dict) else None
    run_nonce = payload.get("run_nonce") if isinstance(payload, dict) else None
    receipt_started_at = receipt.get("started_at_epoch") if isinstance(receipt, dict) else None
    finished_at = receipt.get("finished_at_epoch") if isinstance(receipt, dict) else None
    exit_code = receipt.get("exit_code") if isinstance(receipt, dict) else None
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
        or identity_mtime is None
        or captured_at > identity_mtime + 1
        or not isinstance(run_nonce, str)
        or re.fullmatch(r"[0-9a-f]{32}", run_nonce) is None
        or not isinstance(receipt, dict)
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
        raise ProductAcceptanceError("PROJECT_START_EVIDENCE_INVALID")


def _validate_usage(
    evidence: dict[str, Any],
    *,
    max_claude_cost_usd: float = DEFAULT_CLAUDE_COST_LIMIT_USD,
) -> UsageEvidence:
    max_claude_cost_usd = _validate_cost_limit(max_claude_cost_usd)
    _validate_declared_cost_policy(
        evidence,
        max_claude_cost_usd=max_claude_cost_usd,
    )
    usage = evidence.get("usage")
    if not isinstance(usage, dict):
        raise ProductAcceptanceError("USAGE_NUMERIC_EVIDENCE_MISSING")
    normalized: UsageEvidence = {
        "input_tokens": _number(
            usage.get("input_tokens"), "USAGE_NUMERIC_EVIDENCE_MISSING"
        ),
        "cached_input_tokens": _number(
            usage.get("cached_input_tokens"), "USAGE_NUMERIC_EVIDENCE_MISSING"
        ),
        "output_tokens": _number(
            usage.get("output_tokens"), "USAGE_NUMERIC_EVIDENCE_MISSING"
        ),
        "cost_usd": None,
    }
    cost = usage.get("cost_usd")
    normalized["cost_usd"] = (
        None if cost is None else _number(cost, "USAGE_NUMERIC_EVIDENCE_MISSING")
    )
    if evidence["host"] == "codex":
        if normalized["input_tokens"] > 1_000_000:
            raise ProductAcceptanceError("CODEX_INPUT_BUDGET_EXCEEDED")
        if normalized["cached_input_tokens"] > 1_500_000:
            raise ProductAcceptanceError("CODEX_CACHE_BUDGET_EXCEEDED")
    elif normalized["cost_usd"] is None:
        raise ProductAcceptanceError("USAGE_NUMERIC_EVIDENCE_MISSING")
    elif normalized["cost_usd"] > max_claude_cost_usd:
        raise ProductAcceptanceError("CLAUDE_COST_BUDGET_EXCEEDED")
    return normalized


def _validate_runtime_source(
    installation: dict[str, Any],
    *,
    evidence_root: Path | None,
) -> tuple[Path, Path]:
    runtime_value = installation.get("runtime_root")
    development_value = installation.get("development_root")
    if (
        installation.get("source_isolated") is not True
        or not isinstance(runtime_value, str)
        or not isinstance(development_value, str)
    ):
        raise ProductAcceptanceError("RUNTIME_SOURCE_EVIDENCE_MISSING")
    runtime_root = Path(runtime_value).resolve()
    development_root = Path(development_value).resolve()
    if evidence_root is not None and (
        not runtime_root.is_dir() or not development_root.is_dir()
    ):
        raise ProductAcceptanceError("RUNTIME_SOURCE_EVIDENCE_MISSING")
    if (
        runtime_root == development_root
        or runtime_root.is_relative_to(development_root)
        or development_root.is_relative_to(runtime_root)
    ):
        raise ProductAcceptanceError("RUNTIME_SOURCE_NOT_ISOLATED")
    return runtime_root, development_root


def _validate_installation_source(
    installation: dict[str, Any],
    *,
    build_id: str,
    host: str,
) -> None:
    """把真实产品安装来源绑定到完整候选制品摘要。"""

    source_kind = installation.get("source_kind")
    source_ref = installation.get("source_ref")
    source_build_id = installation.get("source_build_id")
    content_sha256 = installation.get("source_content_sha256")
    if (
        source_kind != "marketplace"
        or not isinstance(source_ref, str)
        or not source_ref.strip()
        or not isinstance(source_build_id, str)
        or not isinstance(content_sha256, str)
        or len(content_sha256) != 64
        or any(char not in "0123456789abcdef" for char in content_sha256)
    ):
        raise ProductAcceptanceError("INSTALLATION_SOURCE_EVIDENCE_MISSING")
    if (
        source_build_id != build_id
        or not build_id.endswith(content_sha256[:16])
    ):
        raise ProductAcceptanceError("INSTALLATION_BUILD_ID_MISMATCH")
    registry = installation.get("registry_evidence")
    signature = registry.get("cli_signature") if isinstance(registry, dict) else None
    try:
        expected_authority, expected_team = expected_vendor_identity(host)
        expected_publisher = expected_windows_publisher(host)
    except ValueError:
        expected_authority, expected_team = "", ""
        expected_publisher = ""
    executables = signature.get("executables") if isinstance(signature, dict) else None
    executable = (
        executables[0]
        if isinstance(executables, list) and len(executables) == 1
        and isinstance(executables[0], dict)
        else None
    )
    if registry is not None and (
        not isinstance(registry, dict)
        or registry.get("schema_version") != "1.1"
        or registry.get("host") != host
        or not isinstance(registry.get("host_cli_path"), str)
        or not Path(registry["host_cli_path"]).is_absolute()
        or registry.get("marketplace_name") != "auto-engineering"
        or registry.get("marketplace_source_kind")
        != ("local" if host == "codex" else "directory")
        or registry.get("plugin_id") != "auto-engineering@auto-engineering"
        or registry.get("marketplace_root") != source_ref
        or registry.get("build_id") != source_build_id
        or registry.get("content_sha256") != content_sha256
        or not isinstance(registry.get("plugin_root"), str)
        or not isinstance(registry.get("marketplace_plugin_root"), str)
        or not isinstance(registry.get("build_info_sha256"), str)
        or len(registry["build_info_sha256"]) != 64
        or any(
            character not in "0123456789abcdef"
            for character in registry["build_info_sha256"]
        )
        or isinstance(registry.get("build_info_bytes"), bool)
        or not isinstance(registry.get("build_info_bytes"), int)
        or registry["build_info_bytes"] <= 0
        or not Path(registry["marketplace_root"]).is_absolute()
        or not Path(registry["plugin_root"]).is_absolute()
        or not Path(registry["marketplace_plugin_root"]).is_absolute()
        or not isinstance(signature, dict)
        or signature.get("verification_status") != "verified"
        or signature.get("platform") not in {"macos", "windows"}
        or executable is None
        or not isinstance(executable.get("path"), str)
        or not Path(executable["path"]).is_absolute()
        or (
            signature.get("platform") == "macos"
            and (
                executable.get("authority") != expected_authority
                or executable.get("team_identifier") != expected_team
                or not isinstance(executable.get("cdhash"), str)
                or re.fullmatch(r"[a-f0-9]{40,64}", executable["cdhash"]) is None
            )
        )
        or (
            signature.get("platform") == "windows"
            and (
                executable.get("publisher") != expected_publisher
                or not isinstance(executable.get("subject"), str)
                or not isinstance(executable.get("thumbprint"), str)
                or re.fullmatch(r"[a-f0-9]{40}", executable["thumbprint"]) is None
                or not isinstance(executable.get("sha256"), str)
                or re.fullmatch(r"[a-f0-9]{64}", executable["sha256"]) is None
            )
        )
    ):
        raise ProductAcceptanceError("INSTALLATION_REGISTRY_EVIDENCE_INVALID")


def _validate_canary_event_store_single(
    evidence: dict[str, Any],
    *,
    canary_root: Path,
) -> None:
    """重新读取 Canary EventStore，验证摘要没有脱离恢复事实链。"""

    canary = evidence.get("canary")
    if not isinstance(canary, dict):
        raise ProductAcceptanceError("CANARY_EVENT_STORE_EVIDENCE_MISSING")
    source = canary.get("event_store_source")
    if not isinstance(source, dict):
        raise ProductAcceptanceError("CANARY_EVENT_STORE_EVIDENCE_MISSING")
    root = canary_root.resolve()
    declared_root = source.get("root")
    if not isinstance(declared_root, str) or Path(declared_root).resolve() != root:
        raise ProductAcceptanceError("CANARY_EVENT_STORE_ROOT_MISMATCH")
    thread_id = source.get("thread_id")
    recovery_id = canary.get("recovery_action_message_id")
    if not isinstance(thread_id, str) or not thread_id or not isinstance(recovery_id, str):
        raise ProductAcceptanceError("CANARY_EVENT_STORE_EVIDENCE_INVALID")
    try:
        database = project_event_store_path(root)
    except EventStorePathError as exc:
        raise ProductAcceptanceError(str(exc)) from exc
    try:
        with SQLiteEventStore(database, read_only=True) as event_store:
            if event_store.thread_ids() != [thread_id]:
                raise ProductAcceptanceError("CANARY_EVENT_THREAD_INVALID")
            signature = event_store.semantic_signature(thread_id)
            stream = event_store.load_stream(thread_id)
    except ProductAcceptanceError:
        raise
    except (OSError, sqlite3.Error, ValueError, RuntimeError) as exc:
        raise ProductAcceptanceError("CANARY_EVENT_STORE_UNREADABLE") from exc
    if signature is None or list(signature) != source.get("semantic_signature"):
        raise ProductAcceptanceError("CANARY_EVENT_STORE_SIGNATURE_MISMATCH")
    if not recovery_id or Path(recovery_id).name != recovery_id or "\\" in recovery_id:
        raise ProductAcceptanceError("CANARY_RECOVERY_EVENT_BINDING_MISSING")
    actions: list[tuple[int, dict[str, Any]]] = []
    accepted: list[tuple[int, Any, dict[str, Any]]] = []
    issued_action_ids: list[str] = []
    for index, event in enumerate(stream):
        payload = event.to_dict().get("payload")
        if not isinstance(payload, dict):
            continue
        if event.event_type.value == "ActionIssued":
            action = payload.get("action")
            if isinstance(action, dict):
                action_id = action.get("message_id")
                if not isinstance(action_id, str) or not action_id:
                    raise ProductAcceptanceError("CANARY_EVENT_STORE_EVIDENCE_INVALID")
                issued_action_ids.append(action_id)
            if isinstance(action, dict) and action.get("message_id") == recovery_id:
                actions.append((index, action))
        elif (
            event.event_type.value == "ResultAccepted"
            and event.causation_id == recovery_id
        ):
            accepted.append((index, event, payload))
    if len(actions) != 1 or len(accepted) != 1:
        raise ProductAcceptanceError("CANARY_RECOVERY_EVENT_BINDING_MISSING")
    action_index, action = actions[0]
    accepted_index, accepted_event, accepted_payload = accepted[0]
    accepted_result_id = accepted_payload.get("result_message_id")
    if (
        not isinstance(action.get("spawn"), dict)
        or action_index >= accepted_index
        or not isinstance(accepted_result_id, str)
        or not accepted_result_id
    ):
        raise ProductAcceptanceError("CANARY_RECOVERY_EVENT_BINDING_MISSING")
    try:
        actual_manual_repairs = manual_reopen_count(
            OutcomeJournal(root), sorted(issued_action_ids)
        )
    except OutcomeJournalTransitionError as exc:
        raise ProductAcceptanceError("MANUAL_PROTOCOL_REPAIRS_SOURCE_INVALID") from exc
    if canary.get("manual_protocol_repairs") != actual_manual_repairs:
        raise ProductAcceptanceError("MANUAL_PROTOCOL_REPAIRS_MISMATCH")
    if actual_manual_repairs != 0:
        raise ProductAcceptanceError("MANUAL_PROTOCOL_REPAIRS_PRESENT")
    journal_path = (
        root / ".ae-state" / "host-runtime" / "outcomes" / f"{recovery_id}.json"
    )
    try:
        journal = json.loads(journal_path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise ProductAcceptanceError("CANARY_RECOVERY_JOURNAL_INVALID") from exc
    if not isinstance(journal, dict):
        raise ProductAcceptanceError("CANARY_RECOVERY_JOURNAL_INVALID")
    history = journal.get("rejection_history")
    result = journal.get("result")
    attempt = journal.get("attempt")
    if (
        journal.get("schema_version") != "1.1"
        or journal.get("status") != "accepted"
        or journal.get("action_message_id") != recovery_id
        or journal.get("accepted_result_message_id") != accepted_result_id
        or not isinstance(result, dict)
        or result.get("message_id") != accepted_result_id
        or result.get("causation_id") != recovery_id
        or not isinstance(attempt, int)
        or isinstance(attempt, bool)
        or not isinstance(history, list)
        or not history
        or attempt != len(history) + 1
    ):
        raise ProductAcceptanceError("CANARY_RECOVERY_JOURNAL_INVALID")
    rejection_payloads: list[dict[str, Any]] = []
    for index, event in enumerate(stream):
        if event.event_type.value != "ResultRejectionRecorded":
            continue
        if event.causation_id != recovery_id:
            continue
        payload = event.to_dict().get("payload")
        if (
            index <= action_index
            or index >= accepted_index
            or not isinstance(payload, dict)
            or not is_valid_result_rejection_payload(payload, recovery_id)
        ):
            raise ProductAcceptanceError("CANARY_RECOVERY_EVENT_BINDING_MISSING")
        rejection_payloads.append(payload)
    if (
        any(not isinstance(item, dict) for item in history)
        or len(history) != len(rejection_payloads)
        or any(
            sum(
                all(
                    item.get(key) == payload.get(key)
                    for key in (
                        "error_code",
                        "violations",
                        "candidate_sha256",
                        "candidate_result_message_id",
                        "rejection_source",
                    )
                )
                for payload in rejection_payloads
            ) != 1
            for item in history
        )
        or any(
            sum(
                all(
                    item.get(key) == payload.get(key)
                    for key in (
                        "error_code",
                        "violations",
                        "candidate_sha256",
                        "candidate_result_message_id",
                        "rejection_source",
                    )
                )
                for item in history
            ) != 1
            for payload in rejection_payloads
        )
        or attempt != len(rejection_payloads) + 1
        or accepted_event.causation_id != recovery_id
    ):
        raise ProductAcceptanceError("CANARY_RECOVERY_EVENT_BINDING_MISSING")


def _validate_canary_event_store(
    evidence: dict[str, Any],
    *,
    canary_root: Path,
    profile: str = "legacy",
) -> None:
    """Re-derive the complete ordered recovery set, then verify each chain."""

    if profile not in {"legacy", "normal"}:
        raise ProductAcceptanceError("CANARY_PROFILE_INVALID")
    canary = evidence.get("canary")
    if not isinstance(canary, dict):
        raise ProductAcceptanceError("CANARY_EVENT_STORE_EVIDENCE_MISSING")
    declared = canary.get("recovery_actions")
    if not isinstance(declared, list) or (not declared and profile == "legacy"):
        raise ProductAcceptanceError("CANARY_RECOVERY_NOT_VERIFIED")

    root = canary_root.resolve()
    source = canary.get("event_store_source")
    declared_root = source.get("root") if isinstance(source, dict) else None
    if not isinstance(declared_root, str) or Path(declared_root).resolve() != root:
        raise ProductAcceptanceError("CANARY_EVENT_STORE_ROOT_MISMATCH")
    try:
        database = project_event_store_path(root)
    except EventStorePathError as exc:
        raise ProductAcceptanceError(str(exc)) from exc
    try:
        with SQLiteEventStore(database, read_only=True) as event_store:
            thread_ids = event_store.thread_ids()
            if len(thread_ids) != 1:
                raise ProductAcceptanceError("CANARY_EVENT_THREAD_INVALID")
            stream = event_store.load_stream(thread_ids[0])
    except ProductAcceptanceError:
        raise
    except (OSError, sqlite3.Error, ValueError, RuntimeError) as exc:
        raise ProductAcceptanceError("CANARY_EVENT_STORE_UNREADABLE") from exc

    try:
        validate_terminal_event_order([event.event_type.value for event in stream])
    except CanaryRecoveryError as exc:
        raise ProductAcceptanceError(str(exc)) from exc

    actions: list[dict[str, Any]] = []
    accepted_results: dict[str, tuple[str, int]] = {}
    rejection_facts: dict[str, list[dict[str, Any]]] = {}
    conflicting_ids: set[str] = set()
    for index, event in enumerate(stream):
        event_type = event.event_type.value
        payload = event.to_dict().get("payload")
        if event_type == "ActionIssued" and isinstance(payload, dict):
            action = payload.get("action")
            if isinstance(action, dict):
                actions.append(action)
        elif event_type == "ResultRejectionRecorded":
            action_id = event.causation_id
            if isinstance(action_id, str):
                rejection_facts.setdefault(action_id, []).append({
                    "sequence": getattr(event, "sequence", index),
                    "causation_id": event.causation_id,
                    "payload": payload,
                })
        elif event_type == "ResultAccepted" and isinstance(payload, dict):
            action_id = event.causation_id
            result_id = payload.get("result_message_id")
            if isinstance(action_id, str) and isinstance(result_id, str) and result_id:
                previous = accepted_results.get(action_id)
                if previous is not None and previous[0] != result_id:
                    conflicting_ids.add(action_id)
                accepted_results[action_id] = (
                    result_id, getattr(event, "sequence", index),
                )
    for action_id in conflicting_ids:
        accepted_results.pop(action_id, None)
    try:
        candidates = journal_recovery_candidates(
            root, actions, accepted_results, rejection_facts,
        )
    except CanaryRecoveryError as exc:
        raise ProductAcceptanceError(str(exc)) from exc

    declared_ids: list[str] = []
    for item in declared:
        if not _is_verified_recovery_action(item):
            raise ProductAcceptanceError("CANARY_RECOVERY_NOT_VERIFIED")
        action_id = item.get("action_message_id")
        if (
            not isinstance(action_id, str)
            or not action_id
            or item.get("result_causation_id") != action_id
        ):
            raise ProductAcceptanceError("CANARY_RECOVERY_NOT_VERIFIED")
        declared_ids.append(action_id)
    candidate_ids = [item[0] for item in candidates]
    if len(set(declared_ids)) != len(declared_ids) or declared_ids != candidate_ids:
        raise ProductAcceptanceError("CANARY_RECOVERY_EVENT_BINDING_MISSING")

    for item in declared:
        single_evidence = {**evidence, "canary": {
            **canary,
            "recovery_method": item["method"],
            "recovery_action_message_id": item["action_message_id"],
            "recovery_result_causation_id": item["result_causation_id"],
        }}
        _validate_canary_event_store_single(
            single_evidence, canary_root=root,
        )


def _observation_file(root: Path, relative: str) -> Path:
    """统一拒绝循环链接、缺失文件与越界路径，兼容不同 Python 的解析异常。"""
    try:
        path = (root / relative).resolve(strict=True)
    except (OSError, RuntimeError) as exc:
        raise ProductAcceptanceError("CANARY_WORKER_OBSERVATION_MISSING") from exc
    if not path.is_relative_to(root) or not path.is_file():
        raise ProductAcceptanceError("CANARY_WORKER_OBSERVATION_MISSING")
    return path


def _validate_canary_worker_observations(
    evidence: dict[str, Any],
    *,
    canary_root: Path,
    profile: str = "legacy",
) -> None:
    """重验 Canary 的真实 Worker 观察文件及 Action/代际/fence 绑定。"""

    if profile not in {"legacy", "normal"}:
        raise ProductAcceptanceError("CANARY_PROFILE_INVALID")
    canary = evidence.get("canary")
    if not isinstance(canary, dict):
        raise ProductAcceptanceError("CANARY_WORKER_OBSERVATION_EVIDENCE_MISSING")
    summary = canary.get("worker_observations")
    host = evidence.get("host")
    root = canary_root.resolve()
    if not isinstance(summary, dict) or not isinstance(host, str):
        raise ProductAcceptanceError("CANARY_WORKER_OBSERVATION_EVIDENCE_MISSING")
    try:
        expected_contract = WorkerObservationContract.for_platform(host)
    except WorkerObservationContractError as exc:
        raise ProductAcceptanceError("CANARY_WORKER_OBSERVATION_HOST_INVALID") from exc
    records = summary.get("records")
    if (
        summary.get("mode") != expected_contract.mode
        or summary.get("wait_verified") is not True
        or not isinstance(records, list)
        or not records
    ):
        raise ProductAcceptanceError("CANARY_WORKER_OBSERVATION_EVIDENCE_INVALID")
    try:
        database = project_event_store_path(root)
    except EventStorePathError as exc:
        raise ProductAcceptanceError(str(exc)) from exc
    try:
        with SQLiteEventStore(database, read_only=True) as event_store:
            thread_ids = event_store.thread_ids()
            if len(thread_ids) != 1:
                raise ProductAcceptanceError("CANARY_WORKER_ACTION_INVALID")
            stream = event_store.load_stream(thread_ids[0])
    except ProductAcceptanceError:
        raise
    except (OSError, sqlite3.Error, ValueError, RuntimeError) as exc:
        raise ProductAcceptanceError("CANARY_WORKER_ACTION_INVALID") from exc
    expected: dict[tuple[str, str], tuple[int, str, str]] = {}
    expected_native_results: dict[tuple[str, str], tuple[int, str]] = {}
    outcome_handles: dict[tuple[str, str], str] = {}
    for event in stream:
        if event.event_type.value != "ActionIssued":
            continue
        payload = event.to_dict()["payload"]
        action = payload.get("action") if isinstance(payload, dict) else None
        if not isinstance(action, dict) or not isinstance(action.get("spawn"), dict):
            continue
        action_id = action.get("message_id")
        execution = action.get("host_execution")
        if not isinstance(action_id, str) or not action_id:
            raise ProductAcceptanceError("CANARY_WORKER_ACTION_INVALID")
        invocations = action["spawn"].get("invocations")
        if not isinstance(invocations, list) or not invocations:
            raise ProductAcceptanceError("CANARY_WORKER_ACTION_INVALID")
        invocation_ids = [
            item.get("worker_id") for item in invocations if isinstance(item, dict)
        ]
        if (
            len(invocation_ids) != len(invocations)
            or any(not isinstance(item, str) for item in invocation_ids)
            or any(not item for item in invocation_ids)
            or len(set(invocation_ids)) != len(invocation_ids)
        ):
            raise ProductAcceptanceError("CANARY_WORKER_ACTION_INVALID")
        action_outcome_handles: dict[str, str] = {}
        if isinstance(execution, dict):
            try:
                contract = WorkerObservationContract.from_dict(
                    execution.get("worker_observation", {}),
                )
            except WorkerObservationContractError as exc:
                raise ProductAcceptanceError(
                    "CANARY_WORKER_CONTRACT_INVALID"
                ) from exc
            if contract != expected_contract:
                raise ProductAcceptanceError("CANARY_WORKER_CONTRACT_MISMATCH")
            workers = execution.get("workers")
            if not isinstance(workers, list) or len(workers) != len(invocation_ids):
                raise ProductAcceptanceError("CANARY_WORKER_ACTION_INVALID")
        else:
            identity = action.get("worker_execution_identity")
            if (
                not isinstance(identity, dict)
                or identity.get("role") != "worker"
                or identity.get("stage") != action.get("stage")
                or identity.get("inherit_parent_context") is not False
                or identity.get("may_drive_loop") is not False
                or identity.get("may_spawn_workers") is not False
            ):
                raise ProductAcceptanceError("CANARY_WORKER_ACTION_INVALID")
            try:
                journal = OutcomeJournal(root).load(action_id)
            except OutcomeJournalTransitionError as exc:
                raise ProductAcceptanceError(
                    "CANARY_WORKER_OUTCOME_JOURNAL_INVALID"
                ) from exc
            outcomes = journal.get("outcomes") if isinstance(journal, dict) else None
            if (
                not isinstance(journal, dict)
                or journal.get("action_message_id") != action_id
                or journal.get("status") not in {"accepted", "committed"}
                or not isinstance(outcomes, list)
                or len(outcomes) != len(invocation_ids)
            ):
                raise ProductAcceptanceError("CANARY_WORKER_OUTCOME_JOURNAL_INVALID")
            workers = []
            for outcome in outcomes:
                if not isinstance(outcome, dict):
                    raise ProductAcceptanceError(
                        "CANARY_WORKER_OUTCOME_JOURNAL_INVALID"
                    )
                worker_id = outcome.get("worker_id")
                generation = outcome.get("execution_generation")
                fence = outcome.get("fencing_token")
                handle = outcome.get("native_worker_handle")
                if (
                    not isinstance(worker_id, str)
                    or worker_id in action_outcome_handles
                    or worker_id not in invocation_ids
                    or not isinstance(generation, int)
                    or isinstance(generation, bool)
                    or generation < 1
                    or not isinstance(fence, str)
                    or fence != worker_fencing_token(
                        action_id, worker_id, generation,
                    )
                    or outcome.get("status") != "completed"
                    or not isinstance(handle, str)
                    or not handle
                ):
                    raise ProductAcceptanceError(
                        "CANARY_WORKER_OUTCOME_JOURNAL_INVALID"
                    )
                action_outcome_handles[worker_id] = handle
                workers.append({
                    "worker_id": worker_id,
                    "execution_generation": generation,
                    "fencing_token": fence,
                    "observation_path": observation_relative_path(
                        action_id, worker_id, generation,
                    ).as_posix(),
                })
            if set(action_outcome_handles) != set(invocation_ids):
                raise ProductAcceptanceError("CANARY_WORKER_OUTCOME_JOURNAL_INVALID")
            outcome_handles.update({
                (action_id, worker_id): handle
                for worker_id, handle in action_outcome_handles.items()
            })
        worker_ids: set[str] = set()
        for worker in workers:
            if not isinstance(worker, dict):
                raise ProductAcceptanceError("CANARY_WORKER_ACTION_INVALID")
            worker_id = worker.get("worker_id")
            generation = worker.get("execution_generation")
            fence = worker.get("fencing_token")
            relative = worker.get("observation_path")
            if (
                not isinstance(worker_id, str)
                or worker_id in worker_ids
                or not isinstance(generation, int)
                or isinstance(generation, bool)
                or not isinstance(fence, str)
            ):
                raise ProductAcceptanceError("CANARY_WORKER_ACTION_INVALID")
            worker_ids.add(worker_id)
            try:
                expected_path = observation_relative_path(
                    action_id, worker_id, generation,
                ).as_posix()
            except WorkerObservationContractError as exc:
                raise ProductAcceptanceError("CANARY_WORKER_ACTION_INVALID") from exc
            if relative != expected_path:
                raise ProductAcceptanceError("CANARY_WORKER_PATH_MISMATCH")
            expected[(action_id, worker_id)] = (generation, fence, relative)
            expected_native_results[(action_id, worker_id)] = (
                generation,
                worker_native_result_path(action_id, worker_id, generation),
            )
        if worker_ids != set(invocation_ids):
            raise ProductAcceptanceError("CANARY_WORKER_ACTION_INVALID")
    declared: dict[tuple[str, str], dict[str, Any]] = {}
    for item in records:
        if not isinstance(item, dict):
            raise ProductAcceptanceError("CANARY_WORKER_OBSERVATION_EVIDENCE_INVALID")
        action_id = item.get("action_message_id")
        worker_id = item.get("worker_id")
        if (
            not isinstance(action_id, str) or not action_id
            or not isinstance(worker_id, str) or not worker_id
        ):
            raise ProductAcceptanceError("CANARY_WORKER_OBSERVATION_EVIDENCE_INVALID")
        key = (action_id, worker_id)
        if key in declared:
            raise ProductAcceptanceError("CANARY_WORKER_OBSERVATION_EVIDENCE_INVALID")
        declared[key] = item
    if set(declared) != set(expected):
        raise ProductAcceptanceError("CANARY_WORKER_OBSERVATION_BINDING_MISMATCH")
    observed_wait = host != "codex"
    for key, (generation, fence, relative) in expected.items():
        item = declared[key]
        path = _observation_file(root, relative)
        try:
            raw = path.read_bytes()
            record = WorkerObservationRecord.from_dict(
                json.loads(raw.decode("utf-8")),
            )
        except (OSError, UnicodeDecodeError, json.JSONDecodeError,
                WorkerObservationContractError) as exc:
            raise ProductAcceptanceError("CANARY_WORKER_OBSERVATION_INVALID") from exc
        if (
            hashlib.sha256(raw).hexdigest() != item.get("sha256")
            or len(raw) != item.get("bytes")
            or item.get("path") != relative
            or item.get("execution_generation") != generation
            or item.get("fencing_token") != fence
            or record.action_message_id != key[0]
            or record.worker_id != key[1]
            or record.execution_generation != generation
            or record.fencing_token != fence
            or record.native_status != "completed"
            or not record.owner_known
            or not record.native_worker_handle
            or (
                key in outcome_handles
                and record.native_worker_handle != outcome_handles[key]
            )
            or (host == "claude-code" and record.wait_attempt != 0)
            or item.get("native_status") != record.native_status
            or item.get("wait_attempt") != record.wait_attempt
        ):
            raise ProductAcceptanceError("CANARY_WORKER_OBSERVATION_MISMATCH")
        observed_wait = observed_wait or (
            host == "codex"
            and record.wait_attempt >= (1 if profile == "normal" else 2)
        )
    if not observed_wait:
        raise ProductAcceptanceError("CANARY_WAIT_NOT_OBSERVED")

    native_manifest = canary.get("native_result_manifest")
    canary_source = evidence.get("canary_source")
    if (
        not isinstance(native_manifest, list)
        or not isinstance(canary_source, dict)
        or canary_source.get("native_result_manifest") != native_manifest
    ):
        raise ProductAcceptanceError("CANARY_NATIVE_RESULT_EVIDENCE_INVALID")
    declared_native: dict[tuple[str, str], dict[str, Any]] = {}
    for item in native_manifest:
        if not isinstance(item, dict):
            raise ProductAcceptanceError("CANARY_NATIVE_RESULT_EVIDENCE_INVALID")
        action_id = item.get("action_message_id")
        worker_id = item.get("worker_id")
        if (
            not isinstance(action_id, str)
            or not action_id
            or not isinstance(worker_id, str)
            or not worker_id
        ):
            raise ProductAcceptanceError("CANARY_NATIVE_RESULT_EVIDENCE_INVALID")
        key = (action_id, worker_id)
        if key in declared_native:
            raise ProductAcceptanceError("CANARY_NATIVE_RESULT_EVIDENCE_INVALID")
        declared_native[key] = item
    if set(declared_native) != set(expected_native_results):
        raise ProductAcceptanceError("CANARY_NATIVE_RESULT_BINDING_MISMATCH")
    for key, (generation, expected_path) in expected_native_results.items():
        item = declared_native[key]
        relative = item.get("path")
        digest = item.get("sha256")
        size = item.get("bytes")
        if (
            relative != expected_path
            or not isinstance(digest, str)
            or re.fullmatch(r"[0-9a-f]{64}", digest) is None
            or not isinstance(size, int)
            or isinstance(size, bool)
            or size <= 0
        ):
            raise ProductAcceptanceError("CANARY_NATIVE_RESULT_EVIDENCE_INVALID")
        path = (root / relative).resolve()
        if not path.is_relative_to(root) or not path.is_file():
            raise ProductAcceptanceError("CANARY_NATIVE_RESULT_MISSING")
        try:
            raw = path.read_bytes()
            validate_native_result_evidence(
                root,
                action_message_id=key[0],
                worker_id=key[1],
                execution_generation=generation,
                fencing_token=expected[key][1],
                native_result_ref=relative,
                raw_envelope=raw,
                require_receipt=profile == "normal",
            )
        except (OSError, NativeResultCaptureError) as exc:
            raise ProductAcceptanceError("CANARY_NATIVE_RESULT_INVALID") from exc
        if len(raw) != size or hashlib.sha256(raw).hexdigest() != digest:
            raise ProductAcceptanceError("CANARY_NATIVE_RESULT_MISMATCH")


def _event_stream_digest(facts: list[dict[str, Any]]) -> str:
    """只对 EventStore 事实序列取摘要，不把业务 payload 放入验收报告。"""

    encoded = json.dumps(
        facts, ensure_ascii=False, sort_keys=True, separators=(",", ":"),
        allow_nan=False,
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _is_valid_golden_terminal_event(
    terminal: Any,
    issued: list[dict[str, Any]],
    completed: list[dict[str, Any]],
) -> bool:
    """按 Loop 核心事件契约校验终止 Action 与 LoopCompleted 因果绑定。"""

    if not isinstance(terminal, dict) or not issued or issued[-1] != terminal:
        return False
    if len(completed) != 1 or terminal.get("action") != "done":
        return False
    if terminal.get("verdict") != "GOAL_ACHIEVED":
        return False
    payload = completed[0].get("payload")
    return (
        completed[0].get("causation_id") == terminal.get("message_id")
        and isinstance(payload, dict)
        and payload.get("action") == "done"
        and payload.get("verdict") == "GOAL_ACHIEVED"
        and payload.get("verdict") == terminal.get("verdict")
        and type(payload.get("tick")) is int
        and payload.get("tick") == terminal.get("tick")
    )


def _read_design_decision_evidence(project_root: Path) -> dict[str, Any]:
    """从 EventStore 重建 Architect 决策证据，并核对原始设计文件。"""

    from auto_engineering.loop.design_decision_ledger import (
        DesignDecisionError,
        DesignDecisionLedger,
    )
    from auto_engineering.loop.events import LoopEventType

    root = project_root.resolve()
    state_dir = root / ".ae-state"
    try:
        database = project_event_store_path(root)
    except EventStorePathError as exc:
        raise ProductAcceptanceError(str(exc)) from exc
    ledger_path = state_dir / "design-decision-ledger.json"
    if any(
        path.is_symlink() or not path.resolve().is_relative_to(root)
        for path in (ledger_path,)
    ):
        raise ProductAcceptanceError("PROJECT_EVENT_STORE_PATH_INVALID")
    try:
        with SQLiteEventStore(database, read_only=True) as store:
            thread_ids = store.thread_ids()
            if len(thread_ids) != 1:
                raise ProductAcceptanceError("DESIGN_DECISION_EVENT_THREAD_INVALID")
            events = store.load_stream(thread_ids[0])
    except ProductAcceptanceError:
        raise
    except (OSError, sqlite3.Error, ValueError, RuntimeError) as exc:
        raise ProductAcceptanceError("DESIGN_DECISION_EVENT_STORE_UNREADABLE") from exc

    accepted = [
        event for event in events
        if event.event_type is LoopEventType.ARCHITECTURE_BASELINE_ACCEPTED
    ]
    if not accepted:
        raise ProductAcceptanceError("DESIGN_DECISION_BASELINE_MISSING")
    baseline = accepted[-1].payload.get("baseline")
    raw_evidence = (
        baseline.get("design_decision_evidence")
        if isinstance(baseline, Mapping) else None
    )
    if not isinstance(raw_evidence, Mapping):
        raise ProductAcceptanceError("DESIGN_DECISION_EVIDENCE_MISSING")
    source_ref = raw_evidence.get("source_ref")
    source_sha256 = raw_evidence.get("source_sha256")
    impacts = raw_evidence.get("impacts")
    if (
        raw_evidence.get("semantic_enforcement") != "full"
        or not isinstance(source_ref, str)
        or not source_ref
        or Path(source_ref).is_absolute()
        or not isinstance(source_sha256, str)
        or len(source_sha256) != 64
        or not isinstance(impacts, Sequence)
        or isinstance(impacts, (str, bytes))
        or not isinstance(baseline, Mapping)
        or not isinstance(baseline.get("baseline_id"), str)
    ):
        raise ProductAcceptanceError("DESIGN_DECISION_EVIDENCE_PARTIAL")

    source_candidate = root / source_ref
    source_path = source_candidate.resolve()
    if (
        ledger_path.is_symlink()
        or source_candidate.is_symlink()
        or not source_path.is_relative_to(root)
        or not source_path.is_file()
    ):
        raise ProductAcceptanceError("DESIGN_DECISION_SOURCE_INVALID")
    try:
        source_digest = hashlib.sha256(source_path.read_bytes()).hexdigest()
        ledger = DesignDecisionLedger.from_project(root)
        if ledger.source_ref != source_ref or ledger.source_sha256 != source_digest:
            raise ProductAcceptanceError("DESIGN_DECISION_SOURCE_MISMATCH")
        approved = DesignDecisionLedger.project_approved_changes(events)
        ledger.validate_source_binding(
            source_sha256=source_digest,
            binding_decision_ids=(
                decision.decision_id for decision in ledger.decisions
                if decision.classification == "binding"
            ),
        )
        ledger.validate_impacts(impacts, approved_changes=approved)
    except DesignDecisionError as exc:
        raise ProductAcceptanceError("DESIGN_DECISION_LEDGER_INVALID") from exc
    except ProductAcceptanceError:
        raise
    except OSError as exc:
        raise ProductAcceptanceError("DESIGN_DECISION_SOURCE_UNREADABLE") from exc
    if (
        ledger.source_ref != source_ref
        or source_digest != source_sha256
        or ledger.enforcement_status != "full"
    ):
        raise ProductAcceptanceError("DESIGN_DECISION_SOURCE_MISMATCH")

    binding_ids = {
        decision.decision_id for decision in ledger.decisions
        if decision.classification == "binding"
        and decision.scope.value == "current"
    }
    impact_ids = {
        item.get("decision_id") for item in impacts
        if isinstance(item, Mapping)
    }
    return {
        "schema_version": "1.0",
        "thread_id": thread_ids[0],
        "baseline_id": baseline["baseline_id"],
        "semantic_enforcement": "full",
        "source_ref": source_ref,
        "source_sha256": source_sha256,
        "binding_decision_count": len(binding_ids),
        "covered_binding_decision_count": len(binding_ids & impact_ids),
        # validate_impacts 仅接受 preserve 或有 EventStore 批准事实的 change；
        # 因而该零值有决策账本与事件流作为依据，不是默认填充值。
        "unapproved_changes": 0,
        "impacts": [dict(item) for item in impacts if isinstance(item, Mapping)],
    }


def _validate_golden_event_store(
    artifact: dict[str, Any], *, project_root: Path,
) -> tuple[list[UsageRecord], set[str], set[tuple[str, str]]]:
    """从黄金项目事实流重验 L4 终态，不能只相信采集 artifact。"""

    source = artifact.get("event_store_source")
    root = project_root.resolve()
    if not isinstance(source, dict):
        raise ProductAcceptanceError("GOLDEN_EVENT_STORE_EVIDENCE_MISSING")
    thread_id = source.get("thread_id")
    if (
        not isinstance(thread_id, str) or not thread_id
        or not isinstance(source.get("root"), str)
        or Path(source["root"]).resolve() != root
        or source.get("event_store_path") != ".ae-state/events.db"
        or not isinstance(source.get("semantic_signature"), list)
        or not isinstance(source.get("stream_sha256"), str)
    ):
        raise ProductAcceptanceError("GOLDEN_EVENT_STORE_EVIDENCE_INVALID")
    try:
        try:
            database = project_event_store_path(root)
        except EventStorePathError as exc:
            raise ProductAcceptanceError(str(exc)) from exc
        with SQLiteEventStore(database, read_only=True) as store:
            if store.thread_ids() != [thread_id]:
                raise ProductAcceptanceError("GOLDEN_EVENT_THREAD_INVALID")
            signature = store.semantic_signature(thread_id)
            stream = store.load_stream(thread_id)
    except ProductAcceptanceError:
        raise
    except (OSError, sqlite3.Error, ValueError, RuntimeError) as exc:
        raise ProductAcceptanceError("GOLDEN_EVENT_STORE_UNREADABLE") from exc
    if signature is None or list(signature) != source["semantic_signature"]:
        raise ProductAcceptanceError("GOLDEN_EVENT_STORE_SIGNATURE_MISMATCH")
    facts = [
        {
            "sequence": event.sequence,
            "thread_id": event.thread_id,
            "event_type": event.event_type.value,
            "causation_id": event.causation_id,
            "payload": event.to_dict()["payload"],
        }
        for event in stream
    ]
    if _event_stream_digest(facts) != source["stream_sha256"]:
        raise ProductAcceptanceError("GOLDEN_EVENT_STORE_DIGEST_MISMATCH")
    if sorted({fact["event_type"] for fact in facts}) != artifact.get("event_types"):
        raise ProductAcceptanceError("GOLDEN_EVENT_TYPES_MISMATCH")
    try:
        validate_terminal_event_order([fact["event_type"] for fact in facts])
    except CanaryRecoveryError as exc:
        code = (
            "GOLDEN_EVENTS_AFTER_TERMINAL"
            if str(exc) == "CANARY_EVENTS_AFTER_TERMINAL"
            else "GOLDEN_TERMINAL_EVENT_INVALID"
        )
        raise ProductAcceptanceError(code) from exc
    terminal = artifact.get("terminal_action")
    completed = [fact for fact in facts if fact["event_type"] == "LoopCompleted"]
    issued = [
        fact["payload"].get("action") for fact in facts
        if fact["event_type"] == "ActionIssued"
        and isinstance(fact["payload"].get("action"), dict)
    ]
    issued_action_ids = {
        action.get("message_id") for action in issued
        if isinstance(action.get("message_id"), str)
    }
    worker_action_ids = {
        action["message_id"] for action in issued
        if isinstance(action.get("message_id"), str)
        and isinstance(action.get("spawn"), dict)
    }
    worker_identities: set[tuple[str, str]] = set()
    for action in issued:
        spawn = action.get("spawn")
        if not isinstance(spawn, dict):
            continue
        invocations = spawn.get("invocations")
        if not isinstance(invocations, list) or not invocations:
            raise ProductAcceptanceError("GOLDEN_WORKER_INVOCATIONS_INVALID")
        action_id = action.get("message_id")
        invocation_ids: set[str] = set()
        for invocation in invocations:
            worker_id = (
                invocation.get("worker_id")
                if isinstance(invocation, dict)
                else None
            )
            if (
                not isinstance(action_id, str)
                or not isinstance(worker_id, str)
                or not worker_id
                or worker_id in invocation_ids
            ):
                raise ProductAcceptanceError("GOLDEN_WORKER_INVOCATIONS_INVALID")
            invocation_ids.add(worker_id)
            worker_identities.add((action_id, worker_id))
    receipts = artifact.get("action_receipts")
    receipt_action_ids = {
        receipt.get("action_message_id") for receipt in receipts
        if isinstance(receipt, dict)
    } if isinstance(receipts, list) else set()
    if (
        not worker_action_ids.issubset(receipt_action_ids)
        or not receipt_action_ids.issubset(issued_action_ids)
    ):
        raise ProductAcceptanceError("ACTION_RECEIPT_ACTION_BINDING_MISMATCH")
    if (
        not _is_valid_golden_terminal_event(terminal, issued, completed)
        or any(fact["event_type"] == "LoopFailed" for fact in facts)
    ):
        raise ProductAcceptanceError("GOLDEN_TERMINAL_EVENT_INVALID")
    return usage_records_from_events(stream), issued_action_ids, worker_identities


def _validate_build_identity_preflight(
    artifact: dict[str, Any],
    candidate_build_info: dict[str, str],
    *,
    source_root: Path | None = None,
) -> None:
    """要求真实产品 artifact 证明首个 Loop Action 前执行了身份预检。"""

    preflight = artifact.get("build_identity_preflight")
    if not isinstance(preflight, dict):
        raise ProductAcceptanceError("PRODUCT_BUILD_IDENTITY_PREFLIGHT_MISSING")
    if (
        preflight.get("status") != "pass"
        or preflight.get("build_id") != candidate_build_info["build_id"]
        or preflight.get("version") != candidate_build_info["version"]
        or preflight.get("source_kind") != "packaged"
        or preflight.get("content_sha256") != candidate_build_info["content_sha256"]
    ):
        raise ProductAcceptanceError("PRODUCT_BUILD_IDENTITY_PREFLIGHT_MISMATCH")
    if source_root is not None:
        source = preflight.get("source")
        if not isinstance(source, dict):
            raise ProductAcceptanceError("PRODUCT_BUILD_IDENTITY_PREFLIGHT_MISSING")
        relative_path = source.get("path")
        expected_sha256 = source.get("sha256")
        if not isinstance(relative_path, str) or not isinstance(expected_sha256, str):
            raise ProductAcceptanceError("PRODUCT_BUILD_IDENTITY_PREFLIGHT_MISSING")
        _validate_source_file(
            source_root,
            relative_path=relative_path,
            expected_sha256=expected_sha256,
            expected_bytes=source.get("bytes"),
            missing_code="PRODUCT_BUILD_IDENTITY_PREFLIGHT_MISSING",
            mismatch_code="PRODUCT_BUILD_IDENTITY_PREFLIGHT_MISMATCH",
        )


def evaluate_product_evidence(
    evidence: dict[str, Any],
    *,
    evidence_root: Path | None = None,
    canary_root: Path | None = None,
    max_claude_cost_usd: float = DEFAULT_CLAUDE_COST_LIMIT_USD,
) -> dict[str, Any]:
    max_claude_cost_usd = _validate_cost_limit(max_claude_cost_usd)
    validation_level = evidence.get("validation_level", "L4")
    if validation_level not in {"L3", "L4"}:
        raise ProductAcceptanceError("VALIDATION_LEVEL_INVALID")
    if evidence.get("host") not in {"claude-code", "codex"}:
        raise ProductAcceptanceError("HOST_INVALID")
    build_id = evidence.get("build_id")
    if not isinstance(build_id, str) or "+sha256." not in build_id:
        raise ProductAcceptanceError("BUILD_ID_INVALID")
    if evidence.get("project_state") != "fresh":
        raise ProductAcceptanceError("PROJECT_STATE_NOT_FRESH")
    if evidence.get("semantic_enforcement") != "full":
        raise ProductAcceptanceError("SEMANTIC_ENFORCEMENT_PARTIAL")
    if evidence.get("usage_status") != "complete":
        raise ProductAcceptanceError("USAGE_INCOMPLETE")
    unexpected_stops = evidence.get("unexpected_stops")
    if isinstance(unexpected_stops, bool) or not isinstance(unexpected_stops, int):
        raise ProductAcceptanceError("UNEXPECTED_STOP_COUNT_INVALID")
    if unexpected_stops != 0:
        raise ProductAcceptanceError("UNEXPECTED_STOP")
    installation = evidence.get("installation")
    if (
        not isinstance(installation, dict)
        or installation.get("status") != "pass"
        or installation.get("discovered") is not True
    ):
        raise ProductAcceptanceError("PRODUCT_INSTALL_NOT_VERIFIED")
    _validate_installation_source(
        installation,
        build_id=build_id,
        host=str(evidence.get("host")),
    )
    _validate_runtime_source(installation, evidence_root=evidence_root)
    _validate_usage(evidence, max_claude_cost_usd=max_claude_cost_usd)

    canary = evidence.get("canary")
    if not isinstance(canary, dict) or canary.get("status") != "pass":
        raise ProductAcceptanceError("CANARY_NOT_PASSED")
    required_stages = {"architect", "developer", "critic"}
    stages = canary.get("stages")
    if (
        not isinstance(stages, list)
        or any(not isinstance(stage, str) for stage in stages)
        or not required_stages.issubset(set(stages))
    ):
        raise ProductAcceptanceError("CANARY_STAGES_INCOMPLETE")
    recovery_actions = canary.get("recovery_actions")
    if (
        canary.get("recovery_verified") is not True
        or not isinstance(recovery_actions, list)
        or not recovery_actions
    ):
        raise ProductAcceptanceError("CANARY_RECOVERY_NOT_VERIFIED")
    recovery_ids: list[str] = []
    for item in recovery_actions:
        if not _is_verified_recovery_action(item):
            raise ProductAcceptanceError("CANARY_RECOVERY_NOT_VERIFIED")
        recovery_ids.append(item["action_message_id"])
    if len(set(recovery_ids)) != len(recovery_ids):
        raise ProductAcceptanceError("CANARY_RECOVERY_NOT_VERIFIED")
    source = canary.get("event_store_source")
    if (
        not isinstance(source, dict)
        or source.get("kind") != "event_store"
        or not isinstance(source.get("root"), str)
        or not source["root"]
        or not isinstance(source.get("thread_id"), str)
        or not source["thread_id"]
        or source.get("event_store_path") != ".ae-state/events.db"
        or not isinstance(source.get("semantic_signature"), list)
        or not source["semantic_signature"]
    ):
        raise ProductAcceptanceError("CANARY_EVENT_STORE_EVIDENCE_INVALID")
    canary_manual_repairs = canary.get("manual_protocol_repairs")
    if (
        not isinstance(canary_manual_repairs, int)
        or isinstance(canary_manual_repairs, bool)
        or canary_manual_repairs < 0
    ):
        raise ProductAcceptanceError("MANUAL_PROTOCOL_REPAIRS_UNVERIFIED")
    if canary_manual_repairs != 0:
        raise ProductAcceptanceError("MANUAL_PROTOCOL_REPAIRS_PRESENT")
    if canary_root is not None:
        _validate_canary_event_store(evidence, canary_root=canary_root)

    manual_repairs = evidence.get("manual_protocol_repairs")
    if (
        not isinstance(manual_repairs, int)
        or isinstance(manual_repairs, bool)
    ):
        raise ProductAcceptanceError("MANUAL_PROTOCOL_REPAIRS_UNVERIFIED")
    if manual_repairs != 0:
        raise ProductAcceptanceError("MANUAL_PROTOCOL_REPAIRS_PRESENT")

    if validation_level == "L3":
        return {
            "status": "pass",
            "host": evidence["host"],
            "build_id": build_id,
            "policy": {"max_claude_cost_usd": max_claude_cost_usd},
            "levels": {"L3": "pass"},
        }

    golden = evidence.get("golden_project")
    if not isinstance(golden, dict) or golden.get("status") != "pass":
        raise ProductAcceptanceError("GOLDEN_PROJECT_NOT_PASSED")
    gates = {"typecheck", "unit_test", "build"}
    business_gates = golden.get("business_gates")
    if (
        not isinstance(business_gates, list)
        or any(not isinstance(gate, str) for gate in business_gates)
        or not gates.issubset(set(business_gates))
    ):
        raise ProductAcceptanceError("BUSINESS_GATES_INCOMPLETE")
    if golden.get("final_verdict") != "pass":
        raise ProductAcceptanceError("FINAL_VERDICT_NOT_PASSED")
    if validation_level == "L4":
        unapproved_changes = evidence.get("unapproved_changes")
        if unapproved_changes is None:
            raise ProductAcceptanceError("UNAPPROVED_CHANGE_COUNT_UNVERIFIED")
        if (
            not isinstance(unapproved_changes, int)
            or isinstance(unapproved_changes, bool)
            or unapproved_changes < 0
        ):
            raise ProductAcceptanceError("UNAPPROVED_CHANGE_COUNT_INVALID")
        if unapproved_changes != 0:
            raise ProductAcceptanceError("UNAPPROVED_DESIGN_CHANGE")
    return {
        "status": "pass",
        "host": evidence["host"],
        "build_id": build_id,
        "policy": {"max_claude_cost_usd": max_claude_cost_usd},
        "levels": {"canary": "pass", "golden_project": "pass"},
    }


def _validate_receipts(
    artifact: dict[str, Any],
    evidence: dict[str, Any],
    *,
    max_claude_cost_usd: float = DEFAULT_CLAUDE_COST_LIMIT_USD,
    event_usage_records: Sequence[UsageRecord] | None = None,
) -> None:
    receipts = artifact.get("action_receipts")
    if not isinstance(receipts, list) or not receipts:
        raise ProductAcceptanceError("ACTION_RECEIPTS_MISSING")
    action_ids: set[str] = set()
    context_ids: set[str] = set()
    stages: set[str] = set()
    totals = {
        "input_tokens": 0.0,
        "cached_input_tokens": 0.0,
        "output_tokens": 0.0,
        "cost_usd": 0.0,
    }
    round_trip_total = 0
    for receipt in receipts:
        if not isinstance(receipt, dict):
            raise ProductAcceptanceError("ACTION_RECEIPTS_INVALID")
        action_id = receipt.get("action_message_id")
        context_id = receipt.get("host_context_id")
        stage = receipt.get("stage")
        if (
            not isinstance(action_id, str)
            or not isinstance(context_id, str)
            or not isinstance(receipt.get("provider_context_id"), str)
            or not receipt["provider_context_id"]
            or not isinstance(stage, str)
            or receipt.get("build_id") != evidence.get("build_id")
            or receipt.get("status") != "completed"
        ):
            raise ProductAcceptanceError("ACTION_RECEIPTS_INVALID")
        if context_id in context_ids:
            raise ProductAcceptanceError("ACTION_CONTEXT_REUSED")
        action_ids.add(action_id)
        context_ids.add(context_id)
        stages.add(stage)
        receipt_usage = receipt.get("usage")
        if not isinstance(receipt_usage, dict):
            raise ProductAcceptanceError("ACTION_RECEIPTS_INVALID")
        round_trips = receipt_usage.get("round_trips")
        if (
            isinstance(round_trips, bool)
            or not isinstance(round_trips, int)
            or round_trips < 0
        ):
            raise ProductAcceptanceError("ACTION_RECEIPTS_INVALID")
        round_trip_total += round_trips
        for key in ("input_tokens", "cached_input_tokens", "output_tokens"):
            totals[key] += float(
                _number(receipt_usage.get(key), "ACTION_RECEIPTS_INVALID")
            )
        if "cost_usd" in receipt_usage:
            totals["cost_usd"] += float(
                _number(receipt_usage["cost_usd"], "ACTION_RECEIPTS_INVALID")
            )
    if not {"architect", "developer", "critic"}.issubset(stages):
        raise ProductAcceptanceError("ACTION_RECEIPT_STAGES_INCOMPLETE")
    expected = _validate_usage(
        evidence,
        max_claude_cost_usd=max_claude_cost_usd,
    )
    usage_evidence = evidence.get("usage")
    if not isinstance(usage_evidence, dict):
        raise ProductAcceptanceError("USAGE_NUMERIC_EVIDENCE_MISSING")
    expected_contexts = usage_evidence.get("host_context_count")
    expected_round_trips = usage_evidence.get("round_trips")
    if (
        isinstance(expected_contexts, bool)
        or not isinstance(expected_contexts, int)
        or isinstance(expected_round_trips, bool)
        or not isinstance(expected_round_trips, int)
        or expected_contexts != len(receipts)
        or expected_round_trips != round_trip_total
    ):
        raise ProductAcceptanceError("ACTION_USAGE_TOTAL_MISMATCH")
    expected_totals = {
        "input_tokens": float(expected["input_tokens"]),
        "cached_input_tokens": float(expected["cached_input_tokens"]),
        "output_tokens": float(expected["output_tokens"]),
    }
    for key in ("input_tokens", "cached_input_tokens", "output_tokens"):
        if not math.isclose(totals[key], expected_totals[key], abs_tol=0.001):
            raise ProductAcceptanceError("ACTION_USAGE_TOTAL_MISMATCH")
    if expected["cost_usd"] is not None and not math.isclose(
        totals["cost_usd"], float(expected["cost_usd"]), abs_tol=0.001
    ):
        raise ProductAcceptanceError("ACTION_USAGE_TOTAL_MISMATCH")
    if event_usage_records is not None:
        grouped: dict[tuple[str, str], list[UsageRecord]] = {}
        for record in event_usage_records:
            if (
                not isinstance(record.action_message_id, str)
                or not record.action_message_id
                or not isinstance(record.host_context_id, str)
                or not record.host_context_id
            ):
                raise ProductAcceptanceError("ACTION_USAGE_EVENT_MISMATCH")
            grouped.setdefault(
                (record.action_message_id, record.host_context_id), []
            ).append(record)

        receipt_context_keys = [
            (receipt["action_message_id"], receipt["provider_context_id"])
            for receipt in receipts
        ]
        if len(receipt_context_keys) != len(set(receipt_context_keys)):
            raise ProductAcceptanceError("ACTION_USAGE_EVENT_MISMATCH")
        receipt_by_context = dict(zip(receipt_context_keys, receipts, strict=True))
        if set(grouped) != set(receipt_by_context):
            raise ProductAcceptanceError("ACTION_USAGE_EVENT_MISMATCH")
        for context_key, records_for_context in grouped.items():
            receipt = receipt_by_context[context_key]
            if any(
                record.stage != receipt["stage"]
                or record.input_units is None
                or isinstance(record.input_units, bool)
                or not isinstance(record.input_units, int)
                or record.input_units < 0
                or record.cache_read_units is None
                or isinstance(record.cache_read_units, bool)
                or not isinstance(record.cache_read_units, int)
                or record.cache_read_units < 0
                or record.output_units is None
                or isinstance(record.output_units, bool)
                or not isinstance(record.output_units, int)
                or record.output_units < 0
                or record.round_trips is None
                or isinstance(record.round_trips, bool)
                or not isinstance(record.round_trips, int)
                or record.round_trips < 0
                or record.estimated
                or record.usage_source in {"", "unsupported"}
                for record in records_for_context
            ):
                raise ProductAcceptanceError("ACTION_USAGE_EVENT_MISMATCH")
            expected_values = {
                "input_tokens": sum(
                    cast(int, record.input_units)
                    for record in records_for_context
                ),
                "cached_input_tokens": sum(
                    cast(int, record.cache_read_units)
                    for record in records_for_context
                ),
                "output_tokens": sum(
                    cast(int, record.output_units)
                    for record in records_for_context
                ),
                "round_trips": sum(
                    cast(int, record.round_trips)
                    for record in records_for_context
                ),
            }
            if (
                receipt["host_context_id"]
                != f"{context_key[1]}:{context_key[0]}"
                or any(
                    receipt["usage"].get(field) != value
                    for field, value in expected_values.items()
                )
            ):
                raise ProductAcceptanceError("ACTION_USAGE_EVENT_MISMATCH")


def _validate_attempt_receipts(
    artifact: dict[str, Any],
    evidence: dict[str, Any],
) -> None:
    """校验 Action 级尝试回执；宿主进程级重启由原始清单单独证明。"""
    attempts = artifact.get("attempt_receipts")
    if attempts is None:
        raise ProductAcceptanceError("ACTION_ATTEMPTS_INVALID")
    if not isinstance(attempts, list) or not attempts:
        raise ProductAcceptanceError("ACTION_ATTEMPTS_INVALID")
    contexts: set[str] = set()
    for receipt in attempts:
        if not isinstance(receipt, dict):
            raise ProductAcceptanceError("ACTION_ATTEMPTS_INVALID")
        context_id = receipt.get("host_context_id")
        if (
            not isinstance(context_id, str)
            or context_id in contexts
            or receipt.get("build_id") != evidence.get("build_id")
            or receipt.get("status") not in {"completed", "failed", "cancelled", "timed_out"}
        ):
            raise ProductAcceptanceError("ACTION_ATTEMPTS_INVALID")
        contexts.add(context_id)
    if attempts != artifact.get("action_receipts"):
        raise ProductAcceptanceError("ACTION_ATTEMPTS_INVALID")


def _validate_machine_claims(
    artifact: dict[str, Any],
    evidence: dict[str, Any],
) -> None:
    """校验 Journal 从事件/回执推导的事实，防止外层声明自相矛盾。

    当前 Journal 始终写入该字段；真实验收报告不能只修改调用者提供的摘要字段
    来伪造通过。
    """

    claims = artifact.get("machine_claims")
    if claims is None:
        raise ProductAcceptanceError("EVIDENCE_MACHINE_CLAIMS_INVALID")
    if not isinstance(claims, dict):
        raise ProductAcceptanceError("EVIDENCE_MACHINE_CLAIMS_INVALID")
    trajectory = artifact.get("trajectory")
    if not isinstance(trajectory, dict):
        raise ProductAcceptanceError("EVIDENCE_MACHINE_CLAIMS_INVALID")
    for source in (trajectory, claims, evidence):
        if "unexpected_stops" not in source:
            continue
        count = source.get("unexpected_stops")
        if isinstance(count, bool) or not isinstance(count, int):
            raise ProductAcceptanceError("EVIDENCE_MACHINE_CLAIMS_INVALID")
    repairs = trajectory.get("manual_protocol_repairs")
    if artifact.get("validation_level", "L4") == "L4" and (
        repairs is None or not isinstance(repairs, int) or isinstance(repairs, bool)
    ):
        raise ProductAcceptanceError("MANUAL_PROTOCOL_REPAIRS_UNVERIFIED")
    if (
        claims.get("usage_status") != evidence.get("usage_status")
        or claims.get("unexpected_stops") != evidence.get("unexpected_stops")
        or (
            "unexpected_stops" in trajectory
            and trajectory.get("unexpected_stops")
            != evidence.get("unexpected_stops")
        )
        or claims.get("manual_protocol_repairs")
        != trajectory.get("manual_protocol_repairs")
        or claims.get("traceability_complete")
        != trajectory.get("traceability_complete")
    ):
        raise ProductAcceptanceError("EVIDENCE_MACHINE_CLAIMS_MISMATCH")


def _validate_native_result_manifest(
    artifact: dict[str, Any],
    *,
    source_root: Path | None = None,
    expected_worker_identities: set[tuple[str, str]] | None = None,
) -> None:
    """校验采集器写入的原生 Worker 回包清单结构。

    清单不是重新信任宿主声明；它是 collector 已从项目绑定路径读取的摘要。
    这里仍拒绝空项、绝对路径、重复 Action/Worker 和伪造的空字节证据，避免
    artifact 在后续复制或审查时悄悄丢失原生回包边界。
    """

    manifest = artifact.get("native_result_manifest")
    if manifest is None:
        raise ProductAcceptanceError("NATIVE_RESULT_MANIFEST_INVALID")
    if not isinstance(manifest, list) or not manifest:
        raise ProductAcceptanceError("NATIVE_RESULT_MANIFEST_INVALID")
    identities: set[tuple[str, str]] = set()
    for item in manifest:
        if not isinstance(item, dict):
            raise ProductAcceptanceError("NATIVE_RESULT_MANIFEST_INVALID")
        action_id = item.get("action_message_id")
        worker_id = item.get("worker_id")
        relative = item.get("path")
        digest = item.get("sha256")
        size = item.get("bytes")
        if (
            not isinstance(action_id, str)
            or not isinstance(worker_id, str)
            or not isinstance(relative, str)
            or not relative
            or Path(relative).is_absolute()
            or not isinstance(digest, str)
            or len(digest) != 64
            or any(char not in "0123456789abcdef" for char in digest)
            or isinstance(size, bool)
            or not isinstance(size, int)
            or size <= 0
        ):
            raise ProductAcceptanceError("NATIVE_RESULT_MANIFEST_INVALID")
        identity = (action_id, worker_id)
        if identity in identities:
            raise ProductAcceptanceError("NATIVE_RESULT_MANIFEST_INVALID")
        identities.add(identity)
        if source_root is not None:
            _validate_source_file(
                source_root,
                relative_path=relative,
                expected_sha256=digest,
                expected_bytes=size,
                missing_code="NATIVE_RESULT_EVIDENCE_MISSING",
                mismatch_code="NATIVE_RESULT_EVIDENCE_MISMATCH",
            )
    if (
        expected_worker_identities is not None
        and identities != expected_worker_identities
    ):
        raise ProductAcceptanceError("NATIVE_RESULT_MANIFEST_BINDING_MISMATCH")


def _validate_business_evidence(
    artifact: dict[str, Any],
    *,
    source_root: Path | None = None,
) -> None:
    """校验当前采集器生成的结构化业务证明。"""

    business = artifact.get("business_evidence")
    if business is None:
        raise ProductAcceptanceError("BUSINESS_EVIDENCE_MISSING")
    if not isinstance(business, dict):
        raise ProductAcceptanceError("BUSINESS_EVIDENCE_INVALID")
    if business.get("scenario_id") != "auto-engineering-loop-v1":
        raise ProductAcceptanceError("BUSINESS_EVIDENCE_SCENARIO_INVALID")
    if (
        business.get("schema_version") != "1.0"
        or not isinstance(business.get("build_id"), str)
        or business.get("final_verdict") != "pass"
    ):
        raise ProductAcceptanceError("BUSINESS_EVIDENCE_INVALID")
    gates = business.get("gates")
    required = {"typecheck", "unit_test", "build"}
    if not isinstance(gates, dict) or not required.issubset(gates):
        raise ProductAcceptanceError("BUSINESS_GATE_INCOMPLETE")
    if source_root is None:
        raise ProductAcceptanceError("BUSINESS_GATE_COMMANDS_UNVERIFIED")
    submitted_commands: dict[str, list[str]] = {}
    for name, gate in gates.items():
        command = gate.get("command") if isinstance(gate, dict) else None
        if (
            name in required
            and isinstance(command, list)
            and all(isinstance(part, str) for part in command)
        ):
            submitted_commands[name] = command
    try:
        validate_business_gate_commands(submitted_commands)
    except BusinessGateContractError as exc:
        raise ProductAcceptanceError(str(exc)) from exc
    gate_source = business.get("gate_source")
    preflight = artifact.get("build_identity_preflight")
    expected_content_sha256 = (
        preflight.get("content_sha256") if isinstance(preflight, dict) else None
    )
    if gate_source != {
        "project": "auto-engineering",
        "build_id": business["build_id"],
        "content_sha256": expected_content_sha256,
    }:
        raise ProductAcceptanceError("BUSINESS_GATE_SOURCE_INVALID")
    for name in required:
        gate = gates.get(name)
        if (
            not isinstance(gate, dict)
            or gate.get("status") != "pass"
            or not isinstance(gate.get("command"), list)
            or not gate["command"]
            or not all(isinstance(part, str) and part for part in gate["command"])
            or isinstance(gate.get("exit_code"), bool)
            or not isinstance(gate.get("exit_code"), int)
            or gate.get("exit_code") != 0
            or not isinstance(gate.get("evidence_path"), str)
            or Path(gate["evidence_path"]).is_absolute()
            or not isinstance(gate.get("evidence_sha256"), str)
            or len(gate["evidence_sha256"]) != 64
        ):
            raise ProductAcceptanceError("BUSINESS_GATE_INVALID")
        if source_root is not None:
            _validate_source_file(
                source_root,
                relative_path=gate["evidence_path"],
                expected_sha256=gate["evidence_sha256"],
                expected_bytes=gate.get("evidence_bytes"),
                missing_code="BUSINESS_GATE_EVIDENCE_MISSING",
                mismatch_code="BUSINESS_GATE_EVIDENCE_MISMATCH",
            )
    source = business.get("source")
    if (
        not isinstance(source, dict)
        or not isinstance(source.get("path"), str)
        or Path(source["path"]).is_absolute()
        or not isinstance(source.get("sha256"), str)
        or len(source["sha256"]) != 64
        or isinstance(source.get("bytes"), bool)
        or not isinstance(source.get("bytes"), int)
        or source["bytes"] <= 0
    ):
        raise ProductAcceptanceError("BUSINESS_EVIDENCE_INVALID")
    if source_root is not None:
        _validate_source_file(
            source_root,
            relative_path=source["path"],
            expected_sha256=source["sha256"],
            expected_bytes=source.get("bytes"),
            missing_code="BUSINESS_EVIDENCE_SOURCE_MISSING",
            mismatch_code="BUSINESS_EVIDENCE_SOURCE_MISMATCH",
        )


def _validate_host_usage_attestation(
    artifact: dict[str, Any],
    *,
    required: bool = False,
    source_root: Path | None = None,
    declared_cost_usd: Any = None,
) -> None:
    """校验 Claude 成本来自原始宿主输出，而不是人工输入数字。"""

    proof = artifact.get("project_start_evidence")
    chain = proof.get("run_chain") if isinstance(proof, dict) else None
    attestations = artifact.get("host_usage_attestations")
    if isinstance(chain, dict) and attestations is None:
        raise ProductAcceptanceError("HOST_USAGE_ATTESTATION_MISSING")
    if attestations is not None:
        if (
            not isinstance(chain, dict)
            or not isinstance(attestations, list)
            or len(attestations) != 2
            or artifact.get("host_usage_attestation") is not None
            or [item.get("path") if isinstance(item, dict) else None
                for item in attestations] != chain.get("host_outputs")
        ):
            raise ProductAcceptanceError("HOST_USAGE_ATTESTATION_INVALID")
        actual_costs: list[float] = []
        for item in attestations:
            if not isinstance(item, dict):
                raise ProductAcceptanceError("HOST_USAGE_ATTESTATION_INVALID")
            manifest = item.get("attempt_manifest")
            path_value = item.get("path")
            manifest_value = (
                manifest.get("path") if isinstance(manifest, dict) else None
            )
            if source_root is not None:
                if not isinstance(path_value, str) or not isinstance(manifest_value, str):
                    raise ProductAcceptanceError("HOST_USAGE_ATTESTATION_INVALID")
                if not (source_root / path_value).resolve().is_relative_to(
                    source_root.resolve()
                ) or not (source_root / manifest_value).resolve().is_relative_to(
                    source_root.resolve()
                ):
                    raise ProductAcceptanceError("HOST_USAGE_ATTESTATION_INVALID")
                try:
                    actual_cost = read_claude_stream_usage(
                        source_root / path_value,
                        attempt_manifest_path=source_root / manifest_value,
                    ).cost_usd
                except HostUsageAttestationError as exc:
                    raise ProductAcceptanceError(str(exc)) from exc
                actual_costs.append(actual_cost)
            else:
                actual_cost = 0.0
            _validate_host_usage_attestation(
                {"host_usage_attestation": item}, required=required,
                source_root=source_root, declared_cost_usd=actual_cost,
            )
        if source_root is not None and not math.isclose(
            math.fsum(actual_costs),
            _number(declared_cost_usd, "HOST_USAGE_COST_MISMATCH"),
            rel_tol=0, abs_tol=1e-6,
        ):
            raise ProductAcceptanceError("HOST_USAGE_COST_MISMATCH")
        return
    attestation = artifact.get("host_usage_attestation")
    if attestation is None:
        if required:
            raise ProductAcceptanceError("HOST_USAGE_ATTESTATION_MISSING")
        return
    if not isinstance(attestation, dict):
        raise ProductAcceptanceError("HOST_USAGE_ATTESTATION_INVALID")
    path = attestation.get("path")
    digest = attestation.get("sha256")
    size = attestation.get("bytes")
    attempt_manifest = attestation.get("attempt_manifest")
    if (
        not isinstance(path, str)
        or not path
        or Path(path).is_absolute()
        or "\\" in path
        or ".." in Path(path).parts
        or not isinstance(digest, str)
        or len(digest) != 64
        or any(char not in "0123456789abcdef" for char in digest)
        or isinstance(size, bool)
        or not isinstance(size, int)
        or size <= 0
        or attestation.get("source") != "claude-cli-result"
    ):
        raise ProductAcceptanceError("HOST_USAGE_ATTESTATION_INVALID")
    if required:
        if not isinstance(attempt_manifest, dict):
            raise ProductAcceptanceError("HOST_ATTEMPT_MANIFEST_INVALID")
        if (
            attempt_manifest.get("path") != f"{path}.attempts.json"
            or not isinstance(attempt_manifest.get("sha256"), str)
            or len(attempt_manifest["sha256"]) != 64
            or any(char not in "0123456789abcdef" for char in attempt_manifest["sha256"])
            or isinstance(attempt_manifest.get("bytes"), bool)
            or not isinstance(attempt_manifest.get("bytes"), int)
            or attempt_manifest["bytes"] <= 0
        ):
            raise ProductAcceptanceError("HOST_ATTEMPT_MANIFEST_INVALID")
    if source_root is not None:
        _validate_source_file(
            source_root,
            relative_path=path,
            expected_sha256=digest,
            expected_bytes=size,
            missing_code="HOST_USAGE_ATTESTATION_MISSING",
            mismatch_code="HOST_USAGE_ATTESTATION_MISMATCH",
        )
        if required:
            if not isinstance(attempt_manifest, dict):
                raise ProductAcceptanceError("HOST_ATTEMPT_MANIFEST_INVALID")
            _validate_source_file(
                source_root,
                relative_path=attempt_manifest["path"],
                expected_sha256=attempt_manifest["sha256"],
                expected_bytes=attempt_manifest["bytes"],
                missing_code="HOST_ATTEMPT_MANIFEST_MISSING",
                mismatch_code="HOST_ATTEMPT_MANIFEST_INVALID",
            )
            try:
                actual_cost = read_claude_stream_usage(
                    source_root / path,
                    attempt_manifest_path=source_root / attempt_manifest["path"],
                ).cost_usd
            except HostUsageAttestationError as exc:
                raise ProductAcceptanceError(str(exc)) from exc
            declared_cost = _number(declared_cost_usd, "HOST_USAGE_COST_MISMATCH")
            if not math.isclose(actual_cost, declared_cost, rel_tol=0, abs_tol=1e-6):
                raise ProductAcceptanceError("HOST_USAGE_COST_MISMATCH")


def _validate_terminal_acceptance_summary(terminal_action: dict[str, Any]) -> None:
    """终态必须携带 Core/产品验收边界，防止 done 被冒充发布完成。"""
    core_checks = {
        "design_coverage",
        "system_deep_audit",
        "project_gates",
        "task_verification",
    }
    summary = terminal_action.get("acceptance_summary")
    if not isinstance(summary, dict):
        raise ProductAcceptanceError("TERMINAL_ACCEPTANCE_SUMMARY_MISSING")
    if (
        summary.get("scope") != "core"
        or summary.get("release_eligible") is not False
        or summary.get("status") not in {
            "core_verified_product_unverified", "core_incomplete",
        }
        or not isinstance(summary.get("verified_checks"), list)
        or not isinstance(summary.get("unverified_items"), list)
        or not summary["unverified_items"]
        or not isinstance(summary.get("coverage"), dict)
    ):
        raise ProductAcceptanceError("TERMINAL_ACCEPTANCE_SUMMARY_INVALID")
    coverage = summary["coverage"]
    verified = summary["verified_checks"]
    unverified = summary["unverified_items"]
    if not all(isinstance(item, str) for item in (*verified, *unverified)):
        raise ProductAcceptanceError("TERMINAL_ACCEPTANCE_SUMMARY_INVALID")
    coverage_verified = coverage.get("verified")
    coverage_total = coverage.get("total")
    if (
        not isinstance(coverage_verified, int)
        or isinstance(coverage_verified, bool)
        or not isinstance(coverage_total, int)
        or isinstance(coverage_total, bool)
    ):
        raise ProductAcceptanceError("TERMINAL_ACCEPTANCE_SUMMARY_INVALID")
    verified_set = set(verified)
    unverified_set = set(unverified)
    if (
        len(verified_set) != len(verified)
        or len(unverified_set) != len(unverified)
        or not verified_set.issubset(core_checks)
        or not unverified_set.issubset(
            core_checks | {"core_completion", "product_business_acceptance"}
        )
        or "product_business_acceptance" not in unverified_set
        or verified_set & unverified_set
        or verified_set | (unverified_set & core_checks) != core_checks
        or coverage_verified != len(verified)
        or coverage_total != len(core_checks)
    ):
        raise ProductAcceptanceError("TERMINAL_ACCEPTANCE_SUMMARY_INVALID")
    is_core_complete = (
        verified_set == core_checks and "core_completion" not in unverified_set
    )
    expected_status = (
        "core_verified_product_unverified" if is_core_complete else "core_incomplete"
    )
    if summary["status"] != expected_status:
        raise ProductAcceptanceError("TERMINAL_ACCEPTANCE_SUMMARY_INVALID")
    if not is_core_complete:
        raise ProductAcceptanceError("TERMINAL_CORE_CHECKS_INCOMPLETE")


def _read_evidence_artifact(
    evidence: dict[str, Any], *, evidence_root: Path
) -> dict[str, Any]:
    root = evidence_root.resolve()
    artifact = evidence.get("evidence_artifact")
    if not isinstance(artifact, dict):
        raise ProductAcceptanceError("EVIDENCE_ARTIFACT_MISSING")
    relative = artifact.get("path")
    expected = artifact.get("sha256")
    if not isinstance(relative, str) or not isinstance(expected, str):
        raise ProductAcceptanceError("EVIDENCE_ARTIFACT_INVALID")
    path = (root / relative).resolve()
    if not path.is_relative_to(root) or not path.is_file():
        raise ProductAcceptanceError("EVIDENCE_ARTIFACT_INVALID")
    if hashlib.sha256(path.read_bytes()).hexdigest() != expected:
        raise ProductAcceptanceError("EVIDENCE_ARTIFACT_MISMATCH")
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ProductAcceptanceError("EVIDENCE_ARTIFACT_INVALID") from exc
    if not isinstance(payload, dict):
        raise ProductAcceptanceError("EVIDENCE_ARTIFACT_INVALID")
    return payload


def evaluate_host_evidence(
    evidence: dict[str, Any],
    *,
    evidence_root: Path,
    source_root: Path | None = None,
    canary_root: Path | None = None,
    candidate_build_info: dict[str, str] | None = None,
    max_claude_cost_usd: float = DEFAULT_CLAUDE_COST_LIMIT_USD,
) -> dict[str, Any]:
    """验证单宿主声明与同一内容寻址 artifact，禁止绕过事实证据。"""
    max_claude_cost_usd = _validate_cost_limit(max_claude_cost_usd)
    root = evidence_root.resolve()
    artifact_payload = _read_evidence_artifact(
        evidence, evidence_root=evidence_root
    )
    validation_level = artifact_payload.get("validation_level", "L4")
    if (
        validation_level not in {"L3", "L4"}
        or evidence.get("validation_level", "L4") != validation_level
    ):
        raise ProductAcceptanceError("VALIDATION_LEVEL_INVALID")
    if validation_level == "L3":
        if source_root is None or canary_root is None:
            raise ProductAcceptanceError("L3_PROJECT_ROOT_REQUIRED")
        if source_root.resolve() != canary_root.resolve():
            raise ProductAcceptanceError("L3_PROJECT_ROOT_MISMATCH")
    has_canary_artifact = "canary" in artifact_payload
    if has_canary_artifact and (
        artifact_payload.get("canary") != evidence.get("canary_source")
    ):
        raise ProductAcceptanceError("CANARY_ARTIFACT_BINDING_MISMATCH")
    required_events = {"ActionIssued", "ResultAccepted", "LoopCompleted"}
    event_types = artifact_payload.get("event_types")
    terminal_action = artifact_payload.get("terminal_action")
    trajectory = artifact_payload.get("trajectory")
    installation = evidence.get("installation")
    if (
        artifact_payload.get("schema_version") != "1.3"
        or artifact_payload.get("host") != evidence.get("host")
        or artifact_payload.get("build_id") != evidence.get("build_id")
        or artifact_payload.get("installed_build_id") != evidence.get("build_id")
        or artifact_payload.get("project_start_evidence")
        != evidence.get("project_start_evidence")
        or not isinstance(installation, dict)
        or (
            artifact_payload.get("schema_version") == "1.3"
            and (
                not isinstance(installation.get("registry_evidence"), dict)
                or artifact_payload.get("installation_registry")
                != installation.get("registry_evidence")
            )
        )
        or artifact_payload.get("plugin_discovered") is not True
        or Path(str(artifact_payload.get("runtime_root"))).resolve()
        != Path(str(installation.get("runtime_root"))).resolve()
        or not isinstance(terminal_action, dict)
        or terminal_action.get("action") != "done"
        or not isinstance(event_types, list)
        or any(not isinstance(event_type, str) for event_type in event_types)
        or not required_events.issubset(set(event_types))
        or not isinstance(trajectory, dict)
        or trajectory.get("final_disposition") != "TERMINAL"
        or isinstance(trajectory.get("unexpected_stops"), bool)
        or not isinstance(trajectory.get("unexpected_stops"), int)
        or trajectory.get("unexpected_stops") != 0
        or isinstance(trajectory.get("host_context_count"), bool)
        or not isinstance(trajectory.get("host_context_count"), int)
        or trajectory.get("host_context_count")
        != len(artifact_payload.get("action_receipts", []))
        or trajectory.get("traceability_complete") is not True
        or isinstance(trajectory.get("invocation_count"), bool)
        or not isinstance(trajectory.get("invocation_count"), int)
        or trajectory.get("invocation_count")
        != (
            2 if isinstance(evidence.get("project_start_evidence"), dict)
            and isinstance(evidence["project_start_evidence"].get("run_chain"), dict)
            else 1
        )
        or (
            "attempt_receipts" in artifact_payload
            and (
                isinstance(trajectory.get("attempt_count"), bool)
                or not isinstance(trajectory.get("attempt_count"), int)
                or trajectory.get("attempt_count")
                != len(artifact_payload.get("attempt_receipts", []))
            )
        )
    ):
        raise ProductAcceptanceError("EVIDENCE_ARTIFACT_CLAIMS_INVALID")
    if not has_canary_artifact:
        raise ProductAcceptanceError("CANARY_ARTIFACT_MISSING")
    if candidate_build_info is not None and (
        evidence.get("build_id") != candidate_build_info["build_id"]
        or artifact_payload.get("build_id") != candidate_build_info["build_id"]
        or installation.get("source_content_sha256")
        != candidate_build_info["content_sha256"]
    ):
        raise ProductAcceptanceError("CANDIDATE_BUILD_MISMATCH")
    if candidate_build_info is not None:
        _validate_build_identity_preflight(
            artifact_payload,
            candidate_build_info,
            source_root=source_root,
        )
    _validate_declared_cost_policy(
        artifact_payload,
        max_claude_cost_usd=max_claude_cost_usd,
        required=True,
    )
    declared_usage = evidence.get("usage")
    _validate_host_usage_attestation(
        artifact_payload,
        required=evidence.get("host") == "claude-code",
        source_root=source_root,
        declared_cost_usd=declared_usage.get("cost_usd")
        if isinstance(declared_usage, dict) else None,
    )
    if artifact_payload.get("host_usage_attestations") != evidence.get(
        "host_usage_attestations"
    ):
        raise ProductAcceptanceError("HOST_USAGE_ATTESTATION_MISMATCH")
    if validation_level == "L4":
        _validate_business_evidence(artifact_payload, source_root=source_root)
        if source_root is None:
            raise ProductAcceptanceError("PROJECT_ROOT_REQUIRED")
        try:
            actual_decision_evidence = _read_design_decision_evidence(source_root)
        except ProductAcceptanceError:
            raise
        claimed_decision_evidence = artifact_payload.get(
            "design_decision_evidence"
        )
        if claimed_decision_evidence != actual_decision_evidence:
            raise ProductAcceptanceError("DESIGN_DECISION_EVIDENCE_MISMATCH")
        if evidence.get("unapproved_changes") != actual_decision_evidence[
            "unapproved_changes"
        ]:
            raise ProductAcceptanceError("UNAPPROVED_CHANGE_COUNT_MISMATCH")
        business_evidence = artifact_payload.get("business_evidence")
        if (
            isinstance(business_evidence, dict)
            and business_evidence.get("build_id") != evidence.get("build_id")
        ):
            raise ProductAcceptanceError("BUSINESS_EVIDENCE_BUILD_MISMATCH")
    elif "business_evidence" in artifact_payload or "golden_project" in evidence:
        raise ProductAcceptanceError("L3_EVIDENCE_CONTAINS_L4_CLAIMS")
    _validate_terminal_acceptance_summary(terminal_action)
    if source_root is None:
        raise ProductAcceptanceError("PROJECT_ROOT_REQUIRED")
    (
        event_usage_records,
        issued_action_ids,
        expected_worker_identities,
    ) = _validate_golden_event_store(
        artifact_payload,
        project_root=source_root,
    )
    project_start_proof = evidence.get("project_start_evidence")
    chain = (
        project_start_proof.get("run_chain")
        if isinstance(project_start_proof, dict) else None
    )
    if isinstance(chain, dict):
        try:
            validate_two_run_event_binding(source_root, chain)
        except (OSError, ValueError, sqlite3.Error) as exc:
            raise ProductAcceptanceError("RUN_CHAIN_EVENT_BINDING_INVALID") from exc
    effective_canary_root = _resolve_canary_root(canary_root)
    _validate_canary_event_store(evidence, canary_root=effective_canary_root)
    _validate_canary_worker_observations(
        evidence,
        canary_root=effective_canary_root,
    )
    _validate_native_result_manifest(
        artifact_payload,
        source_root=source_root,
        expected_worker_identities=expected_worker_identities,
    )
    _validate_receipts(
        artifact_payload,
        evidence,
        max_claude_cost_usd=max_claude_cost_usd,
        event_usage_records=event_usage_records,
    )
    _validate_attempt_receipts(artifact_payload, evidence)
    if source_root is not None:
        _validate_project_start_evidence(
            artifact_payload,
            evidence,
            source_root=source_root,
        )
    verdict = evaluate_product_evidence(
        evidence,
        evidence_root=root,
        canary_root=canary_root,
        max_claude_cost_usd=max_claude_cost_usd,
    )
    _validate_machine_claims(artifact_payload, evidence)
    if validation_level == "L4":
        trajectory = artifact_payload.get("trajectory")
        claims = artifact_payload.get("machine_claims")
        if not isinstance(trajectory, dict) or not isinstance(claims, dict):
            raise ProductAcceptanceError("EVIDENCE_MACHINE_CLAIMS_INVALID")
        try:
            actual_manual_repairs = manual_reopen_count(
                OutcomeJournal(source_root),
                sorted(issued_action_ids),
            )
        except OutcomeJournalTransitionError as exc:
            raise ProductAcceptanceError(
                "MANUAL_PROTOCOL_REPAIRS_SOURCE_INVALID"
            ) from exc
        if (
            trajectory.get("manual_protocol_repairs") != actual_manual_repairs
            or claims.get("manual_protocol_repairs") != actual_manual_repairs
            or evidence.get("manual_protocol_repairs") != actual_manual_repairs
        ):
            raise ProductAcceptanceError("MANUAL_PROTOCOL_REPAIRS_MISMATCH")
    return verdict


def evaluate_release_evidence(
    evidences: list[dict[str, Any]],
    *,
    evidence_root: Path,
    source_root: Path | None = None,
    source_roots: Mapping[str, Path] | None = None,
    canary_roots: Mapping[str, Path] | None = None,
    candidate_build_info: dict[str, str] | None = None,
    max_claude_cost_usd: float = DEFAULT_CLAUDE_COST_LIMIT_USD,
) -> dict[str, Any]:
    """验证同一候选制品的双宿主证据和内容寻址 artifact。"""
    max_claude_cost_usd = _validate_cost_limit(max_claude_cost_usd)

    if (
        len(evidences) != 2
        or {item.get("host") for item in evidences} != {"claude-code", "codex"}
    ):
        raise ProductAcceptanceError("BOTH_HOSTS_REQUIRED")
    build_ids = {item.get("build_id") for item in evidences}
    if len(build_ids) != 1:
        raise ProductAcceptanceError("BUILD_ID_MISMATCH")
    if source_roots is not None:
        expected_hosts = {"claude-code", "codex"}
        if set(source_roots) != expected_hosts:
            raise ProductAcceptanceError("PROJECT_ROOTS_INCOMPLETE")
    else:
        source_roots = {
            host: source_root
            for host in {"claude-code", "codex"}
            if source_root is not None
        }
    if canary_roots is not None and set(canary_roots) != {"claude-code", "codex"}:
        raise ProductAcceptanceError("CANARY_ROOTS_INCOMPLETE")
    for evidence in evidences:
        payload = _read_evidence_artifact(evidence, evidence_root=evidence_root)
        if payload.get("schema_version") != "1.3":
            continue
        usage = evidence.get("usage")
        _validate_host_usage_attestation(
            payload,
            required=evidence.get("host") == "claude-code",
            declared_cost_usd=(
                usage.get("cost_usd") if isinstance(usage, dict) else None
            ),
        )
    results: list[dict[str, Any]] = []
    for evidence in evidences:
        host = evidence.get("host")
        if not isinstance(host, str):
            raise ProductAcceptanceError("HOST_INVALID")
        try:
            host_result = evaluate_host_evidence(
                evidence,
                evidence_root=evidence_root,
                source_root=source_roots.get(host),
                canary_root=(
                    canary_roots.get(host)
                    if canary_roots is not None
                    else None
                ),
                candidate_build_info=candidate_build_info,
                max_claude_cost_usd=max_claude_cost_usd,
            )
        except ProductAcceptanceError as exc:
            if (
                str(exc) == "BUSINESS_GATE_COMMANDS_UNVERIFIED"
                and set(source_roots) != {"claude-code", "codex"}
            ):
                raise ProductAcceptanceError("RELEASE_PROJECT_ROOTS_REQUIRED") from exc
            raise
        if host_result.get("levels", {}).get("golden_project") != "pass":
            raise ProductAcceptanceError("RELEASE_L4_EVIDENCE_REQUIRED")
        results.append(host_result)
    if canary_roots is None:
        raise ProductAcceptanceError("CANARY_ROOTS_REQUIRED")
    roots = [
        project_root.resolve()
        for host in ("codex", "claude-code")
        for project_root in (source_roots[host], canary_roots[host])
    ]
    if len(set(roots)) != 4:
        raise ProductAcceptanceError("RELEASE_PROJECT_ROOT_REUSED")
    if has_nested_project_roots(roots):
        raise ProductAcceptanceError("RELEASE_PROJECT_ROOT_OVERLAP")
    return {
        "status": "pass",
        "build_id": next(iter(build_ids)),
        "hosts": sorted(item["host"] for item in results),
        "policy": {"max_claude_cost_usd": max_claude_cost_usd},
        "levels": {"L3": "pass", "L4": "pass"},
    }


def _parse_project_roots(values: list[str]) -> dict[str, Path]:
    roots: dict[str, Path] = {}
    for value in values:
        host, separator, raw_path = value.partition("=")
        if (
            not separator
            or host not in {"claude-code", "codex"}
            or not raw_path
            or host in roots
        ):
            raise ProductAcceptanceError("PROJECT_ROOT_INVALID")
        roots[host] = Path(raw_path)
    return roots


def verify_candidate_sources(
    archive: Path, manifests: list[Path], *, version: str, build_id: str, archive_sha256: str,
) -> dict[str, Any]:
    """分别核对冻结归档与双宿主现场，不签发 L3/L4 放行结论。"""
    from scripts.check_release_candidate import (
        ReleaseCandidateError,
        _archive_sha256,
        verify_release_candidate,
    )
    from scripts.l3_product_scenarios import (
        L3ProductSourceError,
        _read_l3_manifest,
        validate_dual_host_l3_sources,
    )

    try:
        candidate = verify_release_candidate(
            archive, version=version, expected_build_id=build_id,
            expected_archive_sha256=archive_sha256,
        )
        records = [_read_l3_manifest(path) for path in manifests]
        for record in records:
            if record.get("schema_version") != "1.4":
                raise ProductAcceptanceError("L3_MANIFEST_VERSION_INVALID")
            if (
                record.get("build_id") != candidate["build_id"]
                or record.get("archive_sha256") != candidate["archive_sha256"]
            ):
                raise ProductAcceptanceError("L3_CANDIDATE_MISMATCH")
        result = validate_dual_host_l3_sources(records, archive=archive)
        if _archive_sha256(archive) != candidate["archive_sha256"]:
            raise ProductAcceptanceError("RELEASE_CANDIDATE_CHANGED_DURING_CHECK")
    except (ReleaseCandidateError, L3ProductSourceError) as exc:
        raise ProductAcceptanceError(str(exc)) from exc
    return {**result, "version": candidate["version"]}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    inputs = parser.add_mutually_exclusive_group(required=True)
    inputs.add_argument("--evidence", type=Path, action="append")
    inputs.add_argument("--l3-manifest", type=Path, action="append",
                        help="双宿主 1.4 来源复核，每个宿主一份，不签发发布结论")
    parser.add_argument("--version")
    parser.add_argument("--expected-build-id")
    parser.add_argument("--expected-archive-sha256")
    parser.add_argument(
        "--archive", type=Path, required=True,
        help="本次验收使用的候选 Release archive",
    )
    parser.add_argument("--evidence-root", type=Path)
    parser.add_argument(
        "--project-root", action="append", metavar="HOST=PATH",
        help="真实宿主项目根映射，例如 codex=/tmp/project；双宿主各传一次",
    )
    parser.add_argument(
        "--canary-root", action="append", default=[], metavar="HOST=PATH",
        help="真实 L3 Canary 项目根映射；用于重新校验 EventStore 恢复因果链",
    )
    parser.add_argument(
        "--max-claude-cost-usd",
        type=float,
        help="本次验收声明的 Claude 成本上限；默认保持 2.0 美元兼容策略",
    )
    args = parser.parse_args()
    identity = (args.version, args.expected_build_id, args.expected_archive_sha256)
    if args.l3_manifest:
        if len(args.l3_manifest) != 2 or not all(identity):
            parser.error("双宿主复核需要两份清单、版本、构建编号和归档摘要")
        if (args.project_root or args.canary_root or args.evidence_root
                or args.max_claude_cost_usd is not None):
            parser.error("双宿主来源复核不能混用旧版验收参数")
        sources = verify_candidate_sources(
            args.archive, args.l3_manifest, version=args.version,
            build_id=args.expected_build_id, archive_sha256=args.expected_archive_sha256,
        )
        print(json.dumps(sources, ensure_ascii=False, sort_keys=True))
        return 0
    if not args.project_root or any(value is not None for value in identity):
        parser.error("旧版验收需要项目根目录，不能混用新版候选参数")
    if args.max_claude_cost_usd is None:
        args.max_claude_cost_usd = DEFAULT_CLAUDE_COST_LIMIT_USD
    if args.evidence_root is None:
        args.evidence_root = Path.cwd()
    payloads = []
    for path in args.evidence:
        try:
            payloads.append(json.loads(path.read_text(encoding="utf-8")))
        except (OSError, UnicodeError, json.JSONDecodeError) as exc:
            raise ProductAcceptanceError("EVIDENCE_UNREADABLE") from exc
    if not all(isinstance(payload, dict) for payload in payloads):
        raise ProductAcceptanceError("EVIDENCE_INVALID")
    project_roots = _parse_project_roots(args.project_root)
    canary_roots = _parse_project_roots(args.canary_root) if args.canary_root else {}
    if len(payloads) == 1:
        source_root = project_roots.get(payloads[0].get("host"))
        if source_root is None:
            raise ProductAcceptanceError("PROJECT_ROOT_INVALID")
        canary_root = canary_roots.get(payloads[0].get("host"))
        if canary_root is None:
            raise ProductAcceptanceError("CANARY_ROOT_INVALID")
    else:
        source_root = None
        canary_root = None
    candidate_build_info = _read_candidate_build_info(args.archive)
    verdict = (
        evaluate_host_evidence(
            payloads[0],
            evidence_root=args.evidence_root,
            source_root=source_root,
            canary_root=canary_root,
            candidate_build_info=candidate_build_info,
            max_claude_cost_usd=args.max_claude_cost_usd,
        )
        if len(payloads) == 1
        else evaluate_release_evidence(
            payloads,
            evidence_root=args.evidence_root,
            source_roots=project_roots,
            canary_roots=canary_roots,
            candidate_build_info=candidate_build_info,
            max_claude_cost_usd=args.max_claude_cost_usd,
        )
    )
    for evidence in payloads:
        artifact_ref = evidence.get("evidence_artifact")
        installation = evidence.get("installation")
        if (
            not isinstance(artifact_ref, dict)
            or not isinstance(installation, dict)
            or not isinstance(artifact_ref.get("path"), str)
            or not isinstance(artifact_ref.get("sha256"), str)
        ):
            raise ProductAcceptanceError("INSTALLATION_REGISTRY_EVIDENCE_MISSING")
        artifact_root = args.evidence_root.resolve()
        artifact_path = (artifact_root / artifact_ref["path"]).resolve()
        if (
            not artifact_path.is_relative_to(artifact_root)
            or not artifact_path.is_file()
            or hashlib.sha256(artifact_path.read_bytes()).hexdigest()
            != artifact_ref["sha256"]
        ):
            raise ProductAcceptanceError("EVIDENCE_ARTIFACT_MISMATCH")
        try:
            artifact_payload = json.loads(artifact_path.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise ProductAcceptanceError("EVIDENCE_ARTIFACT_INVALID") from exc
        if (
            not isinstance(artifact_payload, dict)
            or artifact_payload.get("schema_version") != "1.3"
        ):
            raise ProductAcceptanceError("INSTALLATION_REGISTRY_EVIDENCE_MISSING")
        registry_evidence = installation.get("registry_evidence")
        host = evidence.get("host")
        if not isinstance(registry_evidence, dict) or not isinstance(host, str):
            raise ProductAcceptanceError("INSTALLATION_REGISTRY_EVIDENCE_MISSING")
        try:
            observed_registry = probe_installed_plugin(
                host,
                expected_build_id=candidate_build_info["build_id"],
                expected_content_sha256=candidate_build_info["content_sha256"],
            )
        except InstallationRegistryError as exc:
            raise ProductAcceptanceError(str(exc)) from exc
        if (
            registry_evidence != observed_registry
            or artifact_payload.get("installation_registry") != observed_registry
        ):
            raise ProductAcceptanceError("INSTALLATION_REGISTRY_EVIDENCE_MISMATCH")
    print(json.dumps(verdict, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except ProductAcceptanceError as exc:
        if str(exc) == "EVIDENCE_UNREADABLE":
            message = "验收证据文件无法读取或不是有效 JSON。"
        else:
            message = f"产品验收失败（{exc}）。"
        print(message, file=sys.stderr)
        raise SystemExit(2) from exc
