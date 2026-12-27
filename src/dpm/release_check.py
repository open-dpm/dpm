"""``dpm release-check``: may this change be released, and who is affected.

Compares two commits with the published history. The history comes from the
remote on every run: an unavailable or not yet started history is refused and
never read as "nothing was released before".
"""

from __future__ import annotations

import argparse
import sys
from typing import Any

from dpm import selection, settings
from dpm.comparison import ChangeSet
from dpm.lib.inputs import InputError, write_json
from dpm.publish import published_history
from dpm.release import ReleaseDecision
from dpm.release_history import ReleaseHistory
from dpm.settings import SETTINGS_PATH, Settings
from dpm.sources import GitSource


def add_arguments(parser: argparse.ArgumentParser) -> None:
    selection.add_arguments(parser, snapshot=False)
    parser.add_argument("--consumers", help="Consumer registry file (default: from dpm.yaml)")
    parser.add_argument("--base-ref", default="origin/main", help="Accepted commit (default: origin/main)")
    parser.add_argument("--head-ref", default="HEAD", help="Proposed commit (default: HEAD)")
    parser.add_argument("--remote", default="origin", help="Remote with the published release history")
    parser.add_argument("--target", default="main", help="Protected branch with accepted contracts")
    parser.add_argument("--published-repo", help="Local full clone with release tags, instead of --remote")
    parser.add_argument("--output", help="Output JSON report")


def _layout(base: GitSource, head: GitSource, args: argparse.Namespace) -> Settings:
    """A merge request cannot move contracts out of the checked directories."""
    before, after = settings.load(base), settings.load(head)
    first = (base.kind(SETTINGS_PATH) == "missing" and base.kind(before.contracts) == "missing"
             and base.kind(before.consumers) == "missing")
    old, new = selection.override(after if first else before, args), selection.override(after, args)
    if old != new:
        raise InputError(head.label(SETTINGS_PATH), "layout_changed",
                         "the change moves the checked directories; select them with --contracts, --models and --consumers")
    return new


def evaluate(args: argparse.Namespace) -> dict[str, Any]:
    layout = _layout(GitSource(args.repo_path, args.base_ref), GitSource(args.repo_path, args.head_ref), args)
    comparison = ChangeSet(args.repo_path, args.base_ref, args.head_ref, layout.contracts, layout.models)

    def decide(history: ReleaseHistory) -> dict[str, Any]:
        return ReleaseDecision(comparison, history, layout.consumers).evaluate()

    if args.published_repo:
        return decide(ReleaseHistory(args.published_repo))
    with published_history(args.repo_path, args.remote, target=args.target) as history:
        return decide(history)


def _consumers(pins: list[dict[str, Any]]) -> str:
    return ", ".join(f"{pin['id']} ({pin['version']})" for pin in pins) or "none registered"


def _print(report: dict[str, Any]) -> None:
    print(f"Release check: {report['status']} ({report['operation']})")
    for item in report["contracts"]:
        versions = " -> ".join(value for value in (item["old_version"], item["new_version"]) if value)
        print(f"{item['manifest']} {versions}: {item['status']}, required change: {item['minimum_bump']}")
        if item["status"] != "passed" and item["suggested_version"]:
            print(f"  suggested version: {item['suggested_version']}")
        for finding in item["findings"]:
            print(f"  [{finding['check']}/{finding['code']}] {finding['message']}")
        if "consumers" in item:
            print(f"  consumers of this major: {_consumers(item['consumers']['branch_registered'])}")
    for item in report["affected_conformers"]:
        print(f"{item['manifest']}@{item['major']} follows changed {', '.join(item['entities'])}: "
              f"{_consumers(item['consumers']['branch_registered'])}")
    for item in report["checks"]:
        name = item.get("consumer") or f"{item['branch_id']['product']}@{item['branch_id']['major']}"
        for finding in item["findings"]:
            print(f"{name}: [{finding['check']}/{finding['code']}] {finding['message']}")
    for finding in report["findings"]:
        print(f"[{finding['check']}/{finding['code']}] {finding['message']}")


def run(args: argparse.Namespace) -> None:
    report = evaluate(args)
    if args.output:
        write_json(args.output, report)
    _print(report)
    sys.exit(0 if report["status"] == "passed" else 1)
