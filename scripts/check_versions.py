#!/usr/bin/env python3
"""Check the coordinated release and the Rust/Python maintenance boundary."""

from __future__ import annotations

import argparse
import ast
import re
import sys
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def check(root: Path) -> str:
    cargo = tomllib.loads((root / "crates/jgrants-cli/Cargo.toml").read_text(encoding="utf-8"))
    project = tomllib.loads((root / "pyproject.toml").read_text(encoding="utf-8"))["project"]
    lock = tomllib.loads((root / "Cargo.lock").read_text(encoding="utf-8"))
    version = cargo["package"]["version"]
    if not re.fullmatch(r"\d+\.\d+\.\d+", version):
        raise ValueError("Release version must be a stable major.minor.patch value")
    versions = {"Rust manifest": version, "Python manifest": project["version"]}
    for node in ast.parse((root / "jgrants_mcp_server/__init__.py").read_text(encoding="utf-8")).body:
        if isinstance(node, ast.Assign) and any(
            isinstance(target, ast.Name) and target.id == "__version__" for target in node.targets
        ):
            versions["Python package"] = ast.literal_eval(node.value)
    package_versions = [
        item["version"] for item in lock["package"] if item["name"] == "jgrants-cli"
    ]
    if len(package_versions) != 1:
        raise ValueError("Cargo.lock must contain exactly one jgrants-cli package")
    versions["Cargo lock"] = package_versions[0]
    uv_lock_path = root / "uv.lock"
    if uv_lock_path.is_file():
        uv_lock = tomllib.loads(uv_lock_path.read_text(encoding="utf-8"))
        support = [
            item for item in uv_lock["package"]
            if item["name"] == "jgrants-cli" and item.get("source", {}).get("editable") == "."
        ]
        if len(support) != 1 or support[0].get("dependencies"):
            raise ValueError("uv.lock must contain the dependency-free Python support package")
        versions["Python lock"] = support[0]["version"]
    if "Python package" not in versions or any(value != version for value in versions.values()):
        raise ValueError(f"Release versions differ: {versions}")
    if "jgrants" in project.get("scripts", {}):
        raise ValueError("Only Rust may install the jgrants command; Python uses jgrants-support")
    if project.get("dependencies"):
        raise ValueError("Python support must not require an API transport or other base dependencies")
    for name in ("client.py", "service.py"):
        if (root / "jgrants_mcp_server" / name).exists():
            raise ValueError(f"Duplicate Python API implementation remains: {name}")
    return version


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--print-version", action="store_true")
    args = parser.parse_args(argv)
    try:
        version = check(ROOT)
    except (OSError, ValueError, KeyError, TypeError) as error:
        print(f"Release boundary check failed: {error}", file=sys.stderr)
        return 1
    print(version if args.print_version else f"Rust CLI and Python support: {version}; boundary OK")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
