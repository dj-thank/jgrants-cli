"""Exercise downloadable packages without building or running a real binary."""

from __future__ import annotations

import hashlib
import subprocess
import sys
import tarfile
import zipfile
from pathlib import Path

import pytest

REPOSITORY = Path(__file__).resolve().parents[1]
SCRIPT = REPOSITORY / "scripts/package_artifact.py"


def invoke(binary: Path, output: Path, platform_name: str, architecture: str = "X64"):
    return subprocess.run(
        [sys.executable, str(SCRIPT), "--binary", str(binary), "--output", str(output),
         "--platform", platform_name, "--arch", architecture],
        cwd=binary.parent, capture_output=True, text=True, encoding="utf-8", timeout=10,
    )


@pytest.mark.parametrize("platform_name,architecture", [
    ("Linux", "X64"), ("macOS", "ARM64"), ("Windows", "X64"),
])
def test_package_contains_license_verified_contents_and_executable(tmp_path, platform_name, architecture):
    binary = tmp_path / "build-output"
    binary.write_bytes(b"synthetic CLI bytes\x00\xff\n")
    binary.chmod(0o644)
    output = tmp_path / "packages"
    process = invoke(binary, output, platform_name, architecture)
    assert process.returncode == 0, process.stderr
    assert process.stderr == ""
    name = f"jgrants-{platform_name}-{architecture}"
    executable = "jgrants.exe" if platform_name == "Windows" else "jgrants"
    extension = ".zip" if platform_name == "Windows" else ".tar.gz"
    archive_path = output / (name + extension)
    if platform_name == "Windows":
        with zipfile.ZipFile(archive_path) as archive:
            contents = {path: archive.read(path) for path in archive.namelist()}
    else:
        with tarfile.open(archive_path) as archive:
            members = [member for member in archive.getmembers() if member.isfile()]
            contents = {member.name: archive.extractfile(member).read() for member in members}
            assert archive.getmember(f"{name}/{executable}").mode & 0o111 == 0o111
    assert set(contents) == {f"{name}/{filename}" for filename in (
        executable, "LICENSE", "INSTALL.txt", "SHA256SUMS",
    )}
    assert contents[f"{name}/{executable}"] == binary.read_bytes()
    assert contents[f"{name}/LICENSE"] == (REPOSITORY / "LICENSE").read_bytes()
    note = contents[f"{name}/INSTALL.txt"].decode("utf-8")
    assert f"{platform_name} / {architecture}" in note
    assert "https://github.com/dj-thank/jgrants-cli" in note
    checksums = contents[f"{name}/SHA256SUMS"].decode("utf-8").splitlines()
    assert len(checksums) == 3
    for line in checksums:
        digest, filename = line.split("  ", 1)
        assert digest == hashlib.sha256(contents[f"{name}/{filename}"]).hexdigest()
    expected_archive_hash = hashlib.sha256(archive_path.read_bytes()).hexdigest()
    checksum_path = output / (archive_path.name + ".sha256")
    assert checksum_path.read_text() == f"{expected_archive_hash}  {archive_path.name}\n"
    assert sorted(path.name for path in output.iterdir()) == sorted([
        archive_path.name, checksum_path.name,
    ])


@pytest.mark.parametrize("existing_name", [
    "jgrants-Linux-X64.tar.gz", "jgrants-Linux-X64.tar.gz.sha256",
])
def test_existing_download_is_not_replaced(tmp_path, existing_name):
    binary = tmp_path / "build-output"
    binary.write_bytes(b"new CLI")
    output = tmp_path / "packages"
    output.mkdir()
    existing = output / existing_name
    existing.write_bytes(b"keep this existing file")
    process = invoke(binary, output, "Linux")
    assert process.returncode != 0
    assert "Refusing to replace" in process.stderr
    assert existing.read_bytes() == b"keep this existing file"
    assert list(output.iterdir()) == [existing]


def test_missing_binary_does_not_create_empty_distribution(tmp_path):
    output = tmp_path / "packages"
    process = invoke(tmp_path / "missing-binary", output, "Linux")
    assert process.returncode != 0
    assert "CLI binary does not exist" in process.stderr
    assert not output.exists()


def test_architecture_cannot_escape_distribution_directory(tmp_path):
    binary = tmp_path / "build-output"
    binary.write_bytes(b"synthetic CLI")
    output = tmp_path / "packages"
    process = invoke(binary, output, "Linux", "../../elsewhere")
    assert process.returncode != 0
    assert not output.exists()
