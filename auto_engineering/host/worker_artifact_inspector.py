"""检查 Action 绑定的私有 Worker artifact，不升级宿主事实。"""

from __future__ import annotations

import hashlib
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from auto_engineering.host.recovery_contract import HOST_PROTOCOL_FAILURE
from auto_engineering.host.spawn_contract import SpawnContractError, SpawnPlan
from auto_engineering.host.worker_artifact_repair import (
    bound_native_business_rejection_reason,
    path_has_symlink_component,
)
from auto_engineering.host.worker_evidence import (
    HostEvidenceValidationError,
    WorkerOutcomeCollectionError,
    parse_private_worker_artifact,
)
from auto_engineering.host.worker_native_result_parser import load_native_worker_json


@dataclass(frozen=True, slots=True)
class WorkerArtifactClassification:
    """当前 Action 的唯一私有/native 交接分类。"""

    code: str
    worker_id: str
    detail: str = ""
    missing_fields: tuple[str, ...] = ()
    artifact_refs: tuple[tuple[str, str, str | None], ...] = ()
    native_result_rejection: str | None = None


def _repair_artifact_refs(
    root: Path,
    outcome_ref: str,
    template: Mapping[str, Any] | None,
) -> tuple[tuple[str, str, str | None], ...]:
    """只暴露项目内绑定证据的位置和原始字节摘要。"""

    native_ref = template.get("native_result_path") if template else None
    if not isinstance(native_ref, str):
        return ()

    def digest(reference: str) -> str | None:
        if path_has_symlink_component(root, reference):
            return None
        candidate = (root / reference).resolve()
        if candidate == root or root not in candidate.parents:
            return None
        try:
            return hashlib.sha256(candidate.read_bytes()).hexdigest()[:16]
        except OSError:
            return None

    return (
        ("private_worker_artifact", outcome_ref, digest(outcome_ref)),
        ("bound_native_result", native_ref, digest(native_ref)),
    )


