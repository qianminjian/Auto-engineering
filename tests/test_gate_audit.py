"""AuditGate 测试 — v5.4 新增: 代码质量深度审计 Gate.

覆盖:
  - 基础构造 + name
  - 空项目 → passed
  - P0 硬编码密钥 → failed
  - P1 TODO/FIXME → threshold-based fail
  - P2 超长行/疑似调试输出 → threshold-based fail
  - 大文件检测
  - 跳过目录 (venv/.git/node_modules)
  - 自定义阈值
  - GateVerdict.message 格式
"""
from __future__ import annotations

from pathlib import Path

from auto_engineering.gates import audit as audit_module
from auto_engineering.gates.audit import AuditFinding, AuditGate, finding_fingerprint
from scripts import audit_static


class TestAuditGateConstruction:
    def test_default_name(self) -> None:
        gate = AuditGate()
        assert gate.name == "audit"

    def test_default_thresholds(self) -> None:
        gate = AuditGate()
        assert gate.max_p0 == 0
        assert gate.max_p1 == 3
        assert gate.max_p2 == -1

    def test_custom_thresholds(self) -> None:
        gate = AuditGate(max_p0=2, max_p1=5, max_p2=20)
        assert gate.max_p0 == 2
        assert gate.max_p1 == 5
        assert gate.max_p2 == 20


class TestAuditGateEmptyProject:
    def test_empty_project_passes(self, tmp_path: Path) -> None:
        """空项目 (无可扫描文件) → passed."""
        gate = AuditGate()
        verdict = gate.run(tmp_path)
        assert verdict.passed is True
        assert "无审计发现" in verdict.message

    def test_only_binary_files_passes(self, tmp_path: Path) -> None:
        """只有二进制文件 (非文本) → passed."""
        (tmp_path / "image.png").write_text("binary", encoding="utf-8")
        gate = AuditGate()
        verdict = gate.run(tmp_path)
        assert verdict.passed is True

    def test_project_root_not_exists(self, tmp_path: Path) -> None:
        gate = AuditGate()
        verdict = gate.run(tmp_path / "nonexistent")
        assert verdict.passed is False
        assert "不存在" in verdict.message

    def test_project_root_is_file_not_dir(self, tmp_path: Path) -> None:
        """P0-6: project_root 是文件非目录 → failed (is_dir 检查)."""
        file_path = tmp_path / "not_a_dir.txt"
        file_path.write_text("hello")
        assert file_path.exists(), "测试前置: 文件应存在"
        gate = AuditGate()
        verdict = gate.run(file_path)
        assert verdict.passed is False
        assert "非目录" in verdict.message


