"""运行关键 Loop 恢复场景并按场景数检查纵向覆盖率。"""

from __future__ import annotations

import ast
import inspect
import math
import re
import sys
import textwrap
import tomllib
from dataclasses import dataclass
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
CATALOG = ROOT / "tests/e2e/critical_scenarios.toml"
LEVELS = {"L1": 1, "L2": 2, "L3": 3, "L4": 4}
SCENARIO_ID = re.compile(r"R\d{2}")
EVIDENCE_ID = re.compile(r"[a-z][a-z0-9_]*")
MINIMUM_COVERAGE = 0.80


@dataclass(frozen=True)
class Scenario:
    scenario_id: str
    priority: str
    minimum_level: str
    description: str
    required_evidence: tuple[tuple[str, str], ...]
    test_nodeids: tuple[str, ...]
    design_dimensions: tuple[str, ...] = ()


@dataclass(frozen=True)
class CoverageReport:
    covered_ids: tuple[str, ...]
    uncovered_ids: tuple[str, ...]
    uncovered_p0: tuple[str, ...]
    total_count: int
    minimum_count: int

    @property
    def covered_count(self) -> int:
        return len(self.covered_ids)

    @property
    def percentage(self) -> float:
        return self.covered_count * 100 / self.total_count if self.total_count else 0.0

    @property
    def passed(self) -> bool:
        return bool(self.total_count) and not self.uncovered_p0 and (
            self.covered_count >= self.minimum_count
        )


def load_scenarios(path: Path = CATALOG) -> tuple[Scenario, ...]:
    document = tomllib.loads(path.read_text(encoding="utf-8"))
    records = document.get("scenario")
    if not isinstance(records, list) or not records:
        raise ValueError("scenario catalog must contain at least one scenario")

    scenarios: list[Scenario] = []
    seen_ids: set[str] = set()
    seen_nodeids: set[str] = set()
    for record in records:
        if not isinstance(record, dict):
            raise ValueError("scenario record must be a table")
        scenario_id = record.get("id")
        priority = record.get("priority")
        minimum_level = record.get("minimum_level")
        description = record.get("description")
        required_evidence = record.get("required_evidence")
        nodeids = record.get("test_nodeids")
        design_dimensions = record.get("design_dimensions")
        if not isinstance(scenario_id, str) or not SCENARIO_ID.fullmatch(scenario_id):
            raise ValueError(f"invalid scenario id: {scenario_id!r}")
        if scenario_id in seen_ids:
            raise ValueError(f"duplicate scenario id: {scenario_id}")
        if priority not in {"P0", "P1"}:
            raise ValueError(f"invalid priority for {scenario_id}: {priority!r}")
        if minimum_level not in LEVELS:
            raise ValueError(f"invalid minimum level for {scenario_id}: {minimum_level!r}")
        if not isinstance(description, str) or not description.strip():
            raise ValueError(f"description is required for {scenario_id}")
        if not isinstance(required_evidence, dict) or not required_evidence or any(
            not isinstance(key, str)
            or not EVIDENCE_ID.fullmatch(key)
            or not isinstance(claim, str)
            or not claim.strip()
            for key, claim in required_evidence.items()
        ):
            raise ValueError(
                f"required_evidence must map evidence ids to claims for {scenario_id}"
            )
        if not isinstance(nodeids, list) or not nodeids or any(
            not isinstance(item, str) for item in nodeids
        ):
            raise ValueError(f"test_nodeids must be a non-empty string list for {scenario_id}")
        if len(nodeids) != len(set(nodeids)):
            raise ValueError(f"duplicate test nodeid for {scenario_id}")
        if seen_nodeids.intersection(nodeids):
            raise ValueError("a test nodeid cannot represent multiple scenarios")
        if any("::" not in item or not item.startswith("tests/") for item in nodeids):
            raise ValueError(f"invalid test nodeid for {scenario_id}")
        if not isinstance(design_dimensions, list) or any(
            not isinstance(item, str) or not item.strip()
            for item in design_dimensions
        ):
            raise ValueError(
                f"design_dimensions must be a string list for {scenario_id}"
            )
        if len(design_dimensions) != len(set(design_dimensions)):
            raise ValueError(f"duplicate design dimension for {scenario_id}")
        seen_ids.add(scenario_id)
        seen_nodeids.update(nodeids)
        scenarios.append(
            Scenario(
                scenario_id,
                priority,
                minimum_level,
                description,
                tuple(required_evidence.items()),
                tuple(nodeids),
                tuple(design_dimensions),
            )
        )
    return tuple(scenarios)


