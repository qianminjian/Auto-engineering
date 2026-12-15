"""CLI Result 接受、修复与中断恢复的 canonical projection service。"""

from __future__ import annotations

import json
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import TYPE_CHECKING, Any

from auto_engineering.cli.architect_repair_guidance import architect_repair_guidance
from auto_engineering.cli.component_verifier_repair_guidance import (
    component_verifier_repair_guidance,
)
from auto_engineering.cli.critic_repair_guidance import critic_repair_guidance
from auto_engineering.cli.gap_scan_repair_guidance import gap_scan_repair_guidance
from auto_engineering.cli.native_result_recovery import native_result_worker_ids
from auto_engineering.cli.reinitialization_recovery import (
    complete_selected_reinitialization,
)
from auto_engineering.cli.result_rejection_fact import (
    record_result_rejection_fact,  # noqa: F401
)
from auto_engineering.cli.state_reconciliation_projection import (
    validate_state_reconciliation_result_file,  # noqa: F401
)
from auto_engineering.host.outcome_file import (
    OutcomeFileError,
    parse_outcomes_document,
)
from auto_engineering.host.recovery_contract import WORKER_PROTOCOL_ERROR_CODES
from auto_engineering.loop.action_responses import ErrorResponse

if TYPE_CHECKING:
    from auto_engineering.loop.event_store import SQLiteEventStore