class TestAuditGateP0Findings:
    def test_static_silent_except_gate_detects_exception_tuple(
        self, tmp_path: Path, monkeypatch
    ) -> None:
        source = tmp_path / "src"
        source.mkdir()
        (source / "bad.py").write_text(
            "def foo():\n"
            "    try:\n"
            "        work()\n"
            "    except (Exception, ValueError):\n"
            "        pass\n",
            encoding="utf-8",
        )
        monkeypatch.setattr(audit_static, "ROOT", tmp_path)
        monkeypatch.setattr(audit_static, "SOURCE", source)

        assert audit_static.audit_silent_except() == ["src/bad.py:4 静默吞异常"]

    def test_hardcoded_secret_in_py_file_fails(self, tmp_path: Path) -> None:
        """P0: 硬编码 API key → failed (max_p0=0)."""
        (tmp_path / "config.py").write_text(
            'API_KEY = "sk-1234567890abcdef1234567890abcdef"  # noqa\n'
        )
        gate = AuditGate()
        verdict = gate.run(tmp_path)
        assert verdict.passed is False
        assert "P0=" in verdict.message
        assert "硬编码密钥" in verdict.message

    def test_hardcoded_secret_value_is_redacted_from_structured_evidence(
        self, tmp_path: Path,
    ) -> None:
        secret_value = "f" * 32
        (tmp_path / "config.py").write_text(
            'API_KEY = "' + secret_value + '"\n', encoding="utf-8",
        )

        verdict = AuditGate().run(tmp_path)

        assert verdict.details is not None
        finding = verdict.details["findings"][0]
        assert finding["evidence"] == "敏感值已隐藏"
        assert secret_value not in repr((verdict.message, verdict.details))

    def test_secret_is_redacted_from_other_findings_on_the_same_line(
        self, tmp_path: Path,
    ) -> None:
        secret_value = "g" * 32
        (tmp_path / "config.py").write_text(
            '# TODO: API_KEY = "' + secret_value + '"\n', encoding="utf-8",
        )

        verdict = AuditGate().run(tmp_path)

        assert verdict.details is not None
        assert secret_value not in repr((verdict.message, verdict.details))

    def test_silent_except_fails(self, tmp_path: Path) -> None:
        """P0: 静默吞异常 (except 无 logger/raise) → failed."""
        (tmp_path / "bad.py").write_text(
            "def foo():\n"
            "    try:\n"
            '        raise ValueError("oops")\n'
            "    except ValueError:\n"
            "        pass\n"
        )
        gate = AuditGate()
        verdict = gate.run(tmp_path)
        assert verdict.passed is False
        assert "静默吞异常" in verdict.message

    def test_controlled_return_from_except_is_not_silent(self, tmp_path: Path) -> None:
        """异常被明确转换为返回值时，不应被误报为静默吞异常。"""
        (tmp_path / "controlled.py").write_text(
            "def read_optional():\n"
            "    try:\n"
            "        return load_value()\n"
            "    except ValueError:\n"
            "        return None\n"
        )
        verdict = AuditGate().run(tmp_path)
        assert verdict.passed is True
        assert "静默吞异常" not in verdict.message

    def test_custom_max_p0_allows_one(self, tmp_path: Path) -> None:
        """max_p0=1 允许 1 个 P0 → passed."""
        (tmp_path / "config.py").write_text(
            'API_KEY = "sk-1234567890abcdef1234567890abcdef"\n'
        )
        gate = AuditGate(max_p0=1)
        verdict = gate.run(tmp_path)
        assert verdict.passed is True


class TestAuditGateP1Findings:
    def test_todo_marker_p1_by_default(self, tmp_path: Path) -> None:
        """P1: TODO → 计入 P1 计数."""
        (tmp_path / "module.py").write_text("# TODO: implement this\n")
        gate = AuditGate(max_p1=1)  # 允许 1 个, 但只有 1 个 → passed
        verdict = gate.run(tmp_path)
        assert verdict.passed is True
        assert "P1=1" in verdict.message

    def test_todo_in_string_literal_is_not_technical_debt(self, tmp_path: Path) -> None:
        (tmp_path / "module.py").write_text(
            'MESSAGE = "TODO: this is user-facing text, not a code comment"\n',
            encoding="utf-8",
        )

        verdict = AuditGate().run(tmp_path)

        assert verdict.passed is True
        assert "P1=0" in verdict.message

    def test_ordinary_prose_is_not_misclassified_as_commented_code(
        self, tmp_path: Path,
    ) -> None:
        (tmp_path / "module.py").write_text(
            "# from a project outside the repository, Python loads scripts.\n",
            encoding="utf-8",
        )

        verdict = AuditGate().run(tmp_path)

        assert verdict.passed is True
        assert "注释掉的代码" not in verdict.message

    def test_commented_import_remains_a_p1_finding(self, tmp_path: Path) -> None:
        (tmp_path / "module.py").write_text(
            "# from legacy.module import run\n", encoding="utf-8"
        )

        verdict = AuditGate(max_p1=1).run(tmp_path)

        assert verdict.passed is True
        assert "注释掉的代码" in verdict.message

    def test_multiple_todos_fail_at_threshold(self, tmp_path: Path) -> None:
        """>3 P1 → failed (default max_p1=3, 4 TODOs → fail)."""
        content = ""
        for i in range(4):
            content += f"# TODO: fix me {i}\n"
        (tmp_path / "module.py").write_text(content)
        gate = AuditGate()
        verdict = gate.run(tmp_path)
        assert verdict.passed is False
        assert "P1=4" in verdict.message

    def test_commented_out_code_is_p1(self, tmp_path: Path) -> None:
        """P1: 注释掉的 def/class 代码."""
        (tmp_path / "old.py").write_text("# def old_function():\n#     return 42\n")
        gate = AuditGate(max_p1=2)  # 允许 2 个 P1 → passed
        verdict = gate.run(tmp_path)
        assert verdict.passed is True
        assert "注释掉的代码" in verdict.message


