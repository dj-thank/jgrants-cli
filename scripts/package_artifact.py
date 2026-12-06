#!/usr/bin/env python3
"""Package a built CLI with its license, install note, and SHA-256 checksums."""

from __future__ import annotations

import argparse
import hashlib
import re
import shutil
import sys
import tarfile
import tempfile
import zipfile
from pathlib import Path

REPOSITORY = Path(__file__).resolve().parents[1]
SOURCE_URL = "https://github.com/dj-thank/jgrants-cli"


def sha256(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def install_note(platform_name: str, architecture: str, executable: str) -> str:
    if platform_name == "Windows":
        verify = "Get-FileHash .\\jgrants.exe -Algorithm SHA256"
        launch = ".\\jgrants.exe --version"
        verify_note = "表示されたハッシュを SHA256SUMS の jgrants.exe の行と照合してください。"
    else:
        verify = ("shasum -a 256 -c SHA256SUMS" if platform_name == "macOS"
                  else "sha256sum -c SHA256SUMS")
        launch = "./jgrants --version"
        verify_note = "SHA256SUMS は実行ファイル・LICENSE・この導入メモを検証します。"
    return f"""Jグランツ CLI — コミュニティ版

配布元: {SOURCE_URL}
対応するビルド: {platform_name} / {architecture}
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
Agent Skillはリポジトリの skills/jgrants にあります。SkillのコピーだけではCLIは導入されません。
変換環境とSkillの導入手順: {SOURCE_URL}#readme
"""


def package(binary: Path, output: Path, platform_name: str, architecture: str) -> tuple[Path, Path]:
    if platform_name not in {"Linux", "macOS", "Windows"}:
        raise ValueError("platform must be Linux, macOS, or Windows")
    if not re.fullmatch(r"[A-Za-z0-9_-]+", architecture):
        raise ValueError("architecture must contain only letters, numbers, underscores, or hyphens")
    if not binary.is_file():
        raise ValueError(f"CLI binary does not exist: {binary}")
    license_path = REPOSITORY / "LICENSE"
    if not license_path.is_file():
        raise ValueError("Repository LICENSE is missing")
    name = f"jgrants-{platform_name}-{architecture}"
    extension = ".zip" if platform_name == "Windows" else ".tar.gz"
    archive_path = output / (name + extension)
    checksum_path = output / (name + extension + ".sha256")
    for destination in (archive_path, checksum_path):
        if destination.exists() or destination.is_symlink():
            raise FileExistsError(f"Refusing to replace existing package file: {destination}")
    output.mkdir(parents=True, exist_ok=True)
    created: list[Path] = []
    try:
        with tempfile.TemporaryDirectory(prefix="jgrants-package-") as temporary:
            bundle = Path(temporary) / name
            bundle.mkdir()
            executable = "jgrants.exe" if platform_name == "Windows" else "jgrants"
            shutil.copyfile(binary, bundle / executable)
            if platform_name != "Windows":
                (bundle / executable).chmod(0o755)
            shutil.copyfile(license_path, bundle / "LICENSE")
            (bundle / "INSTALL.txt").write_text(
                install_note(platform_name, architecture, executable), encoding="utf-8", newline="\n",
            )
            checksums = "".join(
                f"{sha256(bundle / filename)}  {filename}\n"
                for filename in (executable, "LICENSE", "INSTALL.txt")
            )
            (bundle / "SHA256SUMS").write_text(checksums, encoding="utf-8", newline="\n")
            with archive_path.open("xb") as stream:
                created.append(archive_path)
                if platform_name == "Windows":
                    with zipfile.ZipFile(stream, "w", compression=zipfile.ZIP_DEFLATED) as archive:
                        for path in sorted(bundle.iterdir()):
                            archive.write(path, arcname=f"{name}/{path.name}")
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
    parser.add_argument("--platform", choices=["Linux", "macOS", "Windows"], required=True)
    parser.add_argument("--arch", required=True, help="Target CPU architecture, for example X64 or ARM64")
    parser.add_argument("--output", type=Path, default=Path("dist/artifacts"))
    args = parser.parse_args(argv)
    try:
        paths = package(args.binary, args.output, args.platform, args.arch)
    except (OSError, ValueError) as error:
        print(f"Cannot package CLI: {error}", file=sys.stderr)
        return 1
    for path in paths:
        print(path)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
