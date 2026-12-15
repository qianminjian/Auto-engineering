"""T362 空项目 project_setup Action/Result 协议。"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

from auto_engineering.engine.batch_state import BatchState
from auto_engineering.loop.event_store import SQLiteEventStore
from auto_engineering.loop.events import LoopEventType
from auto_engineering.loop.project_setup_snapshot import project_setup_snapshot_files
from auto_engineering.loop.task_factory import tasks_from_batch_plan
from auto_engineering.loop.tick_gate_runner import TickGateRunner
from auto_engineering.loop.tick_orchestrator import TickOrchestrator


class _EnvelopeTestOrchestrator(TickOrchestrator):
    """把旧的紧凑测试输入扩展为当前 Result Envelope。"""

    def tick_dict(self, result: dict) -> dict:
        if "schema_version" not in result:
            active = self._active_action
            if active is not None:
                result = {
                    "schema_version": "1.1",
                    "message_type": "result",
                    "message_id": f"test-result-{active['tick']}",
                    "thread_id": active["thread_id"],
                    "tick": active["tick"],
                    "stage": result.get("stage", active["stage"]),
                    "causation_id": active["message_id"],
                    "correlation_id": active["correlation_id"],
                    "extensions": {},
                    **result,
                }
        return super().tick_dict(result)


def _orchestrator(project_root: Path) -> TickOrchestrator:
    guardrail = MagicMock()
    guardrail.check.return_value = MagicMock(action="pass")
    return _EnvelopeTestOrchestrator(
        project_root=project_root,
        gate_runner=lambda gate_names, project_root: {
            name: MagicMock(passed=True, message="ok") for name in gate_names
        },
        guardrail=guardrail,
    )


def test_project_setup_policy_has_one_dedicated_service(tmp_path: Path) -> None:
    """Setup policy must not remain embedded in the Tick state machine."""
    from auto_engineering.loop.project_setup_service import ProjectSetupService

    orchestrator = _orchestrator(tmp_path)

    assert isinstance(orchestrator._project_setup_service, ProjectSetupService)
    assert orchestrator._project_setup_service.owner is orchestrator


def test_project_setup_result_collects_usage_before_failure_handling(
    tmp_path: Path,
) -> None:
    orchestrator = _orchestrator(tmp_path)
    orchestrator.init("建立一个最小 Python 项目")
    collect_usage = MagicMock()
    orchestrator._collect_token_usage = collect_usage

    orchestrator.tick_dict({
        "stage": "project_setup",
        "result_type": "project_setup_failed",
        "failure_code": "PROJECT_SETUP_TOOLCHAIN_FAILED",
        "failure_summary": "测试工具不可用",
        "attempts_in_action": 1,
        "artifacts": [],
    })

    collect_usage.assert_called_once_with()


def test_project_setup_result_collects_usage_before_completion_handling(
    tmp_path: Path,
) -> None:
    orchestrator = _orchestrator(tmp_path)
    orchestrator.init("建立一个最小 Python 项目")
    collect_usage = MagicMock()
    orchestrator._collect_token_usage = collect_usage

    orchestrator.tick_dict({
        "stage": "project_setup",
        "result_type": "project_setup_completed",
        "artifacts": [],
    })

    collect_usage.assert_called_once_with()


def test_empty_project_emits_structured_setup_action(tmp_path: Path) -> None:
    action = _orchestrator(tmp_path).init("实现一个页面")

    assert action["action"] == "project_setup_required"
    assert action["stage"] == "project_setup"
    assert action["reason_code"] == "insufficient_project_evidence"
    assert action["missing_capabilities"] == [
        "primary_language",
        "source_roots",
        "test_command",
    ]
    assert action["constraints"]["must_not_assume_framework"] is True
    assert action["message_type"] == "action"


def test_public_tick_redacts_pii_before_recording_setup_failure(
    tmp_path: Path, monkeypatch,
) -> None:
    monkeypatch.setenv("AE_PII_INBOUND", "redact")
    secret_like_value = "138" + "0013" + "8000"
    with SQLiteEventStore(tmp_path / "events.db") as events:
        orchestrator = _EnvelopeTestOrchestrator(
            project_root=tmp_path,
            gate_runner=lambda gate_names, project_root: {
                name: MagicMock(passed=True, message="ok") for name in gate_names
            },
            guardrail=MagicMock(check=MagicMock(return_value=MagicMock(action="pass"))),
            event_store=events,
        )
        initial = orchestrator.init("建立一个最小 Python 项目")
        action = orchestrator.tick_dict({
            "stage": "project_setup",
            "result_type": "project_setup_failed",
            "artifacts": [],
            "failure_code": "PROJECT_SETUP_TOOLCHAIN_FAILED",
            "failure_summary": f"工具输出包含 {secret_like_value}",
            "attempts_in_action": 1,
        })
        failures = [
            event for event in events.load_stream(initial["thread_id"])
            if event.event_type is LoopEventType.PROJECT_SETUP_FAILED
        ]

    assert action["action"] != "error"
    assert len(failures) == 1
    assert secret_like_value not in json.dumps(dict(failures[0].payload), ensure_ascii=False)


def test_public_tick_blocks_pii_before_recording_setup_failure(
    tmp_path: Path, monkeypatch,
) -> None:
    monkeypatch.setenv("AE_PII_INBOUND", "block")
    secret_like_value = "138" + "0013" + "8000"
    with SQLiteEventStore(tmp_path / "events.db") as events:
        orchestrator = _EnvelopeTestOrchestrator(
            project_root=tmp_path,
            gate_runner=lambda gate_names, project_root: {
                name: MagicMock(passed=True, message="ok") for name in gate_names
            },
            guardrail=MagicMock(check=MagicMock(return_value=MagicMock(action="pass"))),
            event_store=events,
        )
        initial = orchestrator.init("建立一个最小 Python 项目")
        action = orchestrator.tick_dict({
            "stage": "project_setup",
            "result_type": "project_setup_failed",
            "artifacts": [],
            "failure_code": "PROJECT_SETUP_TOOLCHAIN_FAILED",
            "failure_summary": f"工具输出包含 {secret_like_value}",
            "attempts_in_action": 1,
        })
        failures = [
            event for event in events.load_stream(initial["thread_id"])
            if event.event_type is LoopEventType.PROJECT_SETUP_FAILED
        ]

    assert action["action"] == "error"
    assert action["error_code"] == "PII_BLOCKED_INBOUND"
    assert failures == []


def test_result_preflight_blocks_inbound_pii(
    tmp_path: Path, monkeypatch,
) -> None:
    monkeypatch.setenv("AE_PII_INBOUND", "block")
    secret_like_value = "138" + "0013" + "8000"
    orchestrator = _orchestrator(tmp_path)
    active = orchestrator.init("建立一个最小 Python 项目")
    result_file = tmp_path / "result.json"
    result_file.write_text(json.dumps({
        "schema_version": "1.1",
        "message_type": "result",
        "message_id": "preflight-result",
        "thread_id": active["thread_id"],
        "tick": active["tick"],
        "stage": active["stage"],
        "causation_id": active["message_id"],
        "correlation_id": active["correlation_id"],
        "extensions": {},
        "result_type": "project_setup_failed",
        "artifacts": [],
        "failure_code": "PROJECT_SETUP_TOOLCHAIN_FAILED",
        "failure_summary": f"工具输出包含 {secret_like_value}",
        "attempts_in_action": 1,
    }), encoding="utf-8")

    validation = orchestrator.validate_result_file(result_file)

    assert validation["action"] == "error"
    assert validation["error_code"] == "PII_BLOCKED_INBOUND"
    assert orchestrator._state.current_stage == "project_setup"


def test_setup_instruction_only_mentions_requested_capabilities(
    tmp_path: Path,
) -> None:
    orchestrator = _orchestrator(tmp_path)
    action = orchestrator.init("实现 Python slugify")

    assert "eslint_flat_config" not in action["instruction"]
    assert "jsdom_dependency" not in action["instruction"]
    assert "primary_language" in action["instruction"]
    assert "source_roots" in action["instruction"]
    assert "test_command" in action["instruction"]


def test_node_setup_guides_peer_compatible_dependency_versions() -> None:
    """Node Setup must not repeat latest-vs-framework peer conflicts."""
    from auto_engineering.loop.project_setup_capability_hints import (
        build_project_setup_capability_hints,
    )

    instruction = "\n".join(
        build_project_setup_capability_hints(["design_toolchain:node_typescript"])
    )

    assert "peer dependency" in instruction
    assert "`latest`" in instruction
    assert "--force" in instruction
    assert "--legacy-peer-deps" in instruction
    assert "设计明确要求冲突版本" in instruction
    assert "在线安装无输出或超时，不等于应切换离线" in instruction
    assert "缓存已核实覆盖锁文件全部依赖" in instruction
    assert "ENOTCACHED" in instruction


def test_node_design_setup_action_delivers_install_recovery_guidance(
    tmp_path: Path,
) -> None:
    """Node recovery safeguards must reach the emitted Action, not only its helper."""
    (tmp_path / "design.md").write_text(
        """# Web App

## Architecture

### Frontend

