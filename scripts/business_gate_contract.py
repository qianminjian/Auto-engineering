"""L4 三项业务 Gate 的固定 Loop 命令合同。"""

from __future__ import annotations

from pathlib import Path

BUSINESS_GATE_COMMANDS = {
    "typecheck": ["uv", "run", "mypy", "auto_engineering"],
    "unit_test": [
        "uv", "run", "pytest", "tests/", "--no-cov", "--timeout=120", "-q",
    ],
    "build": ["uv", "build", "--out-dir", "<temporary-output>"],
}


class BusinessGateContractError(ValueError):
    """报告命令偏离 Loop 的固定业务 Gate。"""


def validate_business_gate_commands(submitted: dict[str, list[str]]) -> None:
    """拒绝由被测项目自行声明的命令，防止空跑冒充 Loop 验收。"""

    if submitted != BUSINESS_GATE_COMMANDS:
        raise BusinessGateContractError("BUSINESS_GATE_COMMANDS_UNVERIFIED")


def validate_loop_source_root(
    source_root: Path,
    expected_build_id: str,
    expected_content_sha256: str,
) -> Path:
    """确保 Gate 源码根与候选 Release 的完整内容指纹一致。"""

    root = source_root.resolve()
    project_file = root / "pyproject.toml"
    package_dir = root / "auto_engineering"
    if not project_file.is_file() or not package_dir.is_dir():
        raise BusinessGateContractError("BUSINESS_GATE_SOURCE_INVALID")
    try:
        import tomllib

        project = tomllib.loads(project_file.read_text(encoding="utf-8"))
    except (OSError, tomllib.TOMLDecodeError) as exc:
        raise BusinessGateContractError("BUSINESS_GATE_SOURCE_INVALID") from exc
    metadata = project.get("project")
    expected_version = expected_build_id.split("+", 1)[0]
    if not isinstance(metadata, dict) or (
        metadata.get("name") != "auto-engineering"
        or metadata.get("version") != expected_version
    ):
        raise BusinessGateContractError("BUSINESS_GATE_SOURCE_INVALID")
    try:
        from scripts.build_release import _build_info

        source_identity = _build_info(root)
    except (OSError, ValueError) as exc:
        raise BusinessGateContractError("BUSINESS_GATE_SOURCE_INVALID") from exc
    if (
        source_identity.get("build_id") != expected_build_id
        or source_identity.get("content_sha256") != expected_content_sha256
    ):
        raise BusinessGateContractError("BUSINESS_GATE_SOURCE_MISMATCH")
    return root


__all__ = [
    "BUSINESS_GATE_COMMANDS",
    "BusinessGateContractError",
    "validate_business_gate_commands",
    "validate_loop_source_root",
]
