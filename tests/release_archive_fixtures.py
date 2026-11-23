"""用于产品验收测试的最小、结构正确的 Release archive。"""

from __future__ import annotations

import copy
import io
import json
import tarfile
from pathlib import Path

from scripts import build_release


def create_candidate_archive(root: Path) -> tuple[Path, str, str]:
    source = root / "release-source"
    directories = {
        Path("commands"), Path("skills"), Path("hooks"),
        Path("auto_engineering"),
    }
    for relative in build_release.REQUIRED_PATHS:
        target = source / relative
        if relative in directories:
            target.mkdir(parents=True, exist_ok=True)
            (target / "payload.txt").write_text("release payload\n", encoding="utf-8")
        else:
            target.parent.mkdir(parents=True, exist_ok=True)
            if relative == Path(".claude-plugin/plugin.json"):
                payload = {"version": "5.8.0-rc.5"}
            elif relative == Path(".codex-plugin/plugin.json"):
                payload = {"name": "auto-engineering", "version": "5.8.0-rc.5"}
            else:
                payload = None
            target.write_text(
                json.dumps(payload) if payload is not None else "release payload\n",
                encoding="utf-8",
            )

    marketplace = source / ".claude-plugin/marketplace.json"
    marketplace.write_text(json.dumps({
        "name": "auto-engineering",
        "plugins": [{
            "name": "auto-engineering",
            "version": "5.8.0-rc.5",
            "source": "./plugins/auto-engineering",
        }],
    }), encoding="utf-8")
    archive = build_release.build_archive(source, root / "candidate.tar.gz")
    with tarfile.open(archive, "r:gz") as package:
        stream = package.extractfile("build-info.json")
        if stream is None:
            raise AssertionError("candidate archive has no build-info.json")
        identity = json.loads(stream.read().decode("utf-8"))
    return archive, identity["build_id"], identity["content_sha256"]


def rewrite_archive_members(
    archive: Path,
    output: Path,
    member_names: tuple[str, ...],
    suffix: bytes = b"tampered\n",
) -> None:
    with tarfile.open(archive, "r:gz") as source, tarfile.open(output, "w:gz") as target:
        for member in source.getmembers():
            stream = source.extractfile(member) if member.isfile() else None
            content = stream.read() if stream is not None else None
            if member.name in member_names:
                if content is None:
                    raise AssertionError(f"regular member required: {member.name}")
                content += suffix
                member.size = len(content)
            target.addfile(member, io.BytesIO(content) if content is not None else None)


def add_archive_member_alias(
    archive: Path, output: Path, member_name: str, alias: str,
) -> None:
    with tarfile.open(archive, "r:gz") as source, tarfile.open(output, "w:gz") as target:
        for member in source.getmembers():
            stream = source.extractfile(member) if member.isfile() else None
            content = stream.read() if stream is not None else None
            target.addfile(member, io.BytesIO(content) if content is not None else None)
            if member.name == member_name:
                if content is None:
                    raise AssertionError(f"regular member required: {member_name}")
                alias_member = copy.copy(member)
                alias_member.name = alias
                target.addfile(alias_member, io.BytesIO(content))