def classify_private_worker_artifacts(
    *,
    project_root: Path,
    action: Mapping[str, Any],
) -> WorkerArtifactClassification:
    """按全部 Worker 证据给出一次确定性恢复分类。"""

    try:
        plan = SpawnPlan.for_recording(action)
    except SpawnContractError as exc:
        return WorkerArtifactClassification(HOST_PROTOCOL_FAILURE, "unknown", str(exc))

    root = project_root.resolve()
    host_execution = action.get("host_execution")
    worker_templates = (
        host_execution.get("workers")
        if isinstance(host_execution, Mapping)
        else None
    )
    template_by_worker = {
        item.get("worker_id"): item
        for item in worker_templates
        if isinstance(item, Mapping) and isinstance(item.get("worker_id"), str)
    } if isinstance(worker_templates, list) else {}
    classifications: list[tuple[int, WorkerArtifactClassification]] = []
    for invocation in plan.invocations:
        template = template_by_worker.get(invocation.worker_id)
        if isinstance(template, Mapping):
            candidate = template.get("outcome_path")
            if not isinstance(candidate, str) or not candidate:
                return WorkerArtifactClassification(
                    HOST_PROTOCOL_FAILURE, invocation.worker_id, "outcome_path_missing"
                )
            if candidate != invocation.outcome_path:
                return WorkerArtifactClassification(
                    HOST_PROTOCOL_FAILURE, invocation.worker_id, "outcome_path_drift"
                )
        if path_has_symlink_component(root, invocation.outcome_path):
            return WorkerArtifactClassification(
                HOST_PROTOCOL_FAILURE,
                invocation.worker_id,
                "outcome_path_symlink",
            )
        path = (root / invocation.outcome_path).resolve()
        if path == root or root not in path.parents:
            return WorkerArtifactClassification(
                HOST_PROTOCOL_FAILURE, invocation.worker_id, "path_outside_project"
            )
        try:
            raw = load_native_worker_json(path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            continue
        except (OSError, UnicodeDecodeError, ValueError) as exc:
            native_rejection = bound_native_business_rejection_reason(
                project_root=root,
                invocation=invocation,
                template=template if isinstance(template, Mapping) else None,
                action=action,
            )
            if native_rejection is None:
                classifications.append((
                    1,
                    WorkerArtifactClassification(
                        "HOST_WORKER_ARTIFACT_REPAIRABLE",
                        invocation.worker_id,
                        "private_artifact_unreadable_native_result_available",
                        artifact_refs=_repair_artifact_refs(
                            root, invocation.outcome_path, template
                        ),
                    ),
                ))
            else:
                classifications.append((
                    0,
                    WorkerArtifactClassification(
                        HOST_PROTOCOL_FAILURE,
                        invocation.worker_id,
                        exc.__class__.__name__,
                        artifact_refs=_repair_artifact_refs(
                            root, invocation.outcome_path, template
                        ),
                        native_result_rejection=native_rejection,
                    ),
                ))
            continue
        try:
            expected_format = action.get("expected_format")
            parse_private_worker_artifact(
                raw,
                worker_id=invocation.worker_id,
                status="completed",
                expected_format=(
                    expected_format if isinstance(expected_format, Mapping) else None
                ),
            )
        except HostEvidenceValidationError:
            envelope = raw.get("outcome") if isinstance(raw, Mapping) and set(raw) == {"outcome"} else raw
            missing_fields = (
                tuple(sorted({"worker_id", "status", "payload", "summary"} - set(envelope)))
                if isinstance(envelope, Mapping) and {"status", "payload"} & set(envelope)
                else ()
            )
            native_rejection = bound_native_business_rejection_reason(
                project_root=root,
                invocation=invocation,
                template=template if isinstance(template, Mapping) else None,
                action=action,
            )
            if native_rejection is None:
                classifications.append((
                    1,
                    WorkerArtifactClassification(
                        "HOST_WORKER_ARTIFACT_REPAIRABLE",
                        invocation.worker_id,
                        "private_artifact_invalid_native_result_available",
                        missing_fields,
                        _repair_artifact_refs(root, invocation.outcome_path, template),
                    ),
                ))
            else:
                classifications.append((
                    0,
                    WorkerArtifactClassification(
                        HOST_PROTOCOL_FAILURE,
                        invocation.worker_id,
                        "private_artifact_invalid",
                        missing_fields,
                        _repair_artifact_refs(
                            root, invocation.outcome_path, template
                        ),
                        native_rejection,
                    ),
                ))
            continue
        classifications.append((
            2,
            WorkerArtifactClassification(
                "HOST_WORKER_ATTESTATION_MISSING",
                invocation.worker_id,
                "private_business_artifact_only",
            ),
        ))
    if classifications:
        return min(classifications, key=lambda item: (item[0], item[1].worker_id))[1]
    return WorkerArtifactClassification(
        "HOST_WORKER_OUTPUT_MISSING", plan.invocations[0].worker_id
    )


def inspect_private_worker_artifacts(
    *,
    project_root: Path,
    action: Mapping[str, Any],
) -> None:
    """检查私有 Worker 产物；不把私有字节升级为 Host outcome。

    当前协议中，``outcome_path`` 只能保存四字段业务 artifact。Host
    handle、model、隔离和 generation/fence 只能在当前宿主仍持有原生事实时，
    由 ``record-worker-outcome`` 合并进共享 outcomes。这个恢复边界因此只
    能返回“缺少宿主事实”或“可由绑定 native 结果修复”；它不再接受旧的
    Host-in-private envelope，也不再自行构造第二套 ``NativeWorkerOutcome``。
    """

    classification = classify_private_worker_artifacts(
        project_root=project_root,
        action=action,
    )
    raise WorkerOutcomeCollectionError(
        classification.code,
        classification.worker_id,
        classification.detail,
    )

__all__ = [
    "WorkerArtifactClassification",
    "classify_private_worker_artifacts",
    "inspect_private_worker_artifacts",
]