def load_pending_design_dimensions(path: Path = CATALOG) -> tuple[str, ...]:
    document = tomllib.loads(path.read_text(encoding="utf-8"))
    coverage = document.get("design_coverage")
    if not isinstance(coverage, dict):
        raise ValueError("design_coverage table is required")
    pending = coverage.get("pending_dimensions")
    if not isinstance(pending, list) or any(
        not isinstance(item, str) or not item.strip() for item in pending
    ):
        raise ValueError("pending_dimensions must be a string list")
    if len(pending) != len(set(pending)):
        raise ValueError("duplicate pending design dimension")
    covered = {
        dimension
        for scenario in load_scenarios(path)
        for dimension in scenario.design_dimensions
    }
    overlap = covered.intersection(pending)
    if overlap:
        raise ValueError(
            "design dimensions cannot be both covered and pending: "
            + ", ".join(sorted(overlap))
        )
    return tuple(pending)


def evaluate_coverage(
    scenarios: tuple[Scenario, ...],
    passed_nodeids: set[str],
    evidence_by_nodeid: dict[str, set[str]] | None = None,
) -> CoverageReport:
    evidence_by_nodeid = evidence_by_nodeid or {}
    covered = tuple(
        scenario.scenario_id
        for scenario in scenarios
        if scenario.test_nodeids
        and all(nodeid in passed_nodeids for nodeid in scenario.test_nodeids)
        and {
            evidence_id for evidence_id, _claim in scenario.required_evidence
        }.issubset(
            set().union(
                *(evidence_by_nodeid.get(nodeid, set()) for nodeid in scenario.test_nodeids)
            )
        )
    )
    covered_set = set(covered)
    uncovered = tuple(item.scenario_id for item in scenarios if item.scenario_id not in covered_set)
    uncovered_p0 = tuple(
        item.scenario_id
        for item in scenarios
        if item.priority == "P0" and item.scenario_id not in covered_set
    )
    total = len(scenarios)
    return CoverageReport(
        covered,
        uncovered,
        uncovered_p0,
        total,
        math.ceil(total * MINIMUM_COVERAGE),
    )


class _ScenarioEvidence:
    """记录场景测试运行时通过的、且已在目录声明的证据断言。"""

    def __init__(
        self,
        nodeid: str,
        declared: set[str],
        observed_by_nodeid: dict[str, set[str]],
    ) -> None:
        self.nodeid = nodeid
        self.declared = declared
        self.observed_by_nodeid = observed_by_nodeid

    def assert_true(self, evidence_id: str, condition: bool) -> None:
        if evidence_id not in self.declared:
            raise AssertionError(f"证据 ID 未声明：{evidence_id}")
        if condition is not True:
            raise AssertionError(f"证据断言未通过：{evidence_id}")
        self.observed_by_nodeid.setdefault(self.nodeid, set()).add(evidence_id)