- Build a Vite, React, TypeScript single-page app.
""",
        encoding="utf-8",
    )
    (tmp_path / "pyproject.toml").write_text(
        '[project]\nname = "profile-conflict"\nversion = "0.1.0"\n'
        '[tool.pytest.ini_options]\ntestpaths = ["tests"]\n',
        encoding="utf-8",
    )
    (tmp_path / "package.json").write_text(
        json.dumps({
            "dependencies": {
                "@vitejs/plugin-react": "latest",
                "vite": "^6.0.0",
            },
        }),
        encoding="utf-8",
    )
    (tmp_path / "src").mkdir()
    (tmp_path / "tests").mkdir()

    action = _orchestrator(tmp_path).init(
        "Build the designed web app", design_doc_path="design.md"
    )

    instruction = action["instruction"]
    assert action["action"] == "project_setup_required"
    assert "design_toolchain:node_typescript" in action["missing_capabilities"]
    assert "node_dependency_versions_unpinned" in action["missing_capabilities"]
    assert "peer dependency" in instruction
    assert "latest" in instruction
    assert "在线安装无输出或超时，不等于应切换离线" in instruction
    assert "缓存已核实覆盖锁文件全部依赖" in instruction
    assert "ENOTCACHED" in instruction
    assert "latest/next 或通配符版本但没有锁文件" in instruction


def test_node_design_setup_action_explains_missing_vite_source_root(
    tmp_path: Path,
) -> None:
    """Vite 项目缺源码根时，Setup 应给出不越界的标准目录修复提示。"""
    (tmp_path / "design.md").write_text(
        "# Web App\n\n## Frontend\n\n"
        "- Build a Vite, React, TypeScript single-page app.\n",
        encoding="utf-8",
    )
    (tmp_path / "package.json").write_text(
        json.dumps({"dependencies": {"vite": "^6.0.0", "react": "^19.0.0"}}),
        encoding="utf-8",
    )

    action = _orchestrator(tmp_path).init(
        "Build the designed web app", design_doc_path="design.md"
    )

    assert "source_roots" in action["missing_capabilities"]
    assert "明确为 Vite/React/TypeScript" in action["instruction"]
    assert "建立标准 `src/`" in action["instruction"]
    assert "不得把 `tests/`、`dist/`、`node_modules/` 当源码根" in (
        action["instruction"]
    )
    assert "没有明确设计依据时，报告具体歧义并等待" in action["instruction"]


def test_setup_instruction_gives_minimal_effective_eslint_config(
    tmp_path: Path,
) -> None:
    """有效配置缺口必须给出宿主可直接执行的最小修复形状。"""

    (tmp_path / "src").mkdir()
    (tmp_path / "package.json").write_text(json.dumps({
        "scripts": {"lint": "eslint .", "test": "vitest run"},
        "devDependencies": {"eslint": "latest", "vitest": "latest"},
    }))
    (tmp_path / "eslint.config.js").write_text("export default [{}];\n")

    action = _orchestrator(tmp_path).init("实现一个页面")

    assert "eslint_effective_config" in action["missing_capabilities"]
    assert "至少一条实际启用的规则" in action["instruction"]
    assert "rules: {\"no-warning-comments\": \"warn\" }" in action["instruction"]


def test_setup_instruction_does_not_take_over_business_implementation(
    tmp_path: Path,
) -> None:
    action = _orchestrator(tmp_path).init("实现 Python slugify")

    assert "不得实现用户业务功能" in action["instruction"]
    assert "不得创建业务测试" in action["instruction"]
    assert "业务实现只能从 Architect/Developer Action 开始" in action["instruction"]
    assert "smoke 不得导入、创建或引用设计中的业务模块、类、函数或行为" in (
        action["instruction"]
    )
    assert "Python smoke 固定放在声明测试根的 `test_smoke.py`" in (
        action["instruction"]
    )
    assert "当 Python 项目按设计使用 pytest 且 `tests/` 根不存在时，先创建 `tests/`" in (
        action["instruction"]
    )
    assert "def test_setup_smoke():" in action["instruction"]
    assert 'testpaths = ["tests"]' in action["instruction"]
    assert "不得为了让 smoke 通过而创建业务模块桩代码" in action["instruction"]
    assert "测试门禁必须是一次性非交互命令" in action["instruction"]
    assert "Python 项目的 Ruff 源码路径由 `ruff check src tests` 命令参数提供" in action["instruction"]
    assert "不要在 pyproject.toml 写 `src_paths`" in action["instruction"]
    assert "Vitest 使用 `vitest run`" in action["instruction"]
    assert "tests/toolchain.smoke.test.ts" in action["instruction"]
    assert "不得创建 `src/smoke*`" in action["instruction"]
    assert "不得使用 `--passWithNoTests`" in action["instruction"]
    assert action["constraints"]["setup_scope"] == {
        "mode": "capability_only",
        "business_stage": "architect",
        "allowed": [
            "project_metadata",
            "toolchain",
            "source_test_roots",
            "minimal_non_business_smoke",
        ],
        "forbidden": [
            "business_implementation",
            "business_tests",
            "user_docs",
        ],
    }
    assert action["setup_attempt_policy"] == {
        "max_retries_in_action": 1,
        "failure_result_type": "project_setup_failed",
        "max_failure_streak": 3,
    }


def test_setup_gate_action_contains_executable_project_environment_steps(
    tmp_path: Path,
) -> None:
    orchestrator = _orchestrator(tmp_path)
    orchestrator.init("实现 Python slugify")
    orchestrator._state.current_stage = "project_setup"
    orchestrator._state.missing_project_capabilities = [
        "setup_gate:build",
        "setup_gate:test",
    ]

    action = orchestrator.build_action()

    assert "uv venv .venv" in action["instruction"]
    assert "uv sync --dev --project ." in action["instruction"]
    assert ".ae-state/.ae-runtime" in action["instruction"]
    assert "pytest/ruff/mypy" in action["instruction"]
    assert "PEP 735" in action["instruction"]
    assert "[project.optional-dependencies]" in action["instruction"]
    assert "tool.hatch.build.targets.wheel" in action["instruction"]
    assert "packages" in action["instruction"]
    assert "不得执行 `rm -rf .venv`" in action["instruction"]
    assert "resource_wait" in action["instruction"]
    assert "绝对路径 symlink" in action["instruction"]
    assert "同一 Action 内无限重复失败命令" in action["instruction"]
    assert "业务测试尚不存在是正常的阶段边界，不是 Setup 死锁" in action["instruction"]
    assert "只创建允许的非业务 smoke 测试" in action["instruction"]
    assert "后续业务测试由 Developer 按 TDD 添加" in action["instruction"]
    assert "project_setup_failed" in action["instruction"]
    assert "failure_code" in action["instruction"]
    assert "attempts_in_action" in action["instruction"]
    assert "立即停止所有 Setup 工具调用" in action["instruction"]
    assert action["result_contract"]["properties"]["failure_code"]["enum"] == [
        "PROJECT_SETUP_BUILD_FAILED",
        "PROJECT_SETUP_COMMAND_FAILED",
        "PROJECT_SETUP_GATE_FAILED",
        "PROJECT_SETUP_SCOPE_VIOLATION",
        "PROJECT_SETUP_TOOLCHAIN_FAILED",
        "PROJECT_SETUP_UNKNOWN_FAILURE",
    ]


def test_setup_gate_instruction_respects_declared_tooling_policy(
    tmp_path: Path,
) -> None:
    orchestrator = _orchestrator(tmp_path)
    orchestrator.init("按 design.md 实现 Python 包")
    orchestrator._state.current_stage = "project_setup"
    orchestrator._state.missing_project_capabilities = [
        "setup_gate:unit_test",
        "setup_gate:lint",
        "setup_gate:typecheck",
    ]

    instruction = orchestrator.build_action()["instruction"]

    assert "先阅读设计文档与现有项目配置" in instruction
    assert "不得为了通用门禁而改写这些约束" in instruction
    assert "设计指定标准库测试或零开发依赖时" in instruction
    assert "不得降低设计标准或自作主张联网" in instruction
    assert "声明缺少的 pytest/ruff/mypy" not in instruction
    assert "[project]" in instruction
    assert "[tool.auto-engineering.commands]" in instruction
    assert "unittest" in instruction
    assert '`type_check = ["uv", "run", "mypy", "src", "tests"]`' in instruction
    assert "`typecheck`、`type` 都不是支持的命令键" in instruction
    assert "至少一个带 AE_SETUP_SMOKE 标记的 `.py` 文件" in instruction
    assert "文本占位文件不会让 mypy 发现 Python 源码" in instruction


def test_setup_gate_explains_how_to_repair_missing_required_pytest(
    tmp_path: Path,
) -> None:
    orchestrator = _orchestrator(tmp_path)
    orchestrator.init("按 design.md 实现 Python 包并运行 pytest")
    orchestrator._state.current_stage = "project_setup"
    orchestrator._state.missing_project_capabilities = ["setup_gate:test"]

    instruction = orchestrator.build_action()["instruction"]

    assert "设计明确要求 pytest" in instruction
    assert "No module named pytest" in instruction
    assert 'dev = ["pytest"]' in instruction
    assert "uv sync --dev --project ." in instruction
    assert "不得把 pytest 强加给标准库测试或零开发依赖设计" in instruction


def test_python_packaging_gap_action_explains_the_deterministic_repair(
    tmp_path: Path,
) -> None:
    orchestrator = _orchestrator(tmp_path)
    orchestrator.init("实现 Python voice package")
    orchestrator._state.current_stage = "project_setup"
    orchestrator._state.missing_project_capabilities = ["python_packaging"]

    action = orchestrator.build_action()

    assert "PEP 517" in action["instruction"]
    assert "build-system" in action["instruction"]
    assert "uv build" in action["instruction"]
    assert '`requires = ["hatchling"]`' in action["instruction"]
    assert '`build-backend = "hatchling.build"`' in action["instruction"]
    assert "前者是安装包名，后者是模块路径" in action["instruction"]
    assert "不得把 `hatchling.build` 写入 requires" in action["instruction"]
    assert "精确 `include` 白名单" in action["instruction"]
    assert "`[tool.hatchling...]` 不会配置 Hatchling" in action["instruction"]
    assert '`packages = ["src/<package>"]`' in action["instruction"]
    assert '`include = ["src/", "tests/", "pyproject.toml"]`' in action["instruction"]
    assert "不要把源码根 `src` 缩窄为 `src/<包名>`" in action["instruction"]
    assert "不得只列单个源文件" in action["instruction"]
    assert "经检查完整的 sdist 排除项" in action["instruction"]
    assert "project_setup_completed" in action["instruction"]


def test_planned_python_package_requires_setup_before_developer(
    tmp_path: Path,
) -> None:
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "main.py").write_text("VALUE = 1\n", encoding="utf-8")
    (tmp_path / "pyproject.toml").write_text(
        "[project]\nname='demo'\nversion='0.1.0'\n"
        "[tool.pytest.ini_options]\ntestpaths=['tests']\n",
        encoding="utf-8",
    )
    orchestrator = _orchestrator(tmp_path)
    assert orchestrator.init("实现 Python 包")["action"] == "architect"
    batches = [{
        "batch_id": "package-batch",
        "design_section": "Package",
        "component": "DemoPackage",
        "depends_on": [],
        "tasks": [{
            "id": "package-task",
            "description": "实现 Python 包",
            "file_targets": ["src/demo/__init__.py", "src/demo/core.py"],
        }],
    }]
    orchestrator._state.batch_plan = batches
    orchestrator._batch_state = BatchState.from_batch_plan(batches)
    orchestrator._plan = tasks_from_batch_plan(batches, "实现 Python 包")
    orchestrator._advance_stage("developer")

    action = orchestrator.build_action()

    assert action["action"] == "project_setup_required"
    assert action["stage"] == "project_setup"
    assert action["missing_capabilities"] == ["python_packaging"]
    assert orchestrator._state.current_stage == "project_setup"
    assert orchestrator._state.project_setup_baseline_hashes["src/main.py"] == (
        hashlib.sha256(b"VALUE = 1\n").hexdigest()
    )
    orchestrator._state.batch_state_json = orchestrator._batch_state.to_json()
    recovered = _EnvelopeTestOrchestrator._restore_loaded_state(
        tmp_path,
        state=orchestrator._state.to_dict(),
        active_action=action,
        gate_runner=lambda gate_names, project_root: {
            name: MagicMock(passed=True, message="ok") for name in gate_names
        },
        guardrail=MagicMock(check=MagicMock(return_value=MagicMock(action="pass"))),
    )
    assert recovered.active_action_snapshot()["message_id"] == action["message_id"]

    (tmp_path / "src" / "demo").mkdir()
    (tmp_path / "src" / "demo" / "__init__.py").write_text("", encoding="utf-8")
    (tmp_path / "pyproject.toml").write_text(
        "[build-system]\nrequires=['hatchling']\n"
        "build-backend='hatchling.build'\n"
        "[project]\nname='demo'\nversion='0.1.0'\n"
        "[tool.hatch.build.targets.wheel]\npackages=['src/demo']\n"
        "[tool.hatch.build.targets.sdist]\n"
        "exclude=['/.ae-state','/.ae-runtime','/.venv','/dist','/build','/_scratch','/**/__pycache__']\n"
        "[tool.pytest.ini_options]\ntestpaths=['tests']\n",
        encoding="utf-8",
    )
    resumed = recovered.tick_dict({
        "stage": "project_setup",
        "result_type": "project_setup_completed",
        "artifacts": ["pyproject.toml", "src/demo/__init__.py"],
    })

    assert resumed["action"] == "developer"
    assert resumed["stage"] == "developer"
    assert resumed["batch_id"] == "package-batch"
    assert recovered._state.current_stage == "developer"


def test_architect_created_unplanned_package_is_rechecked_before_developer(
    tmp_path: Path,
) -> None:
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "main.py").write_text("VALUE = 1\n", encoding="utf-8")
    (tmp_path / "pyproject.toml").write_text(
        "[project]\nname='demo'\nversion='0.1.0'\n"
        "[tool.pytest.ini_options]\ntestpaths=['tests']\n",
        encoding="utf-8",
    )
    orchestrator = _orchestrator(tmp_path)
    assert orchestrator.init("实现 Python 包")["action"] == "architect"
    package = tmp_path / "src" / "demo"
    package.mkdir()
    (package / "__init__.py").write_text("", encoding="utf-8")
    batches = [{
        "batch_id": "package-batch",
        "design_section": "Package",
        "component": "DemoPackage",
        "depends_on": [],
        "tasks": [{
            "id": "package-task",
            "description": "实现 Python 包",
            "file_targets": ["src/demo/core.py"],
        }],
    }]
    orchestrator._state.batch_plan = batches
    orchestrator._batch_state = BatchState.from_batch_plan(batches)
    orchestrator._plan = tasks_from_batch_plan(batches, "实现 Python 包")
    orchestrator._advance_stage("developer")

    action = orchestrator.build_action()

    assert action["action"] == "project_setup_required"
    assert action["missing_capabilities"] == ["python_packaging"]
    assert action["stage"] == "project_setup"


def test_planned_python_package_with_valid_build_mapping_skips_setup(
    tmp_path: Path,
) -> None:
    package = tmp_path / "src" / "demo"
    package.mkdir(parents=True)
    (package / "__init__.py").write_text("", encoding="utf-8")
    (tmp_path / "pyproject.toml").write_text(
        "[build-system]\nrequires=['hatchling']\n"
        "build-backend='hatchling.build'\n"
        "[project]\nname='demo'\nversion='0.1.0'\n"
        "[tool.hatch.build.targets.wheel]\npackages=['src/demo']\n"
        "[tool.hatch.build.targets.sdist]\n"
        "exclude=['/.ae-state','/.ae-runtime','/.venv','/dist','/build',"
        "'/_scratch','/**/__pycache__']\n"
        "[tool.pytest.ini_options]\ntestpaths=['tests']\n",
        encoding="utf-8",
    )
    orchestrator = _orchestrator(tmp_path)
    assert orchestrator.init("实现 Python 包")["action"] == "architect"
    batches = [{
        "batch_id": "package-batch",
        "design_section": "Package",
        "component": "DemoPackage",
        "depends_on": [],
        "tasks": [{
            "id": "package-task",
            "description": "实现 Python 包",
            "file_targets": ["src/demo/core.py"],
        }],
    }]
    orchestrator._state.batch_plan = batches
    orchestrator._batch_state = BatchState.from_batch_plan(batches)
    orchestrator._plan = tasks_from_batch_plan(batches, "实现 Python 包")
    orchestrator._advance_stage("developer")

    action = orchestrator.build_action()

    assert action["action"] == "developer"
    assert action["stage"] == "developer"
    assert orchestrator._state.current_stage == "developer"


def test_unverified_setup_result_keeps_setup_stage(tmp_path: Path) -> None:
    orchestrator = _orchestrator(tmp_path)
    initial = orchestrator.init("实现一个页面")

    action = orchestrator.tick_dict({
        "stage": "project_setup",
        "result_type": "project_setup_completed",
        "artifacts": ["package.json"],
    })

    assert action["action"] == "project_setup_required"
    assert action["stage"] == "project_setup"
    assert action["feedback"].startswith("PROJECT_SETUP_UNVERIFIED")
    assert action["message_id"] != initial["message_id"]
    assert action["tick"] > initial["tick"]
    assert action["extensions"]["ae"]["execution_control"]["disposition"] == (
        "CONTINUE"
    )


def test_unverified_python_packaging_feedback_names_failed_hatchling_settings(
    tmp_path: Path,
) -> None:
    package = tmp_path / "src" / "canary_math"
    package.mkdir(parents=True)
    (package / "__init__.py").write_text("", encoding="utf-8")
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests" / "test_smoke.py").write_text(
        "def test_setup_smoke():\n    assert True\n",
        encoding="utf-8",
    )
    (tmp_path / "pyproject.toml").write_text(
        "[project]\nname='canary-math'\nversion='0.1.0'\n"
        "[build-system]\nrequires=['hatchling']\n"
        "build-backend='hatchling.build'\n"
        "[tool.auto-engineering.commands]\n"
        "test=['python','-m','pytest']\n"
        "[tool.hatchling]\nexclude=['**/.ae-state']\n",
        encoding="utf-8",
    )
    orchestrator = _orchestrator(tmp_path)
    orchestrator.init("建立 Python 包工程")

    action = orchestrator.tick_dict({
        "stage": "project_setup",
        "result_type": "project_setup_completed",
        "artifacts": [
            "pyproject.toml",
            "src/canary_math/__init__.py",
            "tests/test_smoke.py",
        ],
    })

    assert action["action"] == "project_setup_required"
    assert "安全 include 白名单" in action["feedback"]
    assert "[tool.hatch.build.targets.wheel].packages" in action["feedback"]
    assert orchestrator._state.current_stage == "project_setup"


def test_python_packaging_feedback_names_undeclared_test_root(
    tmp_path: Path,
) -> None:
    package = tmp_path / "src" / "canary_math"
    package.mkdir(parents=True)
    (package / "__init__.py").write_text("", encoding="utf-8")
    (tmp_path / "tests").mkdir()
    (tmp_path / "pyproject.toml").write_text(
        "[build-system]\nrequires=['hatchling']\n"
        "build-backend='hatchling.build'\n"
        "[project]\nname='canary-math'\nversion='0.1.0'\n"
        "[tool.hatch.build.targets.wheel]\npackages=['src/canary_math']\n"
        "[tool.hatch.build.targets.sdist]\n"
        "include=['src/','tests/','pyproject.toml']\n"
        "[tool.pytest.ini_options]\npythonpath=['src']\n",
        encoding="utf-8",
    )
    orchestrator = _orchestrator(tmp_path)
    initial = orchestrator.init("建立 Python 包工程")

    assert "testpaths = [\"tests\"]" in initial["instruction"]
    action = orchestrator.tick_dict({
        "stage": "project_setup",
        "result_type": "project_setup_completed",
        "artifacts": ["pyproject.toml", "src/canary_math/__init__.py", "tests"],
    })

    assert action["action"] == "project_setup_required"
    assert "testpaths = ['tests']" in action["feedback"]


def test_unverified_setup_result_records_core_failure_event(
    tmp_path: Path,
) -> None:
    with SQLiteEventStore(tmp_path / "events.db") as events:
        orchestrator = _EnvelopeTestOrchestrator(
            project_root=tmp_path,
            gate_runner=lambda gate_names, project_root: {
                name: MagicMock(passed=True, message="ok") for name in gate_names
            },
            guardrail=MagicMock(check=MagicMock(return_value=MagicMock(action="pass"))),
            event_store=events,
        )
        initial = orchestrator.init("建立一个最小 Python 项目")

        action = orchestrator.tick_dict({
            "stage": "project_setup",
            "result_type": "project_setup_completed",
            "artifacts": ["pyproject.toml"],
        })

        stream = events.load_stream(initial["thread_id"])
        failures = [
            event for event in stream
            if event.event_type is LoopEventType.PROJECT_SETUP_FAILED
        ]
        next_action = next(
            event for event in stream
            if event.event_type is LoopEventType.ACTION_ISSUED
            and event.payload["action"]["message_id"] == action["message_id"]
        )

    assert len(failures) == 1
    assert failures[0].payload["failure_code"] == "PROJECT_SETUP_UNVERIFIED"
    assert failures[0].payload["source"] == "core_validation"
    assert initial["missing_capabilities"][0] in failures[0].payload["failure_summary"]
    assert len(failures[0].payload["failure_summary"]) <= 512
    assert failures[0].causation_id == "test-result-1"
    assert failures[0].sequence < next_action.sequence


def test_setup_does_not_advance_without_declared_unittest_command(
    tmp_path: Path,
) -> None:
    orchestrator = _orchestrator(tmp_path)
    orchestrator.init("按 design.md 建立零依赖 Python 项目")
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "setup_smoke.py").write_text(
        '"""AE_SETUP_SMOKE: tooling only."""\n', encoding="utf-8",
    )
    tests_root = tmp_path / "tests"
    tests_root.mkdir()
    (tests_root / "test_smoke.py").write_text(
        "import unittest\n\n"
        "class SmokeTest(unittest.TestCase):\n"
        "    def test_runner(self):\n"
        "        self.assertTrue(True)\n",
        encoding="utf-8",
    )
    (tmp_path / "pyproject.toml").write_text(
        "[project]\nname='stdlib-demo'\nversion='0.1.0'\n"
        "requires-python='>=3.11'\ndependencies=[]\n",
        encoding="utf-8",
    )

    action = orchestrator.tick_dict({
        "stage": "project_setup",
        "result_type": "project_setup_completed",
        "artifacts": ["pyproject.toml", "src", "tests"],
    })

    assert action["action"] == "project_setup_required"
    assert action["stage"] == "project_setup"
    assert action["missing_capabilities"] == ["test_command"]
    assert action["feedback"].startswith("PROJECT_SETUP_UNVERIFIED")


def test_setup_runs_declared_unittest_gate_before_advancing(
    tmp_path: Path,
) -> None:
    seen_gates: list[str] = []

    def gate_runner(gate_names, project_root):
        seen_gates.extend(gate_names)
        return {
            name: MagicMock(passed=True, message="ok") for name in gate_names
        }

    guardrail = MagicMock()
    guardrail.check.return_value = MagicMock(action="pass")
    orchestrator = _EnvelopeTestOrchestrator(
        project_root=tmp_path,
        gate_runner=gate_runner,
        guardrail=guardrail,
    )
    orchestrator.init("按 design.md 建立零依赖 Python 项目")
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "setup_smoke.py").write_text(
        '"""AE_SETUP_SMOKE: tooling only."""\n', encoding="utf-8",
    )
    tests_root = tmp_path / "tests"
    tests_root.mkdir()
    (tests_root / "test_smoke.py").write_text(
        "import unittest\n\n"
        "class SmokeTest(unittest.TestCase):\n"
        "    def test_runner(self):\n"
        "        self.assertTrue(True)\n",
        encoding="utf-8",
    )
    command = [
        ".venv/bin/python", "-m", "unittest", "discover", "-s", "tests", "-v",
    ]
    (tmp_path / "pyproject.toml").write_text(
        "[project]\nname='stdlib-demo'\nversion='0.1.0'\n"
        "requires-python='>=3.11'\ndependencies=[]\n"
        "[tool.auto-engineering.commands]\n"
        f"test={json.dumps(command)}\n",
        encoding="utf-8",
    )

    action = orchestrator.tick_dict({
        "stage": "project_setup",
        "result_type": "project_setup_completed",
        "artifacts": ["pyproject.toml", "src", "tests"],
    })

    assert action["action"] == "architect"
    assert "test" in seen_gates
    assert orchestrator._project_profile_resolution is not None
    assert orchestrator._project_profile_resolution.profile is not None
    assert orchestrator._project_profile_resolution.profile.commands["test"] == (
        tuple(command)
    )


def test_repeated_setup_failure_enters_recoverable_resource_wait(
    tmp_path: Path,
) -> None:
    orchestrator = _orchestrator(tmp_path)
    orchestrator.init("实现一个页面")
    result = {
        "stage": "project_setup",
        "result_type": "project_setup_completed",
        "artifacts": [],
    }

    first_retry = orchestrator.tick_dict(result)
    second_retry = orchestrator.tick_dict(result)
    exhausted = orchestrator.tick_dict(result)

    assert first_retry["action"] == "project_setup_required"
    assert second_retry["action"] == "project_setup_required"
    assert exhausted["action"] == "resource_wait"
    assert exhausted["reason_code"] == "PROJECT_SETUP_RETRY_EXHAUSTED"
    assert exhausted["retry_stage"] == "project_setup"
    assert exhausted["active_action_message_id"]
    assert orchestrator._state.project_setup_failure_streak == 3


def test_setup_result_after_resource_wait_is_read_only_even_if_failure_is_malformed(
    tmp_path: Path,
) -> None:
    orchestrator = _orchestrator(tmp_path)
    orchestrator.init("实现一个页面")
    for _ in range(3):
        orchestrator.tick_dict({
            "stage": "project_setup",
            "result_type": "project_setup_completed",
            "artifacts": [],
        })

    waiting = orchestrator._active_action
    assert waiting is not None
    assert waiting["action"] == "resource_wait"
    failure = orchestrator.tick_dict({
        "stage": "project_setup",
        "result_type": "project_setup_failed",
        "artifacts": [],
        "failure_code": "model-guessed-code",
        "failure_summary": "宿主在等待边界重复提交了失败摘要",
        "attempts_in_action": 99,
    })

    assert failure["action"] == "resource_wait"
    assert failure["reason_code"] == "PROJECT_SETUP_RETRY_EXHAUSTED"
    assert failure["message_id"] == waiting["message_id"]
    assert orchestrator._state.project_setup_failure_streak == 3


def test_unchanged_setup_completion_after_resource_wait_stays_waiting(
    tmp_path: Path,
) -> None:
    """未改变项目输入时，completed 不能绕过 Core 的重试上限。"""
    orchestrator = _orchestrator(tmp_path)
    orchestrator.init("实现一个页面")
    for _ in range(3):
        orchestrator.tick_dict({
            "stage": "project_setup",
            "result_type": "project_setup_completed",
            "artifacts": [],
        })

    waiting = orchestrator._active_action
    assert waiting is not None
    repeated = orchestrator.tick_dict({
        "stage": "project_setup",
        "result_type": "project_setup_completed",
        "artifacts": [],
    })

    assert repeated["action"] == "resource_wait"
    assert repeated["reason_code"] == "PROJECT_SETUP_RETRY_EXHAUSTED"
    assert repeated["message_id"] == waiting["message_id"]
    assert orchestrator._state.project_setup_failure_streak == 3


def test_setup_wait_fingerprint_is_persisted_as_project_state(
    tmp_path: Path,
) -> None:
    """恢复闸门必须跨进程由 EventStore 保留，而非只依赖内存。"""
    with SQLiteEventStore(tmp_path / "events.db") as events:
        orchestrator = _EnvelopeTestOrchestrator(
            project_root=tmp_path,
            gate_runner=lambda gate_names, project_root: {
                name: MagicMock(passed=True, message="ok") for name in gate_names
            },
            guardrail=MagicMock(check=MagicMock(return_value=MagicMock(action="pass"))),
            event_store=events,
        )
        initial = orchestrator.init("实现一个页面")
        for _ in range(3):
            orchestrator.tick_dict({
                "stage": "project_setup",
                "result_type": "project_setup_completed",
                "artifacts": [],
            })

        projected = events.load_projection(initial["thread_id"])
        assert projected is not None
        assert projected.project_setup_failure_fingerprint
        assert projected.project_setup_failure_fingerprint == (
            orchestrator._state.project_setup_failure_fingerprint
        )


def test_setup_baseline_content_hashes_are_persisted_at_init(
    tmp_path: Path,
) -> None:
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "main.py").write_text(
        "def existing(): return 1\n", encoding="utf-8"
    )
    (tmp_path / ".ae-state").mkdir()
    with SQLiteEventStore(tmp_path / ".ae-state" / "events.db") as events:
        orchestrator = _EnvelopeTestOrchestrator(
            project_root=tmp_path,
            gate_runner=lambda gate_names, project_root: {},
            guardrail=MagicMock(
                check=MagicMock(return_value=MagicMock(action="pass"))
            ),
            event_store=events,
        )
        initial = orchestrator.init("实现一个页面")

        projected = events.load_projection(initial["thread_id"])
        expected = hashlib.sha256(b"def existing(): return 1\n").hexdigest()
        assert projected is not None
        assert projected.project_setup_baseline_hashes == {
            "src/main.py": expected,
        }


def test_invalid_setup_completion_after_resource_wait_returns_repair_action(
    tmp_path: Path,
) -> None:
    """资源恢复后的无效完成声明必须暴露可执行修复，而不能回显旧等待。"""
    orchestrator = _orchestrator(tmp_path)
    orchestrator.init("实现一个页面")
    for _ in range(3):
        orchestrator.tick_dict({
            "stage": "project_setup",
            "result_type": "project_setup_completed",
            "artifacts": [],
        })

    waiting = orchestrator._active_action
    assert waiting is not None
    assert waiting["action"] == "resource_wait"

    (tmp_path / "src").mkdir()
    (tmp_path / "package.json").write_text(json.dumps({
        "scripts": {
            "build": "node -e \"console.log('build passed')\"",
            "lint": "node -e \"console.log('lint passed')\"",
            "test": "node -e \"console.log('test passed')\"",
            "typecheck": "node -e \"console.log('typecheck passed')\"",
        },
        "devDependencies": {"typescript": "^5.0.0"},
    }), encoding="utf-8")
    (tmp_path / "tsconfig.json").write_text(
        json.dumps({"compilerOptions": {"noEmit": True}}),
        encoding="utf-8",
    )
    (tmp_path / "src/index.ts").write_text("export {};\n", encoding="utf-8")

    repaired = orchestrator.tick_dict({
        "stage": "project_setup",
        "result_type": "project_setup_completed",
        "artifacts": ["package.json", "tsconfig.json", "src/index.ts"],
    })

    assert repaired["action"] == "project_setup_required"
    assert repaired["stage"] == "project_setup"
    assert repaired["message_id"] != waiting["message_id"]
    assert repaired["feedback"].startswith("PROJECT_SETUP_SCOPE_VIOLATION")
    assert orchestrator._state.project_setup_failure_streak == 3


def test_reported_setup_failure_is_observable_and_issues_next_action(
    tmp_path: Path,
) -> None:
    orchestrator = _orchestrator(tmp_path)
    initial = orchestrator.init("实现一个页面")

    action = orchestrator.tick_dict({
        "stage": "project_setup",
        "result_type": "project_setup_failed",
        "artifacts": [],
        "failure_code": "PROJECT_SETUP_BUILD_FAILED",
        "failure_summary": "构建产物包含绝对路径 symlink",
        "attempts_in_action": 2,
    })

    assert action["action"] == "project_setup_required"
    assert action["feedback"].startswith("PROJECT_SETUP_REPORTED_FAILURE")
    assert action["setup_failure_streak"] == 1
    assert action["message_id"] != initial["message_id"]
    assert orchestrator._state.project_setup_failure_streak == 1


def test_reported_setup_failure_rejects_unbounded_in_action_attempts(
    tmp_path: Path,
) -> None:
    orchestrator = _orchestrator(tmp_path)
    orchestrator.init("实现一个页面")

    action = orchestrator.tick_dict({
        "stage": "project_setup",
        "result_type": "project_setup_failed",
        "artifacts": [],
        "failure_code": "PROJECT_SETUP_BUILD_FAILED",
        "failure_summary": "仍然失败",
        "attempts_in_action": 3,
    })

    assert action["action"] == "error"
    assert action["error_code"] == "RESULT_VALIDATION_ERROR"
    assert orchestrator._state.project_setup_failure_streak == 0


def test_reported_setup_failure_requires_stable_code_and_bounded_summary(
    tmp_path: Path,
) -> None:
    orchestrator = _orchestrator(tmp_path)
    orchestrator.init("实现一个页面")

    action = orchestrator.tick_dict({
        "stage": "project_setup",
        "result_type": "project_setup_failed",
        "artifacts": [],
        "failure_code": "arbitrary-error",
        "failure_summary": "x" * 513,
        "attempts_in_action": 2,
    })

    assert action["action"] == "error"
    assert action["error_code"] == "RESULT_VALIDATION_ERROR"


def test_verified_setup_result_reprobes_and_continues(tmp_path: Path) -> None:
    orchestrator = _orchestrator(tmp_path)
    orchestrator.init("实现一个页面")
    (tmp_path / "src").mkdir()
    (tmp_path / "package-lock.json").write_text("{}", encoding="utf-8")
    (tmp_path / "package.json").write_text(
        json.dumps({"scripts": {"test": "vitest run"}}),
        encoding="utf-8",
    )

    action = orchestrator.tick_dict({
        "stage": "project_setup",
        "result_type": "project_setup_completed",
        "artifacts": ["package.json", "src"],
    })

    assert action["action"] == "architect"
    assert action["stage"] == "architect"
    assert orchestrator._state.project_profile_id.startswith("sha256:")
    assert orchestrator._state.missing_project_capabilities == []


def test_verified_setup_commits_stage_transition_with_event_store(
    tmp_path: Path,
) -> None:
    """真跑路径必须以 StageAdvanced 拥有 setup→architect 投影变化。"""
    with SQLiteEventStore(tmp_path / "events.db") as events:
        orchestrator = _EnvelopeTestOrchestrator(
            project_root=tmp_path,
            gate_runner=lambda gate_names, project_root: {
                name: MagicMock(passed=True, message="ok")
                for name in gate_names
            },
            event_store=events,
        )
        initial = orchestrator.init("实现一个页面")
        (tmp_path / "src").mkdir()
        (tmp_path / "package-lock.json").write_text("{}", encoding="utf-8")
        (tmp_path / "package.json").write_text(
            json.dumps({"scripts": {"test": "vitest run"}}),
            encoding="utf-8",
        )

        action = orchestrator.tick_dict({
            "stage": "project_setup",
            "result_type": "project_setup_completed",
            "artifacts": ["package.json", "src"],
        })

        assert action["action"] == "architect"
        stream = events.load_stream(initial["thread_id"])
        expected_types = (
            LoopEventType.RESULT_ACCEPTED,
            LoopEventType.PROJECT_SETUP_COMPLETED,
            LoopEventType.STAGE_ADVANCED,
            LoopEventType.ACTION_ISSUED,
        )
        assert [
            event.event_type
            for event in stream
            if event.event_type in expected_types
        ][-4:] == list(expected_types)
        assert events.load_projection(initial["thread_id"]).current_stage == (
            "architect"
        )


def test_restored_setup_result_does_not_drift_profile_projection(
    tmp_path: Path,
) -> None:
    """跨进程恢复重探测 Profile 不得把未提交内存状态混入 Tick。"""
    with SQLiteEventStore(tmp_path / "events.db") as events:
        def gate_runner(gate_names, project_root):
            return {
                name: MagicMock(passed=True, message="ok")
                for name in gate_names
            }
        first = _EnvelopeTestOrchestrator(
            project_root=tmp_path,
            gate_runner=gate_runner,
            event_store=events,
        )
        initial = first.init("实现一个页面")
        (tmp_path / "src").mkdir()
        (tmp_path / "src" / "business.py").write_text(
            "def business_feature(): pass\n", encoding="utf-8"
        )
        (tmp_path / "package-lock.json").write_text("{}", encoding="utf-8")
        (tmp_path / "package.json").write_text(
            '{"scripts":{"test":"vitest run"}}',
            encoding="utf-8",
        )

        restored = _EnvelopeTestOrchestrator.restore_from_event_store(
            tmp_path,
            event_store=events,
            thread_id=initial["thread_id"],
            gate_runner=gate_runner,
        )

        action = restored.tick_dict({
            "stage": "project_setup",
            "result_type": "project_setup_completed",
            "artifacts": ["package.json", "src"],
        })

        assert action["action"] == "project_setup_required"
        assert action["feedback"].startswith("PROJECT_SETUP_SCOPE_VIOLATION")
        projected = events.load_projection(initial["thread_id"])
        assert projected is not None
        assert projected.project_profile == restored._state.project_profile
        assert projected.project_profile_id == restored._state.project_profile_id


def test_failed_setup_commits_only_new_setup_action_without_stage_advance(
    tmp_path: Path,
) -> None:
    with SQLiteEventStore(tmp_path / "events.db") as events:
        orchestrator = _EnvelopeTestOrchestrator(
            project_root=tmp_path,
            gate_runner=lambda gate_names, project_root: {
                name: MagicMock(
                    passed=True,
                    message="ok",
                    not_applicable=False,
                    advisory=False,
                )
                for name in gate_names
            },
            event_store=events,
        )
        initial = orchestrator.init("实现一个页面")

        action = orchestrator.tick_dict({
            "stage": "project_setup",
            "result_type": "project_setup_completed",
            "artifacts": ["package.json"],
        })

        assert action["action"] == "project_setup_required"
        stream = events.load_stream(initial["thread_id"])
        assert sum(
            event.event_type is LoopEventType.ACTION_ISSUED for event in stream
        ) == 2
        assert not any(
            event.event_type in {
                LoopEventType.PROJECT_SETUP_COMPLETED,
                LoopEventType.STAGE_ADVANCED,
            }
            for event in stream
        )
        assert events.load_projection(initial["thread_id"]).current_stage == (
            "project_setup"
        )
        assert events.load_projection(initial["thread_id"]).project_setup_failure_streak == 1


def test_reported_setup_failure_is_persisted_as_a_domain_fact(
    tmp_path: Path,
) -> None:
    with SQLiteEventStore(tmp_path / "events.db") as events:
        orchestrator = _EnvelopeTestOrchestrator(
            project_root=tmp_path,
            gate_runner=lambda gate_names, project_root: {},
            guardrail=MagicMock(check=MagicMock(return_value=MagicMock(action="pass"))),
            event_store=events,
        )
        initial = orchestrator.init("实现一个页面")
        orchestrator.tick_dict({
            "stage": "project_setup",
            "result_type": "project_setup_failed",
            "artifacts": [],
            "failure_code": "PROJECT_SETUP_BUILD_FAILED",
            "failure_summary": "构建产物包含绝对路径 symlink",
            "attempts_in_action": 2,
        })

        failures = [
            event for event in events.load_stream(initial["thread_id"])
            if event.event_type is LoopEventType.PROJECT_SETUP_FAILED
        ]
        assert len(failures) == 1
        assert failures[0].payload["failure_code"] == "PROJECT_SETUP_BUILD_FAILED"
        assert failures[0].payload["attempts_in_action"] == 2


def test_setup_rejects_new_business_files_before_profile_completion(
    tmp_path: Path,
) -> None:
    orchestrator = _orchestrator(tmp_path)
    orchestrator.init("实现一个页面")
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "business.py").write_text("def run(): pass\n")
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests" / "test_business.py").write_text(
        "def test_business(): assert True\n"
    )
    (tmp_path / "pyproject.toml").write_text(
        "[project]\nname='demo'\nversion='0.1.0'\n"
        "[tool.pytest.ini_options]\ntestpaths=['tests']\n",
        encoding="utf-8",
    )

    action = orchestrator.tick_dict({
        "stage": "project_setup",
        "result_type": "project_setup_completed",
        "artifacts": ["pyproject.toml", "src", "tests"],
    })

    assert action["action"] == "project_setup_required"
    assert action["feedback"].startswith("PROJECT_SETUP_SCOPE_VIOLATION")
    assert action["missing_capabilities"] == [
        "primary_language",
        "source_roots",
        "test_command",
    ]
    assert "business_implementation" not in action["missing_capabilities"]
    assert "business_tests" not in action["missing_capabilities"]


def test_setup_scope_violation_is_persisted_as_core_fact(tmp_path: Path) -> None:
    with SQLiteEventStore(tmp_path / "events.db") as events:
        orchestrator = _EnvelopeTestOrchestrator(
            project_root=tmp_path,
            gate_runner=lambda gate_names, project_root: {},
            guardrail=MagicMock(
                check=MagicMock(return_value=MagicMock(action="pass"))
            ),
            event_store=events,
        )
        initial = orchestrator.init("实现一个页面")
        (tmp_path / "src").mkdir()
        (tmp_path / "src" / "business.py").write_text(
            "def feature():\n    return 1\n", encoding="utf-8"
        )
        (tmp_path / "tests").mkdir()
        (tmp_path / "tests" / "test_business.py").write_text(
            "def test_feature():\n    assert True\n", encoding="utf-8"
        )
        (tmp_path / "pyproject.toml").write_text(
            "[project]\nname = 'scope-canary'\nversion = '0.1.0'\n"
            "requires-python = '>=3.11'\n"
            "[tool.pytest.ini_options]\ntestpaths = ['tests']\n",
            encoding="utf-8",
        )

        action = orchestrator.tick_dict({
            "stage": "project_setup",
            "result_type": "project_setup_completed",
            "artifacts": ["pyproject.toml", "src", "tests"],
        })

        assert action["action"] == "project_setup_required"
        failures = [
            event for event in events.load_stream(initial["thread_id"])
            if event.event_type is LoopEventType.PROJECT_SETUP_FAILED
        ]
        assert len(failures) == 1
        assert failures[0].payload["failure_code"] == (
            "PROJECT_SETUP_SCOPE_VIOLATION"
        )
        assert failures[0].payload["source"] == "core_validation"
        assert "src/business.py" in failures[0].payload["violations"][
            "business_implementation"
        ]
        assert action["missing_capabilities"] == [
            "primary_language",
            "source_roots",
            "test_command",
        ]


def test_setup_scope_violation_is_not_exposed_as_impossible_capability(
    tmp_path: Path,
) -> None:
    """越界事实不能被投影成 Setup 必须完成的业务能力。"""
    orchestrator = _orchestrator(tmp_path)
    orchestrator.init("实现一个页面")
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "feature.py").write_text(
        "def feature():\n    return 'business'\n", encoding="utf-8"
    )
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests" / "test_feature.py").write_text(
        "def test_feature():\n    assert True\n", encoding="utf-8"
    )
    (tmp_path / "pyproject.toml").write_text(
        "[project]\nname='scope-contract'\nversion='0.1.0'\n"
        "[tool.pytest.ini_options]\ntestpaths=['tests']\n",
        encoding="utf-8",
    )

    action = orchestrator.tick_dict({
        "stage": "project_setup",
        "result_type": "project_setup_completed",
        "artifacts": ["pyproject.toml", "src", "tests"],
    })

    assert action["feedback"].startswith("PROJECT_SETUP_SCOPE_VIOLATION")
    assert "setup_scope:business_implementation" not in (
        action["missing_capabilities"]
    )
    assert "setup_scope:business_tests" not in action["missing_capabilities"]
    assert "不得通过实现业务代码来满足" in action["feedback"]


def test_setup_test_root_wins_when_it_overlaps_source_root(tmp_path: Path) -> None:
    """前端测试根常与 src 重叠，smoke test 不得被报成业务源码。"""
    orchestrator = _orchestrator(tmp_path)
    orchestrator.init("实现一个页面")
    (tmp_path / "src" / "smoke").mkdir(parents=True)
    (tmp_path / "src" / "smoke" / "toolchain.test.ts").write_text(
        "import { describe, it, expect } from 'vitest'\n"
        "describe('smoke', () => it('works', () => expect(true).toBe(true)))\n",
        encoding="utf-8",
    )

    profile = SimpleNamespace(source_roots=("src",), test_roots=("src",))
    assert orchestrator._project_setup_scope_violations(profile) == {}


def test_setup_scope_allows_python_smoke_test_with_future_annotations(
    tmp_path: Path,
) -> None:
    """标准 __future__ 声明不应让空工具链 smoke 被当成业务测试。"""
    orchestrator = _orchestrator(tmp_path)
    orchestrator.init("按 design.md 建立最小 Python 工程")
    tests = tmp_path / "tests"
    tests.mkdir()
    (tests / "test_smoke.py").write_text(
        "from __future__ import annotations\n\n"
        "def test_smoke():\n    pass\n",
        encoding="utf-8",
    )

    profile = SimpleNamespace(source_roots=("src",), test_roots=("tests",))
    assert orchestrator._project_setup_scope_violations(profile) == {}


def test_setup_scope_allows_test_typescript_config_but_rejects_business_test(
    tmp_path: Path,
) -> None:
    orchestrator = _orchestrator(tmp_path)
    orchestrator.init("实现一个页面")
    tests = tmp_path / "tests"
    tests.mkdir()
    (tests / "tsconfig.json").write_text(
        '{"compilerOptions":{"noEmit":true},"include":["**/*.ts"]}\n',
        encoding="utf-8",
    )
    (tests / "feature.test.ts").write_text(
        "test('feature', () => expect(true).toBe(true))\n", encoding="utf-8"
    )

    profile = SimpleNamespace(source_roots=("src",), test_roots=("tests",))
    assert orchestrator._project_setup_scope_violations(profile) == {
        "business_tests": ["tests/feature.test.ts"],
    }


def test_setup_recognizes_nested_conventional_test_root(tmp_path: Path) -> None:
    """src/__tests__ 是常见布局，即使 Profile 尚未显式声明也应识别。"""
    orchestrator = _orchestrator(tmp_path)
    orchestrator.init("实现一个页面")
    test_file = tmp_path / "src" / "__tests__" / "smoke.test.ts"
    test_file.parent.mkdir(parents=True)
    test_file.write_text(
        "import { describe, it, expect } from 'vitest'\n"
        "describe('smoke', () => it('works', () => expect(true).toBe(true)))\n",
        encoding="utf-8",
    )

    profile = SimpleNamespace(source_roots=("src",), test_roots=())
    assert orchestrator._project_setup_scope_violations(profile) == {}


def test_setup_recognizes_test_files_inside_source_root_without_declared_test_root(
    tmp_path: Path,
) -> None:
    """Vite/Vitest 常见的 src/*.test.ts 与 setupTests.ts 不得被误报为业务源码。"""
    orchestrator = _orchestrator(tmp_path)
    orchestrator.init("实现一个页面")
    src = tmp_path / "src"
    src.mkdir()
    (src / "setupTests.ts").write_text(
        "import '@testing-library/jest-dom/vitest'\n", encoding="utf-8"
    )
    (src / "smoke.test.ts").write_text(
        "import { describe, it, expect } from 'vitest'\n"
        "describe('toolchain smoke', () => it('works', () => expect(true).toBe(true)))\n",
        encoding="utf-8",
    )

    profile = SimpleNamespace(source_roots=("src",), test_roots=())
    assert orchestrator._project_setup_scope_violations(profile) == {}


def test_setup_allows_smoke_test_importing_setup_safe_entry(tmp_path: Path) -> None:
    """Smoke 可验证 setup-safe 入口，但不能因此放行业务模块。"""
    orchestrator = _orchestrator(tmp_path)
    orchestrator.init("实现一个页面")
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "index.ts").write_text(
        "// SETUP SMOKE: placeholder entry\nexport function hello() { return 'setup' }\n",
        encoding="utf-8",
    )
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests" / "smoke.test.ts").write_text(
        "import { describe, expect, it } from 'vitest'\n"
        "import { hello } from '../src/index'\n"
        "describe('toolchain smoke', () => it('works', () => expect(hello()).toBe('setup')))\n",
        encoding="utf-8",
    )

    profile = SimpleNamespace(source_roots=("src",), test_roots=("tests",))
    assert orchestrator._project_setup_scope_violations(profile) == {}


def test_setup_rejects_source_root_test_that_imports_business_module(
    tmp_path: Path,
) -> None:
    """仅凭 .test.ts 后缀不能放行导入业务模块的业务测试。"""
    orchestrator = _orchestrator(tmp_path)
    orchestrator.init("实现一个页面")
    src = tmp_path / "src"
    src.mkdir()
    (src / "smoke.test.ts").write_text(
        "import { cloneVoice } from './voice-clone'\n"
        "test('business', () => cloneVoice())\n",
        encoding="utf-8",
    )

    profile = SimpleNamespace(source_roots=("src",), test_roots=())
    assert orchestrator._project_setup_scope_violations(profile) == {
        "business_tests": ["src/smoke.test.ts"],
    }


def test_setup_allows_project_metadata_and_minimal_smoke_files(
    tmp_path: Path,
) -> None:
    orchestrator = _orchestrator(tmp_path)
    orchestrator.init("实现一个页面")
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "__init__.py").write_text("", encoding="utf-8")
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests" / "test_smoke.py").write_text(
        "def test_smoke(): assert True\n", encoding="utf-8"
    )
    (tmp_path / "pyproject.toml").write_text(
        "[build-system]\nrequires=['hatchling']\n"
        "build-backend='hatchling.build'\n"
        "[project]\nname='demo'\nversion='0.1.0'\n"
        "[tool.hatch.build.targets.wheel]\npackages=['src']\n"
        "[tool.hatch.build.targets.sdist]\n"
        "exclude=['/.ae-state','/.ae-runtime','/.venv','/dist','/build','/_scratch','/**/__pycache__']\n"
        "[tool.pytest.ini_options]\ntestpaths=['tests']\n",
        encoding="utf-8",
    )

    action = orchestrator.tick_dict({
        "stage": "project_setup",
        "result_type": "project_setup_completed",
        "artifacts": ["pyproject.toml", "src", "tests"],
    })

    assert action["action"] == "architect"


