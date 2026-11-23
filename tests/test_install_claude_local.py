"""Claude Code 本机安装必须与开发工作区彻底解耦。"""

from __future__ import annotations

import json
import stat
import subprocess
import sys
from pathlib import Path

import pytest

from scripts import install_claude_local, install_codex_local
from scripts.install_claude_local import (
    CommandRunner,
    install_claude_marketplace,
    install_claude_release,
    prepare_existing_install_for_removal,
    prepare_orphaned_version_cache_for_removal,
    verify_claude_install,
)
from scripts.install_codex_local import StagedRelease
from tests.subprocess_env import build_test_subprocess_env

ROOT = Path(__file__).resolve().parents[1]


def test_install_rejects_unsupported_python_before_staging(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setattr(
        install_codex_local,
        "_python_version",
        lambda: (3, 9),
        raising=False,
    )
    monkeypatch.setattr(
        install_claude_local,
        "stage_archive",
        lambda *_args, **_kwargs: pytest.fail("must reject before staging"),
    )
    monkeypatch.setattr(
        sys,
        "argv",
        ["install_claude_local.py", "--archive", "/tmp/not-read.tar.gz"],
    )

    with pytest.raises(SystemExit) as error:
        install_claude_local.main()

    message = capsys.readouterr().err
    assert error.value.code == 2
    assert "Python 3.12" in message
    assert "uv run python" in message


def test_reinstall_unseals_only_enumerated_owned_cache(tmp_path: Path) -> None:
    boundary = tmp_path / "cache" / "auto-engineering" / "auto-engineering"
    plugin = boundary / "5.8.0-rc.5"
    plugin.mkdir(parents=True)
    payload = plugin / "build-info.json"
    payload.write_text("{}", encoding="utf-8")
    payload.chmod(0o444)
    plugin.chmod(0o555)

    prepare_existing_install_for_removal([{
        "id": "auto-engineering@auto-engineering",
        "scope": "user",
        "installPath": str(plugin),
    }], cache_root=boundary)

    assert stat.S_IMODE(plugin.stat().st_mode) == 0o755
    assert stat.S_IMODE(payload.stat().st_mode) == 0o644


def test_reinstall_rejects_enumerated_path_outside_owned_cache(tmp_path: Path) -> None:
    outside = tmp_path / "outside"
    outside.mkdir()

    with pytest.raises(RuntimeError, match="缓存边界"):
        prepare_existing_install_for_removal([{
            "id": "auto-engineering@auto-engineering",
            "scope": "user",
            "installPath": str(outside),
        }], cache_root=tmp_path / "cache")


def test_reinstall_unseals_exact_valid_orphan_version_cache(tmp_path: Path) -> None:
    boundary = tmp_path / "cache"
    orphan = boundary / "5.8.0-rc.5"
    orphan.mkdir(parents=True)
    (orphan / "build-info.json").write_text(json.dumps({
        "version": "5.8.0-rc.5",
        "build_id": "5.8.0-rc.5+sha256.aaaaaaaaaaaaaaaa",
    }), encoding="utf-8")
    orphan.chmod(0o555)

    prepare_orphaned_version_cache_for_removal(
        version="5.8.0-rc.5",
        cache_root=boundary,
    )

    assert stat.S_IMODE(orphan.stat().st_mode) == 0o755


def test_reinstall_rejects_orphan_with_wrong_build_identity(tmp_path: Path) -> None:
    boundary = tmp_path / "cache"
    orphan = boundary / "5.8.0-rc.5"
    orphan.mkdir(parents=True)
    (orphan / "build-info.json").write_text(json.dumps({
        "version": "5.8.0-rc.5",
        "build_id": "different-build",
    }), encoding="utf-8")

    with pytest.raises(RuntimeError, match="Build Identity"):
        prepare_orphaned_version_cache_for_removal(
            version="5.8.0-rc.5",
            cache_root=boundary,
        )


def _minimal_release(root: Path) -> None:
    (root / ".claude-plugin").mkdir(parents=True)
    (root / ".claude-plugin/marketplace.json").write_text(
        json.dumps({"name": "auto-engineering", "plugins": []}),
        encoding="utf-8",
    )


def test_direct_script_entrypoint_loads_without_repository_pythonpath(
    tmp_path: Path,
) -> None:
    environment = build_test_subprocess_env()
    result = subprocess.run(
        [sys.executable, "-S", str(ROOT / "scripts/install_claude_local.py"), "--help"],
        cwd=tmp_path,
        env=environment,
        capture_output=True,
        text=True,
        check=False,
    )

    assert result.returncode == 0, result.stderr
    assert "--staging-root" in result.stdout
    assert "--archive" in result.stdout


def test_marketplace_command_timeout_is_reported() -> None:
    command = ["claude", "plugin", "marketplace", "add", "fixture"]

    def timed_out(received: list[str]) -> subprocess.CompletedProcess[str]:
        raise subprocess.TimeoutExpired(received, timeout=120)

    with pytest.raises(RuntimeError, match="超过 120 秒"):
        install_claude_local._run_required(CommandRunner(timed_out), command)


def test_marketplace_default_runner_uses_bounded_timeout(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    captured: dict[str, object] = {}

    def fake_run(command: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
        captured["command"] = command
        captured.update(kwargs)
        return subprocess.CompletedProcess(command, 0, stdout="", stderr="")

    monkeypatch.setattr(install_claude_local.subprocess, "run", fake_run)

    install_claude_local._default_runner(["claude", "plugin", "list"])

    assert captured["timeout"] == 120


def test_archive_cli_installs_and_verifies_exact_release(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    archive = tmp_path / "release.tar.gz"
    archive.write_bytes(b"archive")
    staged = StagedRelease(
        root=tmp_path / "staged/5.8.0-rc.5+sha256.test",
        version="5.8.0-rc.5",
        build_id="5.8.0-rc.5+sha256.test",
        content_sha256="a" * 64,
    )
    calls: list[tuple[str, Path, Path]] = []

    def stage(
        archive_path: Path,
        staging_root: Path,
        *,
        development_root: Path,
    ) -> StagedRelease:
        assert archive_path == archive
        assert staging_root == tmp_path / "staging"
        assert development_root == tmp_path / "source"
        return staged

    monkeypatch.setattr(install_claude_local, "stage_archive", stage)
    monkeypatch.setattr(
        install_claude_local,
        "install_claude_release",
        lambda release_root, *, development_root: calls.append(
            ("install", release_root, development_root)
        ),
    )
    monkeypatch.setattr(
        install_claude_local,
        "verify_claude_install",
        lambda release, development_root: calls.append(
            ("verify", release.root, development_root)
        ),
    )
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "install_claude_local.py",
            "--root", str(tmp_path / "source"),
            "--staging-root", str(tmp_path / "staging"),
            "--archive", str(archive),
        ],
    )

    assert install_claude_local.main() == 0
    assert calls == [
        ("install", staged.root, tmp_path / "source"),
        ("verify", staged.root, tmp_path / "source"),
    ]


def test_install_registers_only_staged_claude_marketplace(tmp_path: Path) -> None:
    development_root = tmp_path / "source"
    staged_root = tmp_path / "releases/build-id"
    development_root.mkdir()
    _minimal_release(staged_root)
    commands: list[list[str]] = []

    def runner(command: list[str]) -> subprocess.CompletedProcess[str]:
        commands.append(command)
        stdout = "[]" if command == ["claude", "plugin", "list", "--json"] else "{}"
        return subprocess.CompletedProcess(command, 0, stdout, "")

    install_claude_release(
        staged_root,
        development_root=development_root,
        runner=CommandRunner(runner),
    )

    assert commands == [
        ["claude", "plugin", "list", "--json"],
        ["claude", "plugin", "uninstall", "auto-engineering@auto-engineering", "--scope", "user", "--yes"],
        ["claude", "plugin", "marketplace", "remove", "auto-engineering", "--scope", "user"],
        ["claude", "plugin", "marketplace", "add", str(staged_root), "--scope", "user"],
        ["claude", "plugin", "install", "auto-engineering@auto-engineering", "--scope", "user"],
    ]


def test_install_unseals_orphan_using_release_version(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    development_root = tmp_path / "source"
    staged_root = tmp_path / "releases/5.8.0-rc.5+sha256.test"
    development_root.mkdir()
    _minimal_release(staged_root)
    prepared: list[str] = []
    monkeypatch.setattr(
        install_claude_local,
        "prepare_existing_install_for_removal",
        lambda plugins: None,
    )
    monkeypatch.setattr(
        install_claude_local,
        "prepare_orphaned_version_cache_for_removal",
        lambda *, version, cache_root=None: prepared.append(version),
    )

    def runner(command: list[str]) -> subprocess.CompletedProcess[str]:
        stdout = "[]" if command == ["claude", "plugin", "list", "--json"] else "{}"
        return subprocess.CompletedProcess(command, 0, stdout, "")

    install_claude_release(
        staged_root,
        development_root=development_root,
        runner=CommandRunner(runner),
    )

    assert prepared == ["5.8.0-rc.5"]


def test_standard_install_uses_host_managed_github_marketplace() -> None:
    commands: list[list[str]] = []

    def runner(command: list[str]) -> subprocess.CompletedProcess[str]:
        commands.append(command)
        return subprocess.CompletedProcess(command, 0, "{}", "")

    install_claude_marketplace(
        source="qianminjian/Auto-engineering",
        runner=CommandRunner(runner),
    )

    assert commands == [
        [
            "claude", "plugin", "uninstall", "auto-engineering@auto-engineering",
            "--scope", "user", "--yes",
        ],
        [
            "claude", "plugin", "marketplace", "remove", "auto-engineering",
            "--scope", "user",
        ],
        [
            "claude", "plugin", "marketplace", "add",
            "qianminjian/Auto-engineering", "--scope", "user",
        ],
        [
            "claude", "plugin", "install", "auto-engineering@auto-engineering",
            "--scope", "user",
        ],
    ]


def test_install_rejects_release_inside_development_root(tmp_path: Path) -> None:
    development_root = tmp_path / "source"
    staged_root = development_root / "release"
    development_root.mkdir()
    _minimal_release(staged_root)

    with pytest.raises(ValueError, match="开发目录之外"):
        install_claude_release(staged_root, development_root=development_root)


def test_install_requires_claude_marketplace_manifest(tmp_path: Path) -> None:
    development_root = tmp_path / "source"
    staged_root = tmp_path / "release"
    development_root.mkdir()
    staged_root.mkdir()

    with pytest.raises(RuntimeError, match="Marketplace manifest"):
        install_claude_release(staged_root, development_root=development_root)


def _installed_fixture(tmp_path: Path) -> tuple[Path, Path, StagedRelease]:
    source = tmp_path / "source"
    release_root = tmp_path / "releases/build-id"
    plugin_root = tmp_path / "claude-cache/auto-engineering"
    source.mkdir()
    release_root.mkdir(parents=True)
    candidate_root = release_root / "plugins/auto-engineering"
    build_id = "5.8.0-rc.5+sha256.aaaaaaaaaaaaaaaa"
    build_info = json.dumps({
        "version": "5.8.0-rc.5",
        "build_id": build_id,
        "content_sha256": "a" * 64,
    })
    files = {
        "build-info.json": build_info,
        "auto_engineering/__init__.py": "__version__ = 'fixture'\n",
        "bin/ae-run": "#!/bin/sh\nexit 0\n",
    }
    for root in (candidate_root, plugin_root):
        for relative, content in files.items():
            path = root / relative
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(content, encoding="utf-8")
    (plugin_root / "bin/ae-run").chmod(0o755)
    (candidate_root / "bin/ae-run").chmod(0o755)
    return source, plugin_root, StagedRelease(
        root=release_root,
        version="5.8.0-rc.5",
        build_id=build_id,
        content_sha256="a" * 64,
    )


def test_verify_claude_install_binds_build_and_runtime_origin(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    source, plugin_root, release = _installed_fixture(tmp_path)
    marketplace_root = tmp_path / "claude-marketplace"
    marketplace_root.mkdir()
    responses = iter([
        [{"name": "auto-engineering", "installLocation": str(marketplace_root)}],
        [{
            "id": "auto-engineering@auto-engineering",
            "scope": "user",
            "enabled": True,
            "installPath": str(plugin_root),
        }],
    ])
    monkeypatch.setattr(install_claude_local, "_json_command", lambda command: next(responses))

    observed_environment: dict[str, str] = {}

    def run(command, **kwargs):
        environment = kwargs.get("env", {})
        observed_environment.update(environment)
        assert "CODEX_THREAD_ID" not in environment
        assert "CODEX_SESSION_ID" not in environment
        assert "CODEX_SANDBOX" not in environment
        if command[0].endswith("ae-run"):
            project = Path(kwargs["cwd"])
            assert (project / ".ae-state").is_dir()
            (project / ".ae-state/.ae-runtime").mkdir(parents=True)
        stdout = ""
        if command[0].endswith("python"):
            stdout = str(plugin_root / "auto_engineering/__init__.py") + "\n"
        return subprocess.CompletedProcess(command, 0, stdout, "")

    monkeypatch.setattr(install_claude_local.subprocess, "run", run)

    verify_claude_install(release, source)
    assert observed_environment["CLAUDE_CODE_ENTRYPOINT"] == "cli"


def test_verify_claude_install_rejects_modified_installed_plugin_file(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    source, plugin_root, release = _installed_fixture(tmp_path)
    (plugin_root / "auto_engineering/__init__.py").write_text(
        "__version__ = 'modified'\n", encoding="utf-8"
    )
    marketplace_root = tmp_path / "claude-marketplace"
    marketplace_root.mkdir()
    responses = iter([
        [{"name": "auto-engineering", "installLocation": str(marketplace_root)}],
        [{
            "id": "auto-engineering@auto-engineering",
            "scope": "user",
            "enabled": True,
            "installPath": str(plugin_root),
        }],
    ])
    monkeypatch.setattr(
        install_claude_local, "_json_command", lambda command: next(responses)
    )

    def run(command, **kwargs):
        if command[0].endswith("ae-run"):
            project = Path(kwargs["cwd"])
            (project / ".ae-state/.ae-runtime").mkdir(parents=True)
            return subprocess.CompletedProcess(command, 0, "", "")
        if command[0].endswith("python"):
            return subprocess.CompletedProcess(
                command, 0, str(plugin_root / "auto_engineering/__init__.py"), ""
            )
        return subprocess.CompletedProcess(command, 0, "", "")

    monkeypatch.setattr(install_claude_local.subprocess, "run", run)
    with pytest.raises(RuntimeError, match="Build Identity"):
        verify_claude_install(release, source)


def test_verify_claude_install_rejects_changed_executable_mode(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    source, plugin_root, release = _installed_fixture(tmp_path)
    (plugin_root / "bin/ae-run").chmod(0o644)
    marketplace_root = tmp_path / "claude-marketplace"
    marketplace_root.mkdir()
    responses = iter([
        [{"name": "auto-engineering", "installLocation": str(marketplace_root)}],
        [{
            "id": "auto-engineering@auto-engineering",
            "scope": "user",
            "enabled": True,
            "installPath": str(plugin_root),
        }],
    ])
    monkeypatch.setattr(
        install_claude_local, "_json_command", lambda command: next(responses)
    )

    def run(command, **kwargs):
        if command[0].endswith("ae-run"):
            project = Path(kwargs["cwd"])
            (project / ".ae-state/.ae-runtime").mkdir(parents=True)
            return subprocess.CompletedProcess(command, 0, "", "")
        if command[0].endswith("python"):
            return subprocess.CompletedProcess(
                command, 0, str(plugin_root / "auto_engineering/__init__.py"), ""
            )
        return subprocess.CompletedProcess(command, 0, "", "")

    monkeypatch.setattr(install_claude_local.subprocess, "run", run)
    with pytest.raises(RuntimeError, match="Build Identity"):
        verify_claude_install(release, source)


def test_verify_claude_install_rejects_different_build(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    source, plugin_root, release = _installed_fixture(tmp_path)
    (plugin_root / "build-info.json").write_text(
        json.dumps({"build_id": "different-build"}), encoding="utf-8"
    )
    responses = iter([
        [{"name": "auto-engineering", "installLocation": str(tmp_path / "marketplace")}],
        [{
            "id": "auto-engineering@auto-engineering",
            "scope": "user",
            "enabled": True,
            "installPath": str(plugin_root),
        }],
    ])
    monkeypatch.setattr(install_claude_local, "_json_command", lambda command: next(responses))

    with pytest.raises(RuntimeError, match="Build Identity"):
        verify_claude_install(release, source)
