"""Claude Code 生命周期与 Worker 原生证据 Hook 适配。"""

from __future__ import annotations

import json
import re
import sys
from collections.abc import Mapping
from pathlib import Path
from typing import TextIO

from auto_engineering.host.native_capture_diagnostic import record_post_tool_diagnostic
from auto_engineering.host.runtime_driver import HostRunLeaseStore


def _launch_contract(prompt: object) -> dict[str, object] | None:
    if not isinstance(prompt, str):
        return None
    marker = prompt.rfind("{")
    while marker >= 0:
        try:
            value = json.loads(prompt[marker:])
        except json.JSONDecodeError:
            marker = prompt.rfind("{", 0, marker)
            continue
        if isinstance(value, dict) and isinstance(value.get("worker_id"), str):
            return value
        marker = prompt.rfind("{", 0, marker)
    return None


def _task_output_payload(response: object) -> object | None:
    """把 Claude TaskOutput 的完成观察转换为可解析的原生正文。"""

    if isinstance(response, Mapping):
        status = response.get("status")
        if status in {"running", "pending", "async_launched"}:
            return None
        # Claude Code 的对象格式 TaskOutput 会把真实结果放在
        # ``task.output`` 中，并额外包一层 retrieval_status/task。这个
        # 宿主内部信封不能直接进入 Worker evidence；只提取完成态的原生
        # 正文，交给统一的 native-result parser 解析业务 JSON。
        task = response.get("task")
        if isinstance(task, Mapping):
            task_status = task.get("status")
            if task_status in {"running", "pending", "async_launched"}:
                return None
            if task_status not in {"completed", "complete", "success", "ok"}:
                return None
            output = task.get("output")
            if not isinstance(output, str) or not output.strip():
                return None
            return {"content": [{"type": "text", "text": output}]}
        output = response.get("output")
        if status in {"completed", "complete", "success", "ok"} and isinstance(output, str):
            if output.strip():
                return {"content": [{"type": "text", "text": output}]}
            return None
        return response
    if not isinstance(response, str):
        return response
    status_match = re.search(r"<status>\s*([^<]+?)\s*</status>", response)
    if status_match and status_match.group(1).strip().lower() not in {
        "completed", "complete", "success", "ok",
    }:
        return None
    output_match = re.search(
        r"<output>\s*(.*?)\s*</output>", response, flags=re.DOTALL
    )
    text = output_match.group(1).strip() if output_match else response.strip()
    if not text:
        return None
    return {"content": [{"type": "text", "text": text}]}


def _resolve_task_output_worker(
    *,
    workers: list[Mapping[str, object]],
    task_id: str,
    project_root: Path,
    action_message_id: str,
) -> Mapping[str, object] | None:
    """通过先前固化的 Agent handle 找到对应 Worker，禁止按顺序猜测。"""

    from auto_engineering.host.subagent_stop_observation import (
        worker_observation_matches_handle,
    )

    matches: list[Mapping[str, object]] = []
    for worker in workers:
        native_path = worker.get("native_result_path")
        matched = worker.get("native_worker_handle") == task_id
        if isinstance(native_path, str):
            target = (
                (project_root / native_path).resolve()
                if not Path(native_path).is_absolute()
                else Path(native_path).resolve()
            )
            if project_root in target.parents and target.is_file():
                try:
                    metadata = json.loads(target.read_text(encoding="utf-8"))
                except (OSError, TypeError, ValueError):
                    metadata = None
                if isinstance(metadata, Mapping) and (
                    metadata.get("agentId") == task_id
                    or metadata.get("task_id") == task_id
                ):
                    matched = True
        if (
            not matched
            and worker_observation_matches_handle(
                project_root,
                action_message_id=action_message_id,
                worker=worker,
                native_worker_handle=task_id,
            )
        ):
            matched = True
        if matched:
            matches.append(worker)
    return matches[0] if len(matches) == 1 else None