def test_setup_allows_node_test_smoke_without_business_imports(tmp_path: Path) -> None:
    """Node 项目的纯工具链 smoke 也不应被误判为业务测试。"""
    orchestrator = _orchestrator(tmp_path)
    orchestrator.init("实现一个页面")
    (tmp_path / "src").mkdir()
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests" / "test_smoke.js").write_text(
        "test('toolchain smoke', () => expect(true).toBe(true));\n",
        encoding="utf-8",
    )

    profile = SimpleNamespace(source_roots=("src",), test_roots=("tests",))
    assert orchestrator._project_setup_scope_violations(profile) == {}


def test_setup_ignores_gitkeep_used_to_materialize_empty_source_root(
    tmp_path: Path,
) -> None:
    """空源码根的目录占位文件不能被误报为业务实现。"""
    orchestrator = _orchestrator(tmp_path)
    orchestrator.init("实现一个页面")
    src = tmp_path / "src"
    src.mkdir()
    (src / ".gitkeep").write_text("", encoding="utf-8")

    profile = SimpleNamespace(source_roots=("src",), test_roots=())
    assert orchestrator._project_setup_scope_violations(profile) == {}


def test_setup_snapshot_prunes_runtime_state_when_source_root_is_project_root(
    tmp_path: Path,
) -> None:
    """声明 ``.`` 为源码根时也不得递归历史运行证据。"""
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "main.py").write_text("print('ok')\n", encoding="utf-8")
    (tmp_path / ".ae-state" / "historical" / "nested").mkdir(parents=True)
    (tmp_path / ".ae-state" / "historical" / "nested" / "artifact.py").write_text(
        "should_not_be_scanned = True\n",
        encoding="utf-8",
    )
    profile = SimpleNamespace(
        evidence=(),
        source_roots=(".",),
        test_roots=(),
    )
    owner = SimpleNamespace(project_root=tmp_path)

    assert project_setup_snapshot_files(owner, profile) == ["src/main.py"]


