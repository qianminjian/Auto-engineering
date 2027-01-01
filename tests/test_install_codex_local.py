"""Codex 本机安装必须与开发工作区彻底解耦。"""

from __future__ import annotations

import json
import shutil
import stat
import subprocess
import sys
from pathlib import Path

import pytest

from scripts import install_codex_local
from scripts.build_release import build_archive
from scripts.install_codex_local import (
    CommandRunner,
    StagedRelease,
    _seal_release_tree,
    install_codex_marketplace,
    install_codex_release,
    stage_archive,
    stage_release,
    verify_codex_hook_wire_contract,
    verify_runtime_paths,
)
from tests.release_archive_fixtures import rewrite_archive_members
from tests.subprocess_env import build_test_subprocess_env

ROOT = Path(__file__).resolve().parents[1]


def test_sealed_release_is_read_only(tmp_path: Path) -> None:
    release = tmp_path / "release"
    plugin = release / "plugins" / "auto-engineering"
    plugin.mkdir(parents=True)
    launcher = plugin / "bin" / "ae-run"
    launcher.parent.mkdir()
    launcher.write_text("#!/bin/sh\n", encoding="utf-8")
    launcher.chmod(0o755)

    _seal_release_tree(release)

    assert stat.S_IMODE(release.stat().st_mode) == 0o555
    assert stat.S_IMODE(plugin.stat().st_mode) == 0o555
    assert stat.S_IMODE(launcher.stat().st_mode) == 0o555


def test_seal_release_rejects_tree_that_remains_writable(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    release = tmp_path / "release"
    plugin = release / "plugins" / "auto-engineering"
    plugin.mkdir(parents=True)
    (plugin / "module.py").write_text("VALUE = 1\n", encoding="utf-8")
    original_chmod = Path.chmod

    def ignore_chmod(path: Path, mode: int, *, follow_symlinks: bool = True) -> None:
        if path == release:
            return
        original_chmod(path, mode, follow_symlinks=follow_symlinks)

    monkeypatch.setattr(Path, "chmod", ignore_chmod)

    with pytest.raises(RuntimeError, match="封存后仍可写"):
        _seal_release_tree(release)


def test_direct_script_entrypoint_loads_without_repository_pythonpath(
    tmp_path: Path,
) -> None:
    environment = build_test_subprocess_env()
    result = subprocess.run(
        [sys.executable, "-S", str(ROOT / "scripts/install_codex_local.py"), "--help"],
        cwd=tmp_path,
        env=environment,
        capture_output=True,
        text=True,
        check=False,
    )

    assert result.returncode == 0, result.stderr
    assert "--staging-root" in result.stdout
    assert "--archive" in result.stdout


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
        install_codex_local,
        "stage_archive",
        lambda *_args, **_kwargs: pytest.fail("must reject before staging"),
    )
    monkeypatch.setattr(
        sys,
        "argv",
        ["install_codex_local.py", "--archive", "/tmp/not-read.tar.gz"],
    )

    with pytest.raises(SystemExit) as error:
        install_codex_local.main()

    message = capsys.readouterr().err
    assert error.value.code == 2
    assert "Python 3.12" in message
    assert "uv run python" in message


def test_marketplace_command_timeout_is_reported() -> None:
    command = ["codex", "plugin", "marketplace", "add", "fixture"]

    def timed_out(received: list[str]) -> subprocess.CompletedProcess[str]:
        raise subprocess.TimeoutExpired(received, timeout=120)

    with pytest.raises(RuntimeError, match="超过 120 秒"):
        install_codex_local._run_required(CommandRunner(timed_out), command)


