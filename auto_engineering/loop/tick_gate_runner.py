"""TickGateRunner — gate execution delegate extracted from TickOrchestrator (P0-1).

Handles gate selection, parallel execution, result parsing, snapshot_sha
computation, metrics recording, tracing spans, and audit logging.
"""

from __future__ import annotations

import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from auto_engineering.gates.profile import ProfileCommandGate
from auto_engineering.project_profile.models import ProjectProfile
from auto_engineering.utils.project_files import iter_project_files


class TickGateRunner:
    """Gate execution subsystem — runs all gates and returns structured results.

    Separated from TickOrchestrator so the orchestrator only handles
    coordination (when to run gates), not execution mechanics (how to
    run, parse, measure, trace, and audit gates).
    """

    def __init__(
        self,
        project_root: Path,
        *,
        project_profile: ProjectProfile | None = None,
        gate_runner: Any = None,  # GateRunner Callable | None (T135c)
        tracer: Any = None,  # _TracerLike | None (T135c: avoid circular import)
        audit_logger: Any = None,  # AuditLogger | None (T135c)
    ) -> None:
        self._project_root = project_root
        self._injected_runner = gate_runner
        self._tracer = tracer
        self._audit_logger = audit_logger
        self._gates = self._load_gates(project_profile)

    # ── Gate selection ──

    @staticmethod
    def _load_gates(project_profile: ProjectProfile | None) -> list:
        from auto_engineering.gates.registry import build_gates_from_profile
        if project_profile is not None:
            return build_gates_from_profile(project_profile)
        return [
            ProfileCommandGate(name, None)
            for name in ("lint", "type_check", "test", "build")
        ]

    def reload(self, project_profile: ProjectProfile | None = None) -> None:
        """Reload gate list from the normalized ProjectProfile."""
        self._gates = self._load_gates(project_profile)

    # ── Execution ──

    def run(
        self,
        files_changed: list[str],
        *,
        stage: str = "",
        tick: int = 0,
        contracts: dict[str, Any] | None = None,
    ) -> tuple[dict[str, Any], float]:
        """Run all gates. Returns (gate_results_dict, duration_ms)."""
        if not files_changed and any(
            path.is_file()
            for path in iter_project_files(
                self._project_root,
                skip_dirs={".git", ".ae-state", "_scratch"},
            )
        ):
            raise ValueError("GATE_SNAPSHOT_EMPTY: 非空项目的验证文件快照为空")
        from auto_engineering.loop.guardrails.stateful import aggregate_files_sha
        snapshot_sha = aggregate_files_sha(files_changed, self._project_root)
        gate_names = tuple(g.name for g in self._gates)
        not_applicable_names = tuple(
            gate.name
            for gate in self._gates
            if stage in {"project_setup", "developer"}
            and isinstance(gate, ProfileCommandGate)
            and gate.name in {"lint", "type_check", "build"}
            and gate.command is None
        )
        not_applicable_set = set(not_applicable_names)
        executable_gates = [
            gate for gate in self._gates if gate.name not in not_applicable_set
        ]
        executable_names = tuple(gate.name for gate in executable_gates)

        gate_span = None
        if self._tracer is not None:
            gate_span = self._tracer.start_span(
                "gates.run", attributes={"gate_names": list(gate_names)})

        t_g = time.perf_counter()
        if self._injected_runner:
            raw = self._injected_runner(executable_names, self._project_root)
        else:
            from auto_engineering.gates.contract import ContractGate
            for gate in executable_gates:
                if isinstance(gate, ContractGate):
                    gate.contracts = contracts
            from auto_engineering.gates.runner import run_gate_instances
            raw = run_gate_instances(
                executable_gates,
                self._project_root,
                files_changed=files_changed,
            )
        per_gate = dict(raw.get("gate_summary", raw))
        for name in not_applicable_names:
            per_gate[name] = {
                "passed": None,
                "message": "项目未声明此可选质量命令，因此不适用",
                "status": "not_applicable",
                "not_applicable": True,
            }
        duration_ms = (time.perf_counter() - t_g) * 1000

        after_snapshot_sha = aggregate_files_sha(files_changed, self._project_root)
        if after_snapshot_sha != snapshot_sha:
            raise ValueError("GATE_SNAPSHOT_CHANGED: 验证期间文件内容发生变化")
        ran_at = datetime.now(UTC).isoformat()

        gate_results: dict[str, Any] = {
            name: {
                "passed": (
                    v.get("passed") if isinstance(v, dict)
                    else getattr(v, "passed", None)
                ),
                "message": (
                    v.get("message", "") if isinstance(v, dict)
                    else getattr(v, "message", "") or ""
                ),
                "status": (
                    v.get("status", "") if isinstance(v, dict)
                    else ""
                ),
                "not_applicable": (
                    bool(v.get("not_applicable", False)) if isinstance(v, dict)
                    else bool(getattr(v, "not_applicable", False))
                ),
                "advisory": (
                    bool(v.get("advisory", False)) if isinstance(v, dict)
                    else bool(getattr(v, "advisory", False))
                ),
                "files_snapshot_sha": snapshot_sha,
                "selected_files": sorted(files_changed),
                "ran_at": ran_at,
            }
            for name, v in per_gate.items()
        }

        # T75: close gate tracing span + T76: audit log gate results
        if gate_span is not None:
            passed = all(
                v.get("not_applicable") or v.get("passed")
                for v in gate_results.values()
            )
            gate_span.set_attribute("all_passed", passed)
            gate_span.set_attribute("gate_count", len(gate_results))
            gate_span.end()

        if self._audit_logger is not None:
            self._audit_logger.log_event(
                event="gate_run",
                stage=stage,
                tick=tick,
                gate_results={
                    name: {"passed": v["passed"], "message": v["message"][:200]}
                    for name, v in gate_results.items()
                },
            )

        return gate_results, duration_ms