def test_setup_snapshot_excludes_metadata_even_when_profile_evidence_references_it(
    tmp_path: Path,
) -> None:
    """ProjectProfile evidence 不能绕过文件遍历对 egg-info 的过滤。"""
    source = tmp_path / "src" / "main.py"
    metadata = tmp_path / "src" / "tagkit.egg-info" / "PKG-INFO"
    source.parent.mkdir(parents=True)
    metadata.parent.mkdir(parents=True)
    source.write_text("print('ok')\n", encoding="utf-8")
    metadata.write_text("generated metadata\n", encoding="utf-8")
    profile = SimpleNamespace(
        evidence=(SimpleNamespace(source="src/tagkit.egg-info/PKG-INFO"),),
        source_roots=("src",),
        test_roots=(),
    )
    owner = SimpleNamespace(project_root=tmp_path)

    assert project_setup_snapshot_files(owner, profile) == ["src/main.py"]


def test_setup_snapshot_excludes_single_file_package_metadata(
    tmp_path: Path,
) -> None:
    """文件形态的 egg-info 也属于构建产物，不得进入 Setup 快照。"""
    source = tmp_path / "src" / "main.py"
    metadata = tmp_path / "src" / "tagkit.egg-info"
    dist_metadata = tmp_path / "src" / "tagkit.dist-info"
    source.parent.mkdir(parents=True)
    source.write_text("print('ok')\n", encoding="utf-8")
    metadata.write_text("generated metadata\n", encoding="utf-8")
    dist_metadata.write_text("generated metadata\n", encoding="utf-8")
    profile = SimpleNamespace(
        evidence=(),
        source_roots=("src",),
        test_roots=(),
    )
    owner = SimpleNamespace(project_root=tmp_path)

    snapshot = project_setup_snapshot_files(owner, profile)
    assert snapshot == ["src/main.py"]

    def build_gate(_gate_names, _project_root):
        metadata.write_text("rewritten build metadata\n", encoding="utf-8")
        dist_metadata.write_text("rewritten build metadata\n", encoding="utf-8")
        return {"test": {"passed": True, "message": "ok"}}

    results, _ = TickGateRunner(
        tmp_path,
        gate_runner=build_gate,
    ).run(snapshot, stage="project_setup")

    assert results["test"]["passed"] is True