def test_marketplace_default_runner_uses_bounded_timeout(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    captured: dict[str, object] = {}

    def fake_run(command: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
        captured["command"] = command
        captured.update(kwargs)
        return subprocess.CompletedProcess(command, 0, stdout="", stderr="")

    monkeypatch.setattr(install_codex_local.subprocess, "run", fake_run)

    install_codex_local._default_runner(["codex", "plugin", "list"])

    assert captured["timeout"] == 120


def _minimal_release(root: Path) -> None:
    (root / ".agents/plugins").mkdir(parents=True)
    (root / "plugins/auto-engineering/bin").mkdir(parents=True)
    (root / ".agents/plugins/marketplace.json").write_text(
        json.dumps({"name": "auto-engineering", "plugins": []}),
        encoding="utf-8",
    )
    (root / "build-info.json").write_text(
        json.dumps(
            {
                "schema_version": "1.0",
                "version": "5.8.0-rc.5",
                "content_sha256": "a" * 64,
                "build_id": "5.8.0-rc.5+sha256.aaaaaaaaaaaaaaaa",
            }
        ),
        encoding="utf-8",
    )


def test_stage_release_rejects_destination_inside_development_root(
    tmp_path: Path,
) -> None:
    development_root = tmp_path / "source"
    development_root.mkdir()

    with pytest.raises(ValueError, match="开发目录之外"):
        stage_release(
            development_root,
            development_root / ".release-install",
        )


def test_stage_archive_preserves_content_addressed_build_identity(
    tmp_path: Path,
) -> None:
    archive = tmp_path / "release.tar.gz"
    build_archive(ROOT, archive)

    release = stage_archive(archive, tmp_path / "staging")

    assert release.root == (tmp_path / "staging" / release.build_id).resolve()
    assert release.build_id.startswith("5.8.0-rc.5+sha256.")
    assert (release.root / "build-info.json").is_file()
    assert (release.root / "plugins/auto-engineering/build-info.json").is_file()


def test_stage_archive_rejects_tampered_plugin_projection_before_staging(
    tmp_path: Path,
) -> None:
    archive = tmp_path / "release.tar.gz"
    build_archive(ROOT, archive)
    tampered = tmp_path / "tampered.tar.gz"
    rewrite_archive_members(
        archive,
        tampered,
        ("plugins/auto-engineering/scripts/install_acceptance.py",),
    )
    staging = tmp_path / "staging"

    with pytest.raises(ValueError, match="CANDIDATE_PLUGIN_PROJECTION_MISMATCH"):
        stage_archive(tampered, staging)

    assert not staging.exists()


def test_stage_archive_reuses_release_won_by_concurrent_installer(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """同一 Build 的并发暂存不能因目录移动竞争失败。"""
    archive = tmp_path / "release.tar.gz"
    build_archive(ROOT, archive)
    original_replace = install_codex_local.os.replace

    def racing_replace(source: str | Path, destination: str | Path) -> None:
        destination_path = Path(destination)
        shutil.copytree(source, destination_path)
        raise OSError("simulated concurrent directory move")

    monkeypatch.setattr(install_codex_local.os, "replace", racing_replace)

    release = stage_archive(archive, tmp_path / "staging")

    assert release.root.is_dir()
    assert release.build_id in release.root.name
    monkeypatch.setattr(install_codex_local.os, "replace", original_replace)


def test_archive_cli_installs_and_verifies_exact_release(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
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

    monkeypatch.setattr(install_codex_local, "stage_archive", stage)
    monkeypatch.setattr(
        install_codex_local,
        "install_codex_release",
        lambda release_root, *, development_root: calls.append(
            ("install", release_root, development_root)
        ),
    )
    monkeypatch.setattr(
        install_codex_local,
        "verify_codex_install",
        lambda release, development_root: calls.append(
            ("verify", release.root, development_root)
        ),
    )
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "install_codex_local.py",
            "--root", str(tmp_path / "source"),
            "--staging-root", str(tmp_path / "staging"),
            "--archive", str(archive),
        ],
    )

    assert install_codex_local.main() == 0
    assert calls == [
        ("install", staged.root, tmp_path / "source"),
        ("verify", staged.root, tmp_path / "source"),
    ]
    payload = json.loads(capsys.readouterr().out)
    assert payload["hook_activation"] == {
        "status": "not_verified",
        "message": (
            "Codex 钩子尚未验证。即使版本号不变，更新插件内容也可能需要重新审核。"
            "请在启动审核或 /hooks 中逐项核对 Auto-Engineering 钩子，"
            "确认信任后新建对话验证。旧对话可能仍沿用更新前的状态。"
        ),
    }


def test_install_registers_only_staged_marketplace(tmp_path: Path) -> None:
    development_root = tmp_path / "source"
    staged_root = tmp_path / "releases" / "build-id"
    development_root.mkdir()
    _minimal_release(staged_root)
    commands: list[list[str]] = []

    def runner(command: list[str]) -> subprocess.CompletedProcess[str]:
        commands.append(command)
        return subprocess.CompletedProcess(command, 0, "{}", "")

    install_codex_release(
        staged_root,
        development_root=development_root,
        runner=CommandRunner(runner),
    )

    assert commands == [
        ["codex", "plugin", "remove", "auto-engineering@auto-engineering", "--json"],
        ["codex", "plugin", "marketplace", "remove", "auto-engineering", "--json"],
        ["codex", "plugin", "marketplace", "add", str(staged_root), "--json"],
        ["codex", "plugin", "add", "auto-engineering@auto-engineering", "--json"],
    ]


def test_fresh_install_tolerates_only_missing_old_registration(tmp_path: Path) -> None:
    development_root = tmp_path / "source"
    staged_root = tmp_path / "releases" / "build-id"
    development_root.mkdir()
    _minimal_release(staged_root)
    calls = 0

    def runner(command: list[str]) -> subprocess.CompletedProcess[str]:
        nonlocal calls
        calls += 1
        if calls <= 2:
            return subprocess.CompletedProcess(command, 1, "", "not installed")
        return subprocess.CompletedProcess(command, 0, "{}", "")

    install_codex_release(
        staged_root,
        development_root=development_root,
        runner=CommandRunner(runner),
    )
    assert calls == 4


def test_standard_install_uses_host_managed_github_marketplace() -> None:
    commands: list[list[str]] = []

    def runner(command: list[str]) -> subprocess.CompletedProcess[str]:
        commands.append(command)
        return subprocess.CompletedProcess(command, 0, "{}", "")

    install_codex_marketplace(
        source="qianminjian/Auto-engineering",
        ref="main",
        runner=CommandRunner(runner),
    )

    assert commands == [
        ["codex", "plugin", "remove", "auto-engineering@auto-engineering", "--json"],
        ["codex", "plugin", "marketplace", "remove", "auto-engineering", "--json"],
        [
            "codex", "plugin", "marketplace", "add",
            "qianminjian/Auto-engineering", "--ref", "main", "--json",
        ],
        ["codex", "plugin", "add", "auto-engineering@auto-engineering", "--json"],
    ]


def test_runtime_path_verification_rejects_development_origin(
    tmp_path: Path,
) -> None:
    development_root = tmp_path / "source"
    install_root = tmp_path / "installed"
    development_root.mkdir()
    install_root.mkdir()

    with pytest.raises(RuntimeError, match="开发目录"):
        verify_runtime_paths(
            development_root=development_root,
            marketplace_root=install_root,
            plugin_root=install_root / "plugin",
            module_origin=development_root / "auto_engineering/__init__.py",
            runtime_root=install_root / "project/.ae-state/.ae-runtime",
        )


def test_runtime_path_verification_accepts_isolated_origins(
    tmp_path: Path,
) -> None:
    development_root = tmp_path / "source"
    marketplace_root = tmp_path / "releases" / "build-id"
    plugin_root = tmp_path / "cache" / "auto-engineering"
    development_root.mkdir()
    marketplace_root.mkdir(parents=True)
    plugin_root.mkdir(parents=True)
    (tmp_path / "project/.ae-state/.ae-runtime").mkdir(parents=True)

    verify_runtime_paths(
        development_root=development_root,
        marketplace_root=marketplace_root,
        plugin_root=plugin_root,
        module_origin=plugin_root / "auto_engineering/__init__.py",
        runtime_root=tmp_path / "project/.ae-state/.ae-runtime",
    )


def test_installed_codex_hook_wire_contract_blocks_before_mutation(
    tmp_path: Path,
) -> None:
    project = tmp_path / "project"
    (project / ".ae-state").mkdir(parents=True)
    verify_codex_hook_wire_contract(
        plugin_root=ROOT,
        project_root=project,
        environment=build_test_subprocess_env(),
    )
    runtime = project / ".ae-state" / ".ae-runtime"
    python = runtime / ("Scripts/python.exe" if sys.platform == "win32" else "bin/python")
    version = subprocess.run(
        [str(python), "-I", "-c", "import sys; print(*sys.version_info[:2])"],
        env=build_test_subprocess_env(), capture_output=True, text=True, check=True, timeout=5,
    )
    assert version.stdout.strip() == f"{sys.version_info.major} {sys.version_info.minor}"


def test_codex_install_rejects_loaded_plugin_with_different_build_identity(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Marketplace 注册正确但缓存内容过期时，安装验收必须 fail-closed。"""
    development_root = tmp_path / "source"
    release_root = tmp_path / "releases/5.8.0-rc.5+sha256.aaaaaaaaaaaaaaaa"
    plugin_root = release_root / "plugins/auto-engineering"
    runtime_root = tmp_path / "project/.ae-state/.ae-runtime"
    development_root.mkdir()
    (plugin_root / "bin").mkdir(parents=True)
    (plugin_root / "build-info.json").write_text(
        json.dumps({
            "version": "5.8.0-rc.5",
            "build_id": "5.8.0-rc.5+sha256.bbbbbbbbbbbbbbbb",
            "content_sha256": "b" * 64,
        }),
        encoding="utf-8",
    )
    release = StagedRelease(
        root=release_root,
        version="5.8.0-rc.5",
        build_id="5.8.0-rc.5+sha256.aaaaaaaaaaaaaaaa",
        content_sha256="a" * 64,
    )

    def list_command(command: list[str]) -> subprocess.CompletedProcess[str]:
        if command[-1] == "list" and "marketplace" in command:
            return subprocess.CompletedProcess(command, 0, str(release_root), "")
        assert command == ["codex", "plugin", "list", "--marketplace", "auto-engineering", "--json"]
        return subprocess.CompletedProcess(
            command,
            0,
            json.dumps({
                "installed": [{
                    "pluginId": "auto-engineering@auto-engineering",
                    "source": {"source": "local", "path": str(plugin_root)},
                }],
            }),
            "",
        )

    monkeypatch.setattr(install_codex_local, "_default_runner", list_command)

    project_root = tmp_path / "project"
    project_root.mkdir(exist_ok=True)

    class TemporaryProject:
        def __enter__(self) -> str:
            return str(project_root)

        def __exit__(self, *_: object) -> None:
            return None

    monkeypatch.setattr(
        install_codex_local.tempfile,
        "TemporaryDirectory",
        lambda **_: TemporaryProject(),
    )

    def fake_subprocess_run(command: list[str], **_: object) -> subprocess.CompletedProcess[str]:
        if "doctor" in command:
            runtime_root.mkdir(parents=True, exist_ok=True)
            return subprocess.CompletedProcess(command, 0, "", "")
        return subprocess.CompletedProcess(
            command, 0, str(plugin_root / "auto_engineering/__init__.py"), ""
        )

    monkeypatch.setattr(install_codex_local.subprocess, "run", fake_subprocess_run)

    with pytest.raises(RuntimeError, match="Build Identity"):
        install_codex_local.verify_codex_install(
            release,
            development_root,
        )


def test_codex_plugin_verification_rejects_modified_installed_file(
    tmp_path: Path,
) -> None:
    release_root = tmp_path / "candidate"
    candidate_plugin = release_root / "plugins/auto-engineering"
    installed_plugin = tmp_path / "installed/auto-engineering"
    build_id = "5.8.0-rc.5+sha256.aaaaaaaaaaaaaaaa"
    build_info = json.dumps({
        "version": "5.8.0-rc.5",
        "build_id": build_id,
        "content_sha256": "a" * 64,
    })
    for root in (candidate_plugin, installed_plugin):
        (root / "auto_engineering").mkdir(parents=True)
        (root / "build-info.json").write_text(build_info, encoding="utf-8")
        (root / "auto_engineering/__init__.py").write_text(
            "__version__ = 'candidate'\n", encoding="utf-8"
        )
    (installed_plugin / "auto_engineering/__init__.py").write_text(
        "__version__ = 'modified'\n", encoding="utf-8"
    )
    release = StagedRelease(
        root=release_root,
        version="5.8.0-rc.5",
        build_id=build_id,
        content_sha256="a" * 64,
    )
    plugin_list = json.dumps({
        "installed": [{
            "pluginId": install_codex_local.PLUGIN_ID,
            "source": {"source": "local", "path": str(installed_plugin)},
        }],
    })

    with pytest.raises(RuntimeError, match="Build Identity"):
        install_codex_local._validate_codex_plugin_build(plugin_list, release)


def test_windows_install_verification_wraps_posix_entrypoint(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    runner = tmp_path / "plugin/bin/ae-run"
    runner.parent.mkdir(parents=True)
    runner.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    monkeypatch.setattr(install_codex_local.sys, "platform", "win32")
    monkeypatch.setattr(
        install_codex_local._INSTALL_ACCEPTANCE.shutil,
        "which",
        lambda _: "C:/Git/bin/sh.exe",
    )

    command = install_codex_local._host_command([str(runner), "doctor"])

    assert command == ["C:/Git/bin/sh.exe", str(runner), "doctor"]


def test_runtime_python_path_uses_windows_venv_layout(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(install_codex_local.sys, "platform", "win32")

    assert install_codex_local._runtime_python_path(tmp_path / "runtime") == (
        tmp_path / "runtime/Scripts/python.exe"
    )


def test_codex_plugin_verification_rejects_changed_executable_mode(
    tmp_path: Path,
) -> None:
    release_root = tmp_path / "candidate"
    candidate_plugin = release_root / "plugins/auto-engineering"
    installed_plugin = tmp_path / "installed/auto-engineering"
    build_id = "5.8.0-rc.5+sha256.aaaaaaaaaaaaaaaa"
    build_info = json.dumps({
        "version": "5.8.0-rc.5",
        "build_id": build_id,
        "content_sha256": "a" * 64,
    })
    for root in (candidate_plugin, installed_plugin):
        (root / "bin").mkdir(parents=True)
        (root / "build-info.json").write_text(build_info, encoding="utf-8")
        (root / "bin/ae-run").write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    (candidate_plugin / "bin/ae-run").chmod(0o755)
    (installed_plugin / "bin/ae-run").chmod(0o644)
    release = StagedRelease(
        root=release_root,
        version="5.8.0-rc.5",
        build_id=build_id,
        content_sha256="a" * 64,
    )
    plugin_list = json.dumps({
        "installed": [{
            "pluginId": install_codex_local.PLUGIN_ID,
            "source": {"source": "local", "path": str(installed_plugin)},
        }],
    })

    with pytest.raises(RuntimeError, match="Build Identity"):
        install_codex_local._validate_codex_plugin_build(plugin_list, release)
