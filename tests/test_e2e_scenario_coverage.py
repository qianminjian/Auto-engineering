from __future__ import annotations

import importlib
import sys
import tomllib
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[1]
SECTION_14_COVERED = {
    "worker.completed",
    "worker.timed_out",
    "worker.failed",
    "worker.cancelled",
    "coordinator.valid",
    "coordinator.empty",
    "coordinator.missing_required",
    "coordinator.type_error",
    "coordinator.old_action_file",
    "transaction.first_finalize",
    "transaction.assembler_reject",
    "transaction.core_reject",
    "transaction.process_recovery",
    "transaction.accepted",
    "resource.capacity",
    "resource.budget_exhaustion",
    "resource.repeated_round_trips",
    "resource.token_attribution",
    "resource.context_timeout",
    "host.codex_claude_equivalent",
}
SECTION_14_PENDING: set[str] = set()


def test_machine_checked_e2e_scenario_gate_exists() -> None:
    assert (ROOT / "scripts/check_e2e_scenario_coverage.py").is_file()


def _checker():
    if not (ROOT / "scripts/check_e2e_scenario_coverage.py").is_file():
        pytest.fail("关键 E2E 场景覆盖门禁尚未实现")
    sys.path.insert(0, str(ROOT))
    return importlib.import_module("scripts.check_e2e_scenario_coverage")


def _scenarios(checker):
    return tuple(
        checker.Scenario(
            scenario_id=f"R{index:02}",
            priority="P0" if index <= 6 else "P1",
            minimum_level="L2",
            description=f"Scenario {index} behavior",
            required_evidence=(),
            test_nodeids=(f"tests/test_scenario_{index:02}.py::test_recovery",),
        )
        for index in range(1, 11)
    )


def _fake_internal_trajectory():
    """模拟不经公开 CLI 的内部轨迹。"""
    return None


def _fake_public_cli_trajectory():
    from click.testing import CliRunner

    from auto_engineering.cli import main

    root = ROOT
    CliRunner().invoke(main, ["dev-loop", "--tick", "--project-root", str(root)])


def test_l2_public_entry_detector_distinguishes_cli_from_internal_runner() -> None:
    checker = _checker()
    internal_only = """
def test_internal_trajectory():
    HostTrajectoryRunner(root, platform, core=core, event_store=events).run(action)
"""
    public_cli = """
from click.testing import CliRunner
from auto_engineering.cli import main

def test_public_trajectory():
    runner = CliRunner()
    runner.invoke(main, ["dev-loop", "--tick", "--project-root", str(root)])
"""

    assert not checker._source_uses_public_cli(internal_only)
    assert checker._source_uses_public_cli(public_cli)


def test_public_cli_detector_rejects_fake_invoke_method() -> None:
    checker = _checker()
    source = '''
def test_fake_invoke():
    fake_runner = SimpleNamespace(invoke=lambda *_args: None)
    main = object()
    fake_runner.invoke(main, ["dev-loop", "--tick"])
'''

    assert not checker._source_uses_public_cli(source)


def test_public_cli_detector_rejects_unrelated_subprocess_with_dev_loop_argument() -> None:
    checker = _checker()
    source = '''
def test_not_the_product_cli():
    subprocess.run(["unrelated-tool", "--label", "dev-loop"])
'''

    assert not checker._source_uses_public_cli(source)


def test_public_cli_detector_ignores_unused_nested_cli_helper() -> None:
    checker = _checker()
    source = '''
from click.testing import CliRunner
from auto_engineering.cli import main

def test_without_cli_call():
    def unused_helper():
        CliRunner().invoke(main, ["dev-loop", "--tick"])
    assert True
'''

    assert not checker._source_uses_public_cli(source)


def test_coverage_gate_accepts_exactly_eighty_percent_when_all_p0_pass() -> None:
    checker = _checker()
    scenarios = _scenarios(checker)
    passed = {
        nodeid
        for scenario in scenarios[:8]
        for nodeid in scenario.test_nodeids
    }

    report = checker.evaluate_coverage(scenarios, passed)

    assert report.passed
    assert report.covered_count == 8
    assert report.total_count == 10
    assert report.percentage == 80.0