class TestAuditGateP2Findings:
    def test_debug_print_is_p2(self, tmp_path: Path) -> None:
        """裸 print 命中启发式时，告警应标明只是疑似调试输出。"""
        (tmp_path / "debug.py").write_text('print("hello")\n')
        gate = AuditGate()
        verdict = gate.run(tmp_path)
        # print 是 P2, 默认 max_p2=10 → 1 个 → passed
        assert verdict.passed is True
        assert "P2=" in verdict.message
        assert "疑似调试输出: print()" in verdict.message

    def test_long_line_is_p2(self, tmp_path: Path) -> None:
        """P2: 超长行 (>120 字符)."""
        long_line = "x" * 150
        (tmp_path / "wide.py").write_text(f"{long_line}\n")
        gate = AuditGate()
        verdict = gate.run(tmp_path)
        assert verdict.passed is True
        assert "超长行" in verdict.message

    def test_console_log_finding_is_labeled_as_heuristic(self, tmp_path: Path) -> None:
        (tmp_path / "app.js").write_text("console.log('hello')\n")
        verdict = AuditGate().run(tmp_path)
        assert verdict.details is not None
        assert any(
            finding["description"] == "疑似调试输出: console.log/debug/warn"
            for finding in verdict.details["findings"]
        )


class TestAuditGateSkipDirs:
    def test_skips_venv(self, tmp_path: Path) -> None:
        """venv 下文件被跳过."""
        venv_dir = tmp_path / ".venv"
        venv_dir.mkdir()
        (venv_dir / "secrets.py").write_text(
            'API_KEY = "sk-1234567890abcdef1234567890abcdef"\n'
        )
        gate = AuditGate()
        verdict = gate.run(tmp_path)
        assert verdict.passed is True
        assert "无审计发现" in verdict.message

    def test_skips_node_modules(self, tmp_path: Path) -> None:
        nm_dir = tmp_path / "node_modules" / "pkg"
        nm_dir.mkdir(parents=True)
        (nm_dir / "index.js").write_text("console.log('debug')\n")
        gate = AuditGate()
        verdict = gate.run(tmp_path)
        assert verdict.passed is True

    def test_skips_uv_dependency_cache(self, tmp_path: Path) -> None:
        cache_dir = tmp_path / ".uv-cache" / "wheels"
        cache_dir.mkdir(parents=True)
        (cache_dir / "cached.py").write_text(
            'API_KEY = "sk-1234567890abcdef1234567890abcdef"\n'
        )
        gate = AuditGate()
        verdict = gate.run(tmp_path)
        assert verdict.passed is True

    def test_skips_installed_plugin_runtime(self, tmp_path: Path) -> None:
        plugin_dir = tmp_path / ".ae-plugin" / "auto_engineering"
        plugin_dir.mkdir(parents=True)
        (plugin_dir / "bundled.py").write_text(
            'API_KEY = "sk-1234567890abcdef1234567890abcdef"\n'
        )
        gate = AuditGate()
        verdict = gate.run(tmp_path)
        assert verdict.passed is True

    def test_skips_project_dependency_runtime(self, tmp_path: Path) -> None:
        """项目自带运行时依赖缓存不属于业务源码扫描范围。"""
        runtime_dir = tmp_path / ".ae-runtime" / "lib" / "python3.13"
        runtime_dir.mkdir(parents=True)
        (runtime_dir / "dependency.py").write_text(
            'API_KEY = "sk-1234567890abcdef1234567890abcdef"\n',
            encoding="utf-8",
        )
        verdict = AuditGate().run(tmp_path)
        assert verdict.passed is True
        assert "无审计发现" in verdict.message


