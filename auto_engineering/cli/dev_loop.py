"""CLI dev_loop — v5.6 离散 Tick 模式。

从 cli.py 拆分 (Plan P1-B, 原 cli.py §218-451).
v5.5 Orchestrator 已退役 (T133b).
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import sys
from collections.abc import Iterable, Mapping
from pathlib import Path
from typing import TYPE_CHECKING, Any, Protocol
from uuid import NAMESPACE_URL, uuid4, uuid5

import auto_engineering.cli.dev_loop_paths as _dev_loop_paths
import auto_engineering.cli.host_action_binding as _host_action_binding
import auto_engineering.cli.host_action_runtime as _host_action_runtime
from auto_engineering.cli.action_status import (
    status_action_summary as _status_action_summary,
)
from auto_engineering.cli.active_action_source import (
    active_thread as _active_thread_impl,
)
from auto_engineering.cli.active_action_source import (
    load_active_action as _load_active_action_impl,
)
from auto_engineering.cli.active_action_source import (
    unfinished_thread as _unfinished_thread_impl,
)
from auto_engineering.cli.compact_action_view import (
    compact_host_action as _compact_host_action_impl,
)
from auto_engineering.cli.dev_loop_injectables import (
    build_injectables as _build_injectables_impl,
)
from auto_engineering.cli.host_action_errors import (
    prepare_action_for_cli as _prepare_action_for_cli_impl,
)
from auto_engineering.cli.host_action_errors import (
    runtime_restore_error_action as _runtime_restore_error_action,
)
from auto_engineering.cli.host_action_errors import (
    runtime_restore_error_status as _runtime_restore_error_status,
)
from auto_engineering.cli.host_recovery_projection import (
    project_host_attestation_repair_action as _project_host_attestation_repair_action_impl,
)
from auto_engineering.cli.result_recovery_projection import (
    process_state_reconciliation_result as _process_state_reconciliation_result_impl,
)
from auto_engineering.cli.result_recovery_projection import (
    project_result_repair_action as _project_result_repair_action_impl,
)
from auto_engineering.cli.result_recovery_projection import (
    project_submitted_worker_failure_recovery as _project_submitted_worker_failure_recovery_impl,
)
from auto_engineering.cli.result_recovery_projection import (
    read_result_candidate as _read_result_candidate,
)
from auto_engineering.cli.result_recovery_projection import (
    record_outcome_acceptance as _record_outcome_acceptance,
)
from auto_engineering.cli.result_recovery_projection import (
    record_result_rejection_fact as _record_result_rejection_fact_impl,
)
from auto_engineering.cli.result_recovery_projection import (
    result_parse_error_action as _result_parse_error_action,
)
from auto_engineering.cli.result_repair_projection import (
    result_repair_exhausted_action as _result_repair_exhausted_action,
)
from auto_engineering.cli.state_reconciliation_projection import (
    host_mapping_error_action as _host_mapping_error_action_impl,
)
from auto_engineering.cli.state_reconciliation_projection import (
    persisted_reconciliation_gate_status as _persisted_reconciliation_gate_status,
)
from auto_engineering.config.runtime_config import RuntimeConfig, get_default_config
from auto_engineering.engine.state import EngineState

if TYPE_CHECKING:
    from auto_engineering.loop.event_store import EffectReceipt, SQLiteEventStore
    from auto_engineering.loop.events import LoopEvent

_logger = logging.getLogger(__name__)


class _ActiveThreadEvents(Protocol):
    def current_thread(self) -> str | None: ...
    def unfinished_threads(self) -> list[str]: ...
    def load_projection(self, thread_id: str) -> EngineState | None: ...
    def load_action_snapshot(self, thread_id: str) -> dict | None: ...
    def next_sequence(self, thread_id: str) -> int: ...
    def commit_tick(
        self,
        *,
        events: Iterable[LoopEvent],
        state: EngineState,
        action: Mapping[str, Any],
        result_causation_id: str | None = None,
        result_hash: str | None = None,
        effect_receipts: Iterable[EffectReceipt] = (),
    ) -> None: ...


# ============================================================
# v5.6 Tick 模式 CLI 处理器 (§A.1 Python 永不调 LLM — 不需 API key)
# 每次调用是独立进程；新运行从唯一的 .ae-state/events.db 恢复。
# ============================================================


def _root_bound_path(path: Path, root: Path) -> Path:
    return _host_action_runtime.root_bound_path(path, root)


def _cleanup_completed_action_work_files(
    *,
    root: Path,
    result_file: Path,
    completed_action: Mapping[str, object] | None,
    next_action: Mapping[str, object],
    commit_confirmed: bool = True,
) -> None:
    _dev_loop_paths.cleanup_completed_action_work_files(
        root=root,
        result_file=result_file,
        completed_action=completed_action,
        next_action=next_action,
        commit_confirmed=commit_confirmed,
        map_bound_action_for_host=_map_bound_action_for_host,
        root_bound_path=_root_bound_path,
        logger=_logger,
    )


def _map_action_for_host(action: dict) -> dict:
    return _host_action_runtime.map_action_for_host(action)


def _bind_worker_execution_identity(
    action: dict,
    root: Path,
    *,
    include_failure_journal: bool = True,
) -> dict:
    return _host_action_runtime.bind_worker_execution_identity(
        action,
        root,
        include_failure_journal=include_failure_journal,
    )


def _map_bound_action_for_host(
    action: dict,
    root: Path,
    *,
    include_failure_journal: bool = True,
) -> dict:
    return _host_action_binding.map_bound_action_for_host(
        action,
        root,
        include_failure_journal=include_failure_journal,
        bind_worker_execution_identity_fn=_bind_worker_execution_identity,
        map_action_fn=_map_action_for_host,
    )


def _prepare_action_for_host(
    action: dict,
    root: Path,
    *,
    compact_view: bool | None = None,
    include_failure_journal: bool = True,
) -> dict:
    return _host_action_runtime.prepare_action_for_host(
        action,
        root,
        compact_view=compact_view,
        include_failure_journal=include_failure_journal,
        bind_worker_execution_identity_fn=_bind_worker_execution_identity,
        map_action_fn=_map_action_for_host,
        project_host_attestation_repair_action=_project_host_attestation_repair_action,
        compact_action=_compact_host_action,
    )


def _prepare_action_for_cli(action: dict, root: Path, **kwargs: Any) -> dict:
    return _prepare_action_for_cli_impl(action, root, prepare_action=_prepare_action_for_host, **kwargs)


def _compact_host_action(action: Mapping[str, Any], root: Path) -> dict[str, Any]:
    return _compact_host_action_impl(action, root)


def _active_thread(events: _ActiveThreadEvents) -> str | None:
    return _active_thread_impl(events)


def _unfinished_thread(events: _ActiveThreadEvents) -> str | None:
    return _unfinished_thread_impl(events)


def _required_unfinished_thread(events: _ActiveThreadEvents) -> str | None:
    """把项目级 thread 歧义转换为 CLI 可读的稳定错误。"""
    import click

    try:
        return _unfinished_thread(events)
    except ValueError as exc:
        raise click.ClickException(str(exc)) from exc


def _load_active_action(
    thread_id: str,
    events: _ActiveThreadEvents,
) -> dict | None:
    return _load_active_action_impl(thread_id, events)


def _state_source_conflict_action(thread_id: str) -> dict[str, Any]:
    """把状态源分叉投影成宿主可处理的协议错误。"""

    from auto_engineering.loop.actions import ActionError
    from auto_engineering.loop.protocol import action_envelope

    return action_envelope(
        ActionError(
            error_code="STATE_SOURCE_CONFLICT",
            message="EventStore 事实与活动 Action 不一致，已停止继续执行。",
            suggestion="保留 .ae-state，核对事件日志后使用正确的恢复操作；不要手工拼接两份状态。",
        ).to_dict(),
        thread_id=thread_id,
        tick=0,
        stage=None,
    )


def _state_reconciliation_result_contract() -> dict[str, Any]:
    """返回状态协调 Gate 的唯一宿主 Result 合同。"""

    return {
        "schema_version": "1.0",
        "required": ["gate_resolution"],
        "properties": {"gate_resolution": {"type": "object"}},
        "additionalProperties": False,
    }


def _state_reconciliation_expected_format() -> dict[str, Any]:
    """返回供宿主/模型直接照抄的状态协调字段形状。"""

    return {
        "gate_resolution": {
            "gate_id": "state_reconciliation",
            "resolution": "reinitialize | reconcile",
        },
    }


def _design_source_error_action(
    thread_id: str,
    error: ValueError,
) -> dict[str, Any]:
    """把设计账本漂移投影成稳定协议错误，阻止恢复路径抛 traceback。"""

    from auto_engineering.loop.actions import ActionError
    from auto_engineering.loop.protocol import action_envelope

    return action_envelope(
        ActionError(
            error_code=str(error) or "DESIGN_LEDGER_INVALID",
            message="当前状态绑定的设计来源已变化，已停止继续执行。",
            suggestion="请确认设计文档和状态版本后重新初始化，或通过显式迁移边界恢复。",
        ).to_dict(),
        thread_id=thread_id,
        tick=0,
        stage=None,
    )


def _resume_operation(thread_id: str) -> dict[str, object]:
    """生成唯一的 active Action 恢复操作，禁止宿主推导命令。"""

    return {
        "operation": "resume_active_action",
        "thread_id": thread_id,
        "argv": ["dev-loop", "--resume", thread_id],
    }


def _status_resume_operation(
    thread_id: str,
    status_action: Mapping[str, Any],
) -> dict[str, object] | None:
    """只为仍需连续驱动的 Action 暴露恢复操作；WAIT_RESOURCE 必须先解除等待。"""

    extensions = status_action.get("extensions")
    ae = extensions.get("ae") if isinstance(extensions, Mapping) else None
    control = ae.get("execution_control") if isinstance(ae, Mapping) else None
    if not isinstance(control, Mapping):
        return None
    if control.get("disposition") == "CONTINUE":
        return _resume_operation(thread_id)
    return None


def active_resume_operation(root: Path) -> dict[str, object] | None:
    """只读查询当前项目占用；不编译 Action，不推进 Tick。"""

    from auto_engineering.loop.event_store import SQLiteEventStore

    events = SQLiteEventStore(_dev_loop_paths.ensure_event_db_path(root))
    try:
        try:
            thread_id = _unfinished_thread(events)
        except ValueError as exc:
            return {
                "operation": "recovery_required",
                "error_code": "PROJECT_THREAD_AMBIGUOUS",
                "message": str(exc),
            }
        return _resume_operation(thread_id) if thread_id is not None else None
    finally:
        events.close()


def _resolve_active_thread_start(
    *,
    root: Path,
    design_doc_path: str,
    events: _ActiveThreadEvents,
) -> dict | None:
    """显式设计文档启动时，在恢复活动 Action 前完成只读一致性决策。"""
    thread_id = _unfinished_thread(events)
    if thread_id is None:
        return None

    from auto_engineering.loop.invocation_intent import InvocationIntent
    from auto_engineering.loop.protocol import action_envelope
    from auto_engineering.loop.state_compatibility import (
        CompatibilityStatus,
        StateCompatibilityInspector,
    )
    from auto_engineering.project_profile import (
        AeConfigProvider,
        LegacyInitProvider,
        LocalProbeProvider,
        ProjectProfileResolver,
    )

    state = events.load_projection(thread_id)
    if state is None:
        return action_envelope(
            {
                "action": "error",
                "error_code": "STATE_CORRUPT",
                "message": "活动 thread 缺少可重放状态投影",
            },
            thread_id=thread_id,
            tick=0,
            stage=None,
        )
    active_action = _load_active_action(thread_id, events)
    intent = InvocationIntent.from_design_doc(root, design_doc_path)
    resolution = ProjectProfileResolver(
        (
            AeConfigProvider(),
            LocalProbeProvider(),
            LegacyInitProvider(),
        )
    ).resolve(
        root,
        design_doc_path=design_doc_path,
        require_test_command=False,
    )
    report = StateCompatibilityInspector(root).inspect(
        intent=intent,
        state=state,
        profile_resolution=resolution,
        active_action=active_action,
    )
    if report.status is CompatibilityStatus.COMPATIBLE:
        return active_action
    if report.status is CompatibilityStatus.CORRUPT:
        return action_envelope(
            {
                "action": "error",
                "error_code": "STATE_CORRUPT",
                "message": "旧状态缺少设计基线，不能自动恢复",
            },
            thread_id=thread_id,
            tick=state.tick + 1,
            stage=state.current_stage,
        )

    message_id = str(
        uuid5(
            NAMESPACE_URL,
            f"state-reconciliation:{thread_id}:{intent.design_doc_digest}",
        )
    )
    action = action_envelope(
        {
            "action": "gate",
            "project_root": str(root.resolve()),
            "gate": {
                "id": "state_reconciliation",
                "type": "decision",
                "prompt": "检测到旧开发状态与当前项目不一致，请选择处理方式。",
                "options": [
                    {"id": "reinitialize", "label": "重新初始化"},
                    {"id": "reconcile", "label": "修复状态并继续"},
                ],
                "reason_codes": list(report.reason_codes),
                "missing_anchors": list(report.missing_anchors),
            },
            "instruction": (
                "这是用户决策 Gate。必须原样展示 gate.options，等待用户选择后，"
                "仅提交 gate_resolution 对象；禁止提交顶层 decision、gate_id 或 decision 字段。"
                "gate_resolution.gate_id 必须为 state_reconciliation，"
                "resolution 必须使用选项 id；Result 的 causation_id 必须绑定当前 Gate message_id。"
            ),
            "expected_format": _state_reconciliation_expected_format(),
            "result_contract": _state_reconciliation_result_contract(),
        },
        thread_id=thread_id,
        tick=state.tick + 1,
        stage=state.current_stage,
        message_id=message_id,
    )
    existing_reconciliation = state.state_reconciliation or {}
    if existing_reconciliation.get("gate_message_id") != message_id:
        from auto_engineering.loop.events import LoopEvent, LoopEventType
        from auto_engineering.loop.reducers import default_reducer_registry

        event = LoopEvent.create(
            thread_id=thread_id,
            sequence=events.next_sequence(thread_id),
            event_type=LoopEventType.STATE_CONFLICT_DETECTED,
            payload={
                "changes": {
                    "state_reconciliation": {
                        "status": "waiting_user",
                        "gate_message_id": message_id,
                        "reason_codes": list(report.reason_codes),
                        "missing_anchors": list(report.missing_anchors),
                        "intent": {
                            "mode": intent.mode,
                            "design_doc_path": intent.design_doc_path,
                            "design_doc_digest": intent.design_doc_digest,
                            "scope": intent.scope,
                        },
                        "gate_action": action,
                    }
                }
            },
            correlation_id=thread_id,
            causation_id=message_id,
        )
        projected = default_reducer_registry().reduce(state, event)
        events.commit_tick(events=[event], state=projected, action=action)
    return action


CATEGORY_SIMPLE = "simple_function"
CATEGORY_MEDIUM = "medium_crud"
CATEGORY_COMPLEX = "complex_multi_module"
_REQUIREMENT_CATEGORIES = (CATEGORY_SIMPLE, CATEGORY_MEDIUM, CATEGORY_COMPLEX)


def _infer_category(requirement: str) -> str:
    """Heuristic category inference for baseline stratification.

    Maps requirement text to one of the known complexity categories.
    Returns one of CATEGORY_SIMPLE / CATEGORY_MEDIUM / CATEGORY_COMPLEX.

    Design ref: v5.6-Design-Loop.md F.2.3 — by_category baselines.
    """
    req_lower = requirement.lower()
    simple_keywords = ["simple", "fix", "typo", "comment", "format", "rename", "remove unused"]
    complex_keywords = [
        "complex",
        "multi",
        "module",
        "refactor",
        "redesign",
        "architecture",
        "pipeline",
        "orchestrat",
        "migration",
        "database schema",
        "auth",
        "payment",
        "transaction",
        "security audit",
    ]
    if any(kw in req_lower for kw in complex_keywords):
        return CATEGORY_COMPLEX
    if any(kw in req_lower for kw in simple_keywords):
        return CATEGORY_SIMPLE
    return CATEGORY_MEDIUM


def _build_injectables(
    root: Path,
    environ_or_config: RuntimeConfig | None = None,
    injectables: dict | None = None,
) -> dict:
    """CLI 兼容入口；具体构造归属 injectable 模块。"""
    return _build_injectables_impl(root, environ_or_config, injectables)


def _activate_project_config(root: Path) -> None:
    """刷新本进程配置快照；缺失或仅含 ProjectProfile 时使用默认值。"""
    from auto_engineering.config.runtime_config import (
        RuntimeConfig,
        set_default_config,
    )

    set_default_config(RuntimeConfig.from_project(root))


def run_tick_init(
    requirement: str,
    design_doc_path: str | None,
    root: Path,
    debug: bool = False,
    debug_dir: str | None = None,
    pause_at_stage: str | None = None,
    escalate: bool = False,
) -> None:
    """ae dev-loop --init: 初始化 tick loop, 输出第一个 action JSON (stdout 契约)."""
    import click

    if requirement.lower().endswith((".md", ".markdown")) and (root / requirement).is_file():
        raise click.ClickException(
            "DESIGN_DOC_REQUIRED: 请将设计文档路径通过 --design-doc 传入，"
            f"requirement 请改为自然语言需求（--design-doc {requirement}）"
        )
    # RuntimeConfig 读取可选的 ae.toml 覆盖；缺失时直接使用 FeatureManifest 默认值。
    # ProjectProfile 的 [project] 与运行时 Feature 配置共享文件但职责独立，不能互相阻断。
    _activate_project_config(root)
    import json

    from auto_engineering.loop.event_store import SQLiteEventStore
    from auto_engineering.loop.tick_orchestrator import TickOrchestrator

    events = SQLiteEventStore(_dev_loop_paths.ensure_event_db_path(root))
    reserved_thread_id = str(uuid4())
    try:
        if design_doc_path:
            try:
                existing_action = _resolve_active_thread_start(
                    root=root,
                    design_doc_path=design_doc_path,
                    events=events,
                )
            except ValueError as exc:
                if str(exc) != "STATE_SOURCE_CONFLICT":
                    raise
                click.echo(
                    json.dumps(
                        _state_source_conflict_action(_active_thread(events) or reserved_thread_id),
                        ensure_ascii=False,
                    )
                )
                return
            if existing_action is not None:
                click.echo(json.dumps(_prepare_action_for_cli(existing_action, root), ensure_ascii=False))
                return
        try:
            existing_thread_id = _unfinished_thread(events)
        except ValueError as exc:
            raise click.ClickException(str(exc)) from exc
        if existing_thread_id is not None:
            raise click.ClickException(
                "PROJECT_THREAD_ACTIVE: 项目已有未完成 thread；"
                f"请运行 scripts/ae-run dev-loop --resume {existing_thread_id}"
            )
        inj = _build_injectables(root)
        orch = TickOrchestrator(
            root,
            event_store=events,
            context_offloader=inj["context_offloader"],
            session_summarizer=inj.get("session_summarizer"),
            tracer=inj["tracer"],
            audit_logger=inj["audit_logger"],
            debug=debug,
            debug_dir=debug_dir,
            escalate=escalate,
        )
        if pause_at_stage:
            stages = [s.strip() for s in pause_at_stage.split(",") if s.strip()]
            orch.set_pause_at_stages(stages)
        action = orch.init(
            requirement,
            design_doc_path=design_doc_path,
            thread_id=reserved_thread_id,
        )

        # T69a: Activate metrics collector when AE_METRICS=1
        if get_default_config().metrics_enabled:
            from auto_engineering.metrics.collector import (
                MetricsCollector,
                set_collector,
            )

            collector = MetricsCollector(root, event_store=events)
            set_collector(collector)
            thread_id = action.get("thread_id", "")
            req_hash = hashlib.sha256(requirement.encode()).hexdigest()[:12]
            collector.begin_requirement(
                thread_id,
                req_hash,
                requirement_category=_infer_category(requirement),
            )

        # T114 5.3: one-line feature status on stderr
        from auto_engineering.config.feature_flags import feature_status_oneline, feature_warnings

        cfg = get_default_config()
        click.echo(feature_status_oneline(cfg.environ), err=True)
        # Phase 45 T216: 配置来源
        toml_path = root / "ae.toml"
        if toml_path.exists():
            from auto_engineering.config.feature_flags import FEATURE_MANIFEST

            active_count = sum(1 for f in FEATURE_MANIFEST if cfg.is_active(f.key))
            click.echo(f"  (配置来源: ae.toml, {active_count}/{len(FEATURE_MANIFEST)} active)", err=True)
        else:
            click.echo("  (配置来源: 内置默认值)", err=True)
        for w in feature_warnings(cfg.environ):
            click.echo(f"  [WARN] {w}", err=True)

        click.echo(json.dumps(_prepare_action_for_cli(action, root), ensure_ascii=False))
    finally:
        events.close()


def run_tick_step(result_file: Path, root: Path, debug: bool = False, debug_dir: str | None = None) -> None:
    """ae dev-loop --tick --result <file>: restore → tick → 下一 action JSON."""
    import json
    from copy import deepcopy

    import click

    from auto_engineering.loop.design_decision_ledger import DesignDecisionError
    from auto_engineering.loop.event_store import SQLiteEventStore
    from auto_engineering.loop.tick_orchestrator import TickOrchestrator

    result_file = _root_bound_path(result_file, root)
    events = SQLiteEventStore(_dev_loop_paths.ensure_event_db_path(root))
    try:
        submitted_result, parse_error = _read_result_candidate(result_file)
        reconciled_action = _process_state_reconciliation_result(
            result_file=None, submitted_result=submitted_result, root=root, events=events,
            debug=debug, debug_dir=debug_dir,
        )
        if reconciled_action is not None:
            click.echo(json.dumps(_prepare_action_for_cli(reconciled_action, root), ensure_ascii=False))
            return
        inj = _build_injectables(root)
        active_thread = _required_unfinished_thread(events)
        try:
            completed_action = _load_active_action(active_thread, events) if active_thread is not None else None
        except ValueError as exc:
            if str(exc) != "STATE_SOURCE_CONFLICT" or active_thread is None:
                raise
            click.echo(
                json.dumps(
                    _state_source_conflict_action(active_thread),
                    ensure_ascii=False,
                )
            )
            return
        # 宿主先提交 Worker 失败而漏掉 attestation 回写时，先检查当前 Action
        # 的私有业务 artifact。合法产物意味着“回写缺失”，不是 Worker 失败；
        # 在 Core tick 前投影修复 Action，避免错误消耗失败预算或重启 Worker。
        if completed_action is not None and isinstance(submitted_result, Mapping):
            attestation_recovery = _project_submitted_worker_failure_recovery(
                action=completed_action,
                submitted_result=deepcopy(submitted_result),
                root=root,
            )
            if attestation_recovery is not None:
                click.echo(json.dumps(attestation_recovery, ensure_ascii=False))
                return
        # 新运行始终通过 EventStore 恢复；事件投影缺失必须明确失败，
        # 不能退回另一套状态事实源。
        if active_thread is None:
            raise click.ClickException(
                "EVENT_THREAD_NOT_FOUND: 没有可恢复的 EventStore 活动 thread；请通过 --init 创建新的运行线程"
            )
        try:
            orch = TickOrchestrator.restore_from_event_store(
                root,
                debug=debug,
                debug_dir=debug_dir,
                event_store=events,
                thread_id=active_thread,
                context_offloader=inj["context_offloader"],
                session_summarizer=inj.get("session_summarizer"),
                tracer=inj["tracer"],
                audit_logger=inj["audit_logger"],
            )
        except DesignDecisionError as exc:
            click.echo(
                json.dumps(
                    _prepare_action_for_cli(_design_source_error_action(active_thread, exc), root),
                    ensure_ascii=False,
                )
            )
            return
        except RuntimeError as exc:
            error_action = _runtime_restore_error_action(
                exc,
                active_thread,
                _load_active_action(active_thread, events),
            )
            if error_action is None:
                raise
            if error_action.get("error_code") == "STATE_RECOVERY_INVALID":
                error_action = _prepare_action_for_cli(error_action, root)
            click.echo(
                json.dumps(
                    error_action,
                    ensure_ascii=False,
                )
            )
            return

        # T69a: Restore metrics collector from disk for cross-process continuity
        if get_default_config().metrics_enabled:
            from auto_engineering.metrics.collector import (
                MetricsCollector,
                set_collector,
            )

            collector = MetricsCollector(root, event_store=events)
            set_collector(collector)
            collector.resume_from_event_store(orch.state_snapshot().thread_id)

        if parse_error is not None:
            read_error = _result_parse_error_action(parse_error, orch.state_snapshot().to_dict())
        else:
            read_error = None
        try:
            action = (
                read_error
                if read_error is not None
                else orch.tick_dict(submitted_result or {})
            )
        except Exception as exc:
            # 已知的事件投影一致性故障必须以协议错误返回，让宿主停止当前
            # action 并保留 EventStore 可恢复事实；未知异常仍 fail-closed 抛出。
            from auto_engineering.loop.event_store import StateProjectionMismatchError

            if not isinstance(exc, StateProjectionMismatchError):
                raise
            from auto_engineering.loop.actions import ActionError
            from auto_engineering.loop.protocol import action_envelope

            channels = ", ".join(exc.channels) or "unknown"
            _logger.error("事件投影一致性校验失败；channels=%s", channels)
            state = orch.state_snapshot()
            action = action_envelope(
                ActionError(
                    error_code="STATE_PROJECTION_MISMATCH",
                    message=f"事件投影与当前状态不一致；冲突通道：{channels}",
                    suggestion="请保留 .ae-state 并在升级或修复引擎后重新执行恢复命令。",
                ).to_dict(),
                thread_id=state.thread_id,
                tick=state.tick,
                stage=state.current_stage,
            )
            click.echo(json.dumps(_prepare_action_for_cli(action, root), ensure_ascii=False))
            return
        candidate_rejected = _record_outcome_acceptance(
            root=root,
            submitted_result=submitted_result,
            core_response=action,
        )
        active_action = orch.active_action_snapshot()
        persisted_rejection = False
        journal_record: Mapping[str, Any] | None = None
        if active_action is not None and action.get("action") == "error":
            # ``--validate-result`` 与 ``--tick`` 可能连续消费同一 Result。
            # 前者已经把候选记录为 rejected，后者仍必须返回同一 Action 的
            # repair 投影；不能因 journal 不再是 prepared 就把结构化错误
            # 降级成宿主无法继续执行的裸 error。
            from auto_engineering.host.outcome_journal import OutcomeJournal

            journal_record = OutcomeJournal(root).load(str(active_action.get("message_id", "")))
            persisted_rejection = isinstance(journal_record, Mapping) and journal_record.get("status") == "rejected"
            if persisted_rejection and journal_record is not None:
                _record_result_rejection_fact(
                    events=events,
                    state=orch.state_snapshot(),
                    action=active_action,
                    journal_record=journal_record,
                )
        if (
            active_action is not None
            and isinstance(journal_record, Mapping)
            and journal_record.get("status") == "rejected"
            and journal_record.get("repairable") is False
        ):
            action = _result_repair_exhausted_action(active_action, journal_record)
        if (
            active_action is not None
            and action.get("action") == "error"
            and action.get("error_code") != "HOST_RESULT_REPAIR_EXHAUSTED"
            and (
                candidate_rejected
                or persisted_rejection
                or (action.get("error_code") == "ARCHITECT_PLAN_INVALID" and active_action.get("stage") == "architect")
            )
        ):
            action = _project_result_repair_action(active_action, action)
        _cleanup_completed_action_work_files(
            root=root,
            result_file=result_file,
            completed_action=completed_action,
            next_action=action,
            commit_confirmed=(action.get("action") != "error" and not candidate_rejected),
        )
        # Metrics are projected from EventStore after the Tick. Only terminal
        # summaries are materialized; no parallel event log is flushed.
        if get_default_config().metrics_enabled:
            from auto_engineering.metrics.collector import get_collector

            mc = get_collector()
            if mc is not None and action.get("action") == "done":
                verdict = action.get("verdict", "UNKNOWN")
                total_ticks = action.get("tick", orch.state_snapshot().tick)
                mc.end_requirement(verdict, total_ticks=total_ticks)
        click.echo(json.dumps(_prepare_action_for_cli(action, root), ensure_ascii=False))
    finally:
        events.close()


def _record_result_rejection_fact(
    *,
    events: SQLiteEventStore,
    state: EngineState,
    action: Mapping[str, Any],
    journal_record: Mapping[str, Any],
) -> bool:
    return _record_result_rejection_fact_impl(
        event_store=events,
        state=state,
        action=action,
        journal_record=journal_record,
    )


def _project_result_repair_action(
    active_action: Mapping[str, Any],
    core_response: Mapping[str, Any],
) -> dict[str, Any]:
    return _project_result_repair_action_impl(
        active_action,
        core_response,
        state_reconciliation_expected_format=_state_reconciliation_expected_format,
        state_reconciliation_result_contract=_state_reconciliation_result_contract,
    )


def _project_host_attestation_repair_action(
    mapped_action: Mapping[str, Any],
    *,
    worker_id: str,
    worker_ids: tuple[str, ...] = (),
    detail: str,
    repair_kind: str = "attestation",
    missing_fields: tuple[str, ...] = (),
    artifact_refs: tuple[tuple[str, str, str | None], ...] = (),
    native_result_rejection: str | None = None,
) -> dict[str, Any]:
    return _project_host_attestation_repair_action_impl(
        mapped_action,
        worker_id=worker_id,
        worker_ids=worker_ids,
        detail=detail,
        repair_kind=repair_kind,
        missing_fields=missing_fields,
        artifact_refs=artifact_refs,
        native_result_rejection=native_result_rejection,
        project_result_repair_action_fn=_project_result_repair_action,
    )


def _project_submitted_worker_failure_recovery(
    *,
    action: Mapping[str, Any] | None,
    submitted_result: Mapping[str, Any],
    root: Path,
) -> dict[str, Any] | None:
    return _project_submitted_worker_failure_recovery_impl(
        action=action,
        submitted_result=submitted_result,
        root=root,
        map_bound_action_fn=_map_bound_action_for_host,
        root_bound_path_fn=_root_bound_path,
        project_host_attestation_repair_action_fn=(_project_host_attestation_repair_action),
    )


def _process_state_reconciliation_result(
    *,
    result_file: Path | None,
    submitted_result: Mapping[str, Any] | None = None,
    root: Path,
    events: SQLiteEventStore,
    debug: bool = False,
    debug_dir: str | None = None,
) -> dict | None:
    from auto_engineering.loop.tick_orchestrator import TickOrchestrator

    return _process_state_reconciliation_result_impl(
        result_file=result_file,
        submitted_result=submitted_result,
        root=root,
        events=events,
        debug=debug,
        debug_dir=debug_dir,
        build_injectables_fn=_build_injectables,
        tick_orchestrator_cls=TickOrchestrator,
    )


def run_tick_validate(result_file: Path, root: Path) -> None:
    """预校验 Result；拒绝时记入 EventStore，但不推进业务状态。"""
    import json

    import click

    from auto_engineering.cli.result_recovery_projection import validate_state_reconciliation_result_file
    from auto_engineering.loop.design_decision_ledger import DesignDecisionError
    from auto_engineering.loop.event_store import SQLiteEventStore
    from auto_engineering.loop.tick_orchestrator import (
        TickOrchestrator,
    )

    result_file = _root_bound_path(result_file, root)
    events = SQLiteEventStore(_dev_loop_paths.ensure_event_db_path(root))
    try:
        active_thread = _required_unfinished_thread(events)
        # EventStore 是唯一运行事实源。
        if active_thread is None:
            raise click.ClickException(
                "EVENT_THREAD_NOT_FOUND: 没有可恢复的 EventStore 活动 thread；请通过 --init 创建新的运行线程"
            )
        reconciliation_validation = validate_state_reconciliation_result_file(
            result_file=result_file, active_thread=active_thread, events=events
        )
        if reconciliation_validation is not None:
            click.echo(json.dumps(reconciliation_validation, ensure_ascii=False))
            if reconciliation_validation.get("action") == "error":
                raise SystemExit(1)
            return
        try:
            orch = TickOrchestrator.restore_from_event_store(
                root,
                event_store=events,
                thread_id=active_thread,
            )
        except DesignDecisionError as exc:
            click.echo(
                json.dumps(
                    _design_source_error_action(active_thread, exc),
                    ensure_ascii=False,
                )
            )
            return
        except RuntimeError as exc:
            error_action = _runtime_restore_error_action(
                exc,
                active_thread,
                _load_active_action(active_thread, events),
            )
            if error_action is None:
                raise
            click.echo(json.dumps(error_action, ensure_ascii=False))
            return
        submitted_result, read_error = orch.read_result_file(result_file)
        result = (
            read_error
            if read_error is not None
            else orch.validate_result_dict(submitted_result or {})
        )
        if result.get("action") == "error":
            candidate_rejected = _record_outcome_acceptance(
                root=root,
                submitted_result=submitted_result,
                core_response=result,
            )
            active_action = orch.active_action_snapshot()
            from auto_engineering.host.outcome_journal import OutcomeJournal

            journal_record = (
                OutcomeJournal(root).load(str(active_action.get("message_id", "")))
                if active_action is not None
                else None
            )
            if (
                candidate_rejected
                and active_action is not None
                and isinstance(journal_record, Mapping)
            ):
                _record_result_rejection_fact(
                    events=events,
                    state=orch.state_snapshot(),
                    action=active_action,
                    journal_record=journal_record,
                )
            if (
                active_action is not None
                and isinstance(journal_record, Mapping)
                and journal_record.get("status") == "rejected"
                and journal_record.get("repairable") is False
            ):
                click.echo(
                    json.dumps(
                        _result_repair_exhausted_action(active_action, journal_record),
                        ensure_ascii=False,
                    )
                )
                raise SystemExit(1)
            if candidate_rejected and active_action is not None:
                repair = _project_result_repair_action(active_action, result)
                click.echo(
                    json.dumps(
                        _prepare_action_for_cli(repair, root, include_failure_journal=False),
                        ensure_ascii=False,
                    )
                )
                return
            click.echo(json.dumps(result, ensure_ascii=False))
            raise SystemExit(1)
        click.echo(json.dumps(result, ensure_ascii=False))
    finally:
        events.close()


def run_tick_finalize(
    outcomes_file: Path | None,
    coordinator_result_file: Path,
    root: Path,
    *,
    output_result_file: Path | None = None,
) -> None:
    """从宿主原生 outcome 原子生成可直接提交 Tick 的完整 Result。"""

    import json

    import click

    from auto_engineering.host import outcome_file
    from auto_engineering.host.execution_assembler import (
        HostEvidenceValidationError,
        HostExecutionAssembler,
        NativeWorkerOutcome,
    )
    from auto_engineering.host.outcome_journal import (
        OutcomeJournal,
        OutcomeJournalTransitionError,
    )
    from auto_engineering.host.recovery_contract import is_worker_execution_action
    from auto_engineering.host.worker_artifact_inspector import (
        classify_private_worker_artifacts,
    )
    from auto_engineering.loop.event_store import SQLiteEventStore

    supplied_outcomes_file = _root_bound_path(outcomes_file, root) if outcomes_file is not None else None
    supplied_coordinator_file = _root_bound_path(coordinator_result_file, root)
    supplied_output_file = _root_bound_path(output_result_file, root) if output_result_file is not None else None

    events = SQLiteEventStore(_dev_loop_paths.ensure_event_db_path(root))
    try:
        thread_id = _required_unfinished_thread(events)
        if thread_id is None:
            raise click.ClickException("PROJECT_THREAD_NOT_ACTIVE")
        try:
            action = _load_active_action(thread_id, events)
        except ValueError as exc:
            if str(exc) != "STATE_SOURCE_CONFLICT":
                raise
            click.echo(
                json.dumps(
                    _state_source_conflict_action(thread_id),
                    ensure_ascii=False,
                )
            )
            return
        if action is None:
            raise click.ClickException("ACTIVE_ACTION_MISSING")
        mapped_action = _host_action_binding.map_finalizable_action_for_host(
            action, root, _map_bound_action_for_host
        )
        outcomes_path = supplied_outcomes_file
        coordinator_path = supplied_coordinator_file
        result_path = supplied_output_file
        host_execution = mapped_action.get("host_execution")
        work_files = host_execution.get("work_files") if isinstance(host_execution, Mapping) else None
        if isinstance(work_files, Mapping):
            current_coordinator_ref = work_files.get("coordinator_result")
            current_outcomes_ref = work_files.get("outcomes")
            current_result_ref = work_files.get("result")
            if isinstance(current_coordinator_ref, str):
                current_coordinator = _root_bound_path(Path(current_coordinator_ref), root)
                # 所有 Action 都只认当前 canonical work_files。即使文件尚未
                # 创建，也不能以“兼容旧调用者”为由回退到宿主传入的旧路径；
                # 缺文件必须进入当前 Action 的有界失败/输入错误分支。
                coordinator_path = current_coordinator
                if isinstance(current_result_ref, str):
                    result_path = _root_bound_path(Path(current_result_ref), root)
                if is_worker_execution_action(mapped_action) and isinstance(current_outcomes_ref, str):
                    outcomes_path = _root_bound_path(Path(current_outcomes_ref), root)
            # Worker 的私有 outcome_path 与 Action 共享 outcomes 是两个不同边界。
            # 宿主误把前者传给 Finalizer 时，仍必须以 active Action 的 canonical
            # work_files 为唯一事实源，不能读取私有业务文件冒充已交接的宿主事实。
            if is_worker_execution_action(mapped_action):
                if isinstance(current_outcomes_ref, str):
                    outcomes_path = _root_bound_path(Path(current_outcomes_ref), root)
                if isinstance(current_result_ref, str):
                    result_path = _root_bound_path(Path(current_result_ref), root)
        input_error: str | None = None
        outcomes_error: str | None = None
        coordinator_error: str | None = None
        collection_error_code: str | None = None
        collection_error_worker_id: str | None = None
        raw_outcomes: object = None
        coordinator_payload: object = {}
        try:
            raw_outcomes = json.loads(outcomes_path.read_text(encoding="utf-8")) if outcomes_path is not None else []
        except (OSError, json.JSONDecodeError) as exc:
            outcomes_error = f"Worker outcomes 不可读取或不是合法 JSON: {exc.__class__.__name__}"
        try:
            coordinator_payload = json.loads(coordinator_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            coordinator_error = f"Coordinator payload 不可读取或不是合法 JSON: {exc.__class__.__name__}"
        outcome_items: list[dict[str, Any]] | None = []
        if outcomes_path is not None and outcomes_error is None:
            try:
                outcome_items = outcome_file.parse_outcomes_document(raw_outcomes)
            except outcome_file.OutcomeFileError as exc:
                outcomes_error = f"Worker outcomes 协议无效: {exc}"
        is_spawn_action = is_worker_execution_action(mapped_action)
        if not isinstance(coordinator_payload, dict):
            coordinator_error = coordinator_error or ("Coordinator payload 顶层必须是 JSON object")
        if is_spawn_action and (not isinstance(outcome_items, list) or not outcome_items):
            # 新版 Worker 先写自己的 outcome_path，Coordinator 只负责合并。
            # 共享 outcomes 缺失/为空时，从当前 Action 绑定的私有产物重建；
            # 真实宿主不依赖 Coordinator 手工捏造 Worker 事实。
            if outcomes_path is None:
                collection_error_code = "HOST_WORKER_OUTPUT_MISSING"
                collection_error_worker_id = "unknown"
                outcomes_error = "HOST_WORKER_OUTPUT_MISSING:unknown:outcomes_path_missing"
            else:
                classification = classify_private_worker_artifacts(
                    project_root=root,
                    action=mapped_action,
                )
                if classification.code != "HOST_WORKER_OUTPUT_MISSING":
                    collection_error_code = classification.code
                    collection_error_worker_id = classification.worker_id
                    outcomes_error = ":".join(
                        part
                        for part in (
                            classification.code,
                            classification.worker_id,
                            classification.detail,
                        )
                        if part
                    )

        input_error = (
            (coordinator_error or outcomes_error)
            if not is_spawn_action
            else outcomes_error or coordinator_error or (
                "Worker outcomes 为空" if not outcome_items else None
            )
        )
        outcomes: list[NativeWorkerOutcome] = []
        if input_error is None:
            try:
                outcomes = [NativeWorkerOutcome(**item) for item in outcome_items]
            except (TypeError, ValueError) as exc:
                input_error = f"Worker outcome 字段不完整或类型错误: {exc.__class__.__name__}"
        if input_error is not None:
            if outcome_file.coordinator_result_recoverable(
                is_spawn_action, coordinator_error, outcomes_error, outcome_items
            ):
                raise click.ClickException("COORDINATOR_RESULT_UNAVAILABLE")
            if (
                is_spawn_action
                and collection_error_code
                in {
                    "HOST_WORKER_ATTESTATION_MISSING",
                    "HOST_WORKER_ARTIFACT_REPAIRABLE",
                }
                and collection_error_worker_id is not None
            ):
                # 私有业务产物已经存在；这不是 Worker 的失败事实。保留
                # active Action 并进入宿主事实修复态，防止 Core 推进失败
                # 代际后重新 spawn，丢失仍可复用的原生 Worker 结果。
                repair = _project_host_attestation_repair_action(
                    mapped_action,
                    worker_id=collection_error_worker_id,
                    detail=outcomes_error or "private_business_artifact_only",
                    repair_kind=(
                        "worker_artifact"
                        if collection_error_code == "HOST_WORKER_ARTIFACT_REPAIRABLE"
                        else "attestation"
                    ),
                )
                output = (
                    _compact_host_action(repair, root)
                    if os.environ.get("AE_HOST_ACTION_VIEW", "").strip().lower() == "compact"
                    else repair
                )
                click.echo(json.dumps(output, ensure_ascii=False))
                return
            # Spawn Action 的空/损坏交接文件是 Host 协议事实，不是 Worker
            # 业务失败，也不是 CLI 参数错误。生成带绑定身份和字段诊断的
            # 有界协议失败事务；inline Action 仍保持严格输入错误。
            if is_worker_execution_action(mapped_action):
                assembler = HostExecutionAssembler(root)
                failure_detail = input_error
                failure_code = collection_error_code or (
                    "HOST_WORKER_OUTPUT_MISSING"
                    if not outcome_items
                    else "HOST_PROTOCOL_FAILURE"
                )
                if failure_code == "HOST_WORKER_OUTPUT_MISSING":
                    # 缺失/空交接是同一个协议事实；不能因为首次是
                    # FileNotFound、第二次是空 JSON 而生成不同 fingerprint，
                    # 否则协议终态会被反复伪装成新的失败。
                    failure_detail = "Worker 未产生可验证的私有 outcome"
                result = assembler.finalize_missing_worker_output(
                    action=mapped_action,
                    reason_code=failure_code,
                    detail=failure_detail,
                    result_path=result_path,
                )
                click.echo(json.dumps(result, ensure_ascii=False))
                return
            raise click.ClickException("HOST_OUTCOME_INPUT_INVALID")
        assert isinstance(coordinator_payload, dict)
        try:
            assembler = HostExecutionAssembler(root)
            if result_path is None:
                result = assembler.finalize(
                    action=mapped_action,
                    outcomes=outcomes,
                    coordinator_payload=coordinator_payload,
                )
            else:
                result = assembler.finalize_to_file(
                    action=mapped_action,
                    outcomes=outcomes,
                    coordinator_payload=coordinator_payload,
                    result_path=result_path,
                )
        except OutcomeJournalTransitionError as exc:
            if str(exc) != "OUTCOME_REPAIR_EXHAUSTED":
                raise click.ClickException(str(exc)) from exc
            action_message_id = mapped_action.get("message_id")
            record = OutcomeJournal(root).load(action_message_id) if isinstance(action_message_id, str) else None
            click.echo(
                json.dumps(
                    _result_repair_exhausted_action(mapped_action, record),
                    ensure_ascii=False,
                )
            )
            raise SystemExit(1) from exc
        except HostEvidenceValidationError as exc:
            action_message_id = mapped_action.get("message_id")
            if not isinstance(action_message_id, str) or not action_message_id:
                raise click.ClickException(str(exc)) from exc
            journal_record = OutcomeJournal(root).reject_assembly(
                action_message_id,
                coordinator_payload=coordinator_payload,
                error_code="HOST_EVIDENCE_INVALID",
                violations=exc.violations,
                outcomes=[item.to_dict() for item in outcomes],
            )
            rejection_state = events.load_projection(thread_id)
            if rejection_state is None:
                raise click.ClickException("RESULT_REJECTION_STATE_MISSING") from exc
            _record_result_rejection_fact(
                events=events,
                state=rejection_state,
                action=action,
                journal_record=journal_record,
            )
            if journal_record.get("repairable") is False:
                click.echo(
                    json.dumps(
                        _result_repair_exhausted_action(
                            mapped_action,
                            journal_record,
                            violations=exc.violations,
                        ),
                        ensure_ascii=False,
                    )
                )
                raise SystemExit(1) from exc
            repair_action = _project_result_repair_action(
                mapped_action,
                {
                    "error_code": "HOST_EVIDENCE_INVALID",
                    "message": "宿主语义产物无法组装为合法 Result",
                    "violations": list(exc.violations),
                },
            )
            click.echo(
                json.dumps(
                    _prepare_action_for_cli(repair_action, root, include_failure_journal=False),
                    ensure_ascii=False,
                )
            )
            return
        click.echo(json.dumps(result, ensure_ascii=False))
    finally:
        events.close()


def run_record_worker_outcome(
    *,
    root: Path,
    worker_id: str,
    native_worker_handle: str | None,
    native_result_file: Path | None,
    native_result_stdin: bool,
    native_status_only: bool,
    worker_status: str,
    actual_model: str,
    isolation_evidence: str | None,
) -> None:
    """接收宿主原生 Worker 事实并原子写入当前 Action 的共享 outcomes。"""

    import click

    from auto_engineering.host.execution_assembler import (
        HostEvidenceValidationError,
        HostExecutionAssembler,
    )
    from auto_engineering.loop.event_store import SQLiteEventStore

    events = SQLiteEventStore(_dev_loop_paths.ensure_event_db_path(root))
    try:
        thread_id = _required_unfinished_thread(events)
        if thread_id is None:
            raise click.ClickException("PROJECT_THREAD_NOT_ACTIVE")
        try:
            action = _load_active_action(thread_id, events)
        except ValueError as exc:
            if str(exc) != "STATE_SOURCE_CONFLICT":
                raise
            click.echo(json.dumps(_state_source_conflict_action(thread_id), ensure_ascii=False))
            return
        if action is None:
            raise click.ClickException("ACTIVE_ACTION_MISSING")
        mapped_action = _map_bound_action_for_host(action, root, include_failure_journal=False)
        assembler = HostExecutionAssembler(root)
        bound_native_result_file = (
            _root_bound_path(native_result_file, root) if native_result_file is not None else None
        )
        try:
            if native_result_stdin and bound_native_result_file is not None:
                # stdin 是宿主原生工具返回 envelope 的传输通道；不把它作为
                # shell 参数解析，也不在这里重编码，避免真实回包丢失或漂移。
                raw_envelope = b"" if sys.stdin.isatty() else sys.stdin.buffer.read()
                if raw_envelope.strip():
                    assembler.stage_native_result(
                        action=mapped_action,
                        worker_id=worker_id,
                        native_result_file=bound_native_result_file,
                        raw_envelope=raw_envelope,
                    )
            outcome = assembler.record_worker_outcome(
                action=mapped_action,
                worker_id=worker_id,
                native_worker_handle=native_worker_handle,
                native_result_file=bound_native_result_file,
                native_status_only=native_status_only,
                status=worker_status,
                actual_model=actual_model,
                isolation_evidence=isolation_evidence,
            )
        except HostEvidenceValidationError as exc:
            invalid_business_artifact = any(
                violation.startswith(
                    (
                        "WORKER_BUSINESS_ARTIFACT_INVALID:",
                        "WORKER_NATIVE_RESULT_INVALID:",
                        "WORKER_NATIVE_RESULT_HOST_FIELDS:",
                        "WORKER_NATIVE_RESULT_CONFLICT:",
                    )
                )
                for violation in exc.violations
            )
            if invalid_business_artifact:
                try:
                    failure = assembler.record_host_protocol_failure(
                        action=mapped_action,
                        worker_id=worker_id,
                        native_worker_handle=native_worker_handle,
                        actual_model=actual_model,
                        isolation_evidence=isolation_evidence,
                        detail=" | ".join(exc.violations),
                        native_output_available=(
                            bound_native_result_file is not None and bound_native_result_file.is_file()
                        ),
                    )
                except HostEvidenceValidationError as record_error:
                    # 只有业务私有文件非法可以转换为失败事实；代际、路径、
                    # 原生句柄和共享 outcomes 冲突仍然必须停在宿主边界。
                    click.echo(
                        json.dumps(
                            {
                                "status": "error",
                                "error_code": "HOST_EVIDENCE_INVALID",
                                "message": "无法安全记录 Worker 失败事实，已停止且未写入共享结果。",
                                "worker_id": worker_id,
                                "stop_reason": "protocol_failure_record_rejected",
                                "violations": list(record_error.violations),
                            },
                            ensure_ascii=False,
                        )
                    )
                    raise click.exceptions.Exit(1) from record_error
                else:
                    click.echo(
                        json.dumps(
                            {
                                "status": "worker_outcome_recorded",
                                "worker_id": worker_id,
                                "outcome": failure,
                                "failure_code": "HOST_PROTOCOL_FAILURE",
                            },
                            ensure_ascii=False,
                        )
                    )
                    return
            missing_native_handle = any(
                violation.startswith("NATIVE_WORKER_HANDLE_MISSING:") for violation in exc.violations
            )
            click.echo(
                json.dumps(
                    {
                        "status": "error",
                        "error_code": (
                            "HOST_WORKER_ATTESTATION_MISSING" if missing_native_handle else "HOST_EVIDENCE_INVALID"
                        ),
                        "message": (
                            "缺少原生 Worker 句柄，已停止；未写入共享 outcomes。"
                            if missing_native_handle
                            else "宿主 Worker 事实未通过校验，已停止；未写入共享 outcomes。"
                        ),
                        "worker_id": worker_id,
                        "stop_reason": (
                            "native_worker_handle_missing" if missing_native_handle else "host_evidence_invalid"
                        ),
                        "violations": list(exc.violations),
                    },
                    ensure_ascii=False,
                )
            )
            raise click.exceptions.Exit(1) from exc
        click.echo(
            json.dumps(
                {
                    "status": "worker_outcome_recorded",
                    "worker_id": worker_id,
                    "outcome": outcome,
                },
                ensure_ascii=False,
            )
        )
    finally:
        events.close()


def run_record_worker_observation(
    *,
    root: Path,
    worker_id: str,
    native_status: str,
    wait_attempt: int,
    owner_known: bool,
    native_worker_handle: str | None,
    observed_at: str | None,
) -> None:
    """原子记录当前 Action 的宿主等待/所有权观察事实。

    这是 Host Runtime 诊断面写入，不是 Result、Event 或重试请求；只有后续
    原生宿主事实满足既有 outcome 合同，宿主才可以进入 Finalizer 链。
    """

    from datetime import UTC, datetime

    import click

    from auto_engineering.host.worker_observation import (
        WorkerObservationContract,
        WorkerObservationContractError,
        WorkerObservationRecord,
    )
    from auto_engineering.host.worker_observation_store import WorkerObservationStore
    from auto_engineering.loop.event_store import SQLiteEventStore

    events = SQLiteEventStore(_dev_loop_paths.ensure_event_db_path(root))
    try:
        thread_id = _required_unfinished_thread(events)
        if thread_id is None:
            raise click.ClickException("PROJECT_THREAD_NOT_ACTIVE")
        try:
            action = _load_active_action(thread_id, events)
        except ValueError as exc:
            if str(exc) != "STATE_SOURCE_CONFLICT":
                raise
            click.echo(json.dumps(_state_source_conflict_action(thread_id), ensure_ascii=False))
            return
        if action is None:
            raise click.ClickException("ACTIVE_ACTION_MISSING")
        mapped_action = _map_bound_action_for_host(action, root, include_failure_journal=False)
        host_execution = mapped_action.get("host_execution")
        if not isinstance(host_execution, Mapping):
            raise click.ClickException("WORKER_OBSERVATION_ACTION_NOT_SPAWN")
        try:
            WorkerObservationContract.from_dict(host_execution["worker_observation"])
        except (KeyError, WorkerObservationContractError) as exc:
            raise click.ClickException("WORKER_OBSERVATION_CONTRACT_INVALID") from exc
        workers = host_execution.get("workers")
        worker = (
            next(
                (item for item in workers if isinstance(item, Mapping) and item.get("worker_id") == worker_id),
                None,
            )
            if isinstance(workers, list)
            else None
        )
        if not isinstance(worker, Mapping):
            raise click.ClickException("WORKER_OBSERVATION_WORKER_NOT_FOUND")
        action_message_id = mapped_action.get("message_id")
        generation = worker.get("execution_generation")
        fencing_token = worker.get("fencing_token")
        if (
            not isinstance(action_message_id, str)
            or not isinstance(generation, int)
            or isinstance(generation, bool)
            or not isinstance(fencing_token, str)
        ):
            raise click.ClickException("WORKER_OBSERVATION_IDENTITY_INVALID")
        from auto_engineering.host.runtime_driver import HostRunLeaseStore

        lease = HostRunLeaseStore(root).load()
        if (
            lease is None
            or lease.disposition != "CONTINUE"
            or lease.action_message_id != action_message_id
            or lease.execution_generation != generation
        ):
            raise click.ClickException("WORKER_OBSERVATION_HOST_LEASE_MISMATCH")
        record = WorkerObservationRecord(
            schema_version="1.1",
            action_message_id=action_message_id,
            worker_id=worker_id,
            execution_generation=generation,
            fencing_token=fencing_token,
            observed_at=(observed_at if observed_at is not None else datetime.now(UTC).isoformat()),
            native_status=native_status,
            wait_attempt=wait_attempt,
            owner_known=owner_known,
            native_worker_handle=native_worker_handle,
            host_fencing_token=lease.fencing_token,
        )
        path = WorkerObservationStore(root).save(record)
        click.echo(
            json.dumps(
                {
                    "status": "worker_observation_recorded",
                    "action_message_id": action_message_id,
                    "worker_id": worker_id,
                    "native_status": native_status,
                    "wait_attempt": wait_attempt,
                    "owner_known": owner_known,
                    "observation_path": str(path.relative_to(root.resolve())),
                },
                ensure_ascii=False,
            )
        )
    finally:
        events.close()


def _host_mapping_error_action(
    action: Mapping[str, Any],
    error: ValueError,
) -> dict[str, Any]:
    """把非法宿主映射转换为稳定错误 Action。"""
    return _host_mapping_error_action_impl(
        action,
        error,
        expected_format=_state_reconciliation_expected_format(),
        result_contract=_state_reconciliation_result_contract(),
    )


def run_tick_status(root: Path, verbose: bool = False) -> None:
    """ae dev-loop --status: restore → 输出当前 tick 状态摘要 JSON."""
    import json

    import click

    from auto_engineering.loop.design_decision_ledger import DesignDecisionError
    from auto_engineering.loop.event_store import SQLiteEventStore
    from auto_engineering.loop.tick_orchestrator import (
        TickOrchestrator,
    )

    events = SQLiteEventStore(_dev_loop_paths.ensure_event_db_path(root))
    try:
        from auto_engineering.host.runtime_driver import HostRunLeaseStore

        lease = HostRunLeaseStore(root).load()
        try:
            active_thread = _active_thread(events)
        except ValueError as exc:
            click.echo(
                json.dumps(
                    {
                        "error_code": "PROJECT_THREAD_AMBIGUOUS",
                        "message": str(exc),
                        "recovery_required": True,
                    },
                    ensure_ascii=False,
                )
            )
            return
        if lease is not None and lease.disposition == "CONTINUE" and active_thread != lease.thread_id:
            click.echo(
                json.dumps(
                    {
                        "error_code": "HOST_RUN_LEASE_THREAD_MISMATCH",
                        "message": "宿主租约与 EventStore 唯一活动 thread 不一致，已停止继续执行。",
                        "recovery_required": True,
                    },
                    ensure_ascii=False,
                )
            )
            return
        from auto_engineering.cli.reinitialization_recovery import (
            find_pending_reinitialization_for_status,
        )

        try:
            pending = find_pending_reinitialization_for_status(events, active_thread)
        except ValueError as exc:
            raise click.ClickException(str(exc)) from exc
        if pending is not None:
            source_id, source_state, outcome = pending
            summary = TickOrchestrator.status_summary_from_state(source_state)
            summary["current_stage"] = "state_reconciliation"
            summary["expected_stage"] = "state_reconciliation"
            summary["recovery_required"] = True
            if outcome.new_thread_id is None:
                summary["error_code"] = "STATE_REINITIALIZATION_TARGET_UNRECOVERABLE"
            else:
                summary["next_operation"] = _resume_operation(source_id)
            click.echo(json.dumps(summary, ensure_ascii=False))
            return
        terminal_status_only = active_thread is None
        if terminal_status_only:
            # 最近终态 thread 仅用于只读 status；不得把它当作可继续 Action。
            active_thread = events.latest_thread()
        if active_thread is None:
            raise click.ClickException(
                "EVENT_THREAD_NOT_FOUND: 没有可查看的 EventStore 活动 thread；请通过 --init 创建新的运行线程"
            )
        if terminal_status_only:
            state = events.load_projection(active_thread)
            if state is None:
                raise click.ClickException("STATE_PROJECTION_NOT_FOUND: 终态 thread 缺少只读状态投影")
            summary = TickOrchestrator.status_summary_from_state(state)
            summary["current_stage"] = "done"
            summary["expected_stage"] = "done"
            click.echo(json.dumps(summary, ensure_ascii=False))
            return
        try:
            orch = TickOrchestrator.restore_from_event_store(
                root,
                event_store=events,
                thread_id=active_thread,
            )
        except DesignDecisionError as exc:
            # 历史状态绑定的设计源可能已变更；status 仍必须可用，
            # 但不能伪造可继续运行的投影或消费旧 Action。
            persisted_action = _load_active_action(active_thread, events)
            if isinstance(persisted_action, Mapping):
                reconciliation_summary = _persisted_reconciliation_gate_status(
                    persisted_action,
                    events.load_projection(active_thread),
                    status_action=_status_action_summary(persisted_action),
                    next_operation=_status_resume_operation(
                        active_thread,
                        _status_action_summary(persisted_action),
                    ),
                )
                if reconciliation_summary is not None:
                    click.echo(json.dumps(reconciliation_summary, ensure_ascii=False))
                    return
            summary = {
                "thread_id": active_thread,
                "current_stage": "unknown",
                "expected_stage": "unknown",
                "tick": 0,
                "verdict": "",
                "total_majors": 0,
                "plan_refine_count": 0,
                "active_action_error": str(exc) or "DESIGN_LEDGER_INVALID",
                "recovery_required": True,
            }
            click.echo(json.dumps(summary, ensure_ascii=False))
            return
        except RuntimeError as exc:
            status_error = _runtime_restore_error_status(
                exc,
                active_thread,
                _load_active_action(active_thread, events),
                events.load_projection(active_thread),
            )
            if status_error is None:
                raise
            click.echo(json.dumps(status_error, ensure_ascii=False))
            return
        summary = orch.status_snapshot(verbose=verbose)
        loop_completed = any(event.event_type.value == "LoopCompleted" for event in events.load_stream(active_thread))
        if loop_completed:
            summary["current_stage"] = "done"
            summary["expected_stage"] = "done"
        elif active_thread is not None:
            # status 必须是纯读取；build_action() 可能提交新的 Action 事件，
            # 在查询阶段会制造 action_timestamp 投影冲突。只读取 EventStore
            # 只读取 EventStore 持久化的 Canonical Action；缺失时不读取其他快照。
            try:
                active_action = _load_active_action(active_thread, events)
            except ValueError as exc:
                if str(exc) != "STATE_SOURCE_CONFLICT":
                    raise
                summary["active_action_error"] = "STATE_SOURCE_CONFLICT"
                summary["recovery_required"] = True
                click.echo(json.dumps(summary, ensure_ascii=False))
                return
            if isinstance(active_action, Mapping):
                from auto_engineering.cli.host_worker_ownership import (
                    ExecutionOwnershipUncertainError,
                    execution_ownership_wait_action,
                )

                try:
                    mapped_active_action = _map_bound_action_for_host(
                        dict(active_action), root, include_failure_journal=False
                    )
                except ExecutionOwnershipUncertainError as exc:
                    # 显示安全等待视图，同时保留底层 Action 以区分只读投影。
                    mapped_active_action = execution_ownership_wait_action(active_action, exc)
                    summary["recovery_required"] = True
                    summary["canonical_active_action"] = _status_action_summary(active_action)
                except ValueError as exc:
                    # 旧在途 Action 不能进入当前严格 Host 合同，但 status
                    # 必须仍可用，以便用户看到稳定的迁移/恢复信号。
                    summary.pop("active_action", None)
                    summary["active_action_error"] = str(exc) or "ACTION_INVALID"
                    summary["recovery_required"] = True
                    click.echo(json.dumps(summary, ensure_ascii=False))
                    return
                active_status_action = _status_action_summary(mapped_active_action)
                summary["active_action"] = active_status_action
                from auto_engineering.cli.recovery_cutpoint import (
                    observe_recovery_cutpoint,
                )

                summary["recovery_cutpoint"] = observe_recovery_cutpoint(
                    root, mapped_active_action, events
                )
                resume_operation = _status_resume_operation(active_thread, active_status_action)
                if resume_operation is not None:
                    summary["next_operation"] = resume_operation
                runtime_identity = summary["active_action"].get("runtime_identity")
                if isinstance(runtime_identity, Mapping):
                    from auto_engineering.build_identity import current_build_identity

                    action_build_id = runtime_identity.get("engine_build_id")
                    current_build_id = current_build_identity()
                    summary["runtime_identity"] = {
                        "action_build_id": action_build_id,
                        "current_build_id": current_build_id,
                        "status": ("match" if action_build_id == current_build_id else "mismatch"),
                        "enforcement": "audit_only",
                    }
            else:
                summary["active_action_error"] = "ACTIVE_ACTION_UNAVAILABLE"
        click.echo(json.dumps(summary, ensure_ascii=False))
    finally:
        events.close()


def run_tick_resume(thread_id: str, root: Path) -> None:
    """ae dev-loop --resume <thread_id>: 从 EventStore 恢复当前 Action。"""
    from auto_engineering.cli.tick_resume import run_tick_resume_impl

    run_tick_resume_impl(
        thread_id, root,
        event_db_path=_dev_loop_paths.ensure_event_db_path(root),
        required_unfinished_thread=_required_unfinished_thread,
        build_injectables_fn=_build_injectables,
        prepare_action_for_host=_prepare_action_for_host,
        host_mapping_error_action=_host_mapping_error_action,
    )
