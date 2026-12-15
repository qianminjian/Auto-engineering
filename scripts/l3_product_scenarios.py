"""三场景产品来源预核验；真实桌面 Hook 与 L3/L4 另行判定。"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
from pathlib import Path
from typing import Any

_PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(_PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(_PROJECT_ROOT))

from scripts.installation_registry import (  # noqa: E402
    InstallationRegistryError,
    probe_installed_plugin,
)
from scripts.l3_core_scenarios import (  # noqa: E402
    L3CoreScenarioError,
    validate_l3_core_scenarios,
)
from scripts.l3_scenario_binding import has_nested_project_roots  # noqa: E402
from scripts.product_acceptance import (  # noqa: E402
    ProductAcceptanceError,
    _read_candidate_build_info,
)


class L3ProductSourceError(ValueError):
    """候选包、三场景或安装来源不能同时得到复核。"""


def validate_l3_product_sources(
    manifest: dict[str, Any], *, archive: Path,
) -> dict[str, str]:
    """重读同一候选、三场景和当前安装登记；不签发 L3 pass。"""

    try:
        core = validate_l3_core_scenarios(manifest, archive=archive)
        candidate = _read_candidate_build_info(archive)
        host = core["host"]
        observed = probe_installed_plugin(
            host,
            expected_build_id=candidate["build_id"],
            expected_content_sha256=candidate["content_sha256"],
        )
    except (
        L3CoreScenarioError, ProductAcceptanceError, InstallationRegistryError,
        OSError,
    ) as exc:
        raise L3ProductSourceError(str(exc)) from exc
    declared = manifest.get("installation_registry")
    if (
        not isinstance(declared, dict)
        or declared != observed
        or observed.get("schema_version") != "1.1"
        or observed.get("host") != host
        or observed.get("build_id") != candidate["build_id"]
        or observed.get("content_sha256") != candidate["content_sha256"]
    ):
        raise L3ProductSourceError("L3_INSTALLATION_REGISTRY_MISMATCH")
    return {
        "status": "product_sources_verified",
        "host": host,
        "build_id": candidate["build_id"],
        "archive_sha256": core["archive_sha256"],
    }


def validate_dual_host_l3_sources(
    manifests: list[dict[str, Any]], *, archive: Path,
) -> dict[str, Any]:
    """跨宿主核对同一候选与六个独立现场；不签发产品 L3。"""

    if (
        len(manifests) != 2
        or any(not isinstance(item, dict) for item in manifests)
        or any(not isinstance(item.get("host"), str) for item in manifests)
        or {item["host"] for item in manifests} != {"codex", "claude-code"}
    ):
        raise L3ProductSourceError("L3_BOTH_HOSTS_REQUIRED")
    results = [
        validate_l3_product_sources(item, archive=archive)
        for item in manifests
    ]
    if any(
        result.get("status") != "product_sources_verified"
        or result.get("host") != item["host"]
        or result.get("build_id") != item.get("build_id")
        or result.get("archive_sha256") != item.get("archive_sha256")
        for result, item in zip(results, manifests, strict=True)
    ):
        raise L3ProductSourceError("L3_HOST_SOURCE_RESULT_MISMATCH")
    build_ids = {item["build_id"] for item in results}
    archives = {item["archive_sha256"] for item in results}
    if len(build_ids) != 1 or len(archives) != 1:
        raise L3ProductSourceError("L3_CANDIDATE_MIXED")
    roots: set[Path] = set()
    threads: set[str] = set()
    for manifest in manifests:
        scenarios = manifest.get("scenarios")
        if not isinstance(scenarios, dict) or set(scenarios) != {
            "normal", "structure_rejection", "controlled_recovery",
        }:
            raise L3ProductSourceError("L3_SCENARIOS_INCOMPLETE")
        for item in scenarios.values():
            if not isinstance(item, dict):
                raise L3ProductSourceError("L3_SCENARIO_INVALID")
            raw_root = item.get("root")
            thread = item.get("thread_id")
            if (
                not isinstance(raw_root, str) or not Path(raw_root).is_absolute()
                or not isinstance(thread, str) or not thread
            ):
                raise L3ProductSourceError("L3_SCENARIO_IDENTITY_INVALID")
            root = Path(raw_root).resolve()
            if root in roots:
                raise L3ProductSourceError("L3_ROOT_REUSED")
            if thread in threads:
                raise L3ProductSourceError("L3_THREAD_REUSED")
            roots.add(root)
            threads.add(thread)
    if has_nested_project_roots(roots):
        raise L3ProductSourceError("L3_ROOT_OVERLAP")
    canonical_evidence = json.dumps(
        {item["host"]: item for item in manifests},
        ensure_ascii=False, sort_keys=True, separators=(",", ":"),
    ).encode("utf-8")
    return {
        "status": "dual_host_sources_verified",
        "build_id": next(iter(build_ids)),
        "archive_sha256": next(iter(archives)),
        "evidence_sha256": hashlib.sha256(canonical_evidence).hexdigest(),
        "hosts": ["claude-code", "codex"],
    }


def _read_l3_manifest(path: Path) -> dict[str, Any]:
    try:
        if path.is_symlink() or not path.is_file() or path.stat().st_size > 1_000_000:
            raise L3ProductSourceError("L3_MANIFEST_INVALID")
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise L3ProductSourceError("L3_MANIFEST_INVALID") from exc
    if not isinstance(payload, dict):
        raise L3ProductSourceError("L3_MANIFEST_INVALID")
    return payload


def verify_l3_manifest(path: Path, *, archive: Path) -> dict[str, str]:
    """从保存的证据文件重新读取原始事实，而非采信采集时的结果。"""

    return validate_l3_product_sources(_read_l3_manifest(path), archive=archive)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--manifest", type=Path, required=True, action="append")
    parser.add_argument("--archive", type=Path, required=True)
    args = parser.parse_args()
    try:
        if len(args.manifest) == 1:
            result: dict[str, Any] = verify_l3_manifest(
                args.manifest[0], archive=args.archive,
            )
        elif len(args.manifest) == 2:
            result = validate_dual_host_l3_sources(
                [_read_l3_manifest(path) for path in args.manifest],
                archive=args.archive,
            )
        else:
            raise L3ProductSourceError("L3_MANIFEST_COUNT_INVALID")
    except L3ProductSourceError as exc:
        parser.exit(75, f"{exc}\n")
    print(json.dumps(result, ensure_ascii=False, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