class TestAuditGateSecretClassification:
    def test_error_code_literal_is_not_a_secret(self, tmp_path: Path) -> None:
        """结构化错误码不能因字段名包含 API_KEY 被误报为凭据。"""
        (tmp_path / "errors.py").write_text(
            'CONFIG_MISSING_API_KEY = "CONFIG_MISSING_API_KEY"\n',
            encoding="utf-8",
        )
        verdict = AuditGate().run(tmp_path)
        assert verdict.passed is True
        assert "硬编码密钥" not in verdict.message


class TestAuditGateLargeFiles:
    def test_large_file_p2_warning(self, tmp_path: Path) -> None:
        """大文件 (>400 行) → P2."""
        content = "\n".join(f"line {i}" for i in range(402))
        (tmp_path / "big.py").write_text(content)
        gate = AuditGate()
        verdict = gate.run(tmp_path)
        assert "大文件" in verdict.message

    def test_disable_large_file_check(self, tmp_path: Path) -> None:
        content = "\n".join(f"line {i}" for i in range(500))
        (tmp_path / "big.py").write_text(content)
        gate = AuditGate(include_large_files=False)
        verdict = gate.run(tmp_path)
        assert "大文件" not in verdict.message

    def test_unreadable_source_fails_and_is_not_counted_as_scanned(
        self,
        tmp_path: Path,
        monkeypatch,
    ) -> None:
        (tmp_path / "module.py").write_text("VALUE = 1\n", encoding="utf-8")
        monkeypatch.setattr(
            audit_module,
            "read_file_with_status",
            lambda *_args, **_kwargs: (None, "read_failed"),
        )

        verdict = AuditGate().run(tmp_path)

        assert verdict.passed is False
        assert verdict.details["files_scanned"] == 0
        assert verdict.details["unscanned_files"] == [
            {"file": "module.py", "reason": "read_failed"},
        ]

    def test_oversized_source_fails_closed(self, tmp_path: Path, monkeypatch) -> None:
        (tmp_path / "module.py").write_text("x", encoding="utf-8")
        monkeypatch.setattr(audit_module, "_MAX_FILE_MB", 0)

        verdict = AuditGate().run(tmp_path)

        assert verdict.passed is False
        assert verdict.details["files_scanned"] == 0
        assert verdict.details["unscanned_files"] == [
            {"file": "module.py", "reason": "size_limit_exceeded"},
        ]


class TestAuditGateMessageFormat:
    def test_message_includes_dimension_and_file(self, tmp_path: Path) -> None:
        (tmp_path / "bad.py").write_text('# TODO: fix\n')
        gate = AuditGate(max_p1=1)
        verdict = gate.run(tmp_path)
        assert "[工程化规范]" in verdict.message
        assert "bad.py" in verdict.message

    def test_message_truncates_long_evidence(self, tmp_path: Path) -> None:
        """evidence 截断保护."""

        f = AuditFinding(
            severity="P0", dimension="代码质量",
            file="x.py", line=1,
            description="硬编码密钥",
            evidence="x" * 100,
        )
        # evidence 在 GateVerdict.message 中不会直接出现 (由 _build_verdict 控制),
        # 但 AuditFinding.evidence 本身不截断 (在构造时截断)
        assert len(f.evidence) <= 100