def test_setup_allows_toolchain_smoke_using_safe_stdlib_modules(
    tmp_path: Path,
) -> None:
    """工具链 smoke 可调用受限标准库，但仍不能导入业务模块。"""
    orchestrator = _orchestrator(tmp_path)
    orchestrator.init("实现一个页面")
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "__init__.py").write_text("", encoding="utf-8")
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests" / "test_smoke.py").write_text(
        "import subprocess\n"
        "import sys\n\n"
        "def test_smoke():\n"
        "    assert subprocess.run([sys.executable, '-c', 'import pytest'], check=True).returncode == 0\n",
        encoding="utf-8",
    )
    (tmp_path / "pyproject.toml").write_text(
        "[build-system]\nrequires=['hatchling']\n"
        "build-backend='hatchling.build'\n"
        "[project]\nname='demo'\nversion='0.1.0'\n"
        "[tool.hatch.build.targets.wheel]\npackages=['src']\n"
        "[tool.hatch.build.targets.sdist]\n"
        "exclude=['/.ae-state','/.ae-runtime','/.venv','/dist','/build','/_scratch','/**/__pycache__']\n"
        "[tool.pytest.ini_options]\ntestpaths=['tests']\n",
        encoding="utf-8",
    )

    action = orchestrator.tick_dict({
        "stage": "project_setup",
        "result_type": "project_setup_completed",
        "artifacts": ["pyproject.toml", "src", "tests"],
    })

    assert action["action"] == "architect"


