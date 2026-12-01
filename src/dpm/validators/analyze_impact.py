#!/usr/bin/env python3
"""
Analyze impact of manifest changes on downstream consumers.

This script identifies which consumers might be affected by manifest changes
and generates an impact report.

Usage:
    python analyze_impact.py --output impact_report.json
    python analyze_impact.py --local --manifest examples/sales/orders/manifest.yaml
"""

import argparse
import json
import sys
from pathlib import Path

from pydantic import BaseModel

from dpm.comparison import ChangeSet
from dpm.lib.inputs import InputError, read_changes_report, run_checked
from dpm.selection import (
    add_release_arguments,
    add_source_arguments,
    loader_from_args,
    reject_removed_release_catalog,
)
from dpm.sources import LocalSource
from dpm.validators.check_release import evaluate


class Consumer(BaseModel):
    """Represents a downstream consumer."""

    name: str
    team: str | None = None
    contact: str | None = None
    criticality: str | None = None
    usage: str | None = None


class ImpactAssessment(BaseModel):
    """Impact assessment for a single manifest change."""

    manifest: str
    manifest_version: str
    change_type: str  # breaking, non_breaking, patch
    affected_consumers: list[Consumer]
    risk_level: str  # critical, high, medium, low
    notification_required: bool

    branch_id: dict | None = None

    model_config = {
        "use_enum_values": True,
    }


def get_changed_manifests(
    base_ref: str = "origin/main",
    head_ref: str = "HEAD",
    *,
    base_path: str = ".",
    repo_path: str = ".",
    registry_path: str | None = None,
) -> list[str]:
    """Compatibility discovery adapter over the common change set."""
    comparison = ChangeSet(repo_path, base_ref, head_ref, base_path, registry_path)
    paths = set()
    for entry in comparison.changed:
        contract = entry.new or entry.old
        assert contract is not None
        paths.add(str(contract.path.parent))
    return sorted(paths)


def load_manifest(manifest_path: str) -> dict | None:
    """Load manifest YAML file."""
    path = Path(manifest_path)

    if path.is_dir():
        manifest_file = path / "manifest.yaml"
    else:
        manifest_file = path

    return LocalSource().manifest(manifest_file)


def get_consumers(manifest: dict) -> list[Consumer]:
    """Extract consumers from manifest lineage."""
    consumers = []

    # Check lineage.downstream
    lineage = manifest.get("lineage", {})
    downstream = lineage.get("downstream", [])

    for consumer in downstream:
        if isinstance(consumer, dict):
            consumers.append(
                Consumer(
                    name=consumer.get("system") or consumer.get("name") or "unknown",
                    team=consumer.get("team"),
                    contact=consumer.get("contact"),
                    criticality=consumer.get("criticality"),
                    usage=consumer.get("usage"),
                )
            )
        elif isinstance(consumer, str):
            consumers.append(Consumer(name=consumer))

    return consumers


def assess_risk(consumers: list[Consumer], change_type: str) -> str:
    """Assess risk level based on consumers and change type."""
    if change_type == "breaking":
        # Check for critical consumers
        for consumer in consumers:
            if consumer.criticality == "critical":
                return "critical"
        return "high"

    elif change_type == "non_breaking":
        for consumer in consumers:
            if consumer.criticality == "critical":
                return "medium"
        return "low"

    else:  # patch
        return "low"


def analyze_manifest_impact(
    manifest_path: str,
    change_type: str = "unknown",
    *,
    manifest: dict | None = None,
) -> ImpactAssessment | None:
    """Analyze impact for a single manifest."""
    if manifest is None:
        manifest = load_manifest(manifest_path)
    if not manifest:
        return None

    metadata = manifest.get("metadata", {})
    manifest_name = f"{metadata.get('namespace', 'unknown')}/{metadata.get('name', 'unknown')}"
    manifest_version = manifest.get("manifest_version", "unknown")

    consumers = get_consumers(manifest)
    risk_level = assess_risk(consumers, change_type)

    return ImpactAssessment(
        manifest=manifest_name,
        manifest_version=manifest_version,
        change_type=change_type,
        affected_consumers=consumers,
        risk_level=risk_level,
        notification_required=change_type == "breaking" or risk_level in ["critical", "high"],
    )