def _source_uses_public_cli(
    source: str, module_namespace: dict[str, object] | None = None
) -> bool:
    """识别测试是否经 Click CLI 或独立 CLI 子进程进入产品入口。"""

    try:
        tree = ast.parse(textwrap.dedent(source))
    except SyntaxError:
        return False
    click_runner_names = _imported_symbols(tree, "click.testing", "CliRunner")
    cli_main_names = _imported_symbols(tree, "auto_engineering.cli", "main")
    if module_namespace is not None:
        click_runner_names.update(
            _module_bound_names(module_namespace, "click.testing", "CliRunner")
        )
        cli_main_names.update(
            _module_bound_names(module_namespace, "auto_engineering.cli", "main")
        )
    click_runner_variables = {
        target.id
        for node in ast.walk(tree)
        if isinstance(node, (ast.Assign, ast.AnnAssign))
        and node.value is not None
        and _is_click_runner_constructor(node.value, click_runner_names)
        for target in (
            node.targets if isinstance(node, ast.Assign) else [node.target]
        )
        if isinstance(target, ast.Name)
    }
    wrapped_subprocess_helpers: set[str] = set()
    function_definitions: dict[str, list[ast.FunctionDef | ast.AsyncFunctionDef]] = {}
    for definition in ast.walk(tree):
        if not isinstance(definition, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        function_definitions.setdefault(definition.name, []).append(definition)
        for call in _function_scope_nodes(definition):
            if not _is_subprocess_run(call):
                continue
            command = _cli_subprocess_command(call)
            if command is not None and _forwards_first_argument(command, definition):
                wrapped_subprocess_helpers.add(definition.name)

    pending = [
        definition
        for definitions in function_definitions.values()
        for definition in definitions
        if definition.name.startswith("test_")
    ]
    if not pending:
        pending = [
            node
            for node in tree.body
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
        ]
    visited: set[int] = set()
    while pending:
        definition = pending.pop()
        if id(definition) in visited:
            continue
        visited.add(id(definition))
        for node in _function_scope_nodes(definition):
            if not isinstance(node, ast.Call):
                continue
            if (
                isinstance(node.func, ast.Attribute)
                and node.func.attr == "invoke"
                and len(node.args) >= 2
                and isinstance(node.args[0], ast.Name)
                and node.args[0].id in cli_main_names
                and (
                    (
                        isinstance(node.func.value, ast.Name)
                        and node.func.value.id in click_runner_variables
                    )
                    or _is_click_runner_constructor(
                        node.func.value, click_runner_names
                    )
                )
                and isinstance(node.args[1], (ast.List, ast.Tuple))
                and node.args[1].elts
                and _string_value(node.args[1].elts[0]) == "dev-loop"
            ):
                return True
            if _is_subprocess_run(node):
                command = _cli_subprocess_command(node)
                if command is not None and _string_value(command) == "dev-loop":
                    return True
            if isinstance(node.func, ast.Name):
                if (
                    node.func.id in wrapped_subprocess_helpers
                    and node.args
                    and _string_value(node.args[0]) == "dev-loop"
                ):
                    return True
                pending.extend(function_definitions.get(node.func.id, ()))
    return False


def _function_scope_nodes(
    function: ast.FunctionDef | ast.AsyncFunctionDef,
) -> list[ast.AST]:
    """Yield nodes executed in one function body, excluding nested definitions."""

    nodes: list[ast.AST] = []
    pending: list[ast.AST] = list(function.body)
    while pending:
        node = pending.pop()
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Lambda)):
            continue
        nodes.append(node)
        pending.extend(ast.iter_child_nodes(node))
    return nodes


def _imported_symbols(tree: ast.Module, module: str, symbol: str) -> set[str]:
    return {
        alias.asname or alias.name
        for node in ast.walk(tree)
        if isinstance(node, ast.ImportFrom) and node.module == module
        for alias in node.names
        if alias.name == symbol
    }


def _module_bound_names(
    namespace: dict[str, object], module_name: str, symbol: str
) -> set[str]:
    module = sys.modules.get(module_name)
    expected = getattr(module, symbol, None) if module is not None else None
    if expected is None:
        return set()
    return {name for name, value in namespace.items() if value is expected}


def _is_click_runner_constructor(node: ast.AST, imported_names: set[str]) -> bool:
    return (
        isinstance(node, ast.Call)
        and isinstance(node.func, ast.Name)
        and node.func.id in imported_names
    )


def _string_value(node: ast.AST) -> str | None:
    return node.value if isinstance(node, ast.Constant) and isinstance(node.value, str) else None


def _is_subprocess_run(node: ast.AST) -> bool:
    return (
        isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr == "run"
        and isinstance(node.func.value, ast.Name)
        and node.func.value.id == "subprocess"
        and bool(node.args)
        and isinstance(node.args[0], (ast.List, ast.Tuple))
    )


def _cli_subprocess_command(node: ast.AST) -> ast.AST | None:
    """Return the subcommand expression only for a recognized product CLI argv."""
    if (
        not isinstance(node, ast.Call)
        or not node.args
        or not isinstance(node.args[0], (ast.List, ast.Tuple))
    ):
        return None
    argv = node.args[0].elts
    if len(argv) < 2:
        return None

    if _is_ae_runner_expression(argv[0]):
        return argv[1]

    if ast.unparse(argv[0]) != "sys.executable" or len(argv) < 4:
        return None
    if _string_value(argv[1]) == "-m" and _string_value(argv[2]) == "auto_engineering.cli":
        return argv[3]
    if _string_value(argv[1]) != "-c":
        return None
    code = _string_value(argv[2])
    if code is None:
        return None
    try:
        code_tree = ast.parse(code)
    except SyntaxError:
        return None
    imports_main = any(
        isinstance(statement, ast.ImportFrom)
        and statement.module == "auto_engineering.cli"
        and any(alias.name == "main" for alias in statement.names)
        for statement in code_tree.body
    )
    calls_main = any(
        isinstance(child, ast.Call)
        and isinstance(child.func, ast.Name)
        and child.func.id == "main"
        for child in ast.walk(code_tree)
    )
    return argv[3] if imports_main and calls_main else None


