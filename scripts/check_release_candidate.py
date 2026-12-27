"""重读候选归档，绑定版本、Build ID 与原始 tarball SHA-256。"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
from pathlib import Path

if not __package__:
    # 独立解包后直接运行时，从该脚本所在归档加载同版本的验收模块。
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts.product_acceptance import ProductAcceptanceError, _read_candidate_build_info

_SHA256 = re.compile(r"[0-9a-f]{64}\Z")


class ReleaseCandidateError(ValueError):
    """候选包文件或版本身份不符合发布声明。"""


def _archive_sha256(path: Path) -> str:
    try:
        if path.is_symlink() or not path.is_file():
            raise ReleaseCandidateError("RELEASE_CANDIDATE_ARCHIVE_INVALID")
        with path.open("rb") as stream:
            return hashlib.file_digest(stream, "sha256").hexdigest()
    except OSError as exc:
        raise ReleaseCandidateError("RELEASE_CANDIDATE_ARCHIVE_INVALID") from exc


def verify_release_candidate(
    archive: Path,
    *,
    version: str,
    expected_archive_sha256: str | None = None,
    expected_build_id: str | None = None,
) -> dict[str, str]:
    """只核对内容身份；不把本函数结果当作产品 L3/L4 验收。"""

    if not version or not isinstance(version, str):
        raise ReleaseCandidateError("RELEASE_CANDIDATE_VERSION_INVALID")
    if expected_archive_sha256 is not None and not _SHA256.fullmatch(
        expected_archive_sha256
    ):
        raise ReleaseCandidateError("RELEASE_CANDIDATE_SHA256_INVALID")
    before = _archive_sha256(archive)
    if expected_archive_sha256 is not None and before != expected_archive_sha256:
        raise ReleaseCandidateError("RELEASE_CANDIDATE_SHA256_MISMATCH")
    try:
        identity = _read_candidate_build_info(archive)
    except (ProductAcceptanceError, OSError) as exc:
        raise ReleaseCandidateError(str(exc)) from exc
    after = _archive_sha256(archive)
    if after != before:
        raise ReleaseCandidateError("RELEASE_CANDIDATE_CHANGED_DURING_CHECK")
    if identity["version"] != version:
        raise ReleaseCandidateError("RELEASE_CANDIDATE_VERSION_MISMATCH")
    if expected_build_id is not None and identity["build_id"] != expected_build_id:
        raise ReleaseCandidateError("RELEASE_CANDIDATE_BUILD_MISMATCH")
    return {
        "version": identity["version"],
        "build_id": identity["build_id"],
        "archive_sha256": after,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--archive", type=Path, required=True)
    parser.add_argument("--version", required=True)
    parser.add_argument("--expected-archive-sha256")
    parser.add_argument("--expected-build-id")
    parser.add_argument("--github-output", type=Path)
    args = parser.parse_args()
    try:
        result = verify_release_candidate(
            args.archive,
            version=args.version,
            expected_archive_sha256=args.expected_archive_sha256,
            expected_build_id=args.expected_build_id,
        )
        if args.github_output is not None:
            with args.github_output.open("a", encoding="utf-8") as stream:
                stream.write(f"archive_sha256={result['archive_sha256']}\n")
                stream.write(f"build_id={result['build_id']}\n")
    except (ReleaseCandidateError, OSError) as exc:
        parser.exit(75, f"{exc}\n")
    print(json.dumps(result, ensure_ascii=False, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