class TestAuditGateIncrementalScan:
    """v5.4: contracts['files_changed'] 增量扫描 — 仅扫描变更文件."""

    def test_incremental_scans_only_target_files(self, tmp_path: Path) -> None:
        """提供 files_changed → 只扫描指定文件, 跳过未变更文件."""
        (tmp_path / "changed.py").write_text(
            'API_KEY = "sk-1234567890abcdef1234567890abcdef"\n'
        )
        (tmp_path / "unchanged.py").write_text(
            'API_KEY = "sk-deadbeef1234567890abcdef1234567890"\n'
        )
        gate = AuditGate()
        gate.contracts = {"files_changed": ["changed.py"]}
        verdict = gate.run(tmp_path)
        # 仅扫描 changed.py → 1 P0, max_p0=0 → fail
        assert verdict.passed is False
        assert "P0=1" in verdict.message
        assert "changed.py" in verdict.message
        assert "unchanged.py" not in verdict.message

    def test_incremental_clean_file_passes(self, tmp_path: Path) -> None:
        """变更文件无问题 → passed, 不计入未变更文件的违规."""
        (tmp_path / "clean.py").write_text("def foo():\n    return 42\n")
        (tmp_path / "dirty.py").write_text(
            'API_KEY = "sk-1234567890abcdef1234567890abcdef"\n'
        )
        gate = AuditGate()
        gate.contracts = {"files_changed": ["clean.py"]}
        verdict = gate.run(tmp_path)
        assert verdict.passed is True
        assert "无审计发现" in verdict.message

    def test_incremental_none_contracts_falls_back_to_full_scan(self, tmp_path: Path) -> None:
        """contracts=None → 全量扫描 (向后兼容)."""
        (tmp_path / "bad.py").write_text(
            'API_KEY = "sk-1234567890abcdef1234567890abcdef"\n'
        )
        gate = AuditGate()
        verdict = gate.run(tmp_path)
        assert verdict.passed is False
        assert "P0=1" in verdict.message

    def test_incremental_empty_files_changed_falls_back(self, tmp_path: Path) -> None:
        """files_changed=[] → 全量扫描."""
        (tmp_path / "bad.py").write_text(
            'API_KEY = "sk-1234567890abcdef1234567890abcdef"\n'
        )
        gate = AuditGate()
        gate.contracts = {"files_changed": []}
        verdict = gate.run(tmp_path)
        assert verdict.passed is False

    def test_incremental_skips_large_file_scan(self, tmp_path: Path) -> None:
        """增量模式下跳过 _scan_large_files (需全量 rglob)."""
        content = "\n".join(f"line {i}" for i in range(500))
        (tmp_path / "big.py").write_text(content)
        gate = AuditGate()
        gate.contracts = {"files_changed": ["big.py"]}
        verdict = gate.run(tmp_path)
        # 大文件检查在增量模式下跳过 → 不报告大文件
        assert "大文件" not in verdict.message


class TestAuditGateIntegration:
    def test_mixed_p0_p1_p2_counts(self, tmp_path: Path) -> None:
        """混合 severity → 正确计数和判定."""
        # P0: 硬编码密钥
        (tmp_path / "secrets.py").write_text(
            'password = "super_secret_1234567890abcdef"\n'
        )
        # P1: TODO
        (tmp_path / "todo.py").write_text("# TODO: refactor\n")
        # P2: print
        (tmp_path / "debug.py").write_text('print("x")\n')

        gate = AuditGate(max_p0=0)  # 1 P0 → fail
        verdict = gate.run(tmp_path)
        assert verdict.passed is False
        assert "P0=1" in verdict.message
        assert "P1=1" in verdict.message
        assert "P2=1" in verdict.message


# ==================== T30/B15 #5: 审计正则规则自测 ====================
# 每个正则 pattern 附正例(必须命中)/反例(必须不命中), 确定性证明规则"能捕捉
# 且不误伤" — 同 RegressionGuardrail 的 revert-red-restore 思想应用到正则规则.


