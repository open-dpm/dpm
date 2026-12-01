#!/usr/bin/env python3
"""
List data products that conform to a given canonical entity version.

Before bumping a canonical entity to a new major (or sunsetting an old one),
the entity owner needs to know which products still declare conformance to the
affected version, so they can be notified to migrate. Conformers are declared
in their own manifests (``metadata.conforms_to``), so this is a manifest scan.

Limitation: the result is only as complete as the manifests visible under
``--base-path``. In a multi-repo setup, products live in many domain repos, so
this should run against an aggregated checkout (or a central catalog) to be
exhaustive. With a single repo it covers exactly that repo.

Usage:
    python conformance_impact.py --entity customer --version 1 --base-path .
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path
from typing import Any

from dpm.comparison import BranchId
from dpm.lib.inputs import InputError, run_checked
from dpm.manifest_loader import ManifestLoader
from dpm.selection import (
    add_source_arguments,
    comparison_from_args,
    loader_from_args,
    snapshot_binding,
)

ENTITY_REF_RE = re.compile(r"^(?P<name>[a-z][a-z0-9_]*)@(?P<major>\d+)$")


def conforms_to_entity(manifest: dict[str, Any], entity: str, major: str) -> bool:
    """Return True if the manifest declares conformance to ``entity@major``."""
    conforms_to = manifest.get("metadata", {}).get("conforms_to")
    if not isinstance(conforms_to, list):
        return False
    for entry in conforms_to:
        if not isinstance(entry, dict):
            continue
        match = ENTITY_REF_RE.match(str(entry.get("entity", "")))
        if match and match.group("name") == entity and match.group("major") == major:
            return True
    return False


def find_conformers(base_path: Path, entity: str, major: str, loader: ManifestLoader | None = None) -> list[dict[str, str]]:
    """Find all products conforming to ``entity@major`` under base_path."""
    loader = loader or ManifestLoader(base_path)
    conformers: list[dict[str, str]] = []
    for manifest_path in loader.find_all_manifests():
        manifest = loader.load_manifest(manifest_path)
        if not conforms_to_entity(manifest, entity, major):
            continue
        metadata = manifest.get("metadata", {})
        owner = metadata.get("owner", {})
        conformers.append(
            {
                "manifest": str(manifest_path),
                "name": f"{metadata.get('namespace', '?')}/{metadata.get('name', '?')}",
                "team": owner.get("team", ""),
                "email": owner.get("email", ""),
            }
        )
    return conformers


def main(argv=None) -> None:
    """Entry point."""
    parser = argparse.ArgumentParser(
        description="List data products conforming to a canonical entity version"
    )
    parser.add_argument("--entity", required=True, help="Canonical entity name (e.g. customer)")
    parser.add_argument("--version", required=True, help="Major version (e.g. 1)")
    parser.add_argument("--base-path", default=".", help="Base path to scan for manifests")
    parser.add_argument("--output", help="Save the JSON report to a file")

    add_source_arguments(parser, compare=True)
    args = parser.parse_args(argv)
    run_checked(lambda: _run(args, parser), args.output)


def _run(args: argparse.Namespace, parser: argparse.ArgumentParser) -> None:
    major = str(args.version).split(".")[0]  # tolerate "1" or "1.0.0"

    if not ENTITY_REF_RE.fullmatch(f"{args.entity}@{major}"):
        raise InputError("--entity/--version", "selection", "expected entity name and numeric major")
    comparison = comparison_from_args(args) if args.base_ref or args.head_ref else None
    snapshot = None
    if comparison:
        records: dict[BranchId, dict[str, Any]] = {}
        for side, catalog in [("base", comparison.base), ("head", comparison.head)]:
            for key, contract in catalog.contracts.items():
                if key.kind != "data_product" or (args.entity, int(major)) not in contract.entity_refs:
                    continue
                owner = contract.manifest.get("metadata", {}).get("owner", {})
                record = records.setdefault(key, {"branch_id": key.to_dict(), "name": key.product,
                    "manifest": str(contract.path), "team": owner.get("team", ""),
                    "email": owner.get("email", ""), "appears_in": []})
                record["appears_in"].append(side)
                record[side + "_manifest"] = str(contract.path)
                if side == "head":
                    record.update(manifest=str(contract.path), team=owner.get("team", ""), email=owner.get("email", ""))
        conformers = list(records.values())
    else:
        loader = loader_from_args(args)
        snapshot = snapshot_binding(loader)
        conformers = find_conformers(Path(args.base_path or "."), args.entity, major, loader)

    print(f"\n{'=' * 60}")
    print(f"Conformers of {args.entity}@{major}: {len(conformers)}")
    print(f"{'=' * 60}")
    for c in conformers:
        contact = c["email"] or c["team"] or "no contact"
        print(f"  - {c['name']}  ({contact})")
        print(f"      {c['manifest']}")
    if not conformers:
        print("  none found in the scanned manifests")

    if args.output:
        with open(args.output, "w", encoding="utf-8") as f:
            json.dump(
                {"status": "passed", "entity": args.entity, "major": major, "conformers": conformers, "comparison": comparison.binding if comparison else None,
                 "snapshot": snapshot, "canonical_present": {side: (args.entity, int(major)) in catalog.canonical for side, catalog in [("base", comparison.base), ("head", comparison.head)]} if comparison else None},
                f,
                indent=2,
                ensure_ascii=False,
            )
        print(f"\nJSON report saved to: {args.output}")

    sys.exit(0)


if __name__ == "__main__":
    main()
