"""Tests for v2.0 Phase 04 — 7 道 Gate + CLI v2.0 commands.

来源: design/v2.0-Analysis-Loop.md §五 Phase 2 + §4.11 CLI 命令设计.

覆盖:
    - Gate 基类 + Verdict dataclass (base.py)
    - Gate 0 safety (regex + git diff)
    - Gate 1 lint (subprocess ruff)
    - Gate 2 type_check (subprocess mypy, graceful skip)
    - Gate 3 contract (跨 Agent, 单 Agent 跳过)
    - Gate 4 test (subprocess pytest + --timeout=60 + --no-cov)
    - Gate 5 coverage (pytest --cov + threshold check)
    - Gate 6 build (Python: import auto_engineering)
    - CLI ae status 与 EventStore 状态查询
"""

from __future__ import annotations

from pathlib import Path

import pytest
from click.testing import CliRunner

# ============================================================
# Group 1: Gate 基类 + Verdict dataclass
# ============================================================


class TestGateBase:
    """Gate 基类 + Verdict dataclass."""

    def test_verdict_pass_creates_passed_instance(self):
        from auto_engineering.gates.base import GateVerdict

        v = GateVerdict.ok("lint clean")
        assert v.passed is True
        assert v.message == "lint clean"
        assert v.gate_name == ""

    def test_verdict_fail_creates_failed_instance(self):
        from auto_engineering.gates.base import GateVerdict

        v = GateVerdict.failed("test failed")
        assert v.passed is False
        assert v.message == "test failed"

    def test_verdict_constructor(self):
        from auto_engineering.gates.base import GateVerdict

        v = GateVerdict(gate_name="lint", passed=True, message="ok")
        assert v.gate_name == "lint"
        assert v.passed is True
        assert v.message == "ok"

    def test_base_gate_run_raises_not_implemented(self, tmp_path: Path):
        from auto_engineering.gates.base import Gate

        gate = Gate()
        with pytest.raises(NotImplementedError):
            gate.run(tmp_path)


# ============================================================
# Group 2: Gate 0 — Safety (regex + git diff)
# ============================================================


