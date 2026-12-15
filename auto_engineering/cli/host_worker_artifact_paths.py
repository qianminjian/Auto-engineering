"""宿主 Worker generation artifact 路径发现。"""

from __future__ import annotations

import json
import re
from collections.abc import Mapping
from pathlib import Path

from auto_engineering.host.path_contract import (
    worker_native_result_path,
    worker_outcome_path,
)


def has_worker_generation_artifact(
    action: Mapping[str, object], root: Path, generation: int
) -> bool:
    """判断当前 Action 的某一代是否已有宿主/Worker 事实。"""

    if generation < 1:
        return False
    message_id = action.get("message_id")
    spawn = action.get("spawn")
    invocations = spawn.get("invocations") if isinstance(spawn, Mapping) else None
    if not isinstance(message_id, str) or not message_id or not isinstance(invocations, list):
        return False
    root = root.resolve()
    for invocation in invocations:
        if not isinstance(invocation, Mapping):
            continue
        worker_id = invocation.get("worker_id")
        if not isinstance(worker_id, str) or not worker_id:
            continue
        for relative in (
            worker_native_result_path(message_id, worker_id, generation),
            worker_outcome_path(message_id, worker_id, generation),
        ):
            candidate = (root / relative).resolve()
            if root in candidate.parents and candidate.is_file():
                return True
    return False


def valid_native_result_artifact(
    action: Mapping[str, object], root: Path, generation: int
) -> bool:
    """只有能被唯一 native 解析器接受的结果才可复用旧代。"""

    if generation < 1:
        return False
    message_id = action.get("message_id")
    spawn = action.get("spawn")
    invocations = spawn.get("invocations") if isinstance(spawn, Mapping) else None
    if not isinstance(message_id, str) or not message_id or not isinstance(invocations, list):
        return False
    from auto_engineering.host.worker_evidence import _native_business_artifact
    from auto_engineering.host.worker_native_result_parser import (
        load_native_worker_json,
    )

    root = root.resolve()
    for invocation in invocations:
        if not isinstance(invocation, Mapping):
            continue
        worker_id = invocation.get("worker_id")
        if not isinstance(worker_id, str) or not worker_id:
            continue
        native_path = (root / worker_native_result_path(
            message_id, worker_id, generation
        )).resolve()
        if root not in native_path.parents or not native_path.is_file():
            continue
        try:
            native_value = load_native_worker_json(
                native_path.read_text(encoding="utf-8")
            )
            native_status = (
                native_value.get("status")
                if isinstance(native_value, Mapping)
                else None
            )
            _native_business_artifact(
                native_value,
                worker_id=worker_id,
                status=native_status if isinstance(native_status, str) else "completed",
            )
        except (OSError, UnicodeDecodeError, json.JSONDecodeError, ValueError):
            continue
        return True
    return False


def existing_worker_generations(
    action: Mapping[str, object], root: Path
) -> set[int]:
    """列出当前 Action 预期路径上已经落盘的 generation。"""

    message_id = action.get("message_id")
    spawn = action.get("spawn")
    invocations = spawn.get("invocations") if isinstance(spawn, Mapping) else None
    if not isinstance(message_id, str) or not message_id or not isinstance(invocations, list):
        return set()
    root = root.resolve()
    generations: set[int] = set()
    for invocation in invocations:
        if not isinstance(invocation, Mapping):
            continue
        worker_id = invocation.get("worker_id")
        if not isinstance(worker_id, str) or not worker_id:
            continue
        for relative in (
            worker_native_result_path(message_id, worker_id, 1),
            worker_outcome_path(message_id, worker_id, 1),
        ):
            directory = (root / relative).resolve().parent
            prefix = Path(relative).name.removesuffix("-g1.json")
            if directory == root or root not in directory.parents:
                continue
            try:
                candidates = directory.glob(f"{prefix}-g*.json")
            except OSError:
                continue
            pattern = re.compile(rf"^{re.escape(prefix)}-g([1-9][0-9]*)\.json$")
            for candidate in candidates:
                match = pattern.fullmatch(candidate.name)
                if match is not None and candidate.is_file():
                    generations.add(int(match.group(1)))
    return generations