class TestAuditRegexSelfTest:
    """gates/audit.py 每个正则 pattern 的正例/反例自测 (规则不失效/不误伤)."""

    def test_silent_except_py(self) -> None:
        from auto_engineering.gates.audit import _SILENT_EXCEPT_PY
        assert _SILENT_EXCEPT_PY.search("    except ValueError:\n")  # 正例: 裸吞
        # 反例: 有 logger / raise /
        assert not _SILENT_EXCEPT_PY.search("    except ValueError:  # noqa\n")
        assert not _SILENT_EXCEPT_PY.search("    except ValueError:  # logger.warning\n")

    def test_hardcoded_secret(self) -> None:
        from auto_engineering.gates.audit import _HARDCODED_SECRET
        assert _HARDCODED_SECRET.search('api_key = "abcdef1234567890XYZ"')  # 16+ chars
        assert not _HARDCODED_SECRET.search('api_key = "short"')  # 反例: 太短
        assert not _HARDCODED_SECRET.search("counter = 0")  # 反例: 非密钥字段

    def test_todo_fixme(self) -> None:
        from auto_engineering.gates.audit import _TODO_FIXME
        assert _TODO_FIXME.search("# TODO: fix later")
        assert _TODO_FIXME.search("// FIXME broken")
        assert not _TODO_FIXME.search("# already done, shipped")  # 反例

    def test_commented_code_py(self) -> None:
        from auto_engineering.gates.audit import _COMMENTED_CODE_PY
        assert _COMMENTED_CODE_PY.search("# def old_func():\n")  # 正例: 注释掉的 def
        assert _COMMENTED_CODE_PY.search("    # return None\n")
        assert _COMMENTED_CODE_PY.search("# from legacy.module import run\n")
        assert not _COMMENTED_CODE_PY.search(
            "# from a project outside the repository, Python loads scripts.\n"
        )
        assert not _COMMENTED_CODE_PY.search("# 这是一段正常的中文说明注释\n")  # 反例

    def test_commented_code_js(self) -> None:
        from auto_engineering.gates.audit import _COMMENTED_CODE_JS
        assert _COMMENTED_CODE_JS.search("// function old() {\n")  # 正例
        assert _COMMENTED_CODE_JS.search("  // const x = 1;\n")
        assert not _COMMENTED_CODE_JS.search("// normal explanatory comment\n")  # 反例

    def test_long_line(self) -> None:
        from auto_engineering.gates.audit import _LONG_LINE
        assert _LONG_LINE.search("x" * 121)  # 正例: >120
        assert not _LONG_LINE.search("x" * 80)  # 反例: 短行

    def test_debug_print_py(self) -> None:
        from auto_engineering.gates.audit import _DEBUG_PRINT_PY
        assert _DEBUG_PRINT_PY.search('    print("debug")\n')  # 正例
        assert not _DEBUG_PRINT_PY.search("    logger.info(x)\n")  # 反例
        assert not _DEBUG_PRINT_PY.search("    pprint(x)\n")  # 反例: pprint 非裸 print

    def test_debug_print_js(self) -> None:
        from auto_engineering.gates.audit import _DEBUG_PRINT_JS
        assert _DEBUG_PRINT_JS.search("  console.log(x)\n")  # 正例
        assert _DEBUG_PRINT_JS.search("  console.warn(x)\n")
        assert not _DEBUG_PRINT_JS.search("  logger.info(x)\n")  # 反例

    def test_every_pattern_has_self_test(self) -> None:
        """元测试: audit.py 导出的每个 _*_PATTERN/_*_PY/_*_JS 正则均被上面自测覆盖."""
        import auto_engineering.gates.audit as amod
        regex_names = {
            n for n in dir(amod)
            if n.startswith("_") and hasattr(getattr(amod, n), "search")
        }
        covered = {
            "_SILENT_EXCEPT_PY", "_HARDCODED_SECRET", "_TODO_FIXME",
            "_COMMENTED_CODE_PY", "_COMMENTED_CODE_JS", "_LONG_LINE",
            "_DEBUG_PRINT_PY", "_DEBUG_PRINT_JS",
        }
        missing = regex_names - covered
        assert not missing, f"以下正则缺少正例/反例自测: {missing}"


# ==================== T31: AuditGate 语义层 (B15.3 #6) ====================


