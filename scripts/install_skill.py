#!/usr/bin/env python3
"""Copy this repository's portable skill to an explicitly selected agent directory."""

from __future__ import annotations

import argparse
import shutil
import sys
from pathlib import Path


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="JグランツSkillをCodex/Claude Code向けに配置")
    parser.add_argument("--agent", choices=["codex", "claude"], required=True)
    parser.add_argument("--scope", choices=["user", "project"], default="project")
    parser.add_argument("--project-dir", type=Path, default=Path.cwd(),
                        help="project scopeで配置する作業ディレクトリ")
    args = parser.parse_args(argv)
    root = Path(__file__).resolve().parents[1]
    source = root / "skills" / "jgrants"
    base = Path.home() if args.scope == "user" else args.project_dir.absolute()
    agent_dir = ".agents" if args.agent == "codex" else ".claude"
    destination = base / agent_dir / "skills" / "jgrants"
    if not (source / "SKILL.md").is_file():
        parser.error("配布元のSKILL.mdが見つかりません。リポジトリ全体を取得してください。")
    if destination.is_symlink():
        if destination.resolve() == source:
            print(f"既にこのリポジトリのSkillを参照しています: {destination}")
            return 0
        parser.error(f"配置先は別のシンボリックリンクです。変更していません: {destination}")
    if destination.exists():
        parser.error(f"配置先が既に存在します。上書きしていません: {destination}")
    try:
        shutil.copytree(source, destination)
    except OSError as error:
        print(f"Skillを配置できませんでした: {error}", file=sys.stderr)
        return 1
    print(f"Skillを配置しました: {destination}")
    print("CLI本体は別途インストールし、対象環境で jgrants --version を確認してください。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
