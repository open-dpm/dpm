#!/usr/bin/env python3
"""
Suggest version bumps based on detected changes.

This script analyzes manifest changes and suggests appropriate version bumps
following semantic versioning (SemVer) rules.

Versioning rules:
- MAJOR: Breaking changes (field removal, type change, required field added)
- MINOR: Non-breaking additions (new optional field, new enum value)
- PATCH: Documentation, description, metadata changes

Usage:
    python suggest_version.py --breaking-changes-file breaking_changes_report.json
    python suggest_version.py --local --manifest examples/sales/orders/manifest.yaml
"""

import argparse
import json
import sys
from pathlib import Path

from pydantic import BaseModel

from dpm.comparison import ChangeSet, Version
from dpm.lib.common import bump_version, get_file_at_ref, parse_version
from dpm.lib.inputs import InputError, parse_manifest, read_changes_report, run_checked
from dpm.selection import (
    add_release_arguments,
    add_source_arguments,
    loader_from_args,
    reject_removed_release_catalog,
)
from dpm.sources import LocalSource
from dpm.validators.check_release import evaluate


class VersionSuggestion(BaseModel):
    """Version suggestion for a manifest."""
    manifest: str
    current_version: str
    suggested_version: str
    bump_type: str  # major, minor, patch, none
    reasons: list[str]
    
    branch_id: dict | None = None

    model_config = {
        "use_enum_values": True,
    }


def get_changed_manifests(base_ref: str = "origin/main", head_ref: str = "HEAD", *, base_path: str = ".", repo_path: str = ".", registry_path: str | None = None) -> list[str]:
    """Compatibility discovery adapter over the common change set."""
    comparison = ChangeSet(repo_path, base_ref, head_ref, base_path, registry_path)
    paths = set()
    for entry in comparison.changed:
        contract = entry.new or entry.old
        assert contract is not None
        paths.add(str(contract.path))
    return sorted(paths)


def load_breaking_changes(report_path: str) -> dict:
    return read_changes_report(report_path)


def determine_bump_type(changes: list[dict]) -> tuple[str, list[str]]:
    """Determine bump type based on changes."""
    reasons = []
    
    has_breaking = False
    has_minor = False
    has_patch = False
    
    for change in changes:
        change_type = change.get("change_type", "")
        description = change.get("description", "")
        
        if change_type == "breaking":
            has_breaking = True
            reasons.append(f"BREAKING: {description}")
        elif change_type == "non_breaking":
            has_minor = True
            reasons.append(f"MINOR: {description}")
        elif change_type == "patch":
            has_patch = True
            reasons.append(f"PATCH: {description}")
    
    if has_breaking:
        return "major", reasons
    elif has_minor:
        return "minor", reasons
    elif has_patch:
        return "patch", reasons
    else:
        return "none", ["No changes detected"]


