"""宿主 Worker 所有权终态证据与安全等待投影。"""

from __future__ import annotations

import json
from collections.abc import Callable, Mapping
from pathlib import Path


class ExecutionOwnershipUncertainError(ValueError):
    """跨宿主恢复缺少旧 Coordinator 或 Worker 已终止的绑定证据。"""

    def __init__(
        self,
        worker_ids: list[str],
        generation: int,
        *,
        owner_session_id: str | None = None,
        owner_uncertain: bool = False,
    ) -> None:
        self.worker_ids = tuple(worker_ids)
        self.generation = generation
        self.owner_session_id = owner_session_id
        self.owner_uncertain = owner_uncertain
        if owner_uncertain:
            detail = owner_session_id or "unknown"
            message = f"OWNER_SESSION_OWNERSHIP_UNCERTAIN:{detail}"
        else:
            message = "WORKER_OWNERSHIP_UNCERTAIN:" + ",".join(worker_ids)
        super().__init__(message)


class WorkerManifestContractError(ValueError):
    """Worker 清单不完整，不能据此推断执行者数量或终态。"""

    def __init__(self, detail: str) -> None:
        super().__init__(f"HOST_WORKER_MANIFEST_INVALID:{detail}")


def _worker_ids(action: Mapping[str, object]) -> tuple[str, ...]:
    message_id = action.get("message_id")
    spawn = action.get("spawn")
    invocations = spawn.get("invocations") if isinstance(spawn, Mapping) else None
    if not isinstance(message_id, str) or not message_id:
        raise WorkerManifestContractError("message_id")
    if not isinstance(spawn, Mapping) or not isinstance(invocations, list):
        raise WorkerManifestContractError("spawn.invocations")
    declared_count = spawn.get("count")
    if declared_count is not None and (
        not isinstance(declared_count, int)
        or isinstance(declared_count, bool)
        or declared_count != len(invocations)
    ):
        raise WorkerManifestContractError("spawn.count_mismatch")

    worker_ids: list[str] = []
    for index, invocation in enumerate(invocations):
        worker_id = (
            invocation.get("worker_id") if isinstance(invocation, Mapping) else None
        )
        if not isinstance(worker_id, str) or not worker_id.strip():
            raise WorkerManifestContractError(f"spawn.invocations[{index}].worker_id")
        if worker_id in worker_ids:
            raise WorkerManifestContractError(f"duplicate_worker_id:{worker_id}")
        worker_ids.append(worker_id)
    return tuple(worker_ids)


def workers_without_terminal_observation(
    action: Mapping[str, object],
    root: Path,
    generation: int,
    *,
    recoverable_artifact_for_worker: Callable[[str], bool] | None = None,
    expected_host_fencing_token: str | None = None,
    host_fencing_token_is_valid: Callable[[str], bool] | None = None,
) -> list[str]:
    """列出未由同 Action/代际/围栏终态观察证明已停止的 Worker。"""

    message_id = action.get("message_id")
    assert isinstance(message_id, str)
    worker_ids = _worker_ids(action)

    from auto_engineering.host.action_mapper_contracts import worker_fencing_token
    from auto_engineering.host.worker_observation import (
        WorkerObservationContractError,
        WorkerObservationRecord,
        observation_relative_path,
    )

    root = root.resolve()
    unresolved: list[str] = []
    for worker_id in worker_ids:
        if (
            recoverable_artifact_for_worker is not None
            and recoverable_artifact_for_worker(worker_id)
        ):
            continue
        observation_path = (
            root / observation_relative_path(message_id, worker_id, generation)
        ).resolve()
        if root not in observation_path.parents:
            unresolved.append(worker_id)
            continue
        try:
            record = WorkerObservationRecord.from_dict(
                json.loads(observation_path.read_text(encoding="utf-8"))
            )
        except FileNotFoundError:
            unresolved.append(worker_id)
            continue
        except (
            OSError,
            UnicodeDecodeError,
            json.JSONDecodeError,
            WorkerObservationContractError,
            TypeError,
            ValueError,
        ):
            unresolved.append(worker_id)
            continue
        if (
            record.action_message_id != message_id
            or record.worker_id != worker_id
            or record.execution_generation != generation
            or record.fencing_token
            != worker_fencing_token(message_id, worker_id, generation)
            or (
                record.schema_version == "1.1"
                and expected_host_fencing_token is not None
                and record.host_fencing_token != expected_host_fencing_token
            )
            or (
                record.schema_version == "1.1"
                and host_fencing_token_is_valid is not None
                and (
                    record.host_fencing_token is None
                    or not host_fencing_token_is_valid(record.host_fencing_token)
                )
            )
            or record.native_status
            not in {"completed", "failed", "cancelled", "timed_out"}
            or not record.owner_known
            or not record.native_worker_handle
        ):
            unresolved.append(worker_id)
    return unresolved


