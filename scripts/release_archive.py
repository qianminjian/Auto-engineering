"""验证 Release archive 的内容身份与宿主插件投影。"""

from __future__ import annotations

import hashlib
import tarfile
from pathlib import Path, PurePosixPath

from scripts.build_release import (
    _EXCLUDED_PARTS,
    _PLUGIN_EXCLUDED_PATHS,
    _PLUGIN_ROOT,
    REQUIRED_PATHS,
)

_REQUIRED_DIRECTORY_PATHS = frozenset({
    Path("commands"), Path("skills"), Path("hooks"), Path("auto_engineering"),
})


class ReleaseArchiveError(ValueError):
    """候选 Release archive 的文件布局或插件副本不可信。"""


def _archive_member_fingerprint(
    package: tarfile.TarFile,
    member: tarfile.TarInfo,
    *,
    aggregate: hashlib._Hash | None = None,
    relative: Path | None = None,
) -> tuple[int, str]:
    stream = package.extractfile(member)
    if stream is None:
        raise ReleaseArchiveError("CANDIDATE_ARCHIVE_INVALID")
    fingerprint = hashlib.sha256()
    size = 0
    if aggregate is not None and relative is not None:
        aggregate.update(relative.as_posix().encode("utf-8"))
        aggregate.update(b"\0")
    with stream:
        while chunk := stream.read(1024 * 1024):
            size += len(chunk)
            fingerprint.update(chunk)
            if aggregate is not None:
                aggregate.update(chunk)
    if aggregate is not None:
        aggregate.update(b"\0")
    return size, fingerprint.hexdigest()


def release_archive_content_digest(package: tarfile.TarFile) -> str:
    """核对 archive 的身份摘要、精确布局及宿主插件逐字节投影。"""
    members: dict[str, tarfile.TarInfo] = {}
    try:
        for member in package.getmembers():
            path = PurePosixPath(member.name)
            canonical_name = path.as_posix()
            if (
                not member.name
                or "\\" in member.name
                or path.is_absolute()
                or (path.parts and path.parts[0].endswith(":"))
                or ".." in path.parts
                or not canonical_name
                or canonical_name == "."
                or (member.name != canonical_name and not (
                    member.isdir() and member.name == f"{canonical_name}/"
                ))
                or canonical_name in members
                or not (member.isdir() or member.isfile())
            ):
                raise ReleaseArchiveError("CANDIDATE_ARCHIVE_INVALID")
            members[canonical_name] = member

        root_files: dict[Path, tarfile.TarInfo] = {}
        for required in REQUIRED_PATHS:
            member = members.get(required.as_posix())
            if required in _REQUIRED_DIRECTORY_PATHS:
                if member is None or not member.isdir():
                    raise ReleaseArchiveError("CANDIDATE_ARCHIVE_INVALID")
                prefix = required.as_posix() + "/"
                root_files.update({
                    Path(name): value for name, value in members.items()
                    if name.startswith(prefix) and value.isfile()
                })
            elif member is not None and member.isfile():
                root_files[required] = member
            else:
                raise ReleaseArchiveError("CANDIDATE_ARCHIVE_INVALID")

        generated = (
            Path(".claude-plugin/marketplace.json"),
            Path(".agents/plugins/marketplace.json"),
        )
        build_info = Path("build-info.json")
        for path in (*generated, build_info):
            member = members.get(path.as_posix())
            if member is None or not member.isfile():
                raise ReleaseArchiveError("CANDIDATE_ARCHIVE_INVALID")
        allowed_root_files = set(root_files) | set(generated) | {build_info}
        plugin_prefix = _PLUGIN_ROOT.as_posix() + "/"
        plugin_files = {
            Path(name[len(plugin_prefix):]): member
            for name, member in members.items()
            if name.startswith(plugin_prefix) and member.isfile()
        }
        archive_files = {
            Path(name) for name, member in members.items() if member.isfile()
        }
        expected_archive_files = allowed_root_files | {
            _PLUGIN_ROOT / path
            for path in allowed_root_files
            if path not in _PLUGIN_EXCLUDED_PATHS and path not in generated
        }
        if archive_files != expected_archive_files:
            raise ReleaseArchiveError("CANDIDATE_ARCHIVE_INVALID")

        expected_plugin_files = {
            path: member for path, member in root_files.items()
            if path not in _PLUGIN_EXCLUDED_PATHS
        }
        plugin_build_info = members[_PLUGIN_ROOT.joinpath(build_info).as_posix()]
        expected_plugin_files[build_info] = plugin_build_info
        if plugin_files.keys() != expected_plugin_files.keys():
            raise ReleaseArchiveError("CANDIDATE_PLUGIN_PROJECTION_MISMATCH")
        for relative, root_member in expected_plugin_files.items():
            if _archive_member_fingerprint(package, root_member) != (
                _archive_member_fingerprint(package, plugin_files[relative])
            ):
                raise ReleaseArchiveError("CANDIDATE_PLUGIN_PROJECTION_MISMATCH")

        digest = hashlib.sha256()
        ordered_files = sorted(root_files.items(), key=lambda item: item[0].as_posix())
        for relative, member in ordered_files:
            if (
                any(part in _EXCLUDED_PARTS for part in relative.parts)
                or relative.name.endswith((".pyc", ".pyo"))
                or relative.name == ".DS_Store"
            ):
                raise ReleaseArchiveError("CANDIDATE_ARCHIVE_INVALID")
            _archive_member_fingerprint(
                package, member, aggregate=digest, relative=relative,
            )
        for relative in generated:
            _archive_member_fingerprint(
                package,
                members[relative.as_posix()],
                aggregate=digest,
                relative=relative,
            )
        return digest.hexdigest()
    except (OSError, tarfile.TarError, KeyError) as exc:
        raise ReleaseArchiveError("CANDIDATE_ARCHIVE_INVALID") from exc