def suggest_for_manifest(
    manifest_path: str,
    changes: list[dict],
    base_ref: str,
    *, current_manifest: dict | None = None, previous_manifest: dict | None = None,
    snapshot: bool = False,
) -> VersionSuggestion | None:
    """Generate version suggestion for a manifest."""
    path = Path(manifest_path)
    
    if current_manifest is None:
        current_manifest = LocalSource().manifest(path)
    
    current_version = Version.parse(current_manifest.get("manifest_version"), str(path)).text
    metadata = current_manifest.get("metadata", {})
    manifest_name = f"{metadata.get('namespace', 'unknown')}/{metadata.get('name', 'unknown')}"
    
    # Filter changes for this manifest
    manifest_changes = [
        c for c in changes
        if c.get("manifest", "") in (metadata.get("name", ""), manifest_name)
    ]
    
    # If no specific changes found, check if version already bumped
    if not manifest_changes:
        # Check old version
        old_manifest = previous_manifest
        if not snapshot:
            old_content = get_file_at_ref(manifest_path, base_ref)
            old_manifest = parse_manifest(old_content, f"{base_ref}:{manifest_path}") if old_content is not None else None
        if old_manifest is not None:
            old_version = Version.parse(old_manifest.get("manifest_version"), str(path)).text
            
            if old_version != current_version:
                return VersionSuggestion(
                    manifest=manifest_name,
                    current_version=current_version,
                    suggested_version=current_version,
                    bump_type="none",
                    reasons=[f"Version already bumped from {old_version} to {current_version}"],
                )
        
        # Default to patch for any changes
        manifest_changes = [{"change_type": "patch", "description": "Manifest file modified"}]
    
    bump_type, reasons = determine_bump_type(manifest_changes)
    suggested_version = bump_version(current_version, bump_type)
    
    # Check if version was already bumped correctly
    if bump_type != "none":
        old_manifest = previous_manifest
        if not snapshot:
            old_content = get_file_at_ref(manifest_path, base_ref)
            old_manifest = parse_manifest(old_content, f"{base_ref}:{manifest_path}") if old_content is not None else None
        if old_manifest is not None:
            old_version = Version.parse(old_manifest.get("manifest_version"), str(path)).text
            
            old_major, old_minor, old_patch = parse_version(old_version)
            cur_major, cur_minor, cur_patch = parse_version(current_version)
            
            # Check if bump was sufficient
            version_ok = False
            if bump_type == "major" and cur_major > old_major:
                version_ok = True
            elif bump_type == "minor" and (cur_major > old_major or cur_minor > old_minor):
                version_ok = True
            elif bump_type == "patch" and (
                cur_major > old_major or cur_minor > old_minor or cur_patch > old_patch
            ):
                version_ok = True
            
            if version_ok:
                return VersionSuggestion(
                    manifest=manifest_name,
                    current_version=current_version,
                    suggested_version=current_version,
                    bump_type="none",
                    reasons=[f"Version correctly bumped from {old_version}"] + reasons,
                )
    
    return VersionSuggestion(
        manifest=manifest_name,
        current_version=current_version,
        suggested_version=suggested_version,
        bump_type=bump_type,
        reasons=reasons,
    )


def main(argv=None):
    parser = argparse.ArgumentParser(description="Suggest version bumps for manifests")
    parser.add_argument("--output", help="Output file for JSON report")
    parser.add_argument("--manifest", help="Path to specific manifest to analyze")
    parser.add_argument(
        "--breaking-changes-file",
        default=None,
        help="Path to breaking changes report",
    )
    parser.add_argument("--base-ref", default="origin/main", help="Base git ref")
    parser.add_argument("--head-ref", default="HEAD", help="Head git ref")
    
    parser.add_argument("--local", action="store_true", help="Explicit standalone local report/manifest; no Git comparison claim")
    add_source_arguments(parser, compare=True)
    add_release_arguments(parser)
    args = parser.parse_args(argv)
    run_checked(lambda: _run(args, parser), args.output)


