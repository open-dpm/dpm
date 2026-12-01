"""Check local release policy against two immutable Git snapshots."""

import argparse
import sys

from dpm.lib.inputs import read_changes_report, run_checked, write_json
from dpm.release import ReleaseDecision
from dpm.selection import (
    add_release_arguments,
    add_source_arguments,
    comparison_from_args,
    reject_removed_release_catalog,
)


def evaluate(args, *, full=False):
    reject_removed_release_catalog(args)
    upstream = (
        read_changes_report(args.breaking_changes_file) if args.breaking_changes_file else None
    )
    comparison = comparison_from_args(args, upstream)
    if upstream is not None:
        comparison.match_changes(upstream)
    if getattr(args, "manifest", None):
        args.manifest = comparison.head_source.path(args.manifest).as_posix()
    return ReleaseDecision(
        comparison,
        release_catalog=args.release_catalog,
        published_repo=args.published_repo,
        consumer_registry=args.consumer_registry,
        full=full,
    ).evaluate()


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", help="Output JSON report")
    parser.add_argument(
        "--breaking-changes-file",
        help="Optional bound upstream report; snapshots are always rechecked",
    )
    add_source_arguments(parser, compare=True)
    add_release_arguments(parser)
    args = parser.parse_args(argv)
    run_checked(lambda: _run(args), args.output)


def _run(args):
    report = evaluate(args, full=True)
    if args.output:
        write_json(args.output, report)
    print(f"Release policy: {report['status']} ({report['operation']})")
    print(
        "Local declarations and snapshots checked; publication and runtime data are outside this check."
    )
    for item in report["contracts"]:
        print(f"{item['branch_id']['product']}@{item['branch_id']['major']}: {item['status']}")
    sys.exit(0 if report["status"] == "passed" else 1)


if __name__ == "__main__":
    main()