def test_setup_allows_marked_node_minimal_smoke_entry(tmp_path: Path) -> None:
    orchestrator = _orchestrator(tmp_path)
    orchestrator.init("实现一个页面")
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "main.tsx").write_text(
        "// Minimal smoke entry — replaced after architect stage\n"
        "export {};\n",
        encoding="utf-8",
    )
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests" / "smoke.test.ts").write_text(
        "describe('smoke', () => {});\n",
        encoding="utf-8",
    )
    (tmp_path / "package.json").write_text(
        json.dumps({
            "scripts": {"test": "vitest run"},
            "devDependencies": {"typescript": "^5.0.0", "vitest": "^3.0.0"},
        }),
        encoding="utf-8",
    )
    (tmp_path / "tsconfig.json").write_text("{}\n", encoding="utf-8")

    action = orchestrator.tick_dict({
        "stage": "project_setup",
        "result_type": "project_setup_completed",
        "artifacts": ["package.json", "src/main.tsx", "tests/smoke.test.ts"],
    })

    assert action["action"] == "architect"


def test_setup_accepts_explicit_non_business_toolchain_placeholder(
    tmp_path: Path,
) -> None:
    """宿主常用的非业务工具链占位说明不能被误报为业务源码。"""
    orchestrator = _orchestrator(tmp_path)
    orchestrator.init("实现一个页面")
    source = tmp_path / "src"
    source.mkdir()
    (source / "toolchain.ts").write_text(
        "// NON-BUSINESS: Toolchain setup verification placeholder.\n"
        "export const __toolchain_placeholder = true;\n",
        encoding="utf-8",
    )

    profile = SimpleNamespace(source_roots=("src",), test_roots=())
    assert orchestrator._project_setup_scope_violations(profile) == {}


