"""宿主原生 Marketplace 登记核验。"""

from __future__ import annotations

import json
import shutil
import subprocess
import tarfile
from pathlib import Path

import pytest

from scripts import build_release, installation_registry
from scripts.installation_registry import (
    InstallationRegistryError,
    probe_installed_plugin,
)
from scripts.installation_registry import (
    _expected_plugin_files as _real_expected_plugin_files,
)


@pytest.fixture(autouse=True)
def host_cli_on_path(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    binaries = {}
    for name in ("codex", "claude"):
        binary = tmp_path / "bin" / name
        binary.parent.mkdir(parents=True, exist_ok=True)
        binary.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
        binary.chmod(0o755)
        binaries[name] = str(binary.resolve())
    monkeypatch.setattr(
        shutil,
        "which",
        lambda name: binaries.get(name),
    )
    monkeypatch.setattr(
        installation_registry,
        "inspect_host_cli_signature",
        lambda host, path: {
            "verification_status": "verified",
            "platform": "macos",
            "executables": [{
                "path": path,
                "authority": (
                    "Developer ID Application: OpenAI OpCo, LLC (2DC432GLL2)"
                    if host == "codex"
                    else "Developer ID Application: Anthropic PBC (Q6L2SF6YDW)"
                ),
                "team_identifier": (
                    "2DC432GLL2" if host == "codex" else "Q6L2SF6YDW"
                ),
                "cdhash": "a" * 40,
            }],
        },
    )
    monkeypatch.setattr(
        installation_registry,
        "_release_content_digest",
        lambda root: json.loads(
            (Path(root) / "build-info.json").read_text(encoding="utf-8")
        )["content_sha256"],
    )
    monkeypatch.setattr(
        installation_registry,
        "_expected_plugin_files",
        lambda root: {Path("build-info.json"): Path(root) / "build-info.json"},
    )


def _build_info(root: Path, *, build_id: str, content_sha256: str) -> None:
    root.mkdir(parents=True, exist_ok=True)
    payload = json.dumps({
        "version": "5.8.0-rc.5",
        "build_id": build_id,
        "content_sha256": content_sha256,
    })
    (root / "build-info.json").write_text(payload, encoding="utf-8")
    if root.parent.name == "plugins":
        (root.parent.parent / "build-info.json").write_text(payload, encoding="utf-8")
    for path in sorted(root.rglob("*"), key=lambda item: len(item.parts), reverse=True):
        if path.is_dir():
            path.chmod(0o555)
        else:
            path.chmod(0o444)
    root.chmod(0o555)


def test_registry_rejects_writable_installed_plugin_tree(tmp_path: Path) -> None:
    plugin = tmp_path / "plugin"
    _build_info(plugin, build_id="5.8.0-rc.5+sha256.aaaa", content_sha256="a" * 64)
    (plugin / "build-info.json").chmod(0o644)

    with pytest.raises(InstallationRegistryError, match="INSTALLED_PLUGIN_TREE_WRITABLE"):
        installation_registry._verify_plugin_tree_read_only(plugin)


def test_codex_probe_rejects_a_writable_registered_plugin_tree(
    tmp_path: Path,
) -> None:
    digest = "b" * 64
    build_id = f"5.8.0-rc.5+sha256.{digest[:16]}"
    marketplace = tmp_path / "release"
    plugin = marketplace / "plugins/auto-engineering"
    _build_info(plugin, build_id=build_id, content_sha256=digest)
    (plugin / "build-info.json").chmod(0o644)
    outputs = {
        ("codex", "plugin", "marketplace", "list"):
            f"auto-engineering {marketplace}\n",
        ("codex", "plugin", "list", "--marketplace", "auto-engineering", "--json"): json.dumps({
            "installed": [{
                "pluginId": "auto-engineering@auto-engineering",
                "version": "5.8.0-rc.5",
                "enabled": True,
                "marketplaceName": "auto-engineering",
                "marketplaceSource": {
                    "sourceType": "local",
                    "source": str(marketplace),
                },
                "source": {"source": "local", "path": str(plugin)},
            }],
        }),
    }

    with pytest.raises(
        InstallationRegistryError, match="INSTALLED_PLUGIN_TREE_WRITABLE",
    ):
        installation_registry._probe_codex(
            expected_build_id=build_id,
            expected_content_sha256=digest,
            host_cli_path="codex",
            runner=lambda argv: subprocess.CompletedProcess(
                argv, 0, outputs[(Path(argv[0]).name, *argv[1:])], "",
            ),
        )


def test_registry_accepts_read_only_installed_plugin_tree(tmp_path: Path) -> None:
    plugin = tmp_path / "plugin"
    _build_info(plugin, build_id="5.8.0-rc.5+sha256.aaaa", content_sha256="a" * 64)

    installation_registry._verify_plugin_tree_read_only(plugin)


def test_codex_probe_pins_resolved_cli_path_for_registry_queries(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    digest = "f" * 64
    build_id = f"5.8.0-rc.5+sha256.{digest[:16]}"
    marketplace = tmp_path / "release"
    plugin = marketplace / "plugins/auto-engineering"
    _build_info(plugin, build_id=build_id, content_sha256=digest)
    cli = tmp_path / "bin/codex"
    cli.parent.mkdir(exist_ok=True)
    cli.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    cli.chmod(0o755)
    resolved_cli = str(cli.resolve())
    monkeypatch.setattr(
        shutil,
        "which",
        lambda command: resolved_cli if command == "codex" else None,
    )
    outputs = {
        ("codex", "plugin", "marketplace", "list"):
            f"auto-engineering {marketplace}\n",
        ("codex", "plugin", "list", "--marketplace", "auto-engineering", "--json"): json.dumps({
            "installed": [{
                "pluginId": "auto-engineering@auto-engineering",
                "version": "5.8.0-rc.5",
                "enabled": True,
                "marketplaceName": "auto-engineering",
                "marketplaceSource": {
                    "sourceType": "local",
                    "source": str(marketplace),
                },
                "source": {"source": "local", "path": str(plugin)},
            }],
        }),
    }
    commands: list[list[str]] = []

    def runner(argv: list[str]) -> subprocess.CompletedProcess[str]:
        commands.append(argv)
        output = outputs[(Path(argv[0]).name, *argv[1:])]
        return subprocess.CompletedProcess(argv, 0, output, "")

    evidence = probe_installed_plugin(
        "codex",
        expected_build_id=build_id,
        expected_content_sha256=digest,
        runner=runner,
    )

    assert [command[0] for command in commands] == [resolved_cli, resolved_cli]
    assert evidence["host_cli_path"] == resolved_cli


def test_codex_registry_binds_marketplace_plugin_path_and_build(tmp_path: Path) -> None:
    digest = "a" * 64
    build_id = f"5.8.0-rc.5+sha256.{digest[:16]}"
    marketplace = tmp_path / "release"
    plugin = marketplace / "plugins/auto-engineering"
    _build_info(plugin, build_id=build_id, content_sha256=digest)
    outputs = {
        ("codex", "plugin", "marketplace", "list"): (
            f"auto-engineering {marketplace}\n"
        ),
        ("codex", "plugin", "list", "--marketplace", "auto-engineering", "--json"): json.dumps({
            "available": [],
            "installed": [{
                "pluginId": "auto-engineering@auto-engineering",
                "version": "5.8.0-rc.5",
                "enabled": True,
                "marketplaceName": "auto-engineering",
                "marketplaceSource": {
                    "sourceType": "local",
                    "source": str(marketplace),
                },
                "source": {"source": "local", "path": str(plugin)},
            }],
        }),
    }

    evidence = probe_installed_plugin(
        "codex",
        expected_build_id=build_id,
        expected_content_sha256=digest,
        runner=lambda argv: subprocess.CompletedProcess(
            argv, 0, outputs[(Path(argv[0]).name, *argv[1:])], "",
        ),
    )

    assert evidence == {
        "schema_version": "1.1",
        "host": "codex",
        "host_cli_path": str((tmp_path / "bin/codex").resolve()),
        "marketplace_name": "auto-engineering",
        "marketplace_source_kind": "local",
        "marketplace_root": str(marketplace.resolve()),
        "plugin_id": "auto-engineering@auto-engineering",
        "plugin_root": str(plugin.resolve()),
        "marketplace_plugin_root": str(plugin.resolve()),
        "build_id": build_id,
        "content_sha256": digest,
        "build_info_sha256": evidence["build_info_sha256"],
        "build_info_bytes": (plugin / "build-info.json").stat().st_size,
        "cli_signature": evidence["cli_signature"],
    }
    assert len(evidence["build_info_sha256"]) == 64


def test_codex_registry_rejects_tampered_installed_plugin_bytes(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        installation_registry,
        "_release_content_digest",
        build_release._release_content_digest,
    )
    monkeypatch.setattr(
        installation_registry,
        "_expected_plugin_files",
        _real_expected_plugin_files,
    )
    build_archive = build_release.build_archive
    from scripts.install_codex_local import _seal_release_tree

    repository_root = Path(__file__).resolve().parents[1]
    archive = build_archive(repository_root, tmp_path / "release.tar.gz")
    marketplace = tmp_path / "marketplace"
    marketplace.mkdir()
    with tarfile.open(archive, "r:gz") as package:
        package.extractall(marketplace, filter="data")

    identity = json.loads((marketplace / "build-info.json").read_text())
    build_id = identity["build_id"]
    digest = identity["content_sha256"]
    plugin = marketplace / "plugins/auto-engineering"
    _seal_release_tree(marketplace)

    tampered_file = plugin / "auto_engineering/build_identity.py"
    tampered_file.chmod(0o644)
    tampered_file.write_bytes(tampered_file.read_bytes() + b"\n# changed\n")
    tampered_file.chmod(0o444)

    outputs = {
        ("codex", "plugin", "marketplace", "list"):
            f"auto-engineering {marketplace}\n",
        ("codex", "plugin", "list", "--marketplace", "auto-engineering", "--json"): json.dumps({
            "installed": [{
                "pluginId": "auto-engineering@auto-engineering",
                "version": "5.8.0-rc.5",
                "enabled": True,
                "marketplaceName": "auto-engineering",
                "marketplaceSource": {
                    "sourceType": "local",
                    "source": str(marketplace),
                },
                "source": {"source": "local", "path": str(plugin)},
            }],
        }),
    }

    with pytest.raises(
        InstallationRegistryError,
        match="INSTALLED_PLUGIN_CONTENT_MISMATCH",
    ):
        installation_registry._probe_codex(
            expected_build_id=build_id,
            expected_content_sha256=digest,
            host_cli_path="codex",
            runner=lambda argv: subprocess.CompletedProcess(
                argv, 0, outputs[(Path(argv[0]).name, *argv[1:])], "",
            ),
        )


def test_codex_registry_rejects_plugin_outside_registered_marketplace(
    tmp_path: Path,
) -> None:
    digest = "b" * 64
    build_id = f"5.8.0-rc.5+sha256.{digest[:16]}"
    marketplace = tmp_path / "release"
    plugin = tmp_path / "other/auto-engineering"
    _build_info(plugin, build_id=build_id, content_sha256=digest)
    outputs = {
        ("codex", "plugin", "marketplace", "list"): (
            f"auto-engineering {marketplace}\n"
        ),
        ("codex", "plugin", "list", "--marketplace", "auto-engineering", "--json"): json.dumps({
            "installed": [{
                "pluginId": "auto-engineering@auto-engineering",
                "version": "5.8.0-rc.5",
                "enabled": True,
                "marketplaceName": "auto-engineering",
                "marketplaceSource": {
                    "sourceType": "local",
                    "source": str(marketplace),
                },
                "source": {"source": "local", "path": str(plugin)},
            }],
        }),
    }

    with pytest.raises(InstallationRegistryError, match="PLUGIN_MARKETPLACE_PATH_MISMATCH"):
        probe_installed_plugin(
            "codex",
            expected_build_id=build_id,
            expected_content_sha256=digest,
            runner=lambda argv: subprocess.CompletedProcess(
                argv, 0, outputs[(Path(argv[0]).name, *argv[1:])], "",
            ),
        )


def test_claude_registry_binds_marketplace_and_installed_plugin_build(
    tmp_path: Path,
) -> None:
    digest = "c" * 64
    build_id = f"5.8.0-rc.5+sha256.{digest[:16]}"
    marketplace = tmp_path / "marketplace"
    plugin = tmp_path / "cache/auto-engineering"
    marketplace_plugin = marketplace / "plugins/auto-engineering"
    _build_info(plugin, build_id=build_id, content_sha256=digest)
    _build_info(marketplace_plugin, build_id=build_id, content_sha256=digest)
    (marketplace / ".claude-plugin").mkdir(parents=True)
    (marketplace / ".claude-plugin/marketplace.json").write_text(
        json.dumps({
            "name": "auto-engineering",
            "plugins": [{
                "name": "auto-engineering",
                "version": "5.8.0-rc.5",
                "source": "./plugins/auto-engineering",
            }],
        }),
        encoding="utf-8",
    )
    outputs = {
        ("claude", "plugin", "marketplace", "list", "--json"): json.dumps([
            {
                "name": "auto-engineering",
                "source": "directory",
                "path": str(marketplace),
                "installLocation": str(marketplace),
            },
        ]),
        ("claude", "plugin", "list", "--json"): json.dumps([
            {
                "id": "auto-engineering@auto-engineering",
                "version": "5.8.0-rc.5",
                "scope": "user",
                "enabled": True,
                "installPath": str(plugin),
            },
        ]),
    }

    evidence = probe_installed_plugin(
        "claude-code",
        expected_build_id=build_id,
        expected_content_sha256=digest,
        runner=lambda argv: subprocess.CompletedProcess(
            argv, 0, outputs[(Path(argv[0]).name, *argv[1:])], "",
        ),
    )

    assert evidence["host"] == "claude-code"
    assert evidence["host_cli_path"] == str((tmp_path / "bin/claude").resolve())
    assert evidence["marketplace_root"] == str(marketplace.resolve())
    assert evidence["plugin_root"] == str(plugin.resolve())
    assert evidence["marketplace_plugin_root"] == str(marketplace_plugin.resolve())
    assert evidence["build_id"] == build_id
    assert evidence["content_sha256"] == digest


def test_registry_rejects_a_different_installed_build(tmp_path: Path) -> None:
    installed_digest = "d" * 64
    installed_build = f"5.8.0-rc.5+sha256.{installed_digest[:16]}"
    candidate_digest = "e" * 64
    candidate_build = f"5.8.0-rc.5+sha256.{candidate_digest[:16]}"
    marketplace = tmp_path / "release"
    plugin = marketplace / "plugins/auto-engineering"
    _build_info(plugin, build_id=installed_build, content_sha256=installed_digest)
    outputs = {
        ("codex", "plugin", "marketplace", "list"): (
            f"auto-engineering {marketplace}\n"
        ),
        ("codex", "plugin", "list", "--marketplace", "auto-engineering", "--json"): json.dumps({
            "installed": [{
                "pluginId": "auto-engineering@auto-engineering",
                "version": "5.8.0-rc.5",
                "enabled": True,
                "marketplaceName": "auto-engineering",
                "marketplaceSource": {
                    "sourceType": "local",
                    "source": str(marketplace),
                },
                "source": {"source": "local", "path": str(plugin)},
            }],
        }),
    }

    with pytest.raises(InstallationRegistryError, match="INSTALLED_BUILD_MISMATCH"):
        probe_installed_plugin(
            "codex",
            expected_build_id=candidate_build,
            expected_content_sha256=candidate_digest,
            runner=lambda argv: subprocess.CompletedProcess(
                argv, 0, outputs[(Path(argv[0]).name, *argv[1:])], "",
            ),
        )
