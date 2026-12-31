"""构建并校验 Auto-Engineering 跨宿主 Release 压缩包。"""

from __future__ import annotations

import argparse
import gzip
import hashlib
import io
import json
import tarfile
from pathlib import Path

REQUIRED_PATHS = (
    Path(".claude-plugin/plugin.json"),
    Path(".codex-plugin/plugin.json"),
    Path(".codex/hooks.json"),
    Path("hooks-codex.json"),
    Path("hooks-codebuddy.json"),
    Path("commands"),
    Path("skills"),
    Path("hooks"),
    Path("bin/ae-run"),
    Path("scripts/ae-run"),
    Path("scripts/ae-host-run"),
    Path("scripts/build_release.py"),
    Path("scripts/release_archive.py"),
    Path("scripts/check_host_package.py"),
    Path("scripts/install_acceptance.py"),
    Path("scripts/install_codex_local.py"),
    Path("scripts/install_claude_local.py"),
    Path("scripts/host_cli_signature.py"),
    Path("scripts/windows_host_cli_signature.ps1"),
    Path("scripts/installation_registry.py"),
    Path("scripts/product_acceptance.py"),
    Path("scripts/check_release_candidate.py"),
    Path("scripts/collect_product_evidence.py"),
    Path("scripts/generate_business_evidence.py"),
    Path("scripts/business_gate_contract.py"),
    Path("scripts/event_store_paths.py"),
    Path("scripts/canary_recovery.py"),
    Path("scripts/l3_scenario_binding.py"),
    Path("scripts/l3_structure_rejection.py"),
    Path("scripts/l3_core_scenarios.py"),
    Path("scripts/l3_host_output.py"),
    Path("scripts/l3_codex_output.py"),
    Path("scripts/codex_spawn_identity.py"),
    Path("scripts/l3_product_scenarios.py"),
    Path("scripts/collect_l3_scenarios.py"),
    Path("tests/fixtures/golden/l3_canary_design.md"),
    Path("tests/fixtures/golden/l3_structure_rejection_design.md"),
    Path("auto_engineering"),
    Path("pyproject.toml"),
    Path("uv.lock"),
    Path("README.md"),
    Path("CLAUDE.md"),
    Path("AGENTS.md"),
    Path("LICENSE"),
)

_PLUGIN_ROOT = Path("plugins/auto-engineering")
_PLUGIN_EXCLUDED_PATHS = frozenset({
    Path("CLAUDE.md"),
    Path("AGENTS.md"),
})

_EXCLUDED_PARTS = frozenset({
    "__pycache__",
    ".pytest_cache",
    ".ruff_cache",
    ".mypy_cache",
})


def _validate_release_source(root: Path) -> None:
    """拒绝无法保持摘要/归档一致性的链接文件。"""

    for required in REQUIRED_PATHS:
        source = root / required
        if source.is_symlink():
            raise ValueError(f"Release 源资产不得包含符号链接: {required}")
        if not source.is_dir():
            continue
        for path in source.rglob("*"):
            if path.is_symlink():
                raise ValueError(
                    f"Release 源资产不得包含符号链接: {path.relative_to(root)}"
                )
            if path.is_file() and path.stat().st_nlink > 1:
                raise ValueError(
                    f"Release 源资产不得包含硬链接: {path.relative_to(root)}"
                )


def _archive_filter(info: tarfile.TarInfo) -> tarfile.TarInfo | None:
    """排除本地元数据，并固定归档成员的可变元数据。"""
    path = Path(info.name)
    if any(part in _EXCLUDED_PARTS for part in path.parts):
        return None
    if path.name.endswith((".pyc", ".pyo")) or path.name == ".DS_Store":
        return None
    info.mtime = 0
    info.uid = 0
    info.gid = 0
    info.uname = ""
    info.gname = ""
    info.mode = 0o755 if info.isdir() or info.mode & 0o111 else 0o644
    return info


def _add_source(
    package: tarfile.TarFile,
    source: Path,
    arcname: Path,
) -> None:
    """按路径排序加入文件，避免文件系统遍历顺序影响归档。"""
    package.add(
        source,
        arcname=arcname.as_posix(),
        recursive=False,
        filter=_archive_filter,
    )
    if source.is_dir():
        for path in sorted(
            source.rglob("*"), key=lambda item: item.relative_to(source).as_posix()
        ):
            package.add(
                path,
                arcname=(arcname / path.relative_to(source)).as_posix(),
                recursive=False,
                filter=_archive_filter,
            )


def _add_json(
    package: tarfile.TarFile,
    path: Path,
    payload: dict[str, object],
) -> None:
    """把确定性 JSON 资产写入 archive，不依赖本地 staging 目录。"""
    content = _json_asset_bytes(payload)
    info = tarfile.TarInfo(path.as_posix())
    info.size = len(content)
    info.mode = 0o644
    package.addfile(info, io.BytesIO(content))


