"""真实宿主验收手册的可执行入口契约。"""

from __future__ import annotations

from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_real_host_install_uses_persistent_marketplace_root() -> None:
    runbook = (ROOT / "design/v5.8-Real-Host-Acceptance-Runbook.md").read_text(
        encoding="utf-8"
    )
    installation = runbook.split("## 3. 安装同一 Build", 1)[1].split("## 4.", 1)[0]

    assert "STAGING_ROOT=/tmp" not in runbook
    assert "--staging-root" not in installation
    assert ".local/share/auto-engineering/releases" in installation


def test_real_host_runbook_uses_locked_project_runner_for_installers() -> None:
    runbook = (ROOT / "design/v5.8-Real-Host-Acceptance-Runbook.md").read_text(
        encoding="utf-8"
    )
    normalized_runbook = " ".join(runbook.split())

    assert "uv run python scripts/install_codex_local.py" in runbook
    assert "uv run python scripts/install_claude_local.py" in runbook
    assert runbook.count("uv run python scripts/install_acceptance.py") == 4
    assert "python3 scripts/install_codex_local.py" not in runbook
    assert "python3 scripts/install_claude_local.py" not in runbook
    assert "python3 scripts/install_acceptance.py" not in runbook
    assert '"$PLUGIN_ROOT/bin/ae-run" build-info --expect-build-id' not in runbook
    assert "项目根手动运行 `build-info`" in runbook
    assert "适配器的 `--expect-build-id` 是强制预检" in runbook
    assert '  --expect-build-id "$EXPECTED_BUILD_ID" \\' in runbook
    assert "AE_INVOCATION_PROJECT_ROOT" in runbook
    assert "AE_PROJECT_ROOT_DRIFT" in runbook
    assert "--setting-sources user,project" in runbook
    assert "--strict-mcp-config" in runbook
    assert "  --disable-slash-commands --no-chrome" not in runbook
    assert "会关闭所有 Skill" in runbook
    assert "--max-coordinator-polls 8" in runbook
    claude_invocation = runbook.split(
        'HOST_OUTPUT="$CLAUDE_PROJECT_ROOT/claude-stream.jsonl"', 1
    )[1].split("```", 1)[0]
    assert "--auto-resume --max-resumes 8" in claude_invocation
    assert "--max-runtime-seconds 1200" in claude_invocation
    assert "--max-coordinator-polls 8" in claude_invocation
    assert "--max-budget-usd" not in claude_invocation
    assert '--failure-output "$EVIDENCE_ROOT/claude-l3-failure.json"' in runbook
    assert "--no-session-persistence" not in claude_invocation
    assert "禁用会话落盘" in runbook
    assert "HOST_COORDINATOR_POLL_LIMIT" in runbook
    assert "HOST_PROVIDER_STREAM_IDLE_TIMEOUT" in runbook
    assert '[observability]\nmetrics = "1"\ntoken-tracking = "1"' in runbook
    assert "两个 Canary 项目" in runbook
    assert "AE_METRICS=0" in runbook
    assert "AE_TOKEN_TRACKING=0" in runbook
    assert "不得先清理 lease 或写 Stop Report" in runbook
    assert "authentication_failed / Not logged in" in runbook
    assert "probe 必须在独立的临时目录运行" in runbook
    assert "不能在 Canary 项目根执行" in runbook
    assert '--project-root "codex=$CODEX_PROJECT_ROOT"' in runbook
    assert '--project-root "claude-code=$CLAUDE_PROJECT_ROOT"' in runbook
    assert "不一致" in runbook
    assert "立即停止本次验收" in runbook
    assert "design_structure_preflight" in runbook
    assert "零 Worker" in runbook
    assert "design.md" in runbook
    assert "--design-doc" in runbook
    assert "首个 Core 命令必须是 dev-loop --init" in runbook
    assert "禁止先调用 status" in runbook
    assert "EVENT_THREAD_NOT_FOUND" in runbook
    assert "业务范围的口号" in runbook
    assert "不得要求 Worker 故意违反 `expected_format`" in runbook
    assert "不得命令 Coordinator 故意提交无效 Result" in runbook
    assert "自然出现的、Core 明确允许修复的 Coordinator repair" in runbook
    assert "不重复同一提示词真跑" in runbook
    assert "若宿主适配器达到有界恢复上限且 Core 仍为 `CONTINUE`，本次 L3 标记为未完成" in runbook
    assert "只有修正已证实的验收参数后，方可使用新的空项目根重新开始" in runbook
    assert "完整 Canary 已到终态但没有自然产生该恢复事实，L3 即未通过" in runbook
    assert "Voice Clone" in runbook
    assert "不是本仓库的交付目标或 L4 发布门槛" in normalized_runbook
    assert "L4：Auto-Engineering Loop 黄金项目" in normalized_runbook
    assert '"scenario_id": "auto-engineering-loop-v1"' in normalized_runbook
    assert "不得把 Voice Clone 的 API" in normalized_runbook


