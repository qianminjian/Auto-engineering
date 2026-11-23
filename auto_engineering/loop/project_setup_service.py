"""Project Setup Action 的确定性事务服务。

Project Setup 是宿主可执行的 capability-only 边界，但不是另一套 Loop。此
服务只编排现有 TickOrchestrator 的状态、事件和 Action 委托；文件分类与
范围判断位于 ``project_setup_scope``，从而保持主状态机只保留一次推进语义。
"""

from __future__ import annotations

import tomllib
from collections.abc import Mapping
from copy import deepcopy
from typing import TYPE_CHECKING

from auto_engineering.config.constants import (
    PROJECT_SETUP_FAILURE_SUMMARY_MAX_LENGTH,
    PROJECT_SETUP_MAX_FAILURE_STREAK,
)
from auto_engineering.loop.events import LoopEventType
from auto_engineering.loop.project_setup_failure_state import update_setup_failure_code
from auto_engineering.loop.project_setup_scope import (
    project_setup_fingerprint,
    project_setup_scope_violations,
)
from auto_engineering.loop.project_setup_snapshot import project_setup_snapshot_files
from auto_engineering.project_profile.python_packaging import (
    python_packaging_gap_diagnostics,
    python_packaging_gaps,
)
from auto_engineering.project_profile.resolver import ResolutionStatus

if TYPE_CHECKING:
    from auto_engineering.loop.tick_orchestrator import TickOrchestrator


