"""Verify release assembly fails closed before generating installable metadata."""

from __future__ import annotations

import hashlib
import json
import shutil
import subprocess
import sys
import tomllib
import zipfile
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


def test_self_consistent_but_wrong_skill_is_rejected(archives):
    """An old/different Skill cannot pass merely by updating its own hashes."""
    path = next(archives.glob("*.zip"))
    with zipfile.ZipFile(path) as archive:
        members = {name: archive.read(name) for name in archive.namelist()}
    root = f"jgrants-v{VERSION}-x86_64-pc-windows-msvc"
    name = "skills/jgrants/SKILL.md"
    members[f"{root}/{name}"] += b"\nStale instructions from a different source.\n"
    build = json.loads(members[f"{root}/BUILD.json"])
    build["skill_files"][name] = hashlib.sha256(members[f"{root}/{name}"]).hexdigest()
    members[f"{root}/BUILD.json"] = json.dumps(build).encode()
    checksum_name = f"{root}/SHA256SUMS"
    members[checksum_name] = "".join(
        f"{hashlib.sha256(payload).hexdigest()}  {key.removeprefix(root + '/')}\n"
        for key, payload in sorted(members.items()) if key != checksum_name
    ).encode()
    with zipfile.ZipFile(path, "w") as archive:
        for key, payload in members.items():
            archive.writestr(key, payload)
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    path.with_name(path.name + ".sha256").write_text(f"{digest}  {path.name}\n")
    result = assemble(archives)
    assert result.returncode != 0
    assert "Bundled Skill does not match release source" in result.stderr
    assert not (archives / "release.json").exists()


def test_windows_autocrlf_checkout_can_assemble_with_unix_release_sources(archives, tmp_path):
    """Exercise real Git checkout conversion across independently built archives."""
    checkout = tmp_path / "windows-checkout"
    checkout.mkdir()
    paths = ["LICENSE", "crates/jgrants-cli/Cargo.toml", "scripts/package_artifact.py",
             "scripts/install_skill.py"]
    paths += [path.relative_to(REPOSITORY).as_posix()
              for path in (REPOSITORY / "skills/jgrants").rglob("*") if path.is_file()]
    for name in paths:
        destination = checkout / name
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(REPOSITORY / name, destination)

    def git(*arguments):
        result = subprocess.run([
            "git", "-C", str(checkout), "-c", "core.autocrlf=true", "-c", "core.eol=crlf",
            *arguments,
        ], capture_output=True, text=True, encoding="utf-8", timeout=20)
        assert result.returncode == 0, result.stderr

    git("init")
    git("add", ".")
    for name in paths:
        (checkout / name).unlink()
    git("checkout-index", "--force", "--all")
    skill = checkout / "skills/jgrants/SKILL.md"
    reference = (REPOSITORY / "skills/jgrants/SKILL.md").read_bytes()
    assert b"\r\n" in skill.read_bytes()
    assert skill.read_bytes().replace(b"\r\n", b"\n") == reference

    binary = tmp_path / "windows-binary"
    binary.write_bytes(b"synthetic PE bytes\x00\xff\r\n")

    def repackage_windows():
        name = f"jgrants-v{VERSION}-x86_64-pc-windows-msvc.zip"
        (archives / name).unlink()
        (archives / (name + ".sha256")).unlink()
        result = subprocess.run([
            sys.executable, str(checkout / "scripts/package_artifact.py"),
            "--binary", str(binary), "--output", str(archives),
            "--target", "x86_64-pc-windows-msvc", "--commit", COMMIT,
        ], capture_output=True, text=True, encoding="utf-8", timeout=20)
        assert result.returncode == 0, result.stderr

    # Reproduce the actual publication failure, without weakening source checks.
    repackage_windows()
    result = assemble(archives)
    assert result.returncode != 0
    assert "Bundled Skill does not match release source" in result.stderr
    assert not (archives / "release.json").exists()

    # The checked-in policy changes checkout bytes, not validation semantics.
    shutil.copyfile(REPOSITORY / ".gitattributes", checkout / ".gitattributes")
    binary_resource = checkout / "binary-resource.bin"
    binary_resource.write_bytes(binary.read_bytes())
    git("add", ".gitattributes", "binary-resource.bin")
    for name in [*paths, "binary-resource.bin"]:
        (checkout / name).unlink()
    git("checkout-index", "--force", "--all")
    assert all((checkout / name).read_bytes() == (REPOSITORY / name).read_bytes()
               for name in paths)
    assert binary_resource.read_bytes() == binary.read_bytes()
    repackage_windows()
    assert assemble(archives).returncode == 0