def test_real_host_runbook_classifies_windows_smoke_and_installation_separately() -> None:
    runbook = (ROOT / "design/v5.8-Real-Host-Acceptance-Runbook.md").read_text(
        encoding="utf-8"
    )
    assert "Windows PowerShell：候选身份与归档冒烟" in runbook
    assert "Windows 产品安装状态（当前未验收）" in runbook
    assert "product_install.status -ne 'not_run'" in runbook
    assert "不提供 Windows 本机产品安装命令" in runbook
    assert "候选身份和归档冒烟，但产品安装、真实 Codex/Claude 会话及 L3/L4 均须标记" in " ".join(runbook.split())
    assert "不得跳过签名检查或把 archive smoke" in runbook
    assert "Windows venv 的 `Scripts/python.exe` 路径" in runbook
    assert "HOST_CLI_SIGNATURE_PLATFORM_UNSUPPORTED" in runbook
    assert "cli_signature.platform=macos" in runbook
    assert "Authenticode" in runbook


def test_host_entry_contract_rejects_vague_input_before_status_probe() -> None:
    skill = (ROOT / "skills/auto-engineering/SKILL.md").read_text(encoding="utf-8")
    command = (ROOT / "commands/dev-loop.md").read_text(encoding="utf-8")

    for content in (skill, command):
        assert "HOST_ENTRY_INPUT_REQUIRED" in content
        assert "泛化口号" in content
        assert "--design-doc <path>" in content
    assert "不得调用 `status`" in skill
    assert "不能 status-first" in command


def test_real_host_canary_uses_the_checked_in_deterministic_fixture() -> None:
    runbook = (ROOT / "design/v5.8-Real-Host-Acceptance-Runbook.md").read_text(
        encoding="utf-8"
    )
    fixture = (ROOT / "tests/fixtures/golden/l3_canary_design.md").read_text(
        encoding="utf-8"
    )
    normalized_runbook = " ".join(runbook.split())

    assert "tests/fixtures/golden/l3_canary_design.md" in runbook
    assert 'cp "$REPO_ROOT/tests/fixtures/golden/l3_canary_design.md"' in runbook
    assert 'git -C "$CODEX_PROJECT_ROOT" init' in runbook
    assert 'git -C "$CLAUDE_PROJECT_ROOT" init' in runbook
    assert "两个新的空路径" in runbook
    assert "不得删除或复用旧目录" in runbook
    assert "src/canary_math/counter.py" in fixture
    assert "tests/test_counter.py" in fixture
    assert "next_value(current: int, step: int = 1) -> int" in fixture
    assert "uv run pytest -q" in fixture
    assert "uv run ruff check src tests" in fixture
    assert "uv run mypy src tests" in fixture
    assert "uv build" in fixture
    assert "next_value(current, step)" in normalized_runbook
    assert "不得修改 Auto-Engineering Loop 源码" in runbook
    assert '/auto-engineering:dev-loop --design-doc design.md "' in normalized_runbook


def test_dev_loop_command_does_not_tick_a_gate_without_a_result() -> None:
    command = (ROOT / "commands/dev-loop.md").read_text(encoding="utf-8")

    assert 'if action.action in {"gate", "skip"}' not in command
    assert "operations.finalize.argv" in command
    assert "gate_resolution" in command
