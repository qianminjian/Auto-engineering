"""核验显式接续时既有且不可覆盖的首次运行证据。"""

from __future__ import annotations

import argparse
import json
import re
from pathlib import Path


def _object(path: Path) -> dict[str, object]:
    if path.is_symlink() or not path.is_file():
        raise ValueError("证据文件不是普通文件")
    value = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(value, dict):
        raise ValueError("证据不是 JSON 对象")
    return value


def validate_resume_evidence(project_root: Path) -> None:
    """只读校验首次项目起始证据与可选的正常结束回执。"""

    evidence = project_root / ".ae-state" / "product-evidence"
    start = _object(evidence / "project-start.json")
    nonce = start.get("run_nonce")
    captured = start.get("captured_at_epoch")
    if (
        start.get("schema_version") != "2.0"
        or start.get("state_root_preexisting") is not False
        or not isinstance(nonce, str)
        or re.fullmatch(r"[0-9a-f]{32}", nonce) is None
        or not isinstance(captured, int)
        or isinstance(captured, bool)
        or captured <= 0
    ):
        raise ValueError("首次项目起始证据无效")
    receipt_path = evidence / "adapter-run.json"
    if not receipt_path.exists() and not receipt_path.is_symlink():
        return  # 受控中断时首次运行尚无正常结束回执。
    receipt = _object(receipt_path)
    finished = receipt.get("finished_at_epoch")
    exit_code = receipt.get("exit_code")
    if (
        receipt.get("schema_version") != "1.0"
        or receipt.get("run_nonce") != nonce
        or receipt.get("started_at_epoch") != captured
        or not isinstance(finished, int)
        or isinstance(finished, bool)
        or finished < captured
        or not isinstance(exit_code, int)
        or isinstance(exit_code, bool)
        or exit_code < 0
        or exit_code > 255
    ):
        raise ValueError("首次适配器回执无效")


def main() -> int:
    parser = argparse.ArgumentParser(description="只读核验接续证据")
    parser.add_argument("--project-root", type=Path, required=True)
    arguments = parser.parse_args()
    try:
        validate_resume_evidence(arguments.project_root)
    except (OSError, UnicodeError, json.JSONDecodeError, ValueError) as exc:
        parser.exit(75, f"RESUME_EVIDENCE_INVALID: {exc}\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