def load_breaking_changes_report(report_path: str) -> dict:
    """Read a completed upstream report; absence is not an empty comparison."""
    return read_changes_report(report_path)


def main(argv=None):
    parser = argparse.ArgumentParser(description="Analyze impact of manifest changes")
    parser.add_argument("--output", help="Output file for JSON report")
    parser.add_argument("--manifest", help="Path to specific manifest to analyze")
    parser.add_argument(
        "--breaking-changes-file",
        default=None,
        help="Path to breaking changes report",
    )
    parser.add_argument("--base-ref", default="origin/main", help="Base git ref")
    parser.add_argument("--head-ref", default="HEAD", help="Head git ref")

    parser.add_argument(
        "--local", action="store_true", help="Explicit local manifest and unbound report"
    )
    add_source_arguments(parser, compare=True)
    add_release_arguments(parser)
    args = parser.parse_args(argv)
    run_checked(lambda: _run(args, parser), args.output)


def _run(args, parser):
    reject_removed_release_catalog(args)

    assessments = []

    # Load breaking changes report to get change types
    if not args.local:
        _run_git(args)
        return
    breaking_report = load_breaking_changes_report(
        args.breaking_changes_file or "breaking_changes_report.json"
    )
    comparison = None
    if args.local:
        if (
            not args.manifest
            or any((args.base_ref, args.head_ref, args.ref))
            or "comparison" in breaking_report
        ):
            raise InputError(
                "--local",
                "selection",
                "local mode needs one manifest and an unbound report, without Git refs",
            )
        manifest = loader_from_args(args).load_manifest(Path(args.manifest))
        name = manifest.get("metadata", {}).get("name", "")
        full_name = f"{manifest.get('metadata', {}).get('namespace', '')}/{name}"
        relevant = [c for c in breaking_report["changes"] if c["manifest"] in (name, full_name)]
        change_type = (
            "breaking"
            if any(c["change_type"] == "breaking" for c in relevant)
            else "non_breaking"
            if any(c["change_type"] == "non_breaking" for c in relevant)
            else "patch"
        )
        assessment = analyze_manifest_impact(args.manifest, change_type, manifest=manifest)
        if assessment:
            assessments.append(assessment)
    else:
        _run_git(args)
        return

    # Build report
    report = {
        "status": "failed" if any(a.risk_level == "critical" for a in assessments) else "passed",
        "total_manifests_analyzed": len(assessments),
        "manifests_requiring_notification": sum(1 for a in assessments if a.notification_required),
        "risk_summary": {
            "critical": sum(1 for a in assessments if a.risk_level == "critical"),
            "high": sum(1 for a in assessments if a.risk_level == "high"),
            "medium": sum(1 for a in assessments if a.risk_level == "medium"),
            "low": sum(1 for a in assessments if a.risk_level == "low"),
        },
        "assessments": [a.model_dump() for a in assessments],
    }

    report["mode"] = "git" if comparison else "local"
    # Output
    if args.output:
        with open(args.output, "w", encoding="utf-8") as f:
            json.dump(report, f, indent=2)
        print(f"Report written to {args.output}")

    # Print summary
    print(f"\n{'=' * 50}")
    print("IMPACT ANALYSIS REPORT")
    print(f"{'=' * 50}")
    print(f"\nManifests analyzed: {report['total_manifests_analyzed']}")
    print(f"Requiring notification: {report['manifests_requiring_notification']}")
    print("\nRisk summary:")
    for level, count in report["risk_summary"].items():
        emoji = {"critical": "🔴", "high": "🟠", "medium": "🟡", "low": "🟢"}.get(level, "⚪")
        print(f"  {emoji} {level.upper()}: {count}")

    for assessment in assessments:
        print(f"\n📋 {assessment.manifest} v{assessment.manifest_version}")
        print(f"   Change: {assessment.change_type}")
        print(f"   Risk: {assessment.risk_level}")
        print(f"   Consumers: {len(assessment.affected_consumers)}")
        if assessment.notification_required:
            print("   ⚠️  Notification required!")

    # Exit with error if critical risk
    if report["risk_summary"]["critical"] > 0:
        sys.exit(1)

    sys.exit(0)


