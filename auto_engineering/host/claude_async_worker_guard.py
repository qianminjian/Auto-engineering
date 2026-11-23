"""Claude async Worker 结果取回前的宿主工具守卫。"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from pathlib import Path


def pending_task_output_decision(
    *,
    tool_name: object,
    tool_input: object,
    workers: Sequence[Mapping[str, object]],
    project_root: Path,
) -> dict[str, str] | None:
    """异步 Worker 原生结果缺失时，只放行其精确 TaskOutput。"""

    root = project_root.resolve()
    pending_handles: list[str] = []
    for worker in workers:
        status = worker.get("native_worker_status")
        handle = worker.get("native_worker_handle")
        result_ref = worker.get("native_result_path")
        if status not in {"running", "completed"}:
            continue
        if (
            not isinstance(handle, str)
            or not handle.strip()
            or not isinstance(result_ref, str)
            or not result_ref.strip()
        ):
            return {
                "decision": "block",
                "reason_code": "AE_CLAUDE_TASK_HANDOFF_INVALID",
                "systemMessage": (
                    "Auto-Engineering 检测到活跃 Claude Worker 的原生句柄或结果路径缺失；"
                    "已阻止继续操作。"
                ),
            }
        candidate = Path(result_ref)
        result_path = (candidate if candidate.is_absolute() else root / candidate).resolve()
        if result_path == root or root not in result_path.parents:
            return {
                "decision": "block",
                "reason_code": "AE_CLAUDE_TASK_RESULT_PATH_INVALID",
                "systemMessage": "Auto-Engineering 无法确认异步 Worker 结果文件位置；已阻止继续操作。",
            }
        if not result_path.is_file():
            pending_handles.append(handle)

    if not pending_handles:
        return None
    task_id = tool_input.get("task_id") if isinstance(tool_input, Mapping) else None
    if tool_name == "TaskOutput" and task_id in pending_handles:
        return None

    handles = "、".join(pending_handles)
    return {
        "decision": "block",
        "reason_code": "AE_CLAUDE_TASK_OUTPUT_REQUIRED",
        "systemMessage": (
            "Auto-Engineering 检测到异步 Worker 尚未取回原生结果。"
            f"下一步只允许调用 TaskOutput，task_id 必须是：{handles}。"
            "取回结果前不要调用其他工具、重启 Worker 或结束当前 Action。"
        ),
    }


__all__ = ["pending_task_output_decision"]
