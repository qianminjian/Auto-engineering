"""Release 归档 smoke 与真实产品安装验收分层测试。"""

from __future__ import annotations

import hashlib
import json
import subprocess
import sys
import tarfile
from pathlib import Path
from subprocess import CompletedProcess

import pytest

from scripts.build_release import build_archive
from tests.release_archive_fixtures import rewrite_archive_members
from tests.subprocess_env import build_test_subprocess_env


def test_packaged_claude_smoke_checks_attempt_record_before_launch(
    tmp_path: Path,
) -> None:
    from scripts.install_acceptance import _verify_packaged_claude_attempt_manifest

    evidence = _verify_packaged_claude_attempt_manifest(
        Path(__file__).parents[1], tmp_path, build_test_subprocess_env(),
    )

    assert evidence == ["claude_attempt_manifest"]


def test_verify_event_store_lifecycle_checks_status_and_resume(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from scripts import install_acceptance

    commands: list[list[str]] = []
    responses = iter(
        [
            CompletedProcess(
                args=[],
                returncode=0,
                stdout=json.dumps(
                    {"thread_id": "thread-1", "stage": "architect"},
                    ensure_ascii=False,
                ),
                stderr="",
            ),
            CompletedProcess(
                args=[],
                returncode=0,
                stdout=json.dumps(
                    {"thread_id": "thread-1", "stage": "architect"},
                    ensure_ascii=False,
                ),
                stderr="",
            ),
        ]
    )

    def fake_run(
        command: list[str],
        *,
        cwd: Path,
        env: dict[str, str],
        timeout: int = 120,
    ) -> CompletedProcess[str]:
        commands.append(command)
        return next(responses)

    monkeypatch.setattr(install_acceptance, "_run", fake_run)

    evidence = install_acceptance._verify_event_store_lifecycle(
        "scripts/ae-run",
        tmp_path,
        {},
        '{"thread_id": "thread-1", "stage": "architect"}\n',
    )

    assert evidence == ["status", "resume"]
    assert commands == [
        [
            "scripts/ae-run",
            "dev-loop",
            "--status",
            "--format",
            "json",
            "--project-root",
            str(tmp_path),
        ],
        [
            "scripts/ae-run",
            "dev-loop",
            "--resume",
            "thread-1",
            "--project-root",
            str(tmp_path),
        ],
    ]


def test_verify_runtime_semantic_contract_executes_installed_modules(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from scripts import install_acceptance

    commands: list[list[str]] = []

    def fake_run(command, *, cwd, env, timeout=120):
        commands.append(command)
        return CompletedProcess(command, 0, "semantic-contract-ok\n", "")

    monkeypatch.setattr(install_acceptance, "_run", fake_run)

    evidence = install_acceptance._verify_runtime_semantic_contract(
        tmp_path, {},
    )

    assert evidence == ["runtime_identity", "design_authority"]
    assert commands[0][:4] == ["uv", "run", "--project", str(tmp_path)]
    assert "ExecutionIdentity.worker" in commands[0][-1]
    assert "DesignAuthorityPolicy.default" in commands[0][-1]


def test_verify_build_identity_preflight_uses_installed_runner(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from scripts import install_acceptance

    commands: list[list[str]] = []
    expected = "5.8.0-rc.5+sha256." + "a" * 16

    def fake_run(command, *, cwd, env, timeout=120):
        commands.append(command)
        return CompletedProcess(
            command,
            0,
            json.dumps({
                "build_id": expected,
                "source_kind": "packaged",
                "version": "5.8.0-rc.5",
            }) + "\n",
            "",
        )

    monkeypatch.setattr(install_acceptance, "_run", fake_run)

    evidence = install_acceptance._verify_build_identity_preflight(
        "plugin/bin/ae-run", tmp_path, {}, expected,
    )

    assert evidence == ["build_identity_preflight"]
    assert commands == [[
        "plugin/bin/ae-run",
        "build-info",
        "--expect-build-id",
        expected,
    ]]


def test_hermetic_sync_requires_controlled_cache(tmp_path: Path) -> None:
    from scripts.install_acceptance import _hermetic_sync

    with pytest.raises(RuntimeError, match="HERMETIC_CACHE_REQUIRED"):
        _hermetic_sync(tmp_path, {}, None)


def test_hermetic_sync_is_frozen_and_offline(tmp_path: Path, monkeypatch) -> None:
    from scripts import install_acceptance

    cache = tmp_path / "cache"
    cache.mkdir()
    commands = []
    environment = {}
    monkeypatch.setattr(
        install_acceptance, "_run",
        lambda command, **kwargs: commands.append((command, kwargs))
        or CompletedProcess(command, 0, "", ""),
    )

    install_acceptance._hermetic_sync(tmp_path, environment, cache)

    assert commands[0][0] == [
        "uv", "sync", "--frozen", "--offline", "--project", str(tmp_path),
    ]
    assert commands[0][1]["env"]["UV_CACHE_DIR"] == str(cache.resolve())
    assert environment["UV_CACHE_DIR"] == str(cache.resolve())


def test_archive_smoke_supplies_host_session_identity() -> None:
    """Claude 归档验收必须模拟真实宿主会话，否则 Lease 应拒绝执行。"""

    from scripts import install_acceptance

    claude = install_acceptance._acceptance_environment("claude-code")
    codex = install_acceptance._acceptance_environment("codex")
    assert claude["CLAUDE_CODE"] == "1"
    assert claude["CLAUDE_CODE_SESSION_ID"] == "release-acceptance"
    assert codex["CODEX_THREAD_ID"] == "release-acceptance"
    assert codex["CODEX_SESSION_ID"] == "release-acceptance"


def test_archive_smoke_contract_keeps_runtime_config_optional() -> None:
    source = Path(__file__).parents[1] / "scripts" / "install_acceptance.py"
    text = source.read_text(encoding="utf-8")
    assert "不得自动写入 ae.toml" in text
    assert "首次启动未生成有效 standard profile" not in text


def test_safe_extract_archive_extracts_regular_member(tmp_path: Path) -> None:
    from scripts.install_acceptance import _safe_extract_archive

    source = tmp_path / "source"
    source.mkdir()
    (source / "asset.txt").write_text("ok", encoding="utf-8")
    archive = tmp_path / "release.tar.gz"
    with tarfile.open(archive, "w:gz") as package:
        package.add(source / "asset.txt", arcname="plugin/asset.txt")

    destination = tmp_path / "destination"
    destination.mkdir()
    with tarfile.open(archive, "r:gz") as package:
        _safe_extract_archive(package, destination)

    assert (destination / "plugin/asset.txt").read_text(encoding="utf-8") == "ok"


def test_safe_extract_archive_rejects_path_traversal(tmp_path: Path) -> None:
    from scripts.install_acceptance import _safe_extract_archive

    source = tmp_path / "escape.txt"
    source.write_text("blocked", encoding="utf-8")
    archive = tmp_path / "malicious.tar.gz"
    with tarfile.open(archive, "w:gz") as package:
        package.add(source, arcname="../escape.txt")

    destination = tmp_path / "destination"
    destination.mkdir()
    with tarfile.open(archive, "r:gz") as package:
        with pytest.raises(ValueError, match="不安全的归档路径"):
            _safe_extract_archive(package, destination)


def test_archive_build_info_is_validated_before_smoke(tmp_path: Path) -> None:
    from scripts import install_acceptance

    build_info = getattr(install_acceptance, "_read_archive_build_info", None)
    assert callable(build_info)
    (tmp_path / "build-info.json").write_text(
        json.dumps({
            "version": "5.8.0-rc.5",
            "build_id": "5.8.0-rc.5+sha256.aaaaaaaaaaaaaaaa",
            "content_sha256": "a" * 64,
        }),
        encoding="utf-8",
    )

    assert build_info(tmp_path) == {
        "version": "5.8.0-rc.5",
        "build_id": "5.8.0-rc.5+sha256.aaaaaaaaaaaaaaaa",
        "content_sha256": "a" * 64,
    }


def test_accept_archive_rejects_tampered_payload_before_extraction(
    tmp_path: Path,
) -> None:
    from scripts.install_acceptance import accept_archive

    source_root = Path(__file__).parents[1]
    archive = build_archive(source_root, tmp_path / "release.tar.gz")
    tampered = tmp_path / "tampered.tar.gz"
    rewrite_archive_members(
        archive,
        tampered,
        ("plugins/auto-engineering/scripts/install_acceptance.py",),
    )
    workspace = tmp_path / "workspace"

    with pytest.raises(ValueError, match="CANDIDATE_PLUGIN_PROJECTION_MISMATCH"):
        accept_archive(tampered, "codex", workspace)

    assert not workspace.exists()


def test_accept_archive_reports_exact_archive_file_sha256(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from scripts import install_acceptance

    archive = build_archive(Path(__file__).parents[1], tmp_path / "release.tar.gz")
    expected_archive_sha256 = hashlib.sha256(archive.read_bytes()).hexdigest()
    monkeypatch.setattr(install_acceptance, "check_host_package", lambda *_args: [])
    monkeypatch.setattr(install_acceptance, "_hermetic_sync", lambda *_args: None)
    monkeypatch.setattr(
        install_acceptance, "_verify_build_identity_preflight", lambda *_args: [],
    )
    monkeypatch.setattr(
        install_acceptance, "_verify_event_store_lifecycle", lambda *_args: [],
    )
    monkeypatch.setattr(
        install_acceptance, "_verify_runtime_semantic_contract", lambda *_args: [],
    )

    def fake_run(command: list[str], **_kwargs: object) -> CompletedProcess[str]:
        if "doctor" in command:
            stdout = "宿主模式已启用"
        elif "--help" in command:
            stdout = "--record-worker-outcome --isolation-evidence"
        elif "--init" in command:
            stdout = json.dumps({"action": "project_setup_required"})
        else:
            stdout = ""
        return CompletedProcess(command, 0, stdout, "")

    monkeypatch.setattr(install_acceptance, "_run", fake_run)

    report = install_acceptance.accept_archive(archive, "codex", tmp_path / "workspace")

    assert report["archive_smoke"]["archive_sha256"] == expected_archive_sha256
    assert report["archive_smoke"]["content_sha256"] != expected_archive_sha256
    assert report["product_install"]["status"] == "not_run"


def test_install_acceptance_direct_script_bootstraps_core_package() -> None:
    script = Path(__file__).parents[1] / "scripts" / "install_acceptance.py"
    result = subprocess.run(
        [sys.executable, str(script), "--help"],
        capture_output=True,
        text=True,
        check=False,
    )

    assert result.returncode == 0
    assert "--archive" in result.stdout


def test_windows_archive_runner_uses_available_posix_shell(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from scripts import install_acceptance

    runner = tmp_path / "ae-run"
    runner.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    monkeypatch.setattr(install_acceptance.shutil, "which", lambda name: "C:/Git/bin/sh.exe")

    command = install_acceptance._command_for_platform(
        [str(runner), "doctor"], platform="win32",
    )

    assert command == ["C:/Git/bin/sh.exe", str(runner), "doctor"]


def test_windows_archive_runner_reports_missing_posix_shell(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from scripts import install_acceptance

    runner = tmp_path / "ae-run"
    runner.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    monkeypatch.setattr(install_acceptance.shutil, "which", lambda _name: None)

    with pytest.raises(RuntimeError, match="WINDOWS_POSIX_SHELL_REQUIRED"):
        install_acceptance._command_for_platform(
            [str(runner), "doctor"], platform="win32",
        )


def test_main_reports_product_install_as_not_run(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    from scripts import install_acceptance

    archive = tmp_path / "release.tar.gz"
    archive.touch()
    monkeypatch.setattr(
        install_acceptance,
        "accept_archive",
        lambda archive, host, workspace, wheel_cache=None: {
            "host": host,
            "archive_smoke": {
                "status": "pass",
                "evidence": ["package", "doctor", "minimal_tick"],
            },
            "product_install": {
                "status": "not_run",
                "reason": "需要在真实宿主产品内执行",
            },
        },
    )
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "install_acceptance.py",
            "--archive",
            str(archive),
            "--host",
            "codex",
        ],
    )

    assert install_acceptance.main() == 0
    report = json.loads(capsys.readouterr().out)

    assert report["archive_smoke"]["status"] == "pass"
    assert report["product_install"]["status"] == "not_run"
    assert report["product_install"]["reason"]
