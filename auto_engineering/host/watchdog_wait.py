"""校验当前宿主的等待记录，防止将有效的子任务等待误判为空闲。"""

from __future__ import annotations

import json
import os
import re
import time
from datetime import datetime
from pathlib import Path

from auto_engineering.host.action_mapper_contracts import worker_fencing_token
from auto_engineering.host.worker_native_result_parser import load_native_worker_json

NATIVE_OBSERVATION_MAX_AGE_SECONDS = 300.0
# 项目运行时首次 bootstrap、宿主启动和第一条 native observation 可能跨越一个
# watchdog 调度周期；该宽限只对已存在且身份完整的 Claude CONTINUE lease 生效，
# 无 lease 的首个 init 仍由 max_idle 直接封口。宽限必须短于宿主 idle 上限的
# 常见测试窗口，避免把“有效 lease”误当成“宿主仍有 native 进展”。
NATIVE_OBSERVATION_STARTUP_GRACE_SECONDS = 2.0


def native_sync_wait_active(
    *,
    state_root: Path,
    attempt_started_epoch: float,
    max_idle: float,
) -> bool:
    """只接受当前租约和有效时间窗口内的宿主等待记录。"""

    lease_path = state_root / "host-runtime" / "active-lease.json"
    try:
        lease = json.loads(lease_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    if (
        not isinstance(lease, dict)
        or lease.get("platform") not in ("claude-code", "codex")
        or lease.get("disposition") != "CONTINUE"
    ):
        return False
    codex = lease["platform"] == "codex"
    if codex and os.environ.get("AE_HOST_PLATFORM") != "codex":
        return False
    action_message_id = lease.get("action_message_id")
    generation = lease.get("execution_generation", 1)
    fencing_token = lease.get("fencing_token")
    if (
        not isinstance(action_message_id, str)
        or not isinstance(generation, int)
        or not isinstance(fencing_token, str)
        or not re.fullmatch(r"[0-9a-f]{64}", fencing_token)
    ):
        return False
    now_epoch = time.time()
    # 首次 observation 到达前，必须同时满足“当前 watchdog 确实由 Claude
    # 宿主边界启动”和“lease 身份完整”。仅凭持久化 lease 不能把任意沉默
    # 宿主误判为 native wait，否则普通宿主会绕过 max_idle。
    if (
        os.environ.get("AE_HOST_PLATFORM") == "claude-code"
        and now_epoch - attempt_started_epoch
        <= max_idle + NATIVE_OBSERVATION_STARTUP_GRACE_SECONDS
    ):
        return True
    observations_root = state_root / "host-runtime" / "worker-observations"
    if not observations_root.is_dir():
        return False
    max_observation_age = max(NATIVE_OBSERVATION_MAX_AGE_SECONDS, max_idle)
    for directory, _, files in os.walk(observations_root, followlinks=False):
        for name in files:
            path = Path(directory) / name
            try:
                observation = load_native_worker_json(path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            observed_at = observation.get("observed_at") if isinstance(observation, dict) else None
            if not isinstance(observed_at, str) or not observed_at:
                continue
            try:
                normalized = re.sub(r"\.(\d{6})\d+(?=(?:Z|[+-]\d{2}:?\d{2})$)", r".\1", observed_at)
                normalized = re.sub(r"([+-]\d{2})(\d{2})$", r"\1:\2", normalized)
                observed_epoch = datetime.fromisoformat(normalized).timestamp()
            except ValueError:
                continue
            if (
                isinstance(observation, dict)
                and isinstance(observation.get("worker_id"), str)
                and observation.get("action_message_id") == action_message_id
                and observation.get("execution_generation") == generation
                and observation.get("host_fencing_token") == fencing_token
                and observation.get("fencing_token") == worker_fencing_token(
                    action_message_id,
                    observation["worker_id"],
                    generation,
                )
                and observation.get("native_status") == ("wait_pending" if codex else "running")
                and (not codex or _codex_wait_owned(observation))
                and observed_epoch + 2.0 >= attempt_started_epoch
                and observed_epoch <= now_epoch + 2.0
                and now_epoch - observed_epoch <= max_observation_age
            ):
                return True
    return False


def _codex_wait_owned(observation: dict[str, object]) -> bool:
    handle = observation.get("native_worker_handle")
    attempt = observation.get("wait_attempt")
    return (
        observation.get("owner_known") is True
        and isinstance(handle, str) and bool(handle.strip())
        and type(attempt) is int and attempt > 0
    )