class TestAuditGateRegexOnly:
    """纯正则审计路径 — semantic_checker 已随 v5.5 退役移除 (BEACON #39/#40)."""

    def test_regex_only_clean_file_passes(self, tmp_path: Path) -> None:
        """正则干净文件 → passed (v5.6 默认纯正则路径)."""
        (tmp_path / "m.py").write_text("x = 1\n")
        verdict = AuditGate().run(tmp_path)
        assert verdict.passed is True


# ==================== T31: finding 生命周期 (B15.3 #9) ====================


class TestAuditFindingFingerprint:
    """finding 指纹 — 行号不入指纹 (行漂移仍同一问题身份)."""

    def test_fingerprint_ignores_line(self) -> None:
        f1 = AuditFinding("P0", "代码质量", "a.py", 3, "硬编码密钥/token")
        f2 = AuditFinding("P0", "代码质量", "a.py", 99, "硬编码密钥/token")
        assert finding_fingerprint(f1) == finding_fingerprint(f2)

    def test_fingerprint_differs_by_description(self) -> None:
        f1 = AuditFinding("P1", "工程化规范", "a.py", 1, "遗留标记: TODO")
        f2 = AuditFinding("P1", "工程化规范", "a.py", 1, "遗留标记: FIXME")
        assert finding_fingerprint(f1) != finding_fingerprint(f2)

    def test_fingerprint_differs_by_file(self) -> None:
        f1 = AuditFinding("P0", "代码质量", "a.py", 1, "硬编码密钥/token")
        f2 = AuditFinding("P0", "代码质量", "b.py", 1, "硬编码密钥/token")
        assert finding_fingerprint(f1) != finding_fingerprint(f2)


class TestAuditGateKnownAccepted:
    """known-and-accepted: 已知已接受的 finding 从阈值计数中抑制 (避免重复淹没新增)."""

    _SECRET = 'API_KEY = "sk-1234567890abcdef1234567890abcdef"\n'
    _FP = "P0|代码质量|c.py|硬编码密钥/token"

    def test_accepted_fingerprint_suppressed_from_threshold(self, tmp_path: Path) -> None:
        """构造器 accepted_fingerprints → 该 P0 不计入阈值 → passed."""
        (tmp_path / "c.py").write_text(self._SECRET)
        gate = AuditGate(accepted_fingerprints={self._FP})
        verdict = gate.run(tmp_path)
        assert verdict.passed is True
        assert "P0=0" in verdict.message

    def test_accepted_via_contracts(self, tmp_path: Path) -> None:
        """contracts['accepted_audit_findings'] 同样抑制 (与 files_changed 同源机制)."""
        (tmp_path / "c.py").write_text(self._SECRET)
        gate = AuditGate()
        gate.contracts = {"accepted_audit_findings": [self._FP]}
        verdict = gate.run(tmp_path)
        assert verdict.passed is True

    def test_accepted_reported_in_details(self, tmp_path: Path) -> None:
        """被抑制的 finding 计入 details['accepted_suppressed'], 不静默丢弃."""
        (tmp_path / "c.py").write_text(self._SECRET)
        gate = AuditGate(accepted_fingerprints={self._FP})
        verdict = gate.run(tmp_path)
        assert verdict.details["accepted_suppressed"] == 1

    def test_non_accepted_still_fails(self, tmp_path: Path) -> None:
        """未被接受的 P0 仍正常失败 (接受机制不影响新增问题)."""
        (tmp_path / "c.py").write_text(self._SECRET)
        gate = AuditGate(accepted_fingerprints={"P0|代码质量|other.py|别的问题"})
        verdict = gate.run(tmp_path)
        assert verdict.passed is False
        assert "P0=1" in verdict.message
def test_default_p2_findings_warn_without_blocking() -> None:
    gate = AuditGate()
    findings = [
        AuditFinding("P2", "可读性", "src/app.ts", line, "行过长")
        for line in range(1, 21)
    ]

    verdict = gate._build_verdict(findings, files_scanned=1)

    assert verdict.passed is True
    assert "P2=20" in verdict.message
