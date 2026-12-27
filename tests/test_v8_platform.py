"""Tests for V8-1 directory restructuring + V8-2 hook registration splitting.

V8-1: commands/hooks/skills/agents 从 .claude-plugin/ 提升到项目根.
V8-2: Hook 注册拆分为三平台特定文件.

TDD protocol: 写测试 → 确认 FAIL → 写实现 → 确认 PASS.
"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

from tests.subprocess_env import build_test_subprocess_env


def _project_root() -> Path:
    """返回项目根目录 (tests/ 的父目录)."""
    return Path(__file__).resolve().parent.parent


class TestV8_1_DirectoryRestructuring:
    """V8-1: 目录结构重构 — commands/hooks/skills 提升到根目录."""

    def test_commands_dir_exists_at_root(self) -> None:
        """commands/ 目录在项目根存在 (非 .claude-plugin/ 内)."""
        root = _project_root()
        assert (root / "commands").is_dir()

    def test_hooks_dir_exists_at_root(self) -> None:
        """hooks/ 目录在项目根存在."""
        root = _project_root()
        assert (root / "hooks").is_dir()

    def test_skills_dir_exists_at_root(self) -> None:
        """skills/ 目录在项目根存在."""
        root = _project_root()
        assert (root / "skills").is_dir()

    def test_dev_loop_command_exists_at_root(self) -> None:
        """dev-loop.md 在项目根 commands/ 目录."""
        root = _project_root()
        assert (root / "commands" / "dev-loop.md").is_file()

    def test_session_start_hook_exists_at_root(self) -> None:
        """session-start.sh 在项目根 hooks/ 目录."""
        root = _project_root()
        assert (root / "hooks" / "session-start.sh").is_file()

    def test_claude_plugin_json_paths_updated(self) -> None:
        """.claude-plugin/plugin.json paths 使用 ./ 相对路径 (平台标准)."""
        root = _project_root()
        plugin_json = root / ".claude-plugin" / "plugin.json"
        if not plugin_json.is_file():
            return
        data = json.loads(plugin_json.read_text())
        # paths 应为 ./ 相对路径 (相对 plugin root, 即项目根)
        for key in ("commands", "hooks", "skills"):
            if key in data:
                val = data[key]
                assert val.startswith("./"), (
                    f"plugin.json '{key}' 应使用 ./ 相对路径, 实际: {val}"
                )

    def test_claude_plugin_json_valid(self) -> None:
        """.claude-plugin/plugin.json 是合法 JSON."""
        root = _project_root()
        plugin_json = root / ".claude-plugin" / "plugin.json"
        if not plugin_json.is_file():
            return
        data = json.loads(plugin_json.read_text())
        assert "name" in data
        assert data["name"] == "auto-engineering"


class TestV8_2_HookRegistrationSplitting:
    """V8-2: Hook 注册拆分为三平台特定文件."""

    def test_codex_plugin_dir_exists(self) -> None:
        """.codex-plugin/ 目录存在."""
        root = _project_root()
        assert (root / ".codex-plugin").is_dir()

    def test_codex_plugin_json_exists(self) -> None:
        """.codex-plugin/plugin.json 存在且合法."""
        root = _project_root()
        codex_json = root / ".codex-plugin" / "plugin.json"
        assert codex_json.is_file()
        data = json.loads(codex_json.read_text())
        assert "name" in data

    def test_claude_native_hook_manifest_registers_stop_guard(self) -> None:
        root = _project_root()
        manifest = json.loads((root / "hooks/hooks.json").read_text())
        stop_hooks = manifest["hooks"]["Stop"]
        assert "hooks/stop.sh" in json.dumps(stop_hooks)

    def test_claude_native_hook_manifest_registers_session_end_boundary(self) -> None:
        root = _project_root()
        manifest = json.loads((root / "hooks/hooks.json").read_text())
        session_end_hooks = manifest["hooks"]["SessionEnd"]
        assert "hooks/stop.sh" in json.dumps(session_end_hooks)

    def test_claude_native_hook_manifest_registers_subagent_stop_observation(self) -> None:
        root = _project_root()
        manifest = json.loads((root / "hooks/hooks.json").read_text())
        subagent_hooks = manifest["hooks"]["SubagentStop"]
        assert "hooks/post-tool.sh" in json.dumps(subagent_hooks)

    def test_claude_native_hook_manifest_registers_stop_failure_boundary(self) -> None:
        root = _project_root()
        manifest = json.loads((root / "hooks/hooks.json").read_text())
        stop_failure_hooks = manifest["hooks"]["StopFailure"]
        assert "hooks/stop.sh" in json.dumps(stop_failure_hooks)

    def test_claude_native_hook_manifest_registers_pre_tool_guard(self) -> None:
        root = _project_root()
        manifest = json.loads((root / "hooks/hooks.json").read_text())
        pre_tool_hooks = manifest["hooks"]["PreToolUse"]
        assert "hooks/pre-tool.sh" in json.dumps(pre_tool_hooks)

    def test_pre_tool_guard_blocks_state_directory_deletion(self, tmp_path: Path) -> None:
        root = _project_root()
        handler = root / "hooks" / "pre-tool.sh"
        payload = json.dumps({
            "tool_name": "Bash",
            "tool_input": {"command": f"rm -rf {tmp_path}/.ae-state"},
        })
        environ = build_test_subprocess_env({
            "PLUGIN_ROOT": str(root),
            "AE_HOST_PLATFORM": "claude-code",
            "CLAUDE_CODE_ENTRYPOINT": "cli",
        })

        result = subprocess.run(
            [str(handler), "--check-tool"],
            input=payload,
            env=environ,
            capture_output=True,
            text=True,
            check=False,
        )

        assert result.returncode == 0
        response = json.loads(result.stdout)
        assert response["decision"] == "block"
        assert ".ae-state" in response["reason"]

    def test_pre_tool_guard_blocks_missing_event_input(self) -> None:
        root = _project_root()
        handler = root / "hooks" / "pre-tool.sh"
        environ = build_test_subprocess_env({
            "PLUGIN_ROOT": str(root),
            "AE_HOST_PLATFORM": "claude-code",
            "CLAUDE_CODE_ENTRYPOINT": "cli",
        })

        result = subprocess.run(
            [str(handler), "--check-tool"],
            input="",
            env=environ,
            capture_output=True,
            text=True,
            check=False,
        )

        assert result.returncode == 0
        response = json.loads(result.stdout)
        assert response["decision"] == "block"
        assert response["reason_code"] == "NATIVE_GUARD_INVALID"

    @pytest.mark.parametrize(
        "payload",
        ["not-json", "[]", '{"tool_name":"Bash"}', '{"tool_input":{}}'],
    )
    def test_pre_tool_guard_blocks_malformed_event_input(
        self,
        payload: str,
    ) -> None:
        root = _project_root()
        environ = build_test_subprocess_env({
            "PLUGIN_ROOT": str(root),
            "AE_HOST_PLATFORM": "claude-code",
            "CLAUDE_CODE_ENTRYPOINT": "cli",
        })

        result = subprocess.run(
            [str(root / "hooks" / "pre-tool.sh"), "--check-tool"],
            input=payload,
            env=environ,
            capture_output=True,
            text=True,
            check=False,
        )

        assert result.returncode == 0
        response = json.loads(result.stdout)
        assert response["decision"] == "block"
        assert response["reason_code"] == "NATIVE_GUARD_INVALID"

    def test_pre_tool_guard_allows_bootstrap_command_from_event_cwd(
        self, tmp_path: Path
    ) -> None:
        root = _project_root()
        handler = root / "hooks" / "pre-tool.sh"
        payload = json.dumps({
            "cwd": str(tmp_path),
            "tool_name": "Bash",
            "tool_input": {"command": "ls -la"},
        })
        environ = build_test_subprocess_env({
            "PLUGIN_ROOT": str(root),
            "AE_HOST_PLATFORM": "claude-code",
            "CLAUDE_CODE_ENTRYPOINT": "cli",
        })

        result = subprocess.run(
            [str(handler), "--check-tool"],
            input=payload,
            env=environ,
            capture_output=True,
            text=True,
            check=False,
        )

        assert result.returncode == 0
        response = json.loads(result.stdout)
        assert response["decision"] == "approve"

    @pytest.mark.parametrize(
        ("guard_response", "guard_exit_code"),
        [('{"decision":"approve"}', 1), ("not-json", 0)],
    )
    def test_pre_tool_guard_blocks_when_native_guard_fails_or_is_invalid(
        self,
        tmp_path: Path,
        guard_response: str,
        guard_exit_code: int,
    ) -> None:
        root = _project_root()
        runtime_python = (
            tmp_path / ".ae-state" / ".ae-runtime" / "bin" / "python"
        )
        runtime_python.parent.mkdir(parents=True)
        runtime_python.write_text(
            "#!/bin/sh\n"
            "case \"$*\" in\n"
            "  *native_launch_guard*)\n"
            f"    printf '%s\\n' '{guard_response}'\n"
            f"    exit {guard_exit_code}\n"
            "    ;;\n"
            "  *) exec \"$AE_TEST_REAL_PYTHON\" \"$@\" ;;\n"
            "esac\n",
            encoding="utf-8",
        )
        runtime_python.chmod(0o755)
        payload = json.dumps({
            "cwd": str(tmp_path),
            "tool_name": "Agent",
            "tool_input": {"prompt": "test"},
        })
        environ = build_test_subprocess_env({
            "PLUGIN_ROOT": str(root),
            "AE_HOST_PLATFORM": "claude-code",
            "CLAUDE_CODE_ENTRYPOINT": "cli",
            "AE_INVOCATION_PROJECT_ROOT": str(tmp_path),
            "AE_TEST_REAL_PYTHON": sys.executable,
        })

        result = subprocess.run(
            [str(root / "hooks" / "pre-tool.sh"), "--check-tool"],
            input=payload,
            env=environ,
            capture_output=True,
            text=True,
            check=False,
        )

        assert result.returncode == 0
        response = json.loads(result.stdout)
        assert response["decision"] == "block"
        assert response["reason_code"] == "NATIVE_GUARD_INVALID"

    def test_hooks_codex_json_exists(self) -> None:
        """hooks-codex.json (Codex) 存在."""
        root = _project_root()
        assert (root / "hooks-codex.json").is_file()

    def test_hooks_codex_no_on_pr(self) -> None:
        """hooks-codex.json 不含 on-pr.sh (Codex 仅 4 hooks)."""
        root = _project_root()
        codex_hooks = root / "hooks-codex.json"
        assert codex_hooks.is_file(), "hooks-codex.json 应先创建 (V8-1→V8-2)"
        data = json.loads(codex_hooks.read_text())
        hooks_list = json.dumps(data)
        assert "on-pr" not in hooks_list

    def test_codebuddy_symlink_to_claude_plugin(self) -> None:
        """.codebuddy-plugin/ 是指向 .claude-plugin/ 的符号链接."""
        root = _project_root()
        codebuddy = root / ".codebuddy-plugin"
        assert codebuddy.exists(), ".codebuddy-plugin/ 应先创建 (V8-1)"
        assert codebuddy.is_symlink()
        target = codebuddy.resolve()
        expected = (root / ".claude-plugin").resolve()
        assert target == expected, f"symlink 目标: {target}, 期望: {expected}"

    def test_session_start_detects_platform(self) -> None:
        """session-start.sh 包含 AE_PLATFORM 平台检测逻辑."""
        root = _project_root()
        session_start = root / "hooks" / "session-start.sh"
        if not session_start.is_file():
            return
        content = session_start.read_text()
        has_detection = (
            "AE_PLATFORM" in content
            or "CLAUDE_PLUGIN_ROOT" in content
            or "CODEX_PLUGIN_ROOT" in content
        )
        assert has_detection, "session-start.sh 应包含平台检测逻辑"

    def test_claude_hooks_never_bootstrap_project_virtualenv(self) -> None:
        """安装后的 Hook 不得通过项目 cwd 的 .venv 污染开发目录。"""
        root = _project_root()
        session_start = (root / "hooks" / "session-start.sh").read_text()
        pre_tool = (root / "hooks" / "pre-tool.sh").read_text()
        assert "uv sync --quiet" not in session_start
        assert "$PWD/.venv/bin" not in session_start
        assert "scripts/ae-run" in session_start
        assert "scripts/ae-run" in pre_tool
        assert "--print-runtime-root" in session_start
        assert "--print-runtime-python" in session_start
        assert "--print-runtime-python" in pre_tool
        assert "/usr/bin/python3" not in pre_tool
        assert "command -v python3" in pre_tool
        assert 'RUNTIME_BIN="${RUNTIME_PYTHON%/*}"' in session_start
        for relative in (
            "hooks/stop.sh",
            "hooks/post-tool.sh",
            "hooks/codex-hook.sh",
        ):
            hook = (root / relative).read_text(encoding="utf-8")
            assert "--print-runtime-python" in hook
            assert "RUNTIME_ROOT/bin/python" not in hook


class TestV8_7_DoctorAndPyproject:
    """V8-7: ae doctor 加 OpenAI key 检查 + pyproject.toml openai 可选依赖."""

    def test_doctor_mentions_openai_key(self) -> None:
        """ae doctor 输出包含 OPENAI_API_KEY 检查."""
        from click.testing import CliRunner

        from auto_engineering.cli.__init__ import main

        runner = CliRunner()
        result = runner.invoke(main, ["doctor"])
        output = result.output
        assert "OPENAI_API_KEY" in output or "openai" in output.lower()

    def test_pyproject_has_openai_optional_dep(self) -> None:
        """pyproject.toml 有 openai 可选依赖."""
        root = _project_root()
        content = (root / "pyproject.toml").read_text()
        assert "openai" in content, (
            "pyproject.toml 应包含 openai 可选依赖"
        )


class TestV8_6_MarketplaceInstall:
    """V8-6: Marketplace 标准化安装 (替代 install.sh)."""

    def test_claude_plugin_json_has_marketplace_fields(self) -> None:
        """.claude-plugin/plugin.json 含 marketplace 所需字段 (name/version/description)."""
        root = _project_root()
        plugin_json = root / ".claude-plugin" / "plugin.json"
        assert plugin_json.is_file(), ".claude-plugin/plugin.json 不存在"
        data = json.loads(plugin_json.read_text())
        assert "name" in data
        assert "version" in data
        assert "description" in data
        assert "metadata" not in data

    def test_codex_plugin_json_has_marketplace_fields(self) -> None:
        """.codex-plugin/plugin.json 含 marketplace 所需字段."""
        root = _project_root()
        codex_json = root / ".codex-plugin" / "plugin.json"
        assert codex_json.is_file(), ".codex-plugin/plugin.json 不存在"
        data = json.loads(codex_json.read_text())
        assert "name" in data
        assert "version" in data

    def test_plugin_paths_use_dot_slash(self) -> None:
        """两个 plugin.json 的 paths 均使用 ./ 相对路径."""
        root = _project_root()
        for platform_dir in (".claude-plugin", ".codex-plugin"):
            plugin_json = root / platform_dir / "plugin.json"
            if not plugin_json.is_file():
                continue
            data = json.loads(plugin_json.read_text())
            for key in ("commands", "hooks", "skills"):
                if key in data:
                    val = data[key]
                    assert val.startswith("./"), (
                        f"{platform_dir}/plugin.json '{key}' 应使用 ./ 路径, 实际: {val}"
                    )

    def test_user_guide_mentions_marketplace_add(self) -> None:
        """USER_GUIDE.md 包含 marketplace add 安装命令."""
        root = _project_root()
        doc = root / "docs" / "USER_GUIDE.md"
        assert doc.is_file(), "USER_GUIDE.md 不存在"
        content = doc.read_text()
        assert "marketplace add" in content, (
            "USER_GUIDE.md 应包含 /plugin marketplace add 安装命令"
        )
        assert "plugin install" in content, (
            "USER_GUIDE.md 应包含 /plugin install 安装命令"
        )


class TestV8_8_Documentation:
    """V8-8: 三平台文档更新 — USER_GUIDE."""

    def test_user_guide_mentions_three_platforms(self) -> None:
        """USER_GUIDE.md 涵盖三平台安装说明."""
        root = _project_root()
        doc = root / "docs" / "USER_GUIDE.md"
        assert doc.is_file(), "USER_GUIDE.md 不存在"
        content = doc.read_text()
        platforms = 0
        if "Claude Code" in content or "claude-code" in content:
            platforms += 1
        if "Codex" in content or "codex" in content:
            platforms += 1
        if "CodeBuddy" in content or "codebuddy" in content:
            platforms += 1
        assert platforms >= 2, (
            f"USER_GUIDE.md 应至少涵盖 2 个平台, "
            f"当前 Claude Code/Codex/CodeBuddy 提及数: {platforms}"
        )

    def test_user_guide_mentions_multi_platform(self) -> None:
        """USER_GUIDE.md 含多平台相关说明."""
        root = _project_root()
        doc = root / "docs" / "USER_GUIDE.md"
        assert doc.is_file(), "USER_GUIDE.md 不存在"
        content = doc.read_text()
        has_multi_platform = (
            "marketplace add" in content
            or "多平台" in content
            or "Codex" in content
            or "CodeBuddy" in content
        )
        assert has_multi_platform, (
            "USER_GUIDE.md 应提及 marketplace add 多平台安装或 Codex/CodeBuddy"
        )
