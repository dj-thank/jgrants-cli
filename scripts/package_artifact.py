#!/usr/bin/env python3
"""Package a native CLI using versioned Rust-target names and checked metadata."""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import shutil
import sys
import tarfile
import tempfile
import tomllib
import zipfile
from pathlib import Path

REPOSITORY = Path(__file__).resolve().parents[1]
SOURCE_URL = "https://github.com/dj-thank/jgrants-cli"
TARGETS = {
    "x86_64-unknown-linux-gnu": ("Linux", "X64"),
    "aarch64-apple-darwin": ("macOS", "ARM64"),
    "x86_64-pc-windows-msvc": ("Windows", "X64"),
}


def sha256(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def skill_files() -> dict[str, Path]:
    """Ship the complete project Skill from the same source as the executable."""
    root = REPOSITORY / "skills/jgrants"
    paths = {}
    for path in sorted(root.rglob("*")):
        if path.is_symlink():
            raise ValueError("Skill distribution must not contain symlinks")
        if path.is_file():
            paths[path.relative_to(REPOSITORY).as_posix()] = path
    if "skills/jgrants/SKILL.md" not in paths:
        raise ValueError("Project Skill is missing")
    paths["scripts/install_skill.py"] = REPOSITORY / "scripts/install_skill.py"
    return paths


def project_version() -> str:
    with (REPOSITORY / "crates/jgrants-cli/Cargo.toml").open("rb") as stream:
        version = tomllib.load(stream)["package"]["version"]
    if not re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", version):
        raise ValueError("Distribution version must be a stable three-part version")
    return version


def archive_name(version: str, target: str) -> str:
    extension = ".zip" if target == "x86_64-pc-windows-msvc" else ".tar.gz"
    return f"jgrants-v{version}-{target}{extension}"


def install_note(target: str, executable: str, version: str) -> str:
    platform_name, architecture = TARGETS[target]
    if platform_name == "Windows":
        verify = "Get-FileHash .\\jgrants.exe -Algorithm SHA256"
        launch = ".\\jgrants.exe --version"
        verify_note = "表示されたハッシュを SHA256SUMS の jgrants.exe の行と照合してください。"
    else:
        verify = ("shasum -a 256 -c SHA256SUMS" if platform_name == "macOS"
                  else "sha256sum -c SHA256SUMS")
        launch = "./jgrants --version"
        verify_note = "SHA256SUMS は実行ファイル・Skill一式・LICENSE・導入メモ・ビルド情報を検証します。"
    return f"""Jグランツ CLI {version} — コミュニティ版

配布元: {SOURCE_URL}/releases/tag/v{version}
対応するビルド: {platform_name} / {architecture}
Rustターゲット: {target}
実行ファイル: {executable}
デジタル庁の公式CLIではありません。著作権表示・利用条件は同梱の LICENSE を確認してください。

1. 自分のOS・CPUと上のビルドが一致することを確認し、アーカイブ全体を展開します。
2. 展開先で次を実行してチェックサムを確認します。
   {verify}
   {verify_note}
   ダウンロード元のアーカイブ自体のハッシュは、隣の .sha256 ファイルにあります。
3. {launch}
   続けて --help を確認してください。普段使う場合は実行ファイルをPATHの通った場所へ置きます。
   OSの実行許可や署名確認が必要な場合は、利用環境の正規の手順に従ってください。

検索・詳細・資料保存・UTF-8読取にはRustやPythonの導入は不要です。
API取得にはHTTPS通信が必要です。PDF・Office変換には任意のPython変換環境を使います。
Linux版はglibc 2.35以降のx86_64向けです。musl環境やLinux ARM64向けではありません。
同じ版のAgent Skill一式を skills/jgrants に同梱しています。SkillのコピーだけではCLIは導入されません。
プロジェクトへ置く場合はPython 3.11以上で、展開先から次を実行できます（既存Skillは上書きしません）。
  python3 scripts/install_skill.py --agent codex --scope project --project-dir /path/to/project
Claude Codeは --agent claude を選びます。Pythonがない場合は skills/jgrants ディレクトリ全体を
対象プロジェクトの .agents/skills/jgrants または .claude/skills/jgrants へ、既存内容を確認してコピーしてください。
変換環境とSkillの導入手順: {SOURCE_URL}/blob/v{version}/README.md
"""


def package(binary: Path, output: Path, target: str, commit: str | None = None) -> tuple[Path, Path]:
    if target not in TARGETS:
        raise ValueError("Target is not included in this release's supported builds")
    if commit is not None and not re.fullmatch(r"[0-9a-f]{40}", commit):
        raise ValueError("Commit must be a full 40-character lowercase Git SHA")
    if not binary.is_file():
        raise ValueError(f"CLI binary does not exist: {binary}")
    license_path = REPOSITORY / "LICENSE"
    if not license_path.is_file():
        raise ValueError("Repository LICENSE is missing")
    version = project_version()
    resources = skill_files()
    name = f"jgrants-v{version}-{target}"
    windows = TARGETS[target][0] == "Windows"
    archive_path = output / archive_name(version, target)
    checksum_path = output / (archive_path.name + ".sha256")
    for destination in (archive_path, checksum_path):
        if destination.exists() or destination.is_symlink():
            raise FileExistsError(f"Refusing to replace existing package file: {destination}")
    output.mkdir(parents=True, exist_ok=True)
    created: list[Path] = []
    try:
        with tempfile.TemporaryDirectory(prefix="jgrants-package-") as temporary:
            bundle = Path(temporary) / name
            bundle.mkdir()
            executable = "jgrants.exe" if windows else "jgrants"
            shutil.copyfile(binary, bundle / executable)
            if not windows:
                (bundle / executable).chmod(0o755)
            shutil.copyfile(license_path, bundle / "LICENSE")
            for relative, source in resources.items():
                destination = bundle / relative
                destination.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(source, destination)
            (bundle / "INSTALL.txt").write_text(
                install_note(target, executable, version), encoding="utf-8", newline="\n",
            )
            (bundle / "BUILD.json").write_text(json.dumps({
                "version": version,
                "target": target,
                "source_commit": commit,
                "binary_sha256": sha256(bundle / executable),
                "skill_files": {name: sha256(bundle / name) for name in sorted(resources)},
            }, ensure_ascii=False, indent=2) + "\n", encoding="utf-8", newline="\n")
            checksums = "".join(
                f"{sha256(bundle / filename)}  {filename}\n"
                for filename in sorted([executable, "LICENSE", "INSTALL.txt", "BUILD.json", *resources])
            )
            (bundle / "SHA256SUMS").write_text(checksums, encoding="utf-8", newline="\n")
            with archive_path.open("xb") as stream:
                created.append(archive_path)
                if windows:
                    with zipfile.ZipFile(stream, "w", compression=zipfile.ZIP_DEFLATED) as archive:
                        for path in sorted(bundle.rglob("*")):
                            if path.is_file():
                                archive.write(path, arcname=f"{name}/{path.relative_to(bundle).as_posix()}")
                else:
                    with tarfile.open(fileobj=stream, mode="w:gz") as archive:
                        archive.add(bundle, arcname=name)
            with checksum_path.open("x", encoding="utf-8", newline="\n") as stream:
                created.append(checksum_path)
                stream.write(f"{sha256(archive_path)}  {archive_path.name}\n")
    except BaseException:
        for path in created:
            path.unlink(missing_ok=True)
        raise
    return archive_path, checksum_path


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--binary", type=Path, required=True)
    parser.add_argument("--target", choices=sorted(TARGETS), required=True)
    parser.add_argument("--commit", help="Exact source commit; required by the release assembly step")
    parser.add_argument("--output", type=Path, default=Path("dist/artifacts"))
    args = parser.parse_args(argv)
    try:
        paths = package(args.binary, args.output, args.target, args.commit)
    except (OSError, ValueError) as error:
        print(f"Cannot package CLI: {error}", file=sys.stderr)
        return 1
    for path in paths:
        print(path)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
