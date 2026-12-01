#!/usr/bin/env python3
"""
Check that the manifest version bump is correct based on the type of changes.

This script verifies that manifest versioning follows SemVer rules:
- MAJOR (x.0.0): Breaking changes (field removal, type change, adding a required field)
- MINOR (0.x.0): Non-breaking changes (new nullable field, new enum value)
- PATCH (0.0.x): Documentation and metadata changes

The script analyzes the git diff and the breaking changes report, compares the
current version with the version from the base branch and validates the version bump.

Exit codes:
    0 - Version bump is correct
    1 - Version bump is incorrect or missing
    1 - Cannot validate because an input or Git operation failed

Usage:
    python check_version_bump.py --breaking-changes-file report.json
    python check_version_bump.py --base-ref origin/main --head-ref HEAD

Examples:
    # Check based on the breaking changes report from the CI pipeline
    python check_version_bump.py --breaking-changes-file breaking_changes_report.json

    # Direct check between git refs
    python check_version_bump.py --base-ref origin/main
"""

import argparse
import re
import sys

from dpm.comparison import Version
from dpm.lib.common import get_file_at_ref
from dpm.lib.inputs import parse_manifest, run_checked, write_json
from dpm.selection import add_release_arguments, add_source_arguments
from dpm.validators.check_release import evaluate


def parse_semver(version: str) -> tuple[int, int, int]:
    """Parse semantic version string.

    Handles pre-release suffixes like ``1.2.3-beta.1`` by stripping
    anything after a hyphen in each numeric segment before converting
    to ``int``.

    Args:
        version: Version string in ``MAJOR.MINOR.PATCH`` format,
            optionally followed by a pre-release suffix.

    Returns:
        Tuple of (major, minor, patch).

    Raises:
        ValueError: If *version* does not contain three dot-separated
            numeric segments.
    """
    match = re.match(r"^(\d+)\.(\d+)\.(\d+)(?:$|[-+])", version)
    if not match:
        raise ValueError(f"Invalid version format: {version}")
    return int(match.group(1)), int(match.group(2)), int(match.group(3))


def get_version_at_ref(file_path: str, ref: str) -> str:
    """Get manifest version at specific git ref."""
    content = get_file_at_ref(file_path, ref)
    if content is None:
        return "0.0.0"  # Proven absent in a valid commit.
    manifest = parse_manifest(content, f"{ref}:{file_path}")
    return Version.parse(manifest.get("manifest_version"), f"{ref}:{file_path}").text


def check_version_bump(
    old_version: str,
    new_version: str,
    has_breaking: bool,
    has_non_breaking: bool,
) -> tuple[bool, str]:
    """
    Check if version bump is appropriate for the changes.
    
    Returns:
        Tuple of (is_valid, message)
    """
    try:
        old = parse_semver(old_version)
        new = parse_semver(new_version)
    except ValueError as e:
        return False, str(e)
    
    if new <= old:
        return False, f"Version must be bumped: {old_version} -> new version required"
    
    if has_breaking:
        # MAJOR must be bumped
        if new[0] <= old[0]:
            return False, f"Breaking changes require MAJOR version bump: {old_version} -> {old[0]+1}.0.0"
        # MAJOR bump must reset MINOR and PATCH to 0
        if new[1] != 0 or new[2] != 0:
            return False, (
                f"MAJOR version bump must reset MINOR and PATCH to 0: "
                f"{old_version} -> {new[0]}.0.0 (got {new_version})"
            )
        return True, f"MAJOR version bump correct: {old_version} -> {new_version}"
    
    if has_non_breaking:
        # MINOR must be bumped (unless MAJOR was bumped)
        if new[0] > old[0]:
            return True, f"MAJOR version bump (includes non-breaking): {old_version} -> {new_version}"
        if new[1] <= old[1]:
            return False, f"Non-breaking changes require MINOR version bump: {old_version} -> {old[0]}.{old[1]+1}.0"
        return True, f"MINOR version bump correct: {old_version} -> {new_version}"
    
    # Patch changes
    if new[0] > old[0] or new[1] > old[1]:
        return True, f"Version bump correct: {old_version} -> {new_version}"
    if new[2] <= old[2]:
        return False, f"Changes require at least PATCH version bump: {old_version} -> {old[0]}.{old[1]}.{old[2]+1}"
    return True, f"PATCH version bump correct: {old_version} -> {new_version}"


def main(argv=None):
    parser = argparse.ArgumentParser(description="Check snapshot-based version and semantic requirements")
    parser.add_argument("--breaking-changes-file", help="Optional bound report; actual snapshots are always rechecked")
    parser.add_argument("--output", help="Output JSON report")
    add_source_arguments(parser, compare=True)
    add_release_arguments(parser)
    args = parser.parse_args(argv)
    run_checked(lambda: _run(args, parser), args.output)


def _run(args, parser):
    report = evaluate(args)
    if args.output:
        write_json(args.output, report)
    print(f"VERSION CHECK: {report['status']} ({report['operation']})")
    for item in report["contracts"]:
        print(f"{item['manifest']}@{item['major']}: {item['status']} — {item.get('version_message', item.get('lifecycle', 'unverified'))}")
        for finding in item["findings"]:
            print(f"  {finding['code']}: {finding['message']}")
    print("Version check alone does not authorize a release; use check-release for all local gates.")
    sys.exit(0 if report["status"] == "passed" else 1)


if __name__ == "__main__":
    main()
