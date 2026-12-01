"""Shared utilities for manifest CI scripts.

Provides common functions for git operations and semantic versioning
used across suggest_version.py and detect_breaking_changes.py.
"""

import re
import subprocess
from pathlib import Path

from dpm.lib.inputs import InputError

__all__ = [
    "get_file_at_ref",
    "parse_version",
    "bump_version",
]


def get_file_at_ref(file_path: str, ref: str) -> str | None:
    """Compatibility helper: an exact blob from the shared immutable source."""
    from dpm.sources import GitSource

    source = GitSource(Path.cwd(), ref)
    path = source.path(file_path)
    kind = source.kind(path)
    if kind == "missing":
        return None
    if kind != "file":
        raise InputError(source.label(path), "git", f"expected a file; found {kind}")
    return source.text(path)


def git_output(arguments: list[str], source: str) -> str:
    try:
        return subprocess.run(["git", *arguments], capture_output=True, text=True, check=True).stdout
    except subprocess.CalledProcessError as error:
        raise InputError(source, "git", (error.stderr or str(error)).strip()) from error
    except (OSError, UnicodeError, ValueError) as error:
        raise InputError(source, "git", str(error)) from error


def resolve_ref(ref: str) -> str:
    return git_output(["rev-parse", "--verify", "--end-of-options", f"{ref}^{{commit}}"], ref).strip()


def changed_files(base_ref: str, head_ref: str) -> list[str]:
    """All changed repository paths, without an implicit examples/ restriction."""
    from dpm.sources import GitSource

    return GitSource(Path.cwd(), base_ref).changed_paths(GitSource(Path.cwd(), head_ref))


def parse_version(version: str) -> tuple[int, int, int]:
    """Parse a semantic version string into a (major, minor, patch) tuple.

    Args:
        version: Version string in ``MAJOR.MINOR.PATCH`` format.

    Returns:
        Tuple of (major, minor, patch). Defaults to (0, 0, 0) on parse failure.
    """
    match = re.match(r"^(\d+)\.(\d+)\.(\d+)", version)
    if match:
        return int(match.group(1)), int(match.group(2)), int(match.group(3))
    return 0, 0, 0


def bump_version(version: str, bump_type: str) -> str:
    """Bump a semantic version according to the specified bump type.

    Args:
        version: Current version string in ``MAJOR.MINOR.PATCH`` format.
        bump_type: One of ``"major"``, ``"minor"``, ``"patch"``.
            Any other value returns the version unchanged.

    Returns:
        The bumped version string.
    """
    major, minor, patch = parse_version(version)

    if bump_type == "major":
        return f"{major + 1}.0.0"
    elif bump_type == "minor":
        return f"{major}.{minor + 1}.0"
    elif bump_type == "patch":
        return f"{major}.{minor}.{patch + 1}"
    return version