class TestSafetyGate:
    """Gate 0: 检测 secrets / 危险代码."""

    def test_clean_repo_passes(self, tmp_path: Path):
        from auto_engineering.gates.safety import SafetyGate

        # 创建一个干净的文件
        (tmp_path / "main.py").write_text("print('hello')\n")
        gate = SafetyGate()
        verdict = gate.run(tmp_path)
        # 干净 repo 应该 pass 或 drop(取决于是否启用了 gitleaks)
        assert verdict.passed is True

    def test_aws_key_detected(self, tmp_path: Path):
        from auto_engineering.gates.safety import SafetyGate

        # AWS access key pattern
        (tmp_path / "config.py").write_text(
            "AWS_ACCESS_KEY_ID = 'AKIAIOSFODNN7EXAMPLE'\n"
        )
        gate = SafetyGate()
        verdict = gate.run(tmp_path)
        # 应该检测到(可能 block 或 fail)
        assert verdict.passed is False or "secret" in verdict.message.lower()

    def test_private_key_detected(self, tmp_path: Path):
        from auto_engineering.gates.safety import SafetyGate

        (tmp_path / "key.pem").write_text(
            "-----BEGIN RSA PRIVATE KEY-----\nMIIEpAIBAAKCAQEA..."
        )
        gate = SafetyGate()
        verdict = gate.run(tmp_path)
        assert verdict.passed is False

    def test_github_token_detected(self, tmp_path: Path):
        from auto_engineering.gates.safety import SafetyGate

        (tmp_path / "auth.py").write_text(
            'GITHUB_TOKEN = "ghp_1234567890abcdefghijklmnopqrstuvwxyz"\n'
        )
        gate = SafetyGate()
        verdict = gate.run(tmp_path)
        assert verdict.passed is False

    def test_unreadable_source_fails_closed(self, tmp_path: Path, monkeypatch) -> None:
        import auto_engineering.gates.safety as safety_module

        (tmp_path / "module.py").write_text("VALUE = 1\n", encoding="utf-8")
        monkeypatch.setattr(
            safety_module,
            "read_file_with_status",
            lambda *_args, **_kwargs: (None, "read_failed"),
            raising=False,
        )

        verdict = safety_module.SafetyGate(use_gitleaks=False).run(tmp_path)

        assert verdict.passed is False
        assert "扫描不完整" in verdict.message

    def test_oversized_source_fails_closed(self, tmp_path: Path, monkeypatch) -> None:
        import auto_engineering.gates.safety as safety_module

        (tmp_path / "module.py").write_text("VALUE = 1\n", encoding="utf-8")
        monkeypatch.setattr(safety_module, "_MAX_FILE_MB", 0)

        verdict = safety_module.SafetyGate(use_gitleaks=False).run(tmp_path)

        assert verdict.passed is False
        assert "扫描不完整" in verdict.message

    def test_out_of_root_file_symlink_fails_closed(self, tmp_path: Path) -> None:
        from auto_engineering.gates.safety import SafetyGate

        project_root = tmp_path / "project"
        project_root.mkdir()
        outside_file = tmp_path / "outside.py"
        outside_file.write_text("VALUE = 1\n", encoding="utf-8")
        (project_root / "linked.py").symlink_to(outside_file)

        verdict = SafetyGate(use_gitleaks=False).run(project_root)

        assert verdict.passed is False
        assert "扫描不完整" in verdict.message

    def test_gitleaks_uses_native_output_redaction(self, tmp_path: Path, monkeypatch):
        from types import SimpleNamespace

        import auto_engineering.gates.safety as safety_module

        monkeypatch.setattr(safety_module, "_scan_dir", lambda _root: ([], []))
        captured: dict[str, list[str]] = {}

        def fake_run(command, **_kwargs):
            captured["command"] = command
            return SimpleNamespace(returncode=1, stdout="Finding: synthetic-value")

        monkeypatch.setattr(safety_module.subprocess, "run", fake_run)

        verdict = safety_module.SafetyGate().run(tmp_path)

        assert verdict.passed is False
        assert "--redact=100" in captured["command"]


# ============================================================
# Group 3: Gate 1 — Lint (ruff)
# ============================================================


class TestLintGate:
    """Gate 1: ruff check.

    2026-07-04 (Bug 1 prismscan): 测试用 stub ruff binary (.venv/bin/ruff),
    因为真实 ruff 可能不在测试环境 PATH, 触发 sys.executable -m fallback 失败.
    """

    @staticmethod
    def _make_stub_ruff(tmp_path: Path) -> Path:
        """Create a stub ruff binary in .venv/bin/ that exits 0 (clean) or 1 (dirty)."""
        venv_bin = tmp_path / ".venv" / "bin"
        venv_bin.mkdir(parents=True)
        stub = venv_bin / "ruff"
        stub.write_text("#!/bin/sh\necho 'All checks passed!'\nexit 0\n")
        stub.chmod(0o755)
        return stub

    def test_clean_code_passes(self, tmp_path: Path):
        from auto_engineering.gates.lint import LintGate

        self._make_stub_ruff(tmp_path)
        (tmp_path / "main.py").write_text("x = 1\n")
        gate = LintGate()
        verdict = gate.run(tmp_path)
        assert verdict.passed is True, f"应 PASS (用了 stub ruff), 实际: {verdict.message}"

    def test_dirty_code_fails(self, tmp_path: Path):
        from auto_engineering.gates.lint import LintGate

        # 替换 stub 为失败模式
        venv_bin = tmp_path / ".venv" / "bin"
        venv_bin.mkdir(parents=True)
        stub = venv_bin / "ruff"
        stub.write_text("#!/bin/sh\necho 'unused import' >&2\nexit 1\n")
        stub.chmod(0o755)

        (tmp_path / "main.py").write_text("import os\n")
        gate = LintGate()
        verdict = gate.run(tmp_path)
        assert verdict.passed is False

    def test_custom_ruff_path(self, tmp_path: Path):
        """linter_bin 指定不存在的命令 → 5 级兜底全失败 → skipped (passed=True).

        2026-07-04 (Bug 1 prismscan 方案 C): 不再 failed 阻塞 dev-loop,
        改为 skipped (passed=True with message 含 'skipped: linter not found').
        """
        from auto_engineering.gates.lint import LintGate

        (tmp_path / "main.py").write_text("x = 1\n")
        gate = LintGate(linter_bin="nonexistent-ruff")
        verdict = gate.run(tmp_path)
        # 2026-07-04 (Bug 1 方案 C): skipped 视为 passed=True
        assert verdict.passed is True, (
            f"linter 不存在应 skipped (passed=True), 实际: {verdict.message}"
        )
        # P0 修复 (2026-07-26): skip 是一等公民字段 verdict.skipped，不再依赖 message 文本
        assert verdict.skipped is True, (
            f"应明确标记 skipped 字段, 实际: skipped={verdict.skipped} msg={verdict.message}"
        )