def test_setup_accepts_toolchain_smoke_without_test_suffix(tmp_path: Path) -> None:
    """常见的 toolchain.smoke.ts 命名不应被误判为业务测试。"""
    orchestrator = _orchestrator(tmp_path)
    orchestrator.init("实现一个页面")
    tests = tmp_path / "tests"
    tests.mkdir()
    (tests / "toolchain.smoke.ts").write_text(
        "describe('toolchain', () => { it('loads', () => expect(true).toBe(true)); });\n",
        encoding="utf-8",
    )

    profile = SimpleNamespace(source_roots=("src",), test_roots=("tests",))
    assert orchestrator._project_setup_scope_violations(profile) == {}


def test_setup_allows_bounded_vite_bootstrap_placeholders(tmp_path: Path) -> None:
    orchestrator = _orchestrator(tmp_path)
    orchestrator.init("实现一个页面")
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "main.tsx").write_text(
        "import React from 'react'\n"
        "import ReactDOM from 'react-dom/client'\n"
        "import { App } from '../container/App'\n\n"
        "ReactDOM.createRoot(document.getElementById('root')!).render(\n"
        "  <React.StrictMode><App /></React.StrictMode>,\n"
        ")\n",
        encoding="utf-8",
    )
    (tmp_path / "src" / "container").mkdir()
    (tmp_path / "src" / "container" / "App.tsx").write_text(
        "/** [SETUP SMOKE] static bootstrap placeholder */\n"
        "export function App() { return <div id=\"app-root\" data-testid=\"setup-root\">toolchain smoke</div> }\n",
        encoding="utf-8",
    )
    (tmp_path / "src" / "test").mkdir()
    (tmp_path / "src" / "test" / "setup.ts").write_text(
        "import '@testing-library/jest-dom'\n",
        encoding="utf-8",
    )
    (tmp_path / "src" / "vite-env.d.ts").write_text(
        "/// <reference types=\"vite/client\" />\n",
        encoding="utf-8",
    )
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests" / "smoke.test.ts").write_text(
        "describe('smoke', () => {});\n",
        encoding="utf-8",
    )
    (tmp_path / "package.json").write_text(
        json.dumps({"scripts": {"test": "vitest run"}}),
        encoding="utf-8",
    )
    (tmp_path / "tsconfig.json").write_text("{}\n", encoding="utf-8")

    action = orchestrator.tick_dict({
        "stage": "project_setup",
        "result_type": "project_setup_completed",
        "artifacts": ["package.json", "src", "tests"],
    })

    assert action["action"] == "architect"


