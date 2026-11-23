"""Project Setup 等待状态的宿主恢复合同。"""

from __future__ import annotations

from collections.abc import Mapping, MutableMapping
from typing import Any


def apply_project_setup_recovery(
    action: Mapping[str, Any],
    mapped_payload: MutableMapping[str, Any],
    host_execution: MutableMapping[str, Any],
) -> None:
    """为唯一可恢复的 Setup 等待 Action 附加有前置条件的恢复合同。"""
    if not (
        action.get("action") == "resource_wait"
        and action.get("retry_stage") == "project_setup"
        and action.get("reason_code") == "PROJECT_SETUP_RETRY_EXHAUSTED"
    ):
        return

    host_execution["resource_recovery"] = {
        "schema_version": "1.0",
        "status": "WAIT_RESOURCE",
        "reason_code": "PROJECT_SETUP_RETRY_EXHAUSTED",
        "recovery_result_type": "project_setup_completed",
        "retry_mode": "revalidate_same_action",
        "spawn_permitted": False,
        "forbidden_operations": ["submit_resource_wait", "advance_stage"],
        "required_operation": "repair_environment_then_submit_setup_result",
    }
    if mapped_payload.get("expected_format") is None:
        mapped_payload["expected_format"] = {
            "result_type": "project_setup_completed",
            "artifacts": [
                "修复后的项目能力入口、工具链与最小非业务验证",
            ],
        }
    mapped_payload["instruction"] = (
        str(mapped_payload.get("instruction") or "")
        + " Project Setup 的重试次数已用完，当前 Action 保持等待。"
        "先修复项目环境，再针对当前等待 Action 提交一次 project_setup_completed；"
        "Core 会重新检查 Profile 和 Gates。若仍失败且输入未变，继续保留当前等待，"
        "不得自动循环、提交等待结果或推进阶段。"
    ).strip()
    mapped_payload["suggestion"] = (
        "修复环境后，针对当前等待 Action 提交一次 project_setup_completed。"
        "Core 会重新检查 Profile 和 Gates；门禁通过即可继续。"
        "门禁仍失败且输入未变时保持当前等待，不增加失败次数，也不会自动重试。"
    )