def test_coverage_gate_fails_when_a_p0_scenario_is_missing_even_above_threshold() -> None:
    checker = _checker()
    scenarios = _scenarios(checker)
    passed = {
        nodeid
        for index, scenario in enumerate(scenarios)
        if index != 0
        for nodeid in scenario.test_nodeids
    }

    report = checker.evaluate_coverage(scenarios, passed)

    assert not report.passed
    assert report.uncovered_p0 == ("R01",)


def test_coverage_gate_fails_below_eighty_percent() -> None:
    checker = _checker()
    scenarios = _scenarios(checker)
    passed = {
        nodeid
        for scenario in scenarios[:7]
        for nodeid in scenario.test_nodeids
    }

    report = checker.evaluate_coverage(scenarios, passed)

    assert not report.passed
    assert report.covered_count == 7


def test_catalog_rejects_duplicate_scenario_ids(tmp_path: Path) -> None:
    checker = _checker()
    catalog = tmp_path / "scenarios.toml"
    catalog.write_text(
        """
[[scenario]]
id = "R01"
priority = "P0"
minimum_level = "L2"
design_dimensions = []
description = "First scenario"
required_evidence = { action_preserved = "same action" }
test_nodeids = ["tests/test_one.py::test_one"]

[[scenario]]
id = "R01"
priority = "P1"
minimum_level = "L2"
design_dimensions = []
description = "Duplicate scenario"
required_evidence = { action_preserved = "same action" }
test_nodeids = ["tests/test_two.py::test_two"]
""",
        encoding="utf-8",
    )

    with pytest.raises(ValueError, match="duplicate scenario id"):
        checker.load_scenarios(catalog)


def test_current_catalog_covers_all_twenty_recovery_scenario_families() -> None:
    checker = _checker()
    scenarios = checker.load_scenarios()

    assert len(scenarios) == 20
    assert {scenario.scenario_id for scenario in scenarios} == {
        f"R{index:02}" for index in range(1, 21)
    }
    assert all(scenario.minimum_level == "L2" for scenario in scenarios)
    assert all(scenario.test_nodeids for scenario in scenarios if scenario.priority == "P0")


def test_scenario_catalog_names_the_behavior_and_machine_evidence() -> None:
    catalog = tomllib.loads(
        (ROOT / "tests/e2e/critical_scenarios.toml").read_text(encoding="utf-8")
    )

    assert all(item.get("description") for item in catalog["scenario"])
    assert all(item.get("required_evidence") for item in catalog["scenario"])


def test_catalog_maps_every_v58_section_14_dimension_to_evidence_or_open_work() -> None:
    catalog = tomllib.loads(
        (ROOT / "tests/e2e/critical_scenarios.toml").read_text(encoding="utf-8")
    )
    covered = {
        dimension
        for scenario in catalog["scenario"]
        for dimension in scenario.get("design_dimensions", [])
    }
    pending = set(catalog.get("design_coverage", {}).get("pending_dimensions", []))

    assert covered == SECTION_14_COVERED
    assert pending == SECTION_14_PENDING
    assert covered.isdisjoint(pending)


def test_scenario_can_use_lower_level_support_tests_with_a_passing_minimum_level_test() -> None:
    checker = _checker()
    scenario = checker.Scenario(
        scenario_id="R99",
        priority="P0",
        minimum_level="L2",
        description="Recovery trajectory",
        required_evidence=(("action_preserved", "same active action"),),
        test_nodeids=("tests/test_unit.py::test_identity", "tests/test_cli.py::test_resume"),
    )
    items = [
        SimpleNamespace(
            nodeid=nodeid,
            function=(
                _fake_internal_trajectory
                if level == "L1"
                else _fake_public_cli_trajectory
            ),
            iter_markers=lambda name, *, level=level: [
                SimpleNamespace(kwargs={"id": "R99", "level": level})
            ],
        )
        for nodeid, level in (
            ("tests/test_unit.py::test_identity", "L1"),
            ("tests/test_cli.py::test_resume", "L2"),
        )
    ]

    plugin = checker._CoveragePlugin((scenario,))
    plugin.pytest_collection_modifyitems(items)

    assert plugin.configuration_errors == []


def test_l2_scenario_with_only_internal_runner_is_rejected() -> None:
    checker = _checker()
    scenario = checker.Scenario(
        scenario_id="R99",
        priority="P0",
        minimum_level="L2",
        description="Public recovery trajectory",
        required_evidence=(("action_preserved", "same active action"),),
        test_nodeids=("tests/test_internal.py::test_recovery",),
    )
    item = SimpleNamespace(
        nodeid="tests/test_internal.py::test_recovery",
        function=_fake_internal_trajectory,
        iter_markers=lambda name: [
            SimpleNamespace(kwargs={"id": "R99", "level": "L2"})
        ],
    )

    plugin = checker._CoveragePlugin((scenario,))
    plugin.pytest_collection_modifyitems([item])

    assert any(
        "no public CLI trace reaches minimum level L2: R99" in error
        for error in plugin.configuration_errors
    )