def read_result_candidate(result_file: Path) -> tuple[dict[str, Any] | None, str | None]:
    """读取一次候选 Result，并返回稳定的解析错误描述。"""

    try:
        result = json.loads(result_file.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        return None, f"无法解析 result 文件: {exc}"
    if not isinstance(result, dict):
        return None, "result 文件必须是 JSON object"
    return result, None


def result_parse_error_action(
    message: str,
    current_state: dict[str, Any],
) -> dict[str, Any]:
    return ErrorResponse("RESULT_PARSE_ERROR", message, current_state).to_dict()


def record_outcome_acceptance(
    *,
    root: Path,
    submitted_result: Mapping[str, Any] | None,
    core_response: Mapping[str, Any],
) -> bool:
    """用 Core 响应完成宿主候选 Result 事务；无 journal 时保持兼容。"""


    from auto_engineering.host.outcome_journal import (
        OutcomeJournal,
        OutcomeJournalTransitionError,
    )

    if not isinstance(submitted_result, Mapping):
        return False
    journal = OutcomeJournal(root)
    try:
        return journal.complete_from_core(submitted_result, core_response)
    except OutcomeJournalTransitionError as exc:
        raise RuntimeError(f"OUTCOME_ACCEPTANCE_RECORD_FAILED:{exc}") from exc


def project_result_repair_action(
    active_action: Mapping[str, Any],
    core_response: Mapping[str, Any],
    *,
    state_reconciliation_expected_format: Callable,
    state_reconciliation_result_contract: Callable,
) -> dict[str, Any]:
    """保持 Core active Action 身份，只附加本次候选拒绝事实。"""

    projected = dict(active_action)
    projected["result_rejection"] = {
        "error_code": core_response.get("error_code", "RESULT_REJECTED"),
        "message": core_response.get("message", "Result 未被 Core 接受"),
        "violations": core_response.get("violations", []),
        "repair_required": True,
        "required_operation": "repair_current_action",
        "active_action_message_id": active_action.get("message_id"),
        "forbidden_operations": ["tick_with_old_result", "resume_old_action"],
    }
    original_instruction = active_action.get("instruction")
    gate = active_action.get("gate")
    is_state_reconciliation_gate = (
        active_action.get("action") == "gate"
        and isinstance(gate, Mapping)
        and gate.get("id") == "state_reconciliation"
    )
    if is_state_reconciliation_gate:
        projected["expected_format"] = state_reconciliation_expected_format()
        projected["result_contract"] = state_reconciliation_result_contract()
        repair_instruction = (
            "当前 active Action 是状态协调 Gate。上一次 Result 未被 Core 接受；"
            "只修复当前 Gate 决策，不重做任何项目或 Worker 工作。"
            "coordinator-result 必须严格写成 {\"gate_resolution\": "
            "{\"gate_id\": \"state_reconciliation\", "
            "\"resolution\": \"reinitialize 或 reconcile 的 option id\"}}；"
            "不得提交顶层 decision、gate_id 或 decision 字段。"
            "Result 的 causation_id 由 Finalizer 绑定当前 Gate message_id。"
        )
    else:
        repair_instruction = (
            "上一次候选 Result 未被 Core 接受。保持当前 Action 身份，"
            "只根据 result_rejection 修复当前语义产物；不得重做已完成的 Worker 工作。"
            "随后必须原样执行 action.host_execution.operations 中的 finalize、validate、"
            "submit.argv，只替换 argv 首项 __AE_BUNDLED_RUNNER__；不得手写、复制或猜测"
            "任何路径，不得使用其他 Action 或 /tmp 临时文件作为输入。"
        )
        rejection_message = str(projected["result_rejection"].get("message", ""))
        repair_instruction += architect_repair_guidance(
            rejection_message,
            projected["result_rejection"].get("violations", []),
        )
        if active_action.get("stage") == "critic":
            repair_instruction += critic_repair_guidance(
                projected["result_rejection"].get("error_code"),
                rejection_message,
                projected["result_rejection"].get("violations", []),
            )
        if active_action.get("action") == "gap_scan":
            repair_instruction += gap_scan_repair_guidance(
                str(projected["result_rejection"].get("error_code", "")),
                rejection_message,
                projected["result_rejection"].get("violations", []),
            )
        if active_action.get("action") == "component_verifier":
            repair_instruction += component_verifier_repair_guidance(
                str(projected["result_rejection"].get("error_code", "")),
                rejection_message,
            )
    projected["instruction"] = (
        f"{original_instruction}\n\n## Result 修复\n\n{repair_instruction}"
        if isinstance(original_instruction, str) and original_instruction
        else repair_instruction
    )
    host_execution = projected.get("host_execution")
    if isinstance(host_execution, Mapping):
        work_files = host_execution.get("work_files")
        projected["repair_operation"] = {
            "operation": "repair_current_action",
            "action_message_id": active_action.get("message_id"),
            "coordinator_result_ref": (
                work_files.get("coordinator_result")
                if isinstance(work_files, Mapping)
                else None
            ),
            "next_operations": ["finalize", "validate", "submit"],
        }
    return projected


def project_submitted_worker_failure_recovery(
    *,
    action: Mapping[str, Any] | None,
    submitted_result: Mapping[str, Any],
    root: Path,
    map_bound_action_fn: Callable,
    root_bound_path_fn: Callable,
    project_host_attestation_repair_action_fn: Callable,
) -> dict[str, Any] | None:

    if not isinstance(action, Mapping) or not isinstance(action.get("spawn"), Mapping):
        return None
    if submitted_result.get("spawned") is not False:
        return None
    spawn_error_code = submitted_result.get("spawn_error_code")
    if spawn_error_code not in {
        "HOST_WORKER_FAILED",
        "HOST_WORKER_FAILURE_EXHAUSTED",
        *WORKER_PROTOCOL_ERROR_CODES,
    }:
        return None
    protocol_recovery_requested = spawn_error_code in WORKER_PROTOCOL_ERROR_CODES

    from auto_engineering.host.worker_artifact_inspector import (
        classify_private_worker_artifacts,
    )

    mapped_action = map_bound_action_fn(
        dict(action),
        root,
        include_failure_journal=False,
    )
    host_execution = mapped_action.get("host_execution")
    work_files = (
        host_execution.get("work_files")
        if isinstance(host_execution, Mapping)
        else None
    )
    outcomes_ref = (
        work_files.get("outcomes")
        if isinstance(work_files, Mapping)
        else None
    )
    if not isinstance(outcomes_ref, str) or not outcomes_ref:
        return None
    outcomes_path = root_bound_path_fn(Path(outcomes_ref), root)
    try:
        raw_outcomes = json.loads(outcomes_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        raw_outcomes = None
    try:
        outcome_items = parse_outcomes_document(raw_outcomes)
    except OutcomeFileError:
        outcome_items = None
    from auto_engineering.host.worker_evidence import (
        worker_failure_outcomes_are_ready,
    )
    failure_ready = worker_failure_outcomes_are_ready(
        action=mapped_action,
        outcome_items=outcome_items,
    )
    native_private_conflict = (
        isinstance(outcome_items, list)
        and any(
            isinstance(item, Mapping)
            and isinstance(item.get("payload"), Mapping)
            and isinstance(item["payload"].get("detail"), str)
            and "WORKER_NATIVE_RESULT_CONFLICT:" in item["payload"]["detail"]
            for item in outcome_items
        )
    )
    if (
        failure_ready
        and (not protocol_recovery_requested or native_private_conflict)
    ):
        # 已记录的原生/私有内容冲突不能通过事后改写私有文件洗成同代成功。
        # 让 Core 正式处理原协议失败，并按现有有界重试策略推进。
        return None
    classification = classify_private_worker_artifacts(
        project_root=root,
        action=mapped_action,
    )
    native_result_workers = native_result_worker_ids(
        host_execution,
        action=mapped_action,
        root=root,
        root_bound_path_fn=root_bound_path_fn,
    )
    if classification.code in {
        "HOST_WORKER_ARTIFACT_REPAIRABLE",
        "HOST_WORKER_ATTESTATION_MISSING",
    }:
        return project_host_attestation_repair_action_fn(
            mapped_action,
            worker_id=classification.worker_id,
            worker_ids=tuple(
                worker_id
                for worker_id in native_result_workers
                if worker_id != classification.worker_id
            ),
            detail=classification.detail or "private_business_artifact_only",
            missing_fields=classification.missing_fields,
            artifact_refs=classification.artifact_refs,
            repair_kind=(
                "worker_artifact"
                if classification.code == "HOST_WORKER_ARTIFACT_REPAIRABLE"
                else "attestation"
            ),
        )
    if classification.code == "HOST_PROTOCOL_FAILURE":
        return project_host_attestation_repair_action_fn(
            mapped_action,
            worker_id=classification.worker_id,
            detail=classification.detail or "private_native_protocol_invalid",
            repair_kind="protocol_failure",
            missing_fields=classification.missing_fields,
            artifact_refs=classification.artifact_refs,
            native_result_rejection=classification.native_result_rejection,
        )
    if native_result_workers:
        return project_host_attestation_repair_action_fn(
            mapped_action,
            worker_id=native_result_workers[0],
            worker_ids=tuple(native_result_workers[1:]),
            detail="native_result_ready_without_record_worker_outcome",
        )
    return None


def process_state_reconciliation_result(
    *,
    result_file: Path | None,
    submitted_result: Mapping[str, Any] | None = None,
    root: Path,
    events: SQLiteEventStore,
    debug: bool = False,
    debug_dir: str | None = None,
    build_injectables_fn: Callable,
    tick_orchestrator_cls: type,
) -> dict | None:
    """处理协调 Gate Result；非协调 Result 返回 None 交回常规 Tick。"""

    if isinstance(submitted_result, Mapping):
        result = dict(submitted_result)
    elif result_file is not None:
        try:
            result = json.loads(result_file.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, json.JSONDecodeError):
            return None
    else:
        return None
    if not isinstance(result, dict):
        return None
    resolution = result.get("gate_resolution")
    if not isinstance(resolution, dict) or resolution.get("gate_id") != "state_reconciliation":
        return None
    if resolution.get("resolution") == "reconcile":
        return None

    from auto_engineering.loop.state_reconciliation import StateReconciliationService

    thread_id = result.get("thread_id")
    causation_id = result.get("causation_id")
    outcome = StateReconciliationService(events).select(result)
    if outcome.choice != "reinitialize":
        return dict(outcome.response)
    if outcome.response.get("thread_id") != thread_id:
        return dict(outcome.response)

    old_state = events.load_projection(str(thread_id))
    if old_state is None:
        raise ValueError("STATE_CORRUPT: 协调 Result 对应的旧 thread 不存在")
    new_thread_id = outcome.new_thread_id
    if not isinstance(new_thread_id, str) or not new_thread_id:
        raise ValueError("STATE_REINITIALIZATION_TARGET_UNRECOVERABLE")
    if not isinstance(causation_id, str) or not causation_id:
        raise ValueError("STATE_REINITIALIZATION_CAUSATION_INVALID")
    design_doc_path = outcome.intent.get("design_doc_path")
    if not isinstance(design_doc_path, str) or not design_doc_path:
        raise ValueError("STATE_RECONCILIATION_INTENT_INVALID")
    return complete_selected_reinitialization(
        root=root,
        events=events,
        old_state=old_state,
        new_thread_id=new_thread_id,
        causation_id=causation_id,
        design_doc_path=design_doc_path,
        build_injectables_fn=build_injectables_fn,
        tick_orchestrator_cls=tick_orchestrator_cls,
        debug=debug,
        debug_dir=debug_dir,
    )
