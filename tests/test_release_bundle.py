"""Verify release assembly fails closed before generating installable metadata."""

from __future__ import annotations

import hashlib
import json
import subprocess
import sys
import tomllib
from pathlib import Path

import pytest

REPOSITORY = Path(__file__).resolve().parents[1]
VERSION = tomllib.loads((REPOSITORY / "crates/jgrants-cli/Cargo.toml").read_text())["package"]["version"]
COMMIT = "a" * 40
TARGETS = ["x86_64-unknown-linux-gnu", "aarch64-apple-darwin", "x86_64-pc-windows-msvc"]


def run_script(script, *args):
    return subprocess.run([sys.executable, str(REPOSITORY / "scripts" / script), *map(str, args)],
                          capture_output=True, text=True, encoding="utf-8", timeout=20)


@pytest.fixture
def archives(tmp_path):
    output = tmp_path / "release"
    binary = tmp_path / "binary"
    for target in TARGETS:
        binary.write_text("Synthetic binary for " + target)
        result = run_script("package_artifact.py", "--binary", binary, "--output", output,
                            "--target", target, "--commit", COMMIT)
        assert result.returncode == 0, result.stderr
    return output


def assemble(directory, commit=COMMIT):
    return run_script("release_bundle.py", "--artifacts", directory, "--commit", commit)


def test_formula_and_release_manifest_use_verified_archive_hashes(archives):
    result = assemble(archives)
    assert result.returncode == 0, result.stderr
    manifest = json.loads((archives / "release.json").read_text())
    assert manifest["source_commit"] == COMMIT
    assert manifest["version"] == VERSION
    assert len(manifest["artifacts"]) == 3
    formula = (archives / "jgrants.rb").read_text()
    assert 'depends_on arch: :arm64' in formula
    assert 'depends_on arch: :x86_64' in formula
    assert 'cargo install' not in formula
    for artifact in manifest["artifacts"]:
        digest = hashlib.sha256((archives / artifact["file"]).read_bytes()).hexdigest()
        assert digest == artifact["sha256"]
        if not artifact["target"].endswith("-windows-msvc"):
            assert digest in formula
            assert "/releases/download/v" + VERSION + "/" + artifact["file"] in formula
    for line in (archives / "SHA256SUMS").read_text().splitlines():
        digest, name = line.split("  ", 1)
        assert hashlib.sha256((archives / name).read_bytes()).hexdigest() == digest


@pytest.mark.parametrize("failure", ["commit", "checksum", "missing"])
def test_wrong_source_or_corrupt_or_missing_build_prevents_release_metadata(archives, failure):
    commit = COMMIT
    if failure == "commit":
        commit = "b" * 40
    elif failure == "checksum":
        checksum = next(archives.glob("*.sha256"))
        checksum.write_text("0" * 64 + "  " + checksum.name.removesuffix(".sha256") + "\n")
    else:
        next(archives.glob("*.zip")).unlink()
    result = assemble(archives, commit)
    assert result.returncode != 0
    assert not (archives / "jgrants.rb").exists()
    assert not (archives / "release.json").exists()
    assert not (archives / "SHA256SUMS").exists()


def test_release_metadata_is_not_overwritten(archives):
    assert assemble(archives).returncode == 0
    before = {name: (archives / name).read_bytes()
              for name in ["jgrants.rb", "release.json", "SHA256SUMS"]}
    result = assemble(archives)
    assert result.returncode != 0
    assert "Refusing to replace" in result.stderr
    assert before == {name: (archives / name).read_bytes() for name in before}