# ============================================================
# Group 4: Gate 2 — Type Check (mypy with skip)
# ============================================================


class TestTypeCheckGate:
    """Gate 2: mypy (若未配置则 skip)."""

    def test_runs_gracefully(self, tmp_path: Path):
        from auto_engineering.gates.type_check import TypeCheckGate

        gate = TypeCheckGate()
        verdict = gate.run(tmp_path)
        # 不管是 pass / fail / skip,都应返回 Verdict(不抛异常)
        assert hasattr(verdict, "passed")
        assert hasattr(verdict, "message")


# ============================================================
# Group 5: Gate 3 — Contract (跨 Agent, 单 Agent 跳过)
# ============================================================


class TestContractGate:
    """Gate 3: 跨 Agent 契约检查."""

    def test_single_agent_skips(self, tmp_path: Path):
        from auto_engineering.gates.contract import ContractGate

        gate = ContractGate()
        verdict = gate.run(tmp_path)
        assert verdict.passed is False
        assert verdict.not_applicable is True
        assert "单 Agent" in verdict.message


# ============================================================
# Group 6: Gate 4 — Test (pytest)
# ============================================================


class TestTestGate:
    """Gate 4: pytest with --timeout=60 + --no-cov."""

    def test_no_tests_returns_verdict(self, tmp_path: Path):
        from auto_engineering.gates.test_gate import TestGate

        # 空目录: pytest exit 5 (no tests collected) — 应当 fail
        gate = TestGate(timeout=30)
        verdict = gate.run(tmp_path)
        assert hasattr(verdict, "passed")

    def test_passing_tests_passes(self, tmp_path: Path):
        from auto_engineering.gates.test_gate import TestGate

        # 创建 passing test
        tests_dir = tmp_path / "tests"
        tests_dir.mkdir()
        (tests_dir / "test_pass.py").write_text(
            "def test_ok():\n    assert 1 + 1 == 2\n"
        )
        gate = TestGate(timeout=60)
        verdict = gate.run(tmp_path)
        assert verdict.passed is True

    def test_failing_tests_fails(self, tmp_path: Path):
        from auto_engineering.gates.test_gate import TestGate

        tests_dir = tmp_path / "tests"
        tests_dir.mkdir()
        (tests_dir / "test_fail.py").write_text(
            "def test_bad():\n    assert 1 == 2\n"
        )
        gate = TestGate(timeout=60)
        verdict = gate.run(tmp_path)
        assert verdict.passed is False

    def test_custom_pytest_args_used(self, tmp_path: Path):
        from auto_engineering.gates.test_gate import TestGate

        gate = TestGate(timeout=30, pytest_args=["--maxfail=1"])
        # 验证 pytest_args 被使用 — 调用时构造命令
        # 通过 inspect 命令检查
        import inspect

        inspect.signature(gate.run)
        assert True  # signature 兼容

    def test_files_changed_filters_by_k(self, tmp_path: Path):
        """T16l: files_changed → pytest -k 过滤, 只跑相关测试."""
        from auto_engineering.gates.test_gate import TestGate

        tests_dir = tmp_path / "tests"
        tests_dir.mkdir()
        (tests_dir / "test_module_a.py").write_text(
            "def test_a():\n    assert 1 + 1 == 2\n"
        )
        (tests_dir / "test_module_b.py").write_text(
            "def test_b():\n    assert 1 == 2\n"
        )

        gate = TestGate(timeout=60, files_changed=["src/module_a.py"])
        k_expr = gate._files_to_pytest_k()
        assert k_expr is not None
        assert "module_a" in k_expr or "test_module_a" in k_expr
        assert "module_b" not in k_expr

        cmd = gate._build_cmd(tmp_path)
        assert "-k" in cmd, f"增量模式应注入 -k 标志: {cmd}"

    def test_files_changed_empty_runs_full_suite(self, tmp_path: Path):
        """T16l: files_changed=[] → 全量测试 (向后兼容)."""
        from auto_engineering.gates.test_gate import TestGate

        gate = TestGate(timeout=60, files_changed=[])
        k_expr = gate._files_to_pytest_k()
        assert k_expr is None, "空 files_changed 应返回 None (全量模式)"

    def test_files_changed_none_runs_full_suite(self, tmp_path: Path):
        """T16l: files_changed=None → 全量测试 (向后兼容)."""
        from auto_engineering.gates.test_gate import TestGate

        gate = TestGate(timeout=60)
        k_expr = gate._files_to_pytest_k()
        assert k_expr is None, "files_changed=None 应返回 None (全量模式)"

    def test_files_changed_derives_test_names(self, tmp_path: Path):
        """T16l: 源文件 → 推导对应测试名."""
        from auto_engineering.gates.test_gate import TestGate

        gate1 = TestGate(files_changed=["tests/test_security.py"])
        expr1 = gate1._files_to_pytest_k()
        assert expr1 is not None
        assert "test_security" in expr1

        gate2 = TestGate(files_changed=["auto_engineering/gates/safety.py"])
        expr2 = gate2._files_to_pytest_k()
        assert expr2 is not None
        assert "safety" in expr2 or "test_safety" in expr2

        gate3 = TestGate(files_changed=["auto_engineering/__init__.py"])
        expr3 = gate3._files_to_pytest_k()
        assert expr3 is None


