"""Exercise portable downloads and the metadata used by binary installers."""

from __future__ import annotations

import hashlib
import json
import subprocess
import sys
import tarfile
import tomllib
import zipfile
from pathlib import Path

import pytest

REPOSITORY = Path(__file__).resolve().parents[1]
SCRIPT = REPOSITORY / "scripts/package_artifact.py"
MANIFEST = tomllib.loads((REPOSITORY / "crates/jgrants-cli/Cargo.toml").read_text())
VERSION = MANIFEST["package"]["version"]
COMMIT = "a" * 40
TARGETS = ["x86_64-unknown-linux-gnu", "aarch64-apple-darwin", "x86_64-pc-windows-msvc"]


def invoke(binary: Path, output: Path, target: str, commit: str = COMMIT):
    return subprocess.run(
        [sys.executable, str(SCRIPT), "--binary", str(binary), "--output", str(output),
         "--target", target, "--commit", commit],
        cwd=binary.parent, capture_output=True, text=True, encoding="utf-8", timeout=10,
    )


@pytest.mark.parametrize("target", TARGETS)
def test_package_checksums_metadata_and_binstall_paths(tmp_path, target):
    binary = tmp_path / "build-output"
    binary.write_bytes(b"synthetic CLI bytes\x00\xff\n")
    binary.chmod(0o644)
    output = tmp_path / "packages"
    process = invoke(binary, output, target)
    assert process.returncode == 0, process.stderr
    assert process.stderr == ""
    name = f"jgrants-v{VERSION}-{target}"
    windows = target.endswith("-windows-msvc")
    executable = "jgrants.exe" if windows else "jgrants"
    extension = ".zip" if windows else ".tar.gz"
    archive_path = output / (name + extension)
    if windows:
        with zipfile.ZipFile(archive_path) as archive:
            contents = {path: archive.read(path) for path in archive.namelist()}
    else:
        with tarfile.open(archive_path) as archive:
            members = [member for member in archive.getmembers() if member.isfile()]
            contents = {member.name: archive.extractfile(member).read() for member in members}
            assert archive.getmember(f"{name}/{executable}").mode & 0o111 == 0o111
    resources = {path.relative_to(REPOSITORY).as_posix(): path.read_bytes()
                 for path in (REPOSITORY / "skills/jgrants").rglob("*") if path.is_file()}
    resources["scripts/install_skill.py"] = (REPOSITORY / "scripts/install_skill.py").read_bytes()
    assert set(contents) == {f"{name}/{filename}" for filename in [
        executable, "LICENSE", "INSTALL.txt", "BUILD.json", "SHA256SUMS", *resources,
    ]}
    for filename, content in resources.items():
        assert contents[f"{name}/{filename}"] == content
    assert contents[f"{name}/{executable}"] == binary.read_bytes()
    assert contents[f"{name}/LICENSE"] == (REPOSITORY / "LICENSE").read_bytes()
    note = contents[f"{name}/INSTALL.txt"].decode("utf-8")
    assert target in note
    assert "https://github.com/dj-thank/jgrants-cli" in note
    metadata = json.loads(contents[f"{name}/BUILD.json"])
    assert metadata == {"version": VERSION, "target": target, "source_commit": COMMIT,
                        "binary_sha256": hashlib.sha256(binary.read_bytes()).hexdigest(),
                        "skill_files": {key: hashlib.sha256(value).hexdigest() for key, value in resources.items()}}
    checksums = contents[f"{name}/SHA256SUMS"].decode("utf-8").splitlines()
    assert len(checksums) == 4 + len(resources)
    for line in checksums:
        digest, filename = line.split("  ", 1)
        assert digest == hashlib.sha256(contents[f"{name}/{filename}"]).hexdigest()
    expected_archive_hash = hashlib.sha256(archive_path.read_bytes()).hexdigest()
    checksum_path = output / (archive_path.name + ".sha256")
    assert checksum_path.read_text() == f"{expected_archive_hash}  {archive_path.name}\n"
    config = dict(MANIFEST["package"]["metadata"]["binstall"])
    config.update(config.get("overrides", {}).get(target, {}))
    replacements = {"repo": MANIFEST["package"]["repository"], "version": VERSION,
                    "target": target, "bin": "jgrants", "binary-ext": ".exe" if windows else ""}
    for key in ("pkg-url", "bin-dir"):
        for placeholder, value in replacements.items():
            config[key] = config[key].replace("{ " + placeholder + " }", value)
    assert config["pkg-url"].endswith("/releases/download/v" + VERSION + "/" + archive_path.name)
    assert config["bin-dir"] in contents
    assert config["pkg-fmt"] == ("zip" if windows else "tgz")

    # Exercise the shipped copy independently of the Git checkout. References
    # and the installer must work even when only the release archive is present.
    unpacked = tmp_path / "unpacked"
    for relative, content in contents.items():
        destination = unpacked / relative
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_bytes(content)
    project = tmp_path / "consumer-project"
    installed = subprocess.run([
        sys.executable, str(unpacked / name / "scripts/install_skill.py"),
        "--agent", "codex", "--scope", "project", "--project-dir", str(project),
    ], cwd=tmp_path, capture_output=True, timeout=10)
    assert installed.returncode == 0, installed.stderr
    copied = project / ".agents/skills/jgrants"
    assert (copied / "references/evidence-record.md").read_bytes() == resources[
        "skills/jgrants/references/evidence-record.md"]


@pytest.mark.parametrize("suffix", [".tar.gz", ".tar.gz.sha256"])
def test_existing_download_is_not_replaced(tmp_path, suffix):
    binary = tmp_path / "build-output"
    binary.write_bytes(b"new CLI")
    output = tmp_path / "packages"
    output.mkdir()
    existing = output / f"jgrants-v{VERSION}-{TARGETS[0]}{suffix}"
    existing.write_bytes(b"keep this existing file")
    process = invoke(binary, output, TARGETS[0])
    assert process.returncode != 0
    assert "Refusing to replace" in process.stderr
    assert existing.read_bytes() == b"keep this existing file"
    assert list(output.iterdir()) == [existing]


def test_missing_binary_does_not_create_empty_distribution(tmp_path):
    output = tmp_path / "packages"
    process = invoke(tmp_path / "missing-binary", output, TARGETS[0])
    assert process.returncode != 0
    assert "CLI binary does not exist" in process.stderr
    assert not output.exists()


@pytest.mark.parametrize("target,commit", [
    ("../../elsewhere", COMMIT), ("aarch64-unknown-linux-gnu", COMMIT),
    (TARGETS[0], "not-a-source-commit"),
])
def test_invalid_release_identity_does_not_create_distribution(tmp_path, target, commit):
    binary = tmp_path / "build-output"
    binary.write_bytes(b"synthetic CLI")
    output = tmp_path / "packages"
    process = invoke(binary, output, target, commit)
    assert process.returncode != 0
    assert not output.exists()
