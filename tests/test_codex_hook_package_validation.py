"""Codex Release 包必须正确声明并包含 Hook 配置。"""

from __future__ import annotations

import json
from pathlib import Path

from scripts.check_host_package import check_host_package


def _minimal_codex_package(root: Path, hook_reference: str) -> None:
    (root / ".codex-plugin").mkdir(parents=True)
    (root / ".codex-plugin/plugin.json").write_text(
        json.dumps({"name": "auto-engineering", "hooks": hook_reference}),
        encoding="utf-8",
    )
    (root / "skills/auto-engineering").mkdir(parents=True)
    (root / "skills/auto-engineering/SKILL.md").write_text(
        "$auto-engineering ae-run", encoding="utf-8"
    )
    for relative in (
        "AGENTS.md",
        "hooks/scope.sh",
        "hooks/scope.py",
        "bin/ae-run",
        "scripts/ae-run",
    ):
        path = root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("ok", encoding="utf-8")
    hook = root / "hooks/codex-hook.sh"
    hook.parent.mkdir(parents=True, exist_ok=True)
    hook.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    hook.chmod(0o755)
    events = (
        "SessionStart",
        "PreToolUse",
        "PostToolUse",
        "Stop",
        "SessionEnd",
        "SubagentStop",
    )
    (root / "hooks-codex.json").write_text(
        json.dumps(
            {
                "hooks": {
                    event: [
                        {
                            "hooks": [
                                {
                                    "type": "command",
                                    "command": f'"$PLUGIN_ROOT/hooks/codex-hook.sh" {event}',
                                }
                            ]
                        }
                    ]
                    for event in events
                }
            }
        ),
        encoding="utf-8",
    )


def test_codex_package_rejects_missing_declared_hook_file(tmp_path: Path) -> None:
    _minimal_codex_package(tmp_path, "./missing-hooks.json")

    errors = check_host_package(tmp_path, "codex")

    assert any("Hook 配置文件不存在" in error for error in errors)


def test_codex_package_rejects_hook_path_outside_plugin(tmp_path: Path) -> None:
    _minimal_codex_package(tmp_path, "../outside.json")
    (tmp_path.parent / "outside.json").write_text("{}", encoding="utf-8")

    errors = check_host_package(tmp_path, "codex")

    assert any("Hook 配置路径越出插件目录" in error for error in errors)


def test_codex_package_rejects_hook_symlink_escape(tmp_path: Path) -> None:
    _minimal_codex_package(tmp_path, "./hooks-link.json")
    outside = tmp_path.parent / "outside-hooks.json"
    outside.write_text('{"hooks": {}}', encoding="utf-8")
    (tmp_path / "hooks-link.json").symlink_to(outside)

    errors = check_host_package(tmp_path, "codex")

    assert any("Hook 配置路径越出插件目录" in error for error in errors)


def test_codex_package_rejects_invalid_hook_json(tmp_path: Path) -> None:
    _minimal_codex_package(tmp_path, "./hooks-codex.json")
    (tmp_path / "hooks-codex.json").write_text("not-json", encoding="utf-8")

    errors = check_host_package(tmp_path, "codex")

    assert any("Hook 配置不是有效 JSON" in error for error in errors)


def test_codex_package_rejects_hook_json_without_event_map(tmp_path: Path) -> None:
    _minimal_codex_package(tmp_path, "./hooks-codex.json")
    (tmp_path / "hooks-codex.json").write_text(
        json.dumps({"hooks": []}), encoding="utf-8"
    )

    errors = check_host_package(tmp_path, "codex")

    assert any("必须包含 hooks 对象" in error for error in errors)


def test_codex_package_rejects_non_object_plugin_manifest(tmp_path: Path) -> None:
    _minimal_codex_package(tmp_path, "./hooks-codex.json")
    (tmp_path / ".codex-plugin/plugin.json").write_text("[]", encoding="utf-8")

    errors = check_host_package(tmp_path, "codex")

    assert any("manifest 必须是 JSON 对象" in error for error in errors)


def test_codex_package_rejects_command_not_invoking_packaged_hook(tmp_path: Path) -> None:
    _minimal_codex_package(tmp_path, "./hooks-codex.json")
    manifest = tmp_path / "hooks-codex.json"
    payload = json.loads(manifest.read_text(encoding="utf-8"))
    payload["hooks"]["SessionStart"][0]["hooks"][0]["command"] = (
        "echo hooks/codex-hook.sh"
    )
    manifest.write_text(json.dumps(payload), encoding="utf-8")

    errors = check_host_package(tmp_path, "codex")

    assert any("未调用包内 hooks/codex-hook.sh" in error for error in errors)


def test_codex_package_rejects_missing_or_non_executable_hook_script(
    tmp_path: Path,
) -> None:
    _minimal_codex_package(tmp_path, "./hooks-codex.json")
    hook = tmp_path / "hooks/codex-hook.sh"
    hook.chmod(0o644)

    errors = check_host_package(tmp_path, "codex")

    assert any("hooks/codex-hook.sh 必须是可执行文件" in error for error in errors)


def test_codex_package_rejects_missing_hook_script(tmp_path: Path) -> None:
    _minimal_codex_package(tmp_path, "./hooks-codex.json")
    (tmp_path / "hooks/codex-hook.sh").unlink()

    errors = check_host_package(tmp_path, "codex")

    assert any("Codex Hook 脚本 hooks/codex-hook.sh 不存在" in error for error in errors)