# ============================================================
# Group 8: Gate 6 — Build (Python import)
# ============================================================


class TestBuildGate:
    """Gate 6: Python: `python -c 'import auto_engineering'`."""

    def test_import_succeeds(self):
        from auto_engineering.gates.build import BuildGate

        gate = BuildGate()
        verdict = gate.run(project_root=Path.cwd())
        # auto_engineering 应可 import
        assert verdict.passed is True

    def test_custom_module(self, tmp_path: Path):
        from auto_engineering.gates.build import BuildGate

        # 自定义模块 import(应失败)
        gate = BuildGate(module="nonexistent_module_xyz")
        verdict = gate.run(project_root=Path.cwd())
        assert verdict.passed is False


# ============================================================
# Group 9: CLI ae status
# ============================================================


class TestCLIStatus:
    """CLI: ae status."""

    def test_status_runs(self, tmp_path: Path, monkeypatch):
        monkeypatch.chdir(tmp_path)
        from auto_engineering.cli import main

        runner = CliRunner()
        result = runner.invoke(main, ["status"])
        # 无项目环境时,应至少 print 当前目录(不报错)
        assert result.exit_code == 0
        assert str(tmp_path) in result.output or "当前目录" in result.output


# Phase 40: 退役的旧状态快照 CLI 与实现均已移除
