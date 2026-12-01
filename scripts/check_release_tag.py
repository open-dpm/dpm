"""Check a stable image tag against the version in the checked-out project."""

import re
import sys
import tomllib
from pathlib import Path


def main(tag: str) -> None:
    project_file = Path(__file__).resolve().parents[1] / "pyproject.toml"
    with project_file.open("rb") as stream:
        expected = "v" + tomllib.load(stream)["project"]["version"]
    component = r"(?:0|[1-9][0-9]*)"
    if tag != expected or not re.fullmatch(rf"v{component}\.{component}\.{component}", tag):
        raise SystemExit(f"Expected stable project release {expected}, got {tag!r}")


if __name__ == "__main__":
    main(sys.argv[1])