def _is_ae_runner_expression(node: ast.AST) -> bool:
    return any(
        isinstance(child, ast.Constant)
        and isinstance(child.value, str)
        and Path(child.value).name == "ae-run"
        for child in ast.walk(node)
    )


def _forwards_first_argument(
    command: ast.AST, definition: ast.FunctionDef | ast.AsyncFunctionDef
) -> bool:
    positional = (*definition.args.posonlyargs, *definition.args.args)
    if (
        isinstance(command, ast.Name)
        and positional
        and command.id == positional[0].arg
    ):
        return True
    return (
        isinstance(command, ast.Starred)
        and isinstance(command.value, ast.Name)
        and definition.args.vararg is not None
        and command.value.id == definition.args.vararg.arg
    )


class _CoveragePlugin:
    def __init__(
        self,
        scenarios: tuple[Scenario, ...],
        pending_dimensions: tuple[str, ...] = (),
    ) -> None:
        self.scenarios = scenarios
        self.pending_dimensions = pending_dimensions
        self.nodeid_scenario = {
            nodeid: scenario
            for scenario in scenarios
            for nodeid in scenario.test_nodeids
        }
        self.passed_nodeids: set[str] = set()
        self.failed_nodeids: set[str] = set()
        self.declared_evidence_by_nodeid: dict[str, set[str]] = {}
        self.runtime_evidence_by_nodeid: dict[str, set[str]] = {}
        self.configuration_errors: list[str] = []
        self.scenario_levels: dict[str, list[str]] = {
            scenario.scenario_id: [] for scenario in scenarios
        }
        self.scenario_public_levels: dict[str, list[str]] = {
            scenario.scenario_id: [] for scenario in scenarios
        }
    def pytest_collection_modifyitems(self, items: list[pytest.Item]) -> None:
        collected = {item.nodeid: item for item in items}
        for nodeid, scenario in self.nodeid_scenario.items():
            item = collected.get(nodeid)
            if item is None:
                self.configuration_errors.append(f"catalog test was not collected: {nodeid}")
                continue
            markers = list(item.iter_markers(name="loop_scenario"))
            if len(markers) != 1:
                self.configuration_errors.append(f"expected one loop_scenario marker: {nodeid}")
                continue
            marker = markers[0]
            if marker.kwargs.get("id") != scenario.scenario_id:
                self.configuration_errors.append(f"scenario id mismatch: {nodeid}")
            level = marker.kwargs.get("level")
            if level not in LEVELS:
                self.configuration_errors.append(f"scenario level invalid: {nodeid}")
                continue
            self.scenario_levels[scenario.scenario_id].append(level)
            evidence = marker.kwargs.get("evidence", [])
            expected_evidence = {
                evidence_id for evidence_id, _claim in scenario.required_evidence
            }
            if not isinstance(evidence, list) or any(
                not isinstance(evidence_id, str) for evidence_id in evidence
            ):
                self.configuration_errors.append(
                    f"scenario evidence marker must be a string list: {nodeid}"
                )
                evidence = []
            if len(evidence) != len(set(evidence)):
                self.configuration_errors.append(
                    f"duplicate scenario evidence marker: {nodeid}"
                )
            unexpected = set(evidence) - expected_evidence
            if unexpected:
                self.configuration_errors.append(
                    f"unexpected evidence ids for {scenario.scenario_id}: "
                    + ", ".join(sorted(unexpected))
                )
            self.declared_evidence_by_nodeid[nodeid] = set(evidence)
            function = getattr(item, "function", None)
            if callable(function):
                try:
                    source = inspect.getsource(function)
                except (OSError, TypeError):
                    source = ""
                module = inspect.getmodule(function)
                module_namespace = vars(module) if module is not None else None
            else:
                source = ""
                module_namespace = None
            if _source_uses_public_cli(source, module_namespace):
                self.scenario_public_levels[scenario.scenario_id].append(level)

        for scenario in self.scenarios:
            if not any(
                LEVELS[level] >= LEVELS[scenario.minimum_level]
                for level in self.scenario_levels[scenario.scenario_id]
            ):
                self.configuration_errors.append(
                    f"no test reaches minimum level {scenario.minimum_level}: "
                    f"{scenario.scenario_id}"
                )
            if (
                LEVELS[scenario.minimum_level] >= LEVELS["L2"]
                and not any(
                    LEVELS[level] >= LEVELS[scenario.minimum_level]
                    for level in self.scenario_public_levels[scenario.scenario_id]
                )
            ):
                self.configuration_errors.append(
                    f"no public CLI trace reaches minimum level "
                    f"{scenario.minimum_level}: {scenario.scenario_id}"
                )

    def pytest_runtest_logreport(self, report: pytest.TestReport) -> None:
        if report.nodeid not in self.nodeid_scenario:
            return
        if report.failed:
            self.failed_nodeids.add(report.nodeid)
        if report.when == "call" and report.passed:
            self.passed_nodeids.add(report.nodeid)

    def pytest_sessionfinish(self, session: pytest.Session, exitstatus: int) -> None:
        report = evaluate_coverage(
            self.scenarios,
            self.passed_nodeids - self.failed_nodeids,
            self.runtime_evidence_by_nodeid,
        )
        print(
            f"\n关键恢复 E2E 覆盖：{report.covered_count}/{report.total_count} "
            f"({report.percentage:.0f}%)，最低要求 {report.minimum_count}/{report.total_count}"
        )
        for scenario in self.scenarios:
            status = (
                "测试与证据均通过"
                if scenario.scenario_id in report.covered_ids
                else "未覆盖"
            )
            print(f"  {status} {scenario.scenario_id} {scenario.priority}：{scenario.description}")
            observed = set().union(
                *(
                    self.declared_evidence_by_nodeid.get(nodeid, set())
                    for nodeid in scenario.test_nodeids
                )
            )
            for evidence_id, claim in scenario.required_evidence:
                runtime_observed = set().union(
                    *(
                        self.runtime_evidence_by_nodeid.get(nodeid, set())
                        for nodeid in scenario.test_nodeids
                    )
                )
                if evidence_id in runtime_observed:
                    mark = "已核验"
                elif evidence_id in observed:
                    mark = "待迁移"
                else:
                    mark = "缺少"
                print(f"    {mark}证据 {evidence_id}：{claim}")
        passing_scenario_dimensions = {
            dimension
            for scenario in self.scenarios
            if scenario.scenario_id in report.covered_ids
            for dimension in scenario.design_dimensions
        }
        declared_dimensions = {
            dimension
            for scenario in self.scenarios
            for dimension in scenario.design_dimensions
        }
        missing_dimensions = sorted(declared_dimensions - passing_scenario_dimensions)
        print(
            f"v5.8 §14 场景映射：{len(passing_scenario_dimensions)}/"
            f"{len(declared_dimensions)} 个已登记维度对应的场景测试通过"
        )
        for dimension in sorted(passing_scenario_dimensions):
            print(f"  场景测试通过 {dimension}（不代表 §14 产物断言已审计）")
        for dimension in missing_dimensions:
            print(f"  L2 证据未通过 {dimension}")
        for dimension in self.pending_dimensions:
            print(f"  待外部/后续验收 {dimension}")
        if self.configuration_errors:
            for error in self.configuration_errors:
                print(f"  配置错误：{error}")
        if (
            not report.passed
            or self.configuration_errors
            or missing_dimensions
            or exitstatus != pytest.ExitCode.OK
        ):
            session.exitstatus = pytest.ExitCode.TESTS_FAILED


def main() -> int:
    scenarios = load_scenarios()
    pending_dimensions = load_pending_design_dimensions()
    nodeids = [nodeid for scenario in scenarios for nodeid in scenario.test_nodeids]
    if not nodeids:
        print("关键恢复 E2E 覆盖失败：没有可执行的场景回归")
        return int(pytest.ExitCode.TESTS_FAILED)
    plugin = _CoveragePlugin(scenarios, pending_dimensions)
    return int(
        pytest.main(
            ["--no-cov", "--timeout=120", "-q", *nodeids],
            plugins=[plugin],
        )
    )


if __name__ == "__main__":
    raise SystemExit(main())