def _run_git(args):
    report = evaluate(args)
    assessments = []
    entries = report["contracts"]
    conformers = report["affected_conformers"]
    if args.manifest:
        entries = [
            entry for entry in entries if args.manifest in (entry["old_path"], entry["new_path"])
        ]
        if len(entries) != 1:
            raise InputError(args.manifest, "selection", "select exactly one changed manifest")
        selected = entries[0]
        if selected["kind"] == "data_product":
            conformers = [item for item in conformers if item["branch_id"] == selected["branch_id"]]
        else:
            entity = f"{selected['manifest'].split('/')[-1]}@{selected['major']}"
            conformers = [
                {**item, "entities": [entity], "canonical_changes": [change], "minimum_bump": change["minimum_bump"]}
                for item in conformers
                for change in item["canonical_changes"] if change["entity"] == entity
            ]
    unknown = False
    for item in entries:
        if item["kind"] != "data_product":
            continue
        consumers = item["consumers"]
        unclassified_sla = item.get("sla", {}).get("status") == "cannot_validate"
        unknown = unknown or not consumers["context_sufficient"]
        assessments.append(
            {
                "manifest": item["manifest"],
                "branch_id": item["branch_id"],
                "manifest_version": item["new_version"] or item["old_version"],
                "change_type": "unclassified" if unclassified_sla else {
                    "major": "breaking",
                    "minor": "non_breaking",
                    "patch": "patch",
                    "none": "none",
                }[item["minimum_bump"]],
                "minimum_bump": None if unclassified_sla else item["minimum_bump"],
                "sla": item.get("sla"),
                "risk_level": "unknown" if unclassified_sla else consumers["risk"],
                "affected_consumers": consumers["branch_registered"],
                "base_consumers": consumers["branch_base"],
                "registration_state": "no_registered"
                if consumers["branch_state"] == "not_registered"
                else consumers["branch_state"],
                "unregistered_consumers": "unknown",
                "notification_required": bool(
                    consumers["branch_registered"] or consumers["branch_base"]
                ),
            }
        )
    for affected in conformers:
        consumers = affected["consumers"]
        unknown = unknown or not consumers["context_sufficient"]
        canonical = {
            "canonical_entities": affected["entities"],
            "canonical_minimum_bump": affected["minimum_bump"],
            "canonical_changes": affected["canonical_changes"],
        }
        existing = next(
            (a for a in assessments if a["branch_id"] == affected["branch_id"]), None
        )
        if existing is not None:
            existing.update(canonical)
            risks = (existing["risk_level"], consumers["risk"])
            existing["risk_level"] = (
                "high" if "high" in risks else "unknown" if "unknown" in risks else "normal"
            )
            continue
        assessments.append(
            {
                "manifest": affected["manifest"],
                "branch_id": affected["branch_id"],
                "manifest_version": affected["manifest_version"],
                "change_type": "canonical_dependency_changed",
                "minimum_bump": affected["minimum_bump"],
                **canonical,
                "risk_level": consumers["risk"],
                "affected_consumers": consumers["branch_registered"],
                "base_consumers": consumers["branch_base"],
                "registration_state": "no_registered"
                if consumers["branch_state"] == "not_registered"
                else consumers["branch_state"],
                "unregistered_consumers": "unknown",
                "notification_required": bool(
                    consumers["branch_registered"] or consumers["branch_base"]
                ),
            }
        )
    if unknown and report["status"] == "passed":
        report["status"] = "cannot_validate"
        report["findings"].append(
            {
                "check": "consumers",
                "status": "cannot_validate",
                "code": "consumers_unknown",
                "message": "registered consumers are unavailable; runtime consumers are unknown",
            }
        )
    report.update(
        mode="git",
        scope="registered_dependencies_only",
        assessments=assessments,
        total_manifests_analyzed=len(assessments),
        manifests_requiring_notification=sum(a["notification_required"] for a in assessments),
        risk_summary={
            level: sum(a["risk_level"] == level for a in assessments)
            for level in ["high", "normal", "unknown"]
        },
    )
    if args.output:
        from dpm.lib.inputs import write_json

        write_json(args.output, report)
    print(f"IMPACT: {report['status']}; exact registered pins, runtime consumers unknown")
    for item in assessments:
        print(
            f"{item['manifest']}: {item['risk_level']}, registered pins: {len(item['affected_consumers'])}"
        )
    sys.exit(0 if report["status"] == "passed" else 1)


if __name__ == "__main__":
    main()
