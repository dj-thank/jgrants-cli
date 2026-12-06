"""A copied project Skill must retain its references without changing personal Skills."""

from __future__ import annotations

import re
import subprocess
import sys
from pathlib import Path

import pytest

REPOSITORY = Path(__file__).resolve().parents[1]


@pytest.mark.parametrize("agent,directory", [("codex", ".agents"), ("claude", ".claude")])
def test_project_install_keeps_recovery_references_and_refuses_overwrite(tmp_path, agent, directory):
    project = tmp_path / "different-project"
    arguments = [
        sys.executable, str(REPOSITORY / "scripts/install_skill.py"),
        "--agent", agent, "--scope", "project", "--project-dir", str(project),
    ]
    process = subprocess.run(arguments, cwd=tmp_path, capture_output=True, timeout=10)
    assert process.returncode == 0, process.stderr
    installed = project / directory / "skills/jgrants"
    instructions = (installed / "SKILL.md").read_text(encoding="utf-8")
    for link in re.findall(r"\]\(([^)]+)\)", instructions):
        if "://" not in link:
            target = (installed / link.split("#", 1)[0]).resolve()
            assert target.is_relative_to(installed.resolve())
            assert target.is_file(), f"Installed reference is missing: {link}"
    setup = (installed / "references/setup.md").read_text(encoding="utf-8")
    assert "https://github.com/dj-thank/jgrants-cli" in setup
    assert "JGRANTS_PYTHON" in setup
    assert (installed / "references/api-filters.md").is_file()
    assert (installed / "agents/openai.yaml").is_file()

    # An edited, already-installed Skill is never silently replaced on a repeat run.
    (installed / "SKILL.md").write_text("local customization", encoding="utf-8")
    before = {str(path.relative_to(installed)): path.read_bytes()
              for path in installed.rglob("*") if path.is_file()}
    repeated = subprocess.run(arguments, cwd=tmp_path, capture_output=True, timeout=10)
    assert repeated.returncode == 2
    after = {str(path.relative_to(installed)): path.read_bytes()
             for path in installed.rglob("*") if path.is_file()}
    assert after == before
