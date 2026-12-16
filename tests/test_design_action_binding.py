"""设计驱动的真实宿主入口必须能从首条指令核对设计来源。"""

import json
from pathlib import Path

import pytest
from click.testing import CliRunner

from auto_engineering.cli import main


@pytest.mark.parametrize("compact", [False, True])
@pytest.mark.parametrize("empty_project", [True, False])
def test_first_action_and_resume_preserve_design_binding(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, codex_host_context: object,
    compact: bool, empty_project: bool,
) -> None:
    fixture = Path(__file__).parent / "fixtures/golden/l3_canary_design.md"
    design = tmp_path / "design.md"
    design.write_bytes(fixture.read_bytes())
    if not empty_project:
        (tmp_path / "src").mkdir()
        (tmp_path / "tests").mkdir()
        (tmp_path / "pyproject.toml").write_text("[project]\nname='counter'\n")
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("AE_HOST_ACTION_VIEW", "compact" if compact else "")
    runner = CliRunner()

    def invoke(*args: str) -> dict:
        result = runner.invoke(main, ["dev-loop", *args, "--project-root", str(tmp_path)])
        assert result.exit_code == 0, result.output
        return json.loads(result.output.strip().splitlines()[-1])

    first = invoke("--init", "按设计实现计数器", "--design-doc", "design.md")
    assert first["action"] == ("project_setup_required" if empty_project else "gap_scan")
    resumed = invoke("--resume", first["thread_id"])
    assert resumed["message_id"] == first["message_id"]
    for action in (first, resumed):
        assert (tmp_path / action["design_doc_path"]).resolve() == design.resolve()