def _json_asset_bytes(payload: dict[str, object]) -> bytes:
    """返回与 archive 写入完全一致的确定性 JSON 字节。"""
    return (json.dumps(payload, ensure_ascii=False, indent=2) + "\n").encode()


def _release_content_digest(root: Path) -> str:
    """计算进入发布包的源资产摘要，不受 tar 元数据和输出路径影响。"""
    digest = hashlib.sha256()
    files: list[tuple[Path, Path]] = []
    for required in REQUIRED_PATHS:
        source = root / required
        if source.is_dir():
            for path in source.rglob("*"):
                if not path.is_file():
                    continue
                relative = path.relative_to(root)
                if any(part in _EXCLUDED_PARTS for part in relative.parts):
                    continue
                if path.name.endswith((".pyc", ".pyo")) or path.name == ".DS_Store":
                    continue
                files.append((relative, path))
        else:
            files.append((required, source))
    for relative, path in sorted(files, key=lambda item: item[0].as_posix()):
        digest.update(relative.as_posix().encode("utf-8"))
        digest.update(b"\0")
        digest.update(path.read_bytes())
        digest.update(b"\0")
    # marketplace manifests are generated assets; include their final bytes so
    # build identity describes the archive consumers actually install.
    claude_marketplace, codex_marketplace = _marketplace_manifests(root)
    for relative, payload in (
        (Path(".claude-plugin/marketplace.json"), claude_marketplace),
        (Path(".agents/plugins/marketplace.json"), codex_marketplace),
    ):
        digest.update(relative.as_posix().encode("utf-8"))
        digest.update(b"\0")
        digest.update(_json_asset_bytes(payload))
        digest.update(b"\0")
    return digest.hexdigest()


def _build_info(root: Path) -> dict[str, object]:
    content_digest = _release_content_digest(root)
    metadata = json.loads(
        (root / ".codex-plugin/plugin.json").read_text(encoding="utf-8")
    )
    version = metadata.get("version")
    if not isinstance(version, str) or not version:
        raise ValueError(".codex-plugin/plugin.json version 必须为非空字符串")
    return {
        "schema_version": "1.0",
        "version": version,
        "content_sha256": content_digest,
        "build_id": f"{version}+sha256.{content_digest[:16]}",
    }


def _marketplace_manifests(root: Path) -> tuple[dict[str, object], dict[str, object]]:
    """生成指向 archive 内自包含插件目录的双宿主 marketplace manifest."""
    claude = json.loads(
        (root / ".claude-plugin/marketplace.json").read_text(encoding="utf-8")
    )
    claude["description"] = "Auto-Engineering 双宿主确定性工程治理内核"
    claude["plugins"][0]["source"] = f"./{_PLUGIN_ROOT.as_posix()}"

    plugin = json.loads(
        (root / ".codex-plugin/plugin.json").read_text(encoding="utf-8")
    )
    codex: dict[str, object] = {
        "name": "auto-engineering",
        "interface": {"displayName": "Auto-Engineering"},
        "plugins": [
            {
                "name": plugin["name"],
                "source": {
                    "source": "local",
                    "path": f"./{_PLUGIN_ROOT.as_posix()}",
                },
                "policy": {
                    "installation": "AVAILABLE",
                    "authentication": "ON_USE",
                },
                "category": "Engineering",
            }
        ],
    }
    return claude, codex


def build_archive(root: Path, output: Path) -> Path:
    """校验必需资产后构建 tar.gz；任何缺失都 fail-fast。"""
    resolved_root = root.resolve()
    missing = [
        path.as_posix()
        for path in REQUIRED_PATHS
        if not (resolved_root / path).exists()
    ]
    if missing:
        raise FileNotFoundError(
            "Release 必需路径缺失: " + ", ".join(missing)
        )
    _validate_release_source(resolved_root)

    output.parent.mkdir(parents=True, exist_ok=True)
    with (
        output.open("wb") as raw,
        gzip.GzipFile(filename="", fileobj=raw, mode="wb", mtime=0) as compressed,
        tarfile.open(fileobj=compressed, mode="w") as package,
    ):
        for relative in REQUIRED_PATHS:
            _add_source(package, resolved_root / relative, relative)
            if relative not in _PLUGIN_EXCLUDED_PATHS:
                _add_source(package, resolved_root / relative, _PLUGIN_ROOT / relative)
        claude_marketplace, codex_marketplace = _marketplace_manifests(resolved_root)
        _add_json(
            package,
            Path(".claude-plugin/marketplace.json"),
            claude_marketplace,
        )
        _add_json(
            package,
            Path(".agents/plugins/marketplace.json"),
            codex_marketplace,
        )
        build_info = _build_info(resolved_root)
        _add_json(package, Path("build-info.json"), build_info)
        _add_json(package, _PLUGIN_ROOT / "build-info.json", build_info)
    return output


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=Path.cwd())
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()

    archive = build_archive(args.root, args.output)
    print(f"Release 包已生成: {archive}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