def _record_native_observation(
    *,
    root: Path,
    worker: Mapping[str, object],
    native_status: str,
    owner_known: bool,
    native_worker_handle: str | None,
) -> bool:
    """固化 Agent 调用阶段，供外层 watchdog 区分合法等待与失活。"""

    from datetime import UTC, datetime

    from auto_engineering.host.worker_observation import WorkerObservationRecord
    from auto_engineering.host.worker_observation_store import WorkerObservationStore

    lease = HostRunLeaseStore(root).load()
    generation = worker.get("execution_generation")
    fencing_token = worker.get("fencing_token")
    if (
        lease is None or lease.disposition != "CONTINUE" or lease.execution_generation != generation
        or not isinstance(generation, int) or isinstance(generation, bool)
        or not isinstance(fencing_token, str)
    ):
        return False
    try:
        record = WorkerObservationRecord(
            schema_version="1.1",
            action_message_id=lease.action_message_id,
            worker_id=str(worker["worker_id"]),
            execution_generation=generation,
            fencing_token=fencing_token,
            observed_at=datetime.now(UTC).isoformat(),
            native_status=native_status,
            wait_attempt=0,
            owner_known=owner_known,
            native_worker_handle=native_worker_handle,
            host_fencing_token=lease.fencing_token,
        )
        WorkerObservationStore(root).save(record)
    except (KeyError, OSError, TypeError, ValueError):
        return False
    return True


def _record_agent_post_tool_observation(
    *,
    root: Path,
    worker: Mapping[str, object],
    response: object,
    native_worker_handle: str | None = None,
) -> None:
    status = response.get("status") if isinstance(response, Mapping) else None
    native_status = ("running" if status in {"running", "pending", "async_launched"}
                     else status if status in {"failed", "cancelled", "timed_out"}
                     else "unknown")
    _record_native_observation(
        root=root,
        worker=worker,
        native_status=native_status,
        owner_known=False,
        native_worker_handle=native_worker_handle,
    )


def _pre_tool_worker(payload: Mapping[str, object]) -> Mapping[str, object] | None:
    """为当前 Agent launch 找到唯一 Action-bound Worker。"""

    from auto_engineering.host import HostPlatform
    from auto_engineering.host.native_launch_guard import active_native_workers

    cwd = payload.get("cwd")
    tool_input = payload.get("tool_input")
    if not isinstance(cwd, str) or not isinstance(tool_input, Mapping):
        return None
    if payload.get("tool_name") not in {"Agent", "Task"}:
        return None
    contract = _launch_contract(tool_input.get("prompt"))
    worker_id = contract.get("worker_id") if contract else None
    if not isinstance(worker_id, str):
        return None
    try:
        workers = active_native_workers(
            project_root=Path(cwd).resolve(),
            platform=HostPlatform.CLAUDE_CODE,
        )
    except (OSError, TypeError, ValueError):
        return None
    if workers is None:
        return None
    return next(
        (
            item for item in workers
            if item.get("worker_id") == worker_id
        ),
        None,
    )