def _run(args, parser):
    reject_removed_release_catalog(args)
    
    if not args.local:
        _run_git(args)
        return
    # Standalone preview retains its historical default filename.
    breaking_report = load_breaking_changes(args.breaking_changes_file or "breaking_changes_report.json")
    changes = breaking_report.get("changes", [])
    
    suggestions = []
    
    comparison = None
    if args.local:
        if not args.manifest or any((args.base_ref, args.head_ref, args.ref)) or "comparison" in breaking_report:
            raise InputError("--local", "selection", "local mode needs one manifest and an unbound report, without Git refs")
        loader = loader_from_args(args)
        suggestion = suggest_for_manifest(args.manifest, changes, "", snapshot=True, current_manifest=loader.load_manifest(Path(args.manifest)))
        if suggestion:
            suggestions.append(suggestion)
    else:
        _run_git(args)
        return

    # Build report
    report = {
        "status": "failed" if any(s.bump_type == "major" for s in suggestions) else "passed",
        "total_manifests": len(suggestions),
        "bump_required": sum(1 for s in suggestions if s.bump_type != "none"),
        "bump_summary": {
            "major": sum(1 for s in suggestions if s.bump_type == "major"),
            "minor": sum(1 for s in suggestions if s.bump_type == "minor"),
            "patch": sum(1 for s in suggestions if s.bump_type == "patch"),
            "none": sum(1 for s in suggestions if s.bump_type == "none"),
        },
        "suggestions": [s.model_dump() for s in suggestions],
    }
    
    report["mode"] = "git" if comparison else "local"
    # Output
    if args.output:
        with open(args.output, "w", encoding="utf-8") as f:
            json.dump(report, f, indent=2)
        print(f"Report written to {args.output}")
    
    # Print summary
    print(f"\n{'=' * 50}")
    print("VERSION SUGGESTION REPORT")
    print(f"{'=' * 50}")
    print(f"\nManifests analyzed: {report['total_manifests']}")
    print(f"Bump required: {report['bump_required']}")
    print("\nBump summary:")
    for bump_type, count in report["bump_summary"].items():
        if count > 0:
            emoji = {
                "major": "🔴",
                "minor": "🟡",
                "patch": "🟢",
                "none": "✅",
            }.get(bump_type, "⚪")
            print(f"  {emoji} {bump_type.upper()}: {count}")
    
    for suggestion in suggestions:
        print(f"\n📋 {suggestion.manifest}")
        print(f"   Current: {suggestion.current_version}")
        if suggestion.bump_type != "none":
            print(f"   Suggested: {suggestion.suggested_version} ({suggestion.bump_type})")
            for reason in suggestion.reasons:
                print(f"   - {reason}")
        else:
            print("   ✅ No bump needed")
    
    # Exit with error if major bump required but not applied
    major_required = report["bump_summary"]["major"]
    if major_required > 0:
        print(f"\n⚠️  {major_required} manifest(s) require MAJOR version bump!")
        sys.exit(1)
    
    sys.exit(0)


def _run_git(args):
    report = evaluate(args)
    entries = report["contracts"]
    if args.manifest:
        entries = [entry for entry in entries if args.manifest in (entry["old_path"], entry["new_path"])]
        if len(entries) != 1:
            raise InputError(args.manifest, "selection", "select exactly one changed manifest")
    suggestions = []
    for item in entries:
        minimum = item["minimum_bump"]
        satisfied = item["status"] == "passed"
        proposed = item["new_version"] if satisfied else item["suggested_version"]
        available = proposed is not None and item["status"] not in ("cannot_validate", "unsupported")
        suggestions.append({"manifest": item["manifest"], "branch_id": item["branch_id"],
            "current_version": item["new_version"], "suggested_version": proposed if available else None,
            "bump_type": ("none" if satisfied else minimum) if available else None,
            "sla": item.get("sla"),
            "requires_separate_major": available and minimum == "major" and item.get("lifecycle") != "new_major",
            "reasons": item.get("reasons", []) + [finding["message"] for finding in item["findings"]]})
    report.update(mode="git", suggestions=suggestions, total_manifests=len(suggestions),
        bump_required=sum(s["bump_type"] not in (None, "none") for s in suggestions),
        suggestions_unavailable=sum(s["suggested_version"] is None for s in suggestions),
        bump_summary={level: sum(s["bump_type"] == level for s in suggestions) for level in ["major", "minor", "patch", "none"]})
    if args.output:
        from dpm.lib.inputs import write_json
        write_json(args.output, report)
    print(f"VERSION SUGGESTION: {report['status']}")
    for suggestion in suggestions:
        if suggestion["suggested_version"] is None:
            print(f"{suggestion['manifest']}: no version recommendation; resolve the reported validation findings")
        else:
            print(f"{suggestion['manifest']}: {suggestion['suggested_version']} ({suggestion['bump_type']})")
    sys.exit(0 if report["status"] == "passed" else 1)


if __name__ == "__main__":
    main()