def test_public_cli_detection_follows_local_subprocess_wrapper() -> None:
    checker = _checker()
    source = '''
def invoke_cli(command, *arguments):
    subprocess.run([sys.executable, "-c", "from auto_engineering.cli import main; main()", command, *arguments])

def test_recovery():
    invoke_cli("dev-loop", "--resume", "thread")
'''

    assert checker._source_uses_public_cli(source)


def test_scenario_without_a_minimum_level_test_is_not_counted_as_covered() -> None:
    checker = _checker()
    scenario = checker.Scenario(
        scenario_id="R99",
        priority="P0",
        minimum_level="L2",
        description="Recovery trajectory",
        required_evidence=(("action_preserved", "same active action"),),
        test_nodeids=("tests/test_unit.py::test_identity",),
    )
    item = SimpleNamespace(
        nodeid="tests/test_unit.py::test_identity",
        iter_markers=lambda name: [SimpleNamespace(kwargs={"id": "R99", "level": "L1"})],
    )

    plugin = checker._CoveragePlugin((scenario,))
    plugin.pytest_collection_modifyitems([item])

    assert any(
        "no test reaches minimum level L2" in error
        for error in plugin.configuration_errors
    )


def test_make_ci_and_check_gate_invoke_scenario_coverage() -> None:
    makefile = (ROOT / "Makefile").read_text(encoding="utf-8")
    workflow = (ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")

    assert "check-e2e-coverage" in makefile
    assert "uv run python scripts/check_e2e_scenario_coverage.py" in makefile
    assert "make check-gate" in workflow


def test_catalog_rejects_scenario_without_any_test_nodeid(tmp_path: Path) -> None:
    checker = _checker()
    catalog = tmp_path / "scenarios.toml"
    catalog.write_text(
        '''
[[scenario]]
id = "R01"
priority = "P0"
minimum_level = "L2"
description = "Recovery scenario"
required_evidence = { action_preserved = "same action" }
test_nodeids = []
''',
        encoding="utf-8",
    )

    with pytest.raises(ValueError, match="test_nodeids must be a non-empty string list"):
        checker.load_scenarios(catalog)


def test_catalog_loads_machine_named_evidence_claims(tmp_path: Path) -> None:
    checker = _checker()
    catalog = tmp_path / "scenarios.toml"
    catalog.write_text(
        '''
[[scenario]]
id = "R01"
priority = "P0"
minimum_level = "L2"
description = "Recovery scenario"
design_dimensions = []
required_evidence = { action_preserved = "active Action 保持不变" }
test_nodeids = ["tests/test_recovery.py::test_resume"]
''',
        encoding="utf-8",
    )

    (scenario,) = checker.load_scenarios(catalog)

    assert scenario.required_evidence == (("action_preserved", "active Action 保持不变"),)


def test_passing_scenario_node_without_claim_evidence_fails_the_gate() -> None:
    checker = _checker()
    nodeid = "tests/test_cli.py::test_resume"
    scenario = checker.Scenario(
        scenario_id="R99",
        priority="P0",
        minimum_level="L2",
        description="Public recovery trajectory",
        required_evidence=(("action_preserved", "active Action 保持不变"),),
        test_nodeids=(nodeid,),
    )
    item = SimpleNamespace(
        nodeid=nodeid,
        function=_fake_public_cli_trajectory,
        iter_markers=lambda name: [
            SimpleNamespace(kwargs={"id": "R99", "level": "L2"})
        ],
    )
    plugin = checker._CoveragePlugin((scenario,))
    plugin.pytest_collection_modifyitems([item])
    plugin.pytest_runtest_logreport(
        SimpleNamespace(
            nodeid=nodeid,
            when="call",
            passed=True,
            failed=False,
            user_properties=[],
        )
    )
    session = SimpleNamespace(exitstatus=pytest.ExitCode.OK)

    plugin.pytest_sessionfinish(session, pytest.ExitCode.OK)

    assert session.exitstatus == pytest.ExitCode.TESTS_FAILED


def test_marker_declared_claim_without_runtime_assertion_fails_the_gate(
    capsys: pytest.CaptureFixture[str],
) -> None:
    checker = _checker()
    nodeid = "tests/test_cli.py::test_resume"
    scenario = checker.Scenario(
        scenario_id="R99",
        priority="P0",
        minimum_level="L2",
        description="Public recovery trajectory",
        required_evidence=(("action_preserved", "active Action 保持不变"),),
        test_nodeids=(nodeid,),
    )
    item = SimpleNamespace(
        nodeid=nodeid,
        function=_fake_public_cli_trajectory,
        iter_markers=lambda name: [
            SimpleNamespace(
                kwargs={
                    "id": "R99",
                    "level": "L2",
                    "evidence": ["action_preserved"],
                }
            )
        ],
    )
    plugin = checker._CoveragePlugin((scenario,))
    plugin.pytest_collection_modifyitems([item])
    plugin.pytest_runtest_logreport(
        SimpleNamespace(
            nodeid=nodeid,
            when="call",
            passed=True,
            failed=False,
            user_properties=[],
        )
    )
    session = SimpleNamespace(exitstatus=pytest.ExitCode.OK)

    plugin.pytest_sessionfinish(session, pytest.ExitCode.OK)

    assert session.exitstatus == pytest.ExitCode.TESTS_FAILED
    output = capsys.readouterr().out
    assert "未覆盖 R99" in output
    assert "待迁移证据 action_preserved" in output


def test_runtime_claim_assertion_satisfies_the_gate() -> None:
    checker = _checker()
    nodeid = "tests/test_cli.py::test_resume"
    scenario = checker.Scenario(
        scenario_id="R99",
        priority="P0",
        minimum_level="L2",
        description="Public recovery trajectory",
        required_evidence=(("action_preserved", "active Action 保持不变"),),
        test_nodeids=(nodeid,),
    )
    item = SimpleNamespace(
        nodeid=nodeid,
        function=_fake_public_cli_trajectory,
        iter_markers=lambda name: [
            SimpleNamespace(
                kwargs={"id": "R99", "level": "L2", "evidence": ["action_preserved"]}
            )
        ],
    )
    plugin = checker._CoveragePlugin((scenario,))
    plugin.pytest_collection_modifyitems([item])
    evidence = checker._ScenarioEvidence(
        nodeid,
        {"action_preserved"},
        plugin.runtime_evidence_by_nodeid,
    )
    evidence.assert_true("action_preserved", True)
    plugin.pytest_runtest_logreport(
        SimpleNamespace(
            nodeid=nodeid,
            when="call",
            passed=True,
            failed=False,
            user_properties=[],
        )
    )
    session = SimpleNamespace(exitstatus=pytest.ExitCode.OK)

    plugin.pytest_sessionfinish(session, pytest.ExitCode.OK)

    assert session.exitstatus == pytest.ExitCode.OK


def test_runtime_evidence_is_recorded_only_after_a_true_declared_check() -> None:
    checker = _checker()
    observed: dict[str, set[str]] = {}
    evidence = checker._ScenarioEvidence(
        "tests/test_cli.py::test_resume",
        {"action_preserved"},
        observed,
    )

    evidence.assert_true("action_preserved", True)

    assert observed == {"tests/test_cli.py::test_resume": {"action_preserved"}}


def test_runtime_evidence_rejects_undeclared_ids_and_false_checks() -> None:
    checker = _checker()
    observed: dict[str, set[str]] = {}
    evidence = checker._ScenarioEvidence(
        "tests/test_cli.py::test_resume",
        {"action_preserved"},
        observed,
    )

    with pytest.raises(AssertionError, match="未声明"):
        evidence.assert_true("invented_claim", True)
    with pytest.raises(AssertionError, match="未通过"):
        evidence.assert_true("action_preserved", False)

    assert observed == {}


def test_makefile_names_collection_check_without_claiming_test_gap_analysis() -> None:
    makefile = (ROOT / "Makefile").read_text(encoding="utf-8")
    audit_command = (ROOT / "commands/audit.md").read_text(encoding="utf-8")

    assert "check-test-collection" in makefile
    assert "audit-test-gap" not in makefile
    assert "make check-test-collection" in audit_command
    assert "make audit-test-gap" not in audit_command
    assert "不分析源码—测试覆盖缺口" in audit_command