def worker_has_recoverable_artifact(
    action: Mapping[str, object],
    root: Path,
    worker_id: str,
    generation: int,
    *,
    artifact_checker: Callable[[Mapping[str, object], Path, int], bool],
) -> bool:
    """只按单个 Worker 检查 artifact，避免同伴的产物掩盖未知 owner。"""

    spawn = action.get("spawn")
    invocations = spawn.get("invocations") if isinstance(spawn, Mapping) else None
    if not isinstance(spawn, Mapping) or not isinstance(invocations, list):
        return False
    selected = [
        item for item in invocations
        if isinstance(item, Mapping) and item.get("worker_id") == worker_id
    ]
    if not selected:
        return False
    narrowed = dict(action)
    narrowed_spawn = dict(spawn)
    narrowed_spawn["invocations"] = selected
    narrowed["spawn"] = narrowed_spawn
    return artifact_checker(narrowed, root, generation)


def execution_ownership_wait_action(
    action: Mapping[str, object], error: ExecutionOwnershipUncertainError
) -> dict:
    """投影为等待终态证据，不更改 Canonical Action/EventStore。"""

    from copy import deepcopy

    from auto_engineering.loop.execution_control import project_execution_control

    projected = deepcopy(dict(action))
    projected.pop("spawn", None)
    projected.pop("spawn_proof_token", None)
    message_id = str(action.get("message_id") or "")
    stage = str(action.get("stage") or "")
    owner_uncertain = error.owner_uncertain
    reason_code = (
        "OWNER_SESSION_OWNERSHIP_UNCERTAIN"
        if owner_uncertain
        else "WORKER_OWNERSHIP_UNCERTAIN"
    )
    projected.update({
        "action": "resource_wait",
        "resource": "owner_session" if owner_uncertain else "worker_ownership",
        "retry_stage": stage,
        "reason_code": reason_code,
        "message": (
            "无法证明上一协调会话已结束；已保留当前任务，未启动新执行者。"
            if owner_uncertain
            else "无法证明上一宿主创建的 Worker 已终止；已保留当前任务，未启动重复 Worker。"
        ),
        "suggestion": (
            "等待并取得匹配当前任务的原协调会话终止报告后，再从同一任务恢复。"
            if owner_uncertain
            else "等待并取得原 Worker 的终态观察后，再从同一任务恢复。"
        ),
        "active_action_message_id": message_id,
    })
    projected["host_execution"] = {
        "schema_version": "1.0",
        "recovery": {
            "status": reason_code.lower(),
            "spawn_permitted": False,
            "action_message_id": message_id,
            "execution_generation": error.generation,
            "worker_ids": list(error.worker_ids),
            "owner_session_id": error.owner_session_id,
            "required_operation": (
                "wait_for_owner_termination_proof"
                if owner_uncertain
                else "wait_for_terminal_worker_observation"
            ),
        },
    }
    return project_execution_control(projected)