def test_setup_rejects_unmarked_node_entry_as_business_source(tmp_path: Path) -> None:
    orchestrator = _orchestrator(tmp_path)
    orchestrator.init("实现一个页面")
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "main.tsx").write_text(
        "export function VoiceClone() { return null; }\n",
        encoding="utf-8",
    )
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests" / "smoke.test.ts").write_text(
        "describe('smoke', () => {});\n",
        encoding="utf-8",
    )
    (tmp_path / "package.json").write_text(
        json.dumps({"scripts": {"test": "vitest run"}}),
        encoding="utf-8",
    )
    (tmp_path / "tsconfig.json").write_text("{}\n", encoding="utf-8")

    action = orchestrator.tick_dict({
        "stage": "project_setup",
        "result_type": "project_setup_completed",
        "artifacts": ["package.json", "src/main.tsx", "tests/smoke.test.ts"],
    })

    assert action["action"] == "project_setup_required"
    assert action["feedback"].startswith("PROJECT_SETUP_SCOPE_VIOLATION")
    assert "setup_scope:business_implementation" not in action["missing_capabilities"]
    assert "不得通过实现业务代码来满足" in action["feedback"]


def test_setup_ignores_generated_python_package_metadata(
    tmp_path: Path,
) -> None:
    orchestrator = _orchestrator(tmp_path)
    orchestrator.init("实现一个页面")
    (tmp_path / "src" / "canary_math.egg-info").mkdir(parents=True)
    (tmp_path / "src" / "canary_math.egg-info" / "PKG-INFO").write_text(
        "Metadata-Version: 2.4\nName: canary-math\n",
        encoding="utf-8",
    )
    (tmp_path / "src" / "canary_math").mkdir()
    (tmp_path / "src" / "canary_math" / "__init__.py").write_text(
        "",
        encoding="utf-8",
    )
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests" / "test_smoke.py").write_text(
        "def test_smoke(): assert True\n", encoding="utf-8"
    )
    (tmp_path / "pyproject.toml").write_text(
        "[build-system]\nrequires=['hatchling']\n"
        "build-backend='hatchling.build'\n"
        "[project]\nname='demo'\nversion='0.1.0'\n"
        "[tool.hatch.build.targets.wheel]\npackages=['src/canary_math']\n"
        "[tool.hatch.build.targets.sdist]\n"
        "exclude=['/.ae-state','/.ae-runtime','/.venv','/dist','/build','/_scratch','/**/__pycache__']\n"
        "[tool.pytest.ini_options]\ntestpaths=['tests']\n",
        encoding="utf-8",
    )

    action = orchestrator.tick_dict({
        "stage": "project_setup",
        "result_type": "project_setup_completed",
        "artifacts": ["pyproject.toml", "src", "tests"],
    })

    assert action["action"] == "architect"


def test_setup_result_requires_expected_result_type(tmp_path: Path) -> None:
    orchestrator = _orchestrator(tmp_path)
    orchestrator.init("实现一个页面")

    action = orchestrator.tick_dict({
        "stage": "project_setup",
        "result_type": "claimed_complete",
        "artifacts": [],
    })

    assert action["action"] == "error"
    assert action["error_code"] == "RESULT_VALIDATION_ERROR"


def test_setup_does_not_complete_when_declared_quality_gate_fails(
    tmp_path: Path,
) -> None:
    def gate_runner(gate_names, project_root):
        return {
            name: MagicMock(
                passed=name != "lint",
                message="lint config ineffective" if name == "lint" else "ok",
                not_applicable=False,
                advisory=False,
            )
            for name in gate_names
        }

    orchestrator = _EnvelopeTestOrchestrator(
        project_root=tmp_path,
        gate_runner=gate_runner,
        guardrail=MagicMock(check=MagicMock(return_value=MagicMock(action="pass"))),
    )
    orchestrator.init("实现一个页面")
    (tmp_path / "src").mkdir()
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests/setup_smoke.test.ts").write_text("export {};\n")
    (tmp_path / "package-lock.json").write_text("{}")
    (tmp_path / "package.json").write_text(json.dumps({
        "scripts": {
            "lint": "eslint .",
            "typecheck": "tsc --noEmit",
            "test": "vitest run",
            "build": "vite build",
        },
        "devDependencies": {"eslint": "^8.0.0", "typescript": "^5.0.0"},
    }))

    action = orchestrator.tick_dict({
        "stage": "project_setup",
        "result_type": "project_setup_completed",
        "artifacts": ["package.json", "src", "tests"],
    })

    assert action["action"] == "project_setup_required"
    assert action["feedback"].startswith("PROJECT_SETUP_GATE_FAILED")
    assert orchestrator._state.current_stage == "project_setup"
    assert orchestrator._state.missing_project_capabilities == ["setup_gate:lint"]
    assert orchestrator._state.gate_results["lint"]["passed"] is False