class ProjectSetupService:
    """拥有 Project Setup 策略、但不拥有第二张 Loop 状态机。"""

    def __init__(self, owner: TickOrchestrator) -> None:
        self.owner = owner

    def _python_packaging_diagnostics(self) -> tuple[str, ...]:
        """重新读取本地声明，只返回失败项名称，不回显配置内容。"""
        owner = self.owner
        pyproject = tomllib.loads(
            (owner.project_root / "pyproject.toml").read_text(encoding="utf-8")
        )
        contributions = (
            provider.inspect(owner.project_root)
            for provider in owner._project_profile_resolver.providers
        )
        python_contribution = next(
            (
                item for item in contributions
                if "python" in item.languages
            ),
            None,
        )
        if python_contribution is None:
            return ("无法确认 Python 源码目录；请检查项目布局和配置。",)
        targets: list[str] = []
        batches = owner._batch_state.batch_plan if owner._batch_state else ()
        for batch in batches:
            tasks = batch.get("tasks")
            if not isinstance(tasks, list):
                continue
            for task in tasks:
                if not isinstance(task, Mapping):
                    continue
                file_targets = task.get("file_targets")
                if isinstance(file_targets, list):
                    targets.extend(
                        value for value in file_targets if isinstance(value, str)
                    )
        return python_packaging_gap_diagnostics(
            owner.project_root,
            pyproject,
            python_contribution.source_roots,
            planned_file_targets=targets,
        )

    def prepare_developer(self) -> bool:
        """已接受计划将新增 Python 包时，在签发 Developer 前转入 Setup。"""
        owner = self.owner
        state = owner._state
        resolution = owner._project_profile_resolution
        profile = resolution.profile if resolution is not None else None
        batches = owner._batch_state.batch_plan if owner._batch_state else ()
        if (
            state is None
            or state.current_stage != "developer"
            or profile is None
            or "python" not in profile.languages
            or not batches
            or (
                isinstance(owner._active_action, Mapping)
                and owner._active_action.get("stage") == "developer"
            )
        ):
            return False
        targets: list[str] = []
        for batch in batches:
            raw_tasks = batch.get("tasks")
            if not isinstance(raw_tasks, list):
                continue
            for task in raw_tasks:
                if not isinstance(task, Mapping):
                    continue
                raw_targets = task.get("file_targets")
                if isinstance(raw_targets, list):
                    targets.extend(
                        target for target in raw_targets
                        if isinstance(target, str)
                    )
        pyproject = tomllib.loads(
            (owner.project_root / "pyproject.toml").read_text(encoding="utf-8")
        )
        missing = python_packaging_gaps(
            owner.project_root,
            pyproject,
            profile.source_roots,
            planned_file_targets=targets,
        )
        if not missing:
            return False
        state.project_setup_baseline_files = owner._project_setup_files()
        state.project_setup_baseline_hashes = owner._project_setup_file_hashes()
        state.missing_project_capabilities = list(missing)
        state.current_stage = "project_setup"
        state.expected_stage = "project_setup"
        owner._queue_domain_event(
            LoopEventType.PROJECT_STATE_UPDATED,
            {"changes": {
                "project_setup_baseline_files": list(state.project_setup_baseline_files),
                "project_setup_baseline_hashes": dict(
                    state.project_setup_baseline_hashes
                ),
                "missing_project_capabilities": list(missing),
            }},
        )
        owner._queue_domain_event(
            LoopEventType.PROJECT_SETUP_REQUIRED,
            {"missing_capabilities": list(missing)},
        )
        owner._queue_domain_event(
            LoopEventType.STAGE_ADVANCED,
            {"from": "developer", "to": "project_setup"},
        )
        return True

    def complete(self) -> dict:
        """重新探测并执行工程门禁；未满足能力时保持原 active Action。"""
        owner = self.owner
        state = owner._state
        if state is None:
            raise RuntimeError("PROJECT_SETUP_STATE_UNAVAILABLE")
        resolution = owner._project_profile_resolver.resolve(
            owner.project_root,
            design_doc_path=state.design_doc_path,
            require_test_command=True,
        )
        owner._project_profile_resolution = resolution
        if resolution.status is not ResolutionStatus.RESOLVED:
            missing = list(resolution.missing_capabilities)
            details = ", ".join(missing) or resolution.status.value
            diagnostic_details = (
                self._python_packaging_diagnostics()
                if "python_packaging" in missing
                else ()
            )
            diagnostic_feedback = (
                "；具体修复项：" + "；".join(diagnostic_details)
                if diagnostic_details
                else ""
            )
            self._record_verification_failure(
                "PROJECT_SETUP_UNVERIFIED",
                f"项目能力复查未通过；缺少能力：{details}{diagnostic_feedback}",
            )
            return self.retry(
                "PROJECT_SETUP_UNVERIFIED: 项目搭建结果未通过本地证据验证"
                + diagnostic_feedback,
                missing,
                allow_recovery=True,
            )
        scope_violations = project_setup_scope_violations(owner, resolution.profile)
        if scope_violations:
            return self.reject_scope(scope_violations)
        owner._apply_project_profile_resolution(resolution)
        profile = resolution.profile
        if profile is None:
            raise RuntimeError("RESOLVED ProjectProfile 缺少 profile")
        snapshot_files = project_setup_snapshot_files(owner, profile)
        try:
            gate_results, duration_ms = owner._tick_gate_runner.run(
                snapshot_files,
                stage="project_setup",
                tick=state.tick,
            )
            owner._t_gate_ms += duration_ms
        except ValueError as exc:
            self._record_verification_failure(
                "PROJECT_SETUP_GATE_FAILED",
                "项目搭建门禁无法执行；缺少能力：setup_gate:snapshot",
            )
            return self.retry(
                f"PROJECT_SETUP_GATE_FAILED: 项目搭建工程门禁无法执行: {exc}",
                ["setup_gate:snapshot"],
                allow_recovery=True,
            )
        state.gate_results = gate_results
        failed_gates = sorted(
            name for name, result in gate_results.items()
            if not result.get("not_applicable") and result.get("passed") is not True
        )
        if failed_gates:
            self._record_verification_failure(
                "PROJECT_SETUP_GATE_FAILED",
                "项目搭建门禁未通过：" + ", ".join(failed_gates),
            )
            return self.retry(
                "PROJECT_SETUP_GATE_FAILED: 项目搭建工程门禁失败: "
                + ", ".join(failed_gates),
                [f"setup_gate:{name}" for name in failed_gates],
                allow_recovery=True,
            )
        if state.project_setup_failure_streak:
            state.project_setup_failure_streak = 0
            update_setup_failure_code(owner, "")
            owner._queue_domain_event(
                LoopEventType.PROJECT_STATE_UPDATED,
                {"changes": {"project_setup_failure_streak": 0}},
            )
        owner._queue_domain_event(
            LoopEventType.PROJECT_SETUP_COMPLETED,
            {"profile_id": state.project_profile_id},
        )
        previous_stage = state.current_stage
        state.current_stage = (
            "developer" if owner._batch_state is not None
            else "gap_scan" if owner._design_doc else "architect"
        )
        state.expected_stage = state.current_stage
        owner._queue_domain_event(
            LoopEventType.STAGE_ADVANCED,
            {"from": previous_stage, "to": state.current_stage},
        )
        state.tick += 1
        owner._persist_state()
        return owner.build_action()

    def _record_verification_failure(
        self,
        failure_code: str,
        failure_summary: str,
    ) -> None:
        """将 Core 对 Setup 完成声明的复查结果写入唯一事件流。"""
        owner = self.owner
        update_setup_failure_code(owner, failure_code)
        owner._queue_domain_event(
            LoopEventType.PROJECT_SETUP_FAILED,
            {
                "failure_code": failure_code,
                "failure_summary": failure_summary[
                    :PROJECT_SETUP_FAILURE_SUMMARY_MAX_LENGTH
                ],
                "source": "core_validation",
            },
        )

    def record_failure(self, result: dict) -> dict:
        """接收宿主显式失败，确保失败发生在 Tick 边界而非宿主内循环。"""
        owner = self.owner
        state = owner._state
        if state is None:
            raise RuntimeError("PROJECT_SETUP_STATE_UNAVAILABLE")
        failure_code = str(result["failure_code"])
        failure_summary = str(result["failure_summary"]).strip()
        update_setup_failure_code(owner, failure_code)
        owner._queue_domain_event(
            LoopEventType.PROJECT_SETUP_FAILED,
            {
                "failure_code": failure_code,
                "failure_summary": failure_summary,
                "attempts_in_action": result["attempts_in_action"],
            },
        )
        return self.retry(
            "PROJECT_SETUP_REPORTED_FAILURE: "
            f"{failure_code}: {failure_summary}",
            list(state.missing_project_capabilities),
        )

    def retry(
        self,
        feedback: str,
        missing: list[str],
        *,
        allow_recovery: bool = False,
    ) -> dict:
        """把可修复 setup 失败转换为下一 Action，而不是终止 Product Driver。"""
        owner = self.owner
        state = owner._state
        if state is None:
            raise RuntimeError("PROJECT_SETUP_STATE_UNAVAILABLE")
        if (
            state.project_setup_failure_streak >= PROJECT_SETUP_MAX_FAILURE_STREAK
            and isinstance(owner._active_action, Mapping)
            and owner._active_action.get("action") == "resource_wait"
        ):
            if allow_recovery and self._project_changed_since_wait():
                fingerprint = project_setup_fingerprint(owner)
                state.missing_project_capabilities = missing
                state.project_setup_failure_fingerprint = fingerprint
                owner._queue_domain_event(
                    LoopEventType.PROJECT_STATE_UPDATED,
                    {"changes": {
                        "missing_project_capabilities": missing,
                        "project_setup_failure_fingerprint": fingerprint,
                    }},
                )
                state.tick += 1
                owner._persist_state()
                return owner.build_action(
                    feedback=feedback,
                    project_setup_recovery=True,
                )
            return deepcopy(dict(owner._active_action))
        failure_streak = state.project_setup_failure_streak + 1
        state.project_setup_failure_streak = failure_streak
        state.missing_project_capabilities = missing
        changes = {
            "missing_project_capabilities": missing,
            "project_setup_failure_streak": failure_streak,
        }
        if failure_streak >= PROJECT_SETUP_MAX_FAILURE_STREAK:
            fingerprint = project_setup_fingerprint(owner)
            state.project_setup_failure_fingerprint = fingerprint
            changes["project_setup_failure_fingerprint"] = fingerprint
        owner._queue_domain_event(
            LoopEventType.PROJECT_STATE_UPDATED,
            {"changes": changes},
        )
        state.tick += 1
        owner._persist_state()
        return owner.build_action(feedback=feedback)

    def _project_changed_since_wait(self) -> bool:
        """只有 Setup 输入发生变化，才能从 resource_wait 恢复。"""
        owner = self.owner
        state = owner._state
        if state is None:
            raise RuntimeError("PROJECT_SETUP_STATE_UNAVAILABLE")
        return project_setup_fingerprint(owner) != state.project_setup_failure_fingerprint

    def reject_scope(self, violations: dict[str, list[str]]) -> dict:
        """拒绝 setup 阶段越过 capability-only 边界的文件写入。"""
        rendered = "; ".join(
            f"{kind}={', '.join(paths)}"
            for kind, paths in violations.items()
            if paths
        )
        summary = (
            "Setup 阶段只能建立工程能力；检测到基线外或已变更的业务文件: "
            f"{rendered}"
        )[:PROJECT_SETUP_FAILURE_SUMMARY_MAX_LENGTH]
        owner = self.owner
        state = owner._state
        if state is None:
            raise RuntimeError("PROJECT_SETUP_STATE_UNAVAILABLE")
        update_setup_failure_code(owner, "PROJECT_SETUP_SCOPE_VIOLATION")
        owner._queue_domain_event(
            LoopEventType.PROJECT_SETUP_FAILED,
            {
                "failure_code": "PROJECT_SETUP_SCOPE_VIOLATION",
                "failure_summary": summary,
                "source": "core_validation",
                "violations": violations,
            },
        )
        remediation = (
            "；不得通过实现业务代码来满足该列表。恢复被修改或删除的基线文件，"
            "并移除本次 Setup 新增的越界文件；完成后重新提交 setup 结果。"
        )
        waiting_for_recovery = (
            isinstance(owner._active_action, Mapping)
            and owner._active_action.get("action") == "resource_wait"
        )
        return self.retry(
            "PROJECT_SETUP_SCOPE_VIOLATION: " + summary + remediation,
            [] if waiting_for_recovery else list(state.missing_project_capabilities),
            allow_recovery=waiting_for_recovery,
        )


__all__ = ["ProjectSetupService"]