def _capture_claude_post_tool(payload: Mapping[str, object]) -> dict[str, object]:
    """由 PostToolUse Hook 固化 Claude Agent 的原生返回，不让 Coordinator 重建。"""

    tool_name = payload.get("tool_name")
    if tool_name not in {"Agent", "Task", "TaskOutput"}:
        return {"systemMessage": "Auto-Engineering Hook 已安全跳过"}
    cwd = payload.get("cwd")
    tool_input = payload.get("tool_input")
    if not isinstance(cwd, str) or not isinstance(tool_input, Mapping):
        return {"systemMessage": "Auto-Engineering Hook 输入无效，已安全跳过"}
    root = Path(cwd).resolve()
    from auto_engineering.host import HostPlatform
    from auto_engineering.host.native_launch_guard import active_native_workers

    try:
        lease = HostRunLeaseStore(root).load()
        session_id = payload.get("session_id")
        if lease is not None and (
            not isinstance(session_id, str)
            or session_id != lease.host_session_id
        ):
            return {"systemMessage": "Auto-Engineering Hook 已拒绝非当前会话事件"}
        workers = active_native_workers(
            project_root=root,
            platform=HostPlatform.CLAUDE_CODE,
        )
    except (OSError, TypeError, ValueError):
        return {"systemMessage": "Auto-Engineering 原生 Worker 证据未能固化"}
    if workers is None:
        return {"systemMessage": "Auto-Engineering 原生 Worker 证据未能固化"}
    worker: Mapping[str, object] | None
    if tool_name in {"Agent", "Task"}:
        contract = _launch_contract(tool_input.get("prompt"))
        worker_id = contract.get("worker_id") if contract else None
        if not isinstance(worker_id, str):
            return {"systemMessage": "Auto-Engineering Hook 已安全跳过"}
        worker = next((item for item in workers if item.get("worker_id") == worker_id), None)
        response = payload.get("tool_response")
    else:
        task_id = tool_input.get("task_id")
        if not isinstance(task_id, str) or not task_id:
            return {"systemMessage": "Auto-Engineering Hook 已安全跳过"}
        worker = _resolve_task_output_worker(
            workers=workers,
            task_id=task_id,
            project_root=root,
            action_message_id=lease.action_message_id if lease is not None else "",
        )
        response = _task_output_payload(payload.get("tool_response"))
        if response is None:
            if worker is not None:
                _record_native_observation(
                    root=Path(cwd).resolve(),
                    worker=worker,
                    native_status="running",
                    owner_known=True,
                    native_worker_handle=task_id,
                )
            return {"systemMessage": "Auto-Engineering Hook 已记录 Worker 仍在运行"}
    native_path = worker.get("native_result_path") if worker else None
    if response is None and tool_name in {"Agent", "Task"} and worker is not None:
        record_post_tool_diagnostic(root, lease, worker, payload, "POST_TOOL_RESPONSE_MISSING")
        return {"systemMessage": "Claude Worker 原生回包缺失；保留终态观察，不自动重放"}
    if worker is None or not isinstance(native_path, str) or response is None:
        if tool_name in {"Agent", "Task"} and worker is not None:
            _record_agent_post_tool_observation(root=root, worker=worker, response=response)
        return {"systemMessage": "Auto-Engineering 原生 Worker 证据未能固化"}

    async_launch = (
        tool_name in {"Agent", "Task"}
        and isinstance(response, Mapping)
        and response.get("status") in {"running", "pending", "async_launched"}
    )
    native_handle_value = response.get("agentId", response.get("task_id")) if isinstance(
        response, Mapping
    ) else None
    native_handle = native_handle_value if isinstance(native_handle_value, str) and native_handle_value else None
    try:
        if not async_launch:
            from auto_engineering.host.native_result_capture import (
                capture_bound_native_result,
                capture_unbound_native_result,
            )

            generation = worker.get("execution_generation")
            fencing_token = worker.get("fencing_token")
            worker_id = worker.get("worker_id")
            raw_envelope = (
                json.dumps(response, ensure_ascii=False, separators=(",", ":"))
                + "\n"
            ).encode("utf-8")
            if generation is None and fencing_token is None:
                capture_unbound_native_result(
                    root,
                    native_result_ref=native_path,
                    raw_envelope=raw_envelope,
                )
            else:
                if (
                    lease is None
                    or not isinstance(generation, int)
                    or isinstance(generation, bool)
                    or not isinstance(fencing_token, str)
                    or not isinstance(worker_id, str)
                ):
                    return {"systemMessage": "Auto-Engineering 原生 Worker 身份不完整"}
                capture_bound_native_result(
                    root,
                    action_message_id=lease.action_message_id,
                    worker_id=worker_id,
                    execution_generation=generation,
                    fencing_token=fencing_token,
                    native_result_ref=native_path,
                    raw_envelope=raw_envelope,
                )
    except (OSError, TypeError, ValueError):
        record_post_tool_diagnostic(root, lease, worker, payload, "NATIVE_RESULT_CAPTURE_FAILED")
        return {"systemMessage": "Auto-Engineering 原生 Worker 证据未能固化"}
    if tool_name in {"Agent", "Task"}:
        _record_agent_post_tool_observation(
            root=root,
            worker=worker,
            response=response,
            native_worker_handle=native_handle,
        )
        if (
            lease is not None
            and isinstance(session_id, str)
            and lease.host_session_id == session_id
            and isinstance(native_handle, str)
            and native_handle
        ):
            resolved_worker = _resolve_task_output_worker(
                workers=workers,
                task_id=native_handle,
                project_root=root,
                action_message_id=lease.action_message_id,
            )
            if resolved_worker is not None and resolved_worker.get("worker_id") == worker.get(
                "worker_id"
            ):
                from auto_engineering.host.claude_subagent_stop import (
                    reconcile_pending_subagent_stop,
                )

                reconcile_pending_subagent_stop(
                    root,
                    platform=HostPlatform.CLAUDE_CODE.value,
                    session_id=session_id,
                    action_message_id=lease.action_message_id,
                    build_id=lease.build_id,
                    worker=worker,
                    native_worker_handle=native_handle,
                )
    if tool_name == "TaskOutput":
        _record_native_observation(
            root=root,
            worker=worker,
            native_status="completed",
            owner_known=True,
            native_worker_handle=task_id,
        )
    message = "Auto-Engineering 原生 Worker 启动事实已固化" if async_launch else (
        "Auto-Engineering 原生 Worker 证据已固化"
    )
    return {"systemMessage": message}


def main(stdin: TextIO = sys.stdin, stdout: TextIO = sys.stdout, stderr: TextIO = sys.stderr) -> int:
    from auto_engineering.host.claude_hook_dispatch import main as dispatch

    return dispatch(stdin, stdout, stderr)


if __name__ == "__main__":
    raise SystemExit(main())
