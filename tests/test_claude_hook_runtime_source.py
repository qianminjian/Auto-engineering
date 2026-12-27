"""Claude 钩子必须优先加载当前插件，不能依赖旧的可编辑安装。"""
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest


@pytest.mark.skipif(os.name == "nt", reason="POSIX 运行环境")
@pytest.mark.parametrize(("tool", "args", "decision"), [
    ("Read", {"file_path": "README.md"}, "approve"),
    ("Bash", {"command": "rm -rf /"}, "block"),
])
def test_hook_uses_plugin_over_stale_import(
    tmp_path: Path, tool: str, args: dict[str, str], decision: str,
) -> None:
    root = Path(__file__).resolve().parents[1]
    runtime = tmp_path / ".ae-state/.ae-runtime/bin/python"
    runtime.parent.mkdir(parents=True)
    runtime.symlink_to(sys.executable)
    stale = tmp_path / "auto_engineering"
    stale.mkdir()
    (stale / "__init__.py").write_text("raise ImportError('stale package')")
    result = subprocess.run(
        [str(root / "hooks/pre-tool.sh"), "--check-tool"], cwd=tmp_path,
        env={"PATH": os.environ["PATH"], "PLUGIN_ROOT": str(root), "PYTHONPATH": str(tmp_path)},
        input=json.dumps({"cwd": str(tmp_path), "tool_name": tool, "tool_input": args}),
        text=True, capture_output=True, check=True, timeout=10,
    )
    response = json.loads(result.stdout)
    assert response.get("reason_code") != "NATIVE_GUARD_INVALID"
    assert response["decision"] == decision
