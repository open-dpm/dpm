#!/usr/bin/env python3
"""DPM CLI — Data Product Manifest toolkit."""

from __future__ import annotations

import argparse
import importlib

from dpm import publish
from dpm.lib.inputs import InputError, run_checked
from dpm.selection import add_release_arguments, add_source_arguments


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="dpm",
        description="Data Product Manifest (DPM) validation and governance toolkit",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_validate = sub.add_parser("validate", help="Validate manifest.yaml structure")
    p_validate.add_argument("path", nargs="?", help="Path to manifest.yaml")
    p_validate.add_argument("--all", action="store_true", help="Validate all manifests under the selected roots")
    p_validate.add_argument("--base-path", default=".", help="Explicit catalogue root (default: .)")
    p_validate.add_argument("--json-output", metavar="FILE", help="Write JSON report to FILE")

    p_gov = sub.add_parser("governance", help="Validate governance requirements")
    p_gov.add_argument("path", nargs="?", help="Path to manifest.yaml")
    p_gov.add_argument("--all", action="store_true")
    p_gov.add_argument("--base-path", default=".")

    p_break = sub.add_parser("breaking-changes", help="Detect breaking schema changes")
    p_break.add_argument("--base-ref", default="origin/main")
    p_break.add_argument("--head-ref", default="HEAD")
    p_break.add_argument("--output", help="Output JSON report path")

    p_version = sub.add_parser("suggest-version", help="Suggest semver bump")
    p_version.add_argument("--breaking-changes-file", help="Optional bound upstream report")
    p_version.add_argument("--output", help="Output JSON path")

    p_check = sub.add_parser("check-version", help="Check version and declared meaning between Git commits")
    p_release = sub.add_parser("check-release", help="Check all local release requirements")
    p_consumers = sub.add_parser("analyze-impact", help="Show exact registered consumer dependencies")
    for command_parser in [p_check, p_release, p_consumers]:
        command_parser.add_argument("--breaking-changes-file", help="Optional bound report; snapshots are always rechecked")
        command_parser.add_argument("--output", help="Output JSON path")
    p_consumers.add_argument("--manifest", help="Select a changed manifest")
    p_consumers.add_argument("--local", action="store_true", help="Standalone descriptive lineage preview")

    p_conf = sub.add_parser(
        "validate-conformance", help="Validate product conformance to canonical entities"
    )
    p_conf.add_argument("path", nargs="?", help="Path to a product manifest.yaml")
    p_conf.add_argument("--all", action="store_true", help="Validate all manifests")
    p_conf.add_argument("--base-path", default=".", help="Base path for product manifests")
    p_conf.add_argument(
        "--registry-path", required=True, help="Path to the canonical registry"
    )
    p_conf.add_argument("--output", help="Output JSON report path")

    p_impact = sub.add_parser(
        "conformance-impact", help="List products conforming to a canonical entity version"
    )
    p_impact.add_argument("--entity", required=True, help="Canonical entity name")
    p_impact.add_argument("--version", required=True, help="Major version (e.g. 1)")
    p_impact.add_argument("--base-path", default=".", help="Base path to scan")
    p_impact.add_argument("--output", help="Output JSON report path")

    p_graph = sub.add_parser(
        "graph", help="Render the conformance graph (products <-> canonical entities)"
    )
    p_graph.add_argument("--base-path", default=".", help="Base path to scan for manifests")
    p_graph.add_argument("--registry-path", help="Path to the canonical registry (optional)")
    p_graph.add_argument("--format", choices=["mermaid", "json"], default="mermaid")
    p_graph.add_argument("--output", help="Write output to a file instead of stdout")

    p_gov.add_argument("--output", help="Output JSON report")
    p_version.add_argument("--manifest", help="Select a manifest in the comparison")
    p_version.add_argument("--local", action="store_true", help="Standalone local manifest and unbound report")
    for command_parser in [p_validate, p_gov, p_graph]:
        add_source_arguments(command_parser)
    for command_parser in [p_break, p_version, p_conf, p_impact]:
        add_source_arguments(command_parser, compare=True)
    for command_parser in [p_check, p_release, p_consumers]:
        add_source_arguments(command_parser, compare=True)
    for command_parser in [p_check, p_release, p_consumers, p_version]:
        add_release_arguments(command_parser)

    p_publish = sub.add_parser("publish", help="Publish accepted contracts as immutable release tags")
    publish.add_arguments(p_publish)

    return parser


def main(argv: list[str] | None = None) -> None:
    parser = _build_parser()
    args = parser.parse_args(argv)
    run_checked(lambda: _run(args, parser), getattr(args, "output", None) or getattr(args, "json_output", None))


def _run(args: argparse.Namespace, parser: argparse.ArgumentParser) -> None:
    if args.command == "publish":
        publish._run(args)
        return
    modules = {
        "validate": "dpm.validators.validate_manifest",
        "governance": "dpm.validators.validate_governance",
        "breaking-changes": "dpm.validators.detect_breaking_changes",
        "suggest-version": "dpm.validators.suggest_version",
        "check-version": "dpm.validators.check_version_bump",
        "check-release": "dpm.validators.check_release",
        "analyze-impact": "dpm.validators.analyze_impact",
        "validate-conformance": "dpm.validators.validate_conformance",
        "conformance-impact": "dpm.validators.conformance_impact",
        "graph": "dpm.graph",
    }
    forwarded: list[str] = []
    for name in ["repo_path", "base_path", "registry_path", "ref", "base_ref", "head_ref", "output", "json_output", "published_repo", "release_catalog", "consumer_registry"]:
        value = getattr(args, name, None)
        if value is not None:
            forwarded.extend(["--" + name.replace("_", "-"), str(value)])
    if args.command in ("validate", "governance", "validate-conformance"):
        if args.all:
            forwarded.append("--all")
        elif args.path:
            forwarded.append(args.path)
        else:
            if not (getattr(args, "output", None) or getattr(args, "json_output", None)):
                parser.error(f"{args.command} requires path or --all")
            raise InputError(args.command, "selection", "provide a manifest path or --all")
    elif args.command in ("suggest-version", "check-version", "check-release", "analyze-impact"):
        if args.breaking_changes_file:
            forwarded += ["--breaking-changes-file", args.breaking_changes_file]
        if getattr(args, "manifest", None):
            forwarded += ["--manifest", args.manifest]
        if getattr(args, "local", False):
            forwarded.append("--local")
    elif args.command == "conformance-impact":
        forwarded += ["--entity", args.entity, "--version", args.version]
    elif args.command == "graph":
        forwarded += ["--format", args.format]
    importlib.import_module(modules[args.command]).main(forwarded)


if __name__ == "__main__":
    main()
