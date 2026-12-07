#!/usr/bin/env python3
"""Validate native archives, then assemble checksums and a Homebrew formula."""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
import tarfile
import zipfile
from pathlib import Path

from package_artifact import SOURCE_URL, TARGETS, archive_name, project_version, sha256, skill_files

MAX_MEMBER_BYTES = 128 * 1024 * 1024


def archive_contents(path: Path) -> dict[str, bytes]:
    contents: dict[str, bytes] = {}
    if path.suffix == ".zip":
        with zipfile.ZipFile(path) as archive:
            for item in archive.infolist():
                if item.is_dir():
                    continue
                if item.filename in contents or item.file_size > MAX_MEMBER_BYTES:
                    raise ValueError("Duplicate or oversized archive member")
                contents[item.filename] = archive.read(item)
    else:
        with tarfile.open(path, "r:gz") as archive:
            for item in archive:
                if item.isdir():
                    continue
                if (not item.isfile() or item.name in contents
                        or item.size > MAX_MEMBER_BYTES):
                    raise ValueError("Unexpected, duplicate, or oversized archive member")
                stream = archive.extractfile(item)
                if stream is None:
                    raise ValueError("Cannot read archive member")
                contents[item.name] = stream.read(MAX_MEMBER_BYTES + 1)
    return contents


def verify_archive(path: Path, version: str, target: str, commit: str) -> dict:
    root = f"jgrants-v{version}-{target}"
    binary = "jgrants.exe" if target.endswith("-windows-msvc") else "jgrants"
    members = archive_contents(path)
    resources = skill_files()
    content_names = {binary, "LICENSE", "INSTALL.txt", "BUILD.json", *resources}
    expected = {f"{root}/{name}" for name in content_names | {"SHA256SUMS"}}
    if set(members) != expected:
        raise ValueError(f"Unexpected archive contents: {path.name}")
    checksums = members[f"{root}/SHA256SUMS"].decode("utf-8").splitlines()
    seen = set()
    for line in checksums:
        digest, name = line.split("  ", 1)
        if name in seen or name not in content_names:
            raise ValueError("Unexpected archive checksum entry")
        seen.add(name)
        if digest != hashlib.sha256(members[f"{root}/{name}"]).hexdigest():
            raise ValueError(f"Inner checksum mismatch: {path.name}/{name}")
    if seen != content_names:
        raise ValueError("Archive checksums are incomplete")
    # Matching inner hashes alone cannot establish that the Skill came from the
    # tested source. Compare each bundled reference and installer with checkout.
    for name, source in resources.items():
        if members[f"{root}/{name}"] != source.read_bytes():
            raise ValueError(f"Bundled Skill does not match release source: {name}")
    metadata = json.loads(members[f"{root}/BUILD.json"])
    expected_metadata = {
        "version": version,
        "target": target,
        "source_commit": commit,
        "binary_sha256": hashlib.sha256(members[f"{root}/{binary}"]).hexdigest(),
        "skill_files": {name: sha256(source) for name, source in sorted(resources.items())},
    }
    if metadata != expected_metadata:
        raise ValueError(f"Build metadata does not match release source: {path.name}")
    digest = sha256(path)
    checksum = path.with_name(path.name + ".sha256")
    if checksum.read_text(encoding="utf-8") != f"{digest}  {path.name}\n":
        raise ValueError(f"Archive checksum mismatch: {path.name}")
    return {"file": path.name, "sha256": digest, **metadata}


def formula(version: str, artifacts: dict[str, dict]) -> str:
    macos = artifacts["aarch64-apple-darwin"]
    linux = artifacts["x86_64-unknown-linux-gnu"]
    release = f"{SOURCE_URL}/releases/download/v{version}"
    return f'''# Generated from verified release archives by scripts/release_bundle.py.
class Jgrants < Formula
  desc "JGrants public API CLI for agents"
  homepage "{SOURCE_URL}"
  version "{version}"
  license "MIT"

  on_macos do
    depends_on arch: :arm64
    url "{release}/{macos['file']}"
    sha256 "{macos['sha256']}"
  end

  on_linux do
    depends_on arch: :x86_64
    url "{release}/{linux['file']}"
    sha256 "{linux['sha256']}"
  end

  def install
    bin.install "jgrants"
    doc.install "INSTALL.txt", "BUILD.json", "SHA256SUMS"
    pkgshare.install "skills", "scripts"
  end

  def caveats
    <<~EOS
      PDF/Office conversion is optional: run `jgrants doctor` for setup guidance.
      Linux binaries require glibc 2.35 or later.
      Matching Agent Skill: #{{pkgshare}}/skills/jgrants
      Project installer: python3 #{{pkgshare}}/scripts/install_skill.py --agent codex --scope project --project-dir /path/to/project
    EOS
  end

  test do
    assert_match "jgrants #{{version}} (Rust)", shell_output("#{{bin}}/jgrants --version")
    assert_path_exists pkgshare/"skills/jgrants/references/evidence-record.md"
    (testpath/"sample.txt").write("JGrants 日本語 read test\\n")
    output = shell_output("#{{bin}}/jgrants read #{{testpath}}/sample.txt --text")
    assert_match "JGrants 日本語 read test", output
  end
end
'''


def prepare(directory: Path, commit: str) -> dict:
    if not re.fullmatch(r"[0-9a-f]{40}", commit):
        raise ValueError("Commit must be a full 40-character lowercase Git SHA")
    version = project_version()
    artifacts = {
        target: verify_archive(directory / archive_name(version, target), version, target, commit)
        for target in TARGETS
    }
    destinations = [directory / name for name in ("jgrants.rb", "release.json", "SHA256SUMS")]
    if any(path.exists() or path.is_symlink() for path in destinations):
        raise FileExistsError("Refusing to replace existing release metadata")
    manifest = {
        "version": version,
        "source_commit": commit,
        "repository": SOURCE_URL,
        "artifacts": list(artifacts.values()),
    }
    created: list[Path] = []
    try:
        with destinations[0].open("x", encoding="utf-8", newline="\n") as stream:
            created.append(destinations[0])
            stream.write(formula(version, artifacts))
        with destinations[1].open("x", encoding="utf-8", newline="\n") as stream:
            created.append(destinations[1])
            stream.write(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n")
        verified_files = [directory / item["file"] for item in artifacts.values()]
        verified_files += [destinations[0], destinations[1]]
        with destinations[2].open("x", encoding="utf-8", newline="\n") as stream:
            created.append(destinations[2])
            for path in sorted(verified_files):
                stream.write(f"{sha256(path)}  {path.name}\n")
    except BaseException:
        for path in created:
            path.unlink(missing_ok=True)
        raise
    return manifest


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--artifacts", required=True, type=Path)
    parser.add_argument("--commit", required=True)
    args = parser.parse_args()
    try:
        result = prepare(args.artifacts, args.commit)
    except (OSError, ValueError, KeyError, tarfile.TarError, zipfile.BadZipFile) as error:
        print(f"Cannot assemble release: {error}", file=sys.stderr)
        return 1
    print(json.dumps(result, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
