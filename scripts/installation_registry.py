"""从宿主当前注册清单核验 Auto-Engineering Marketplace 安装。"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import stat
import subprocess
from collections.abc import Callable
from pathlib import Path

from auto_engineering.build_identity import validate_build_info
from scripts.build_release import (
    _EXCLUDED_PARTS as RELEASE_EXCLUDED_PARTS,
)
from scripts.build_release import (
    _PLUGIN_EXCLUDED_PATHS,
    _release_content_digest,
)
from scripts.build_release import (
    REQUIRED_PATHS as RELEASE_REQUIRED_PATHS,
)
from scripts.host_cli_signature import (
    HostCliSignatureError,
    inspect_host_cli_signature,
)

PLUGIN_ID = "auto-engineering@auto-engineering"
MARKETPLACE_NAME = "auto-engineering"
COMMAND_TIMEOUT_SECONDS = 15
CommandRunner = Callable[[list[str]], subprocess.CompletedProcess[str]]


class InstallationRegistryError(ValueError):
    """宿主 Marketplace 登记或已安装插件不能被独立验证。"""


def _verify_plugin_tree_read_only(plugin_root: Path) -> None:
    """Reject writable entries and symlinks in the installed product tree."""
    try:
        root_info = plugin_root.lstat()
        if not stat.S_ISDIR(root_info.st_mode):
            raise InstallationRegistryError("INSTALLED_PLUGIN_TREE_INVALID")
        pending = [plugin_root]
        while pending:
            directory = pending.pop()
            with os.scandir(directory) as entries:
                for entry in entries:
                    info = entry.stat(follow_symlinks=False)
                    if stat.S_ISLNK(info.st_mode):
                        raise InstallationRegistryError(
                            "INSTALLED_PLUGIN_TREE_INVALID"
                        )
                    if info.st_mode & 0o222 or os.access(entry.path, os.W_OK):
                        raise InstallationRegistryError(
                            "INSTALLED_PLUGIN_TREE_WRITABLE"
                        )
                    if stat.S_ISDIR(info.st_mode):
                        pending.append(Path(entry.path))
                    elif not stat.S_ISREG(info.st_mode):
                        raise InstallationRegistryError(
                            "INSTALLED_PLUGIN_TREE_INVALID"
                        )
            if directory != plugin_root and (
                directory.stat().st_mode & 0o222
                or os.access(directory, os.W_OK)
            ):
                raise InstallationRegistryError(
                    "INSTALLED_PLUGIN_TREE_WRITABLE"
                )
        if root_info.st_mode & 0o222 or os.access(plugin_root, os.W_OK):
            raise InstallationRegistryError("INSTALLED_PLUGIN_TREE_WRITABLE")
    except InstallationRegistryError:
        raise
    except OSError as exc:
        raise InstallationRegistryError("INSTALLED_PLUGIN_TREE_INVALID") from exc


def _is_release_payload_file(relative: Path) -> bool:
    return not (
        any(part in RELEASE_EXCLUDED_PARTS for part in relative.parts)
        or relative.name.endswith((".pyc", ".pyo"))
        or relative.name == ".DS_Store"
    )


def _plugin_file_map(plugin_root: Path) -> dict[Path, Path]:
    files: dict[Path, Path] = {}
    try:
        for path in plugin_root.rglob("*"):
            info = path.lstat()
            if stat.S_ISLNK(info.st_mode):
                raise InstallationRegistryError("INSTALLED_PLUGIN_TREE_INVALID")
            relative = path.relative_to(plugin_root)
            if stat.S_ISREG(info.st_mode) and _is_release_payload_file(relative):
                files[relative] = path
            elif not stat.S_ISREG(info.st_mode) and not stat.S_ISDIR(info.st_mode):
                raise InstallationRegistryError("INSTALLED_PLUGIN_TREE_INVALID")
    except InstallationRegistryError:
        raise
    except OSError as exc:
        raise InstallationRegistryError("INSTALLED_PLUGIN_TREE_INVALID") from exc
    return files


def _expected_plugin_files(release_root: Path) -> dict[Path, Path]:
    expected: dict[Path, Path] = {}
    try:
        for relative in RELEASE_REQUIRED_PATHS:
            if relative in _PLUGIN_EXCLUDED_PATHS:
                continue
            source = release_root / relative
            if source.is_dir():
                for path in source.rglob("*"):
                    asset = path.relative_to(release_root)
                    if path.is_file() and _is_release_payload_file(asset):
                        expected[asset] = path
            elif source.is_file() and _is_release_payload_file(relative):
                expected[relative] = source
            else:
                raise InstallationRegistryError("INSTALLED_BUILD_CONTENT_INVALID")
        expected[Path("build-info.json")] = release_root / "build-info.json"
    except InstallationRegistryError:
        raise
    except OSError as exc:
        raise InstallationRegistryError("INSTALLED_BUILD_CONTENT_INVALID") from exc
    return expected


def _verify_plugin_projection(release_root: Path, plugin_root: Path) -> None:
    """确认实际运行的插件目录是已核验 Release 的逐字节投影。"""
    expected = _expected_plugin_files(release_root)
    actual = _plugin_file_map(plugin_root)
    if expected.keys() != actual.keys():
        raise InstallationRegistryError("INSTALLED_PLUGIN_CONTENT_MISMATCH")
    try:
        for relative, source in expected.items():
            if source.read_bytes() != actual[relative].read_bytes():
                raise InstallationRegistryError("INSTALLED_PLUGIN_CONTENT_MISMATCH")
    except InstallationRegistryError:
        raise
    except OSError as exc:
        raise InstallationRegistryError("INSTALLED_PLUGIN_CONTENT_MISMATCH") from exc


def _verify_plugin_copy(source_root: Path, installed_root: Path) -> None:
    """确认宿主缓存插件与 Marketplace 中的原始插件逐字节一致。"""
    source = _plugin_file_map(source_root)
    installed = _plugin_file_map(installed_root)
    if source.keys() != installed.keys():
        raise InstallationRegistryError("INSTALLED_PLUGIN_CONTENT_MISMATCH")
    try:
        for relative, source_path in source.items():
            if source_path.read_bytes() != installed[relative].read_bytes():
                raise InstallationRegistryError("INSTALLED_PLUGIN_CONTENT_MISMATCH")
    except InstallationRegistryError:
        raise
    except OSError as exc:
        raise InstallationRegistryError("INSTALLED_PLUGIN_CONTENT_MISMATCH") from exc


def _verify_marketplace_release(
    marketplace_root: Path,
    plugin_root: Path,
    *,
    expected_build_id: str,
    expected_content_sha256: str,
) -> None:
    _read_installed_build(
        marketplace_root,
        expected_build_id=expected_build_id,
        expected_content_sha256=expected_content_sha256,
    )
    try:
        actual_digest = _release_content_digest(marketplace_root)
    except (OSError, ValueError) as exc:
        raise InstallationRegistryError("INSTALLED_BUILD_CONTENT_INVALID") from exc
    if actual_digest != expected_content_sha256:
        raise InstallationRegistryError("INSTALLED_BUILD_CONTENT_MISMATCH")
    _verify_plugin_projection(marketplace_root, plugin_root)


def _run(command: list[str], *, runner: CommandRunner) -> str:
    try:
        result = runner(command)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise InstallationRegistryError("INSTALLATION_REGISTRY_COMMAND_FAILED") from exc
    if result.returncode != 0:
        raise InstallationRegistryError("INSTALLATION_REGISTRY_COMMAND_FAILED")
    return result.stdout


def _resolve_host_cli(command_name: str) -> str:
    candidate = shutil.which(command_name)
    if candidate is None:
        raise InstallationRegistryError("HOST_CLI_NOT_FOUND")
    try:
        resolved = Path(candidate).resolve(strict=True)
    except (OSError, RuntimeError) as exc:
        raise InstallationRegistryError("HOST_CLI_INVALID") from exc
    if not resolved.is_file() or not os.access(resolved, os.X_OK):
        raise InstallationRegistryError("HOST_CLI_INVALID")
    return str(resolved)


def _read_json_list(path: Path, *, error: str) -> list[object]:
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise InstallationRegistryError(error) from exc
    if not isinstance(payload, list):
        raise InstallationRegistryError(error)
    return payload


def _read_json_object(path: Path, *, error: str) -> dict[str, object]:
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise InstallationRegistryError(error) from exc
    if not isinstance(payload, dict):
        raise InstallationRegistryError(error)
    return payload


def _read_installed_build(
    plugin_root: Path,
    *,
    expected_build_id: str,
    expected_content_sha256: str,
) -> dict[str, str | int]:
    root = plugin_root.resolve()
    if not root.is_dir():
        raise InstallationRegistryError("INSTALLED_PLUGIN_PATH_INVALID")
    build_info = root / "build-info.json"
    try:
        raw = build_info.read_bytes()
        payload = json.loads(raw.decode("utf-8"))
        identity = validate_build_info(payload)
    except (OSError, UnicodeDecodeError, json.JSONDecodeError, ValueError) as exc:
        raise InstallationRegistryError("INSTALLED_BUILD_IDENTITY_INVALID") from exc
    if (
        identity["build_id"] != expected_build_id
        or identity["content_sha256"] != expected_content_sha256
    ):
        raise InstallationRegistryError("INSTALLED_BUILD_MISMATCH")
    return {
        "build_id": identity["build_id"],
        "content_sha256": identity["content_sha256"],
        "build_info_sha256": hashlib.sha256(raw).hexdigest(),
        "build_info_bytes": len(raw),
    }


def _one_match(
    items: list[object],
    predicate: Callable[[dict[str, object]], bool],
    *,
    error: str,
) -> dict[str, object]:
    matches = [
        item for item in items
        if isinstance(item, dict) and predicate(item)
    ]
    if len(matches) != 1:
        raise InstallationRegistryError(error)
    return matches[0]


def _probe_codex(
    *,
    expected_build_id: str,
    expected_content_sha256: str,
    host_cli_path: str,
    runner: CommandRunner,
) -> dict[str, object]:
    marketplace_output = _run(
        [host_cli_path, "plugin", "marketplace", "list"], runner=runner,
    )
    plugins_output = _run(
        [host_cli_path, "plugin", "list", "--marketplace", MARKETPLACE_NAME, "--json"],
        runner=runner,
    )
    try:
        plugins_payload = json.loads(plugins_output)
    except json.JSONDecodeError as exc:
        raise InstallationRegistryError("INSTALLATION_REGISTRY_INVALID") from exc
    installed = (
        plugins_payload.get("installed")
        if isinstance(plugins_payload, dict)
        else None
    )
    if not isinstance(installed, list):
        raise InstallationRegistryError("INSTALLATION_REGISTRY_INVALID")
    plugin = _one_match(
        installed,
        lambda item: item.get("pluginId") == PLUGIN_ID,
        error="INSTALLED_PLUGIN_NOT_UNIQUE",
    )
    market_source = plugin.get("marketplaceSource")
    source = plugin.get("source")
    if (
        plugin.get("enabled") is not True
        or plugin.get("marketplaceName") != MARKETPLACE_NAME
        or plugin.get("version") != expected_build_id.split("+", 1)[0]
        or not isinstance(market_source, dict)
        or market_source.get("sourceType") != "local"
        or not isinstance(market_source.get("source"), str)
        or not isinstance(source, dict)
        or source.get("source") != "local"
        or not isinstance(source.get("path"), str)
    ):
        raise InstallationRegistryError("INSTALLATION_REGISTRY_INVALID")
    marketplace_root = Path(str(market_source["source"])).expanduser().resolve()
    plugin_root = Path(str(source["path"])).expanduser().resolve()
    expected_plugin_root = marketplace_root / "plugins" / "auto-engineering"
    if (
        plugin_root != expected_plugin_root
        or not marketplace_root.is_dir()
        or not any(
            MARKETPLACE_NAME in line and str(marketplace_root) in line
            for line in marketplace_output.splitlines()
        )
    ):
        raise InstallationRegistryError("PLUGIN_MARKETPLACE_PATH_MISMATCH")
    _verify_plugin_tree_read_only(plugin_root)
    _verify_marketplace_release(
        marketplace_root,
        plugin_root,
        expected_build_id=expected_build_id,
        expected_content_sha256=expected_content_sha256,
    )
    build = _read_installed_build(
        plugin_root,
        expected_build_id=expected_build_id,
        expected_content_sha256=expected_content_sha256,
    )
    return {
        "schema_version": "1.0",
        "host": "codex",
        "host_cli_path": host_cli_path,
        "marketplace_name": MARKETPLACE_NAME,
        "marketplace_source_kind": "local",
        "marketplace_root": str(marketplace_root),
        "plugin_id": PLUGIN_ID,
        "plugin_root": str(plugin_root),
        "marketplace_plugin_root": str(plugin_root),
        **build,
    }


def _probe_claude_code(
    *,
    expected_build_id: str,
    expected_content_sha256: str,
    host_cli_path: str,
    runner: CommandRunner,
) -> dict[str, object]:
    marketplaces_output = _run(
        [host_cli_path, "plugin", "marketplace", "list", "--json"], runner=runner,
    )
    plugins_output = _run(
        [host_cli_path, "plugin", "list", "--json"], runner=runner,
    )
    try:
        marketplaces_payload = json.loads(marketplaces_output)
        plugins_payload = json.loads(plugins_output)
    except json.JSONDecodeError as exc:
        raise InstallationRegistryError("INSTALLATION_REGISTRY_INVALID") from exc
    if not isinstance(marketplaces_payload, list) or not isinstance(plugins_payload, list):
        raise InstallationRegistryError("INSTALLATION_REGISTRY_INVALID")
    marketplace = _one_match(
        marketplaces_payload,
        lambda item: item.get("name") == MARKETPLACE_NAME,
        error="MARKETPLACE_NOT_UNIQUE",
    )
    plugin = _one_match(
        plugins_payload,
        lambda item: item.get("id") == PLUGIN_ID,
        error="INSTALLED_PLUGIN_NOT_UNIQUE",
    )
    marketplace_location = marketplace.get("installLocation")
    marketplace_path = marketplace.get("path")
    plugin_path = plugin.get("installPath")
    if (
        marketplace.get("source") != "directory"
        or not isinstance(marketplace_location, str)
        or not isinstance(marketplace_path, str)
        or not isinstance(plugin_path, str)
        or Path(marketplace_location).expanduser().resolve()
        != Path(marketplace_path).expanduser().resolve()
        or plugin.get("scope") != "user"
        or plugin.get("enabled") is not True
        or plugin.get("version") != expected_build_id.split("+", 1)[0]
    ):
        raise InstallationRegistryError("INSTALLATION_REGISTRY_INVALID")
    marketplace_root = Path(marketplace_location).expanduser().resolve()
    plugin_root = Path(plugin_path).expanduser().resolve()
    if not marketplace_root.is_dir():
        raise InstallationRegistryError("MARKETPLACE_PATH_INVALID")
    manifest_path = (marketplace_root / ".claude-plugin/marketplace.json").resolve()
    if not manifest_path.is_relative_to(marketplace_root):
        raise InstallationRegistryError("MARKETPLACE_MANIFEST_INVALID")
    manifest = _read_json_object(
        manifest_path,
        error="MARKETPLACE_MANIFEST_INVALID",
    )
    manifest_plugins = manifest.get("plugins")
    if manifest.get("name") != MARKETPLACE_NAME or not isinstance(manifest_plugins, list):
        raise InstallationRegistryError("MARKETPLACE_MANIFEST_INVALID")
    marketplace_plugin = _one_match(
        manifest_plugins,
        lambda item: (
            item.get("name") == MARKETPLACE_NAME
            and item.get("version") == expected_build_id.split("+", 1)[0]
        ),
        error="MARKETPLACE_MANIFEST_INVALID",
    )
    marketplace_plugin_source = marketplace_plugin.get("source")
    if not isinstance(marketplace_plugin_source, str) or not marketplace_plugin_source:
        raise InstallationRegistryError("MARKETPLACE_MANIFEST_INVALID")
    marketplace_plugin_root = (
        marketplace_root / marketplace_plugin_source
    ).resolve()
    if (
        Path(marketplace_plugin_source).is_absolute()
        or not marketplace_plugin_root.is_relative_to(marketplace_root)
    ):
        raise InstallationRegistryError("MARKETPLACE_MANIFEST_INVALID")
    _verify_marketplace_release(
        marketplace_root,
        marketplace_plugin_root,
        expected_build_id=expected_build_id,
        expected_content_sha256=expected_content_sha256,
    )
    _read_installed_build(
        marketplace_plugin_root,
        expected_build_id=expected_build_id,
        expected_content_sha256=expected_content_sha256,
    )
    build = _read_installed_build(
        plugin_root,
        expected_build_id=expected_build_id,
        expected_content_sha256=expected_content_sha256,
    )
    _verify_plugin_copy(marketplace_plugin_root, plugin_root)
    _verify_plugin_tree_read_only(plugin_root)
    return {
        "schema_version": "1.0",
        "host": "claude-code",
        "host_cli_path": host_cli_path,
        "marketplace_name": MARKETPLACE_NAME,
        "marketplace_source_kind": "directory",
        "marketplace_root": str(marketplace_root),
        "plugin_id": PLUGIN_ID,
        "plugin_root": str(plugin_root),
        "marketplace_plugin_root": str(marketplace_plugin_root),
        **build,
    }


def probe_installed_plugin(
    host: str,
    *,
    expected_build_id: str,
    expected_content_sha256: str,
    runner: CommandRunner | None = None,
) -> dict[str, object]:
    """查询当前宿主登记并验证已安装插件确为候选 Build。"""
    if (
        not expected_build_id
        or len(expected_content_sha256) != 64
        or any(char not in "0123456789abcdef" for char in expected_content_sha256)
        or not expected_build_id.endswith(expected_content_sha256[:16])
    ):
        raise InstallationRegistryError("CANDIDATE_BUILD_IDENTITY_INVALID")
    execute = runner or (
        lambda command: subprocess.run(
            command,
            capture_output=True,
            text=True,
            check=False,
            timeout=COMMAND_TIMEOUT_SECONDS,
        )
    )
    if host == "codex":
        host_cli_path = _resolve_host_cli("codex")
        try:
            signature = inspect_host_cli_signature(host, host_cli_path)
        except HostCliSignatureError as exc:
            raise InstallationRegistryError(str(exc)) from exc
        evidence = _probe_codex(
            expected_build_id=expected_build_id,
            expected_content_sha256=expected_content_sha256,
            host_cli_path=host_cli_path,
            runner=execute,
        )
        evidence["schema_version"] = "1.1"
        evidence["cli_signature"] = signature
        return evidence
    if host == "claude-code":
        host_cli_path = _resolve_host_cli("claude")
        try:
            signature = inspect_host_cli_signature(host, host_cli_path)
        except HostCliSignatureError as exc:
            raise InstallationRegistryError(str(exc)) from exc
        evidence = _probe_claude_code(
            expected_build_id=expected_build_id,
            expected_content_sha256=expected_content_sha256,
            host_cli_path=host_cli_path,
            runner=execute,
        )
        evidence["schema_version"] = "1.1"
        evidence["cli_signature"] = signature
        return evidence
    raise InstallationRegistryError("HOST_INVALID")
