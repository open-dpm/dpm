"""``dpm check``: everything one contract must satisfy without release history.

The same inspection is part of ``dpm release-check``, so a contract that passes
here is not refused there for its structure, ownership or model conformance.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path
from typing import Any

from dpm import iceberg, selection, sla
from dpm.comparison import Catalog
from dpm.lib.inputs import InputError, UnsupportedInput, write_json
from dpm.manifest_loader import ManifestLoader
from dpm.sources import Source
from dpm.validators.report import Finding, ValidationReport
from dpm.validators.validate_conformance import ConformanceValidator
from dpm.validators.validate_governance import GovernanceValidator
from dpm.validators.validate_manifest import validate_manifest


def status(values: list[str]) -> str:
    """The least certain outcome wins; an unfinished check is never a success."""
    return next((value for value in ("cannot_validate", "unsupported", "failed") if value in values), "passed")


def issue(check: str, code: str, message: str, result: str = "failed") -> dict[str, str]:
    return {"check": check, "code": code, "message": message, "status": result, "severity": "error"}


def input_issue(error: InputError) -> dict[str, str]:
    return issue(error.stage, error.status, str(error), error.status)


def _reported(check: str, report: ValidationReport) -> list[dict[str, str]]:
    def convert(finding: Finding) -> dict[str, str]:
        severity = finding.severity.value
        unfinished = finding.rule in ("cannot_validate", "unsupported")
        result = finding.rule if unfinished else "failed" if severity == "error" else "passed"
        item = {**issue(check, finding.rule, finding.message, result), "severity": severity}
        return item | {key: value for key, value in
                       (("path", finding.path), ("suggestion", finding.suggestion)) if value}

    return [convert(finding) for finding in report.findings]


def _structure(path: Path, loader: ManifestLoader) -> list[dict[str, str]]:
    manifest = loader.load_manifest(path)
    spec = manifest.get("spec_version")
    if spec is not None and spec != "1.0.0":
        raise UnsupportedInput(loader.source.label(path), "manifest_format", f"unsupported manifest spec_version {spec!r}")
    return [issue("structure", "invalid_manifest", error) for error in validate_manifest(path, loader)]


def _sla(path: Path, loader: ManifestLoader) -> list[dict[str, str]]:
    reference = loader.load_manifest(path).get("sla", {}).get("file")
    if reference is not None:
        resource = loader.resource(path, reference)
        sla.parse(loader.source.text(resource), loader.source.label(resource),
                  yaml_format=resource.suffix in (".yml", ".yaml"))
    return []


def _iceberg(path: Path, loader: ManifestLoader) -> list[dict[str, str]]:
    manifest = loader.load_manifest(path)
    reference = manifest.get("physical_layout", {}).get("file")
    if reference is None or not reference.endswith((".yml", ".yaml")):
        return []
    resource = loader.resource(path, reference)
    if iceberg.table(loader.source.text(resource), loader.source.label(resource)) is None:
        return []
    problems = iceberg.representation(loader.load_manifest_avro(manifest, path).fields)
    return [issue("iceberg", "column_not_representable", problem) for problem in problems]


def inspect(path: Path, loader: ManifestLoader, models: Path | None,
            models_loader: ManifestLoader | None = None) -> list[dict[str, str]]:
    """All findings for one contract; unreadable input does not hide the other checks."""

    def conformance() -> list[dict[str, str]]:
        if models is None:
            if loader.load_manifest(path).get("metadata", {}).get("conforms_to"):
                return [issue("conformance", "registry_missing",
                              "the contract refers to a canonical model, but no models directory is selected",
                              "cannot_validate")]
            return []
        validator = ConformanceValidator(models, models_loader or loader, product_loader=loader)
        return _reported("conformance", validator.validate_manifest(path))

    findings: list[dict[str, str]] = []
    for step in (
        lambda: _structure(path, loader),
        lambda: _reported("governance", GovernanceValidator(path.parent, loader).validate_manifest(path)),
        conformance,
        lambda: _sla(path, loader),
        lambda: _iceberg(path, loader),
    ):
        try:
            found = step()
        except InputError as error:
            found = [input_issue(error)]
        for item in found:
            same = next((known for known in findings if known["message"] == item["message"]), None)
            if same is None:
                findings.append(item)
            elif same["code"] == "invalid_manifest":
                findings[findings.index(same)] = item  # Keep the more specific rule.
    return findings


def add_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("paths", nargs="*", help="Contract directories or manifests (default: the whole repository)")
    selection.add_arguments(parser)
    parser.add_argument("--output", help="Output JSON report")


def _selected(source: Source, given: list[str]) -> tuple[list[Path], tuple[Path, ...]]:
    manifests: set[Path] = set()
    folders: set[Path] = set()
    for value in given:
        path = source.path(value)
        if source.kind(path) == "directory":
            found = source.find_manifests(path)
            if not found:
                raise InputError(source.label(path), "discover", "no manifest.yaml found in this directory")
            manifests.update(found)
            folders.add(path)
        else:
            manifests.add(path)
            folders.add(path.parent)
    return sorted(manifests), tuple(sorted(folders))


def evaluate(args: argparse.Namespace) -> dict[str, Any]:
    source = selection.open_source(args)
    chosen = selection.layout(source, args)
    models = Path(chosen.models)
    if args.paths:
        manifests, folders = _selected(source, args.paths)
        available = () if source.kind(models) == "missing" else (models,)
        loader = ManifestLoader(Path(chosen.contracts), source, (*folders, *available))
    else:
        loader = ManifestLoader(Path(chosen.contracts), source, selection.roots(source, chosen))
        manifests = loader.find_all_manifests()
        if not manifests:
            raise InputError(source.label(chosen.contracts), "discover", "no manifests found; create one with dpm init")
    results: list[dict[str, Any]] = []
    top = source.path(".")
    for path in manifests:
        findings = inspect(path, loader, models)
        results.append({"manifest": source.path(path).relative_to(top).as_posix(), "status": status([item["status"] for item in findings]),
                        "findings": findings})
    shared: list[dict[str, str]] = []
    if not args.paths and all(item["status"] == "passed" for item in results):
        # Duplicate products and misplaced models are visible only across files.
        try:
            Catalog(source, chosen.contracts, chosen.models, allow_missing_roots=True)
        except InputError as error:
            shared.append(input_issue(error))
    severities = [item["severity"] for result in results for item in result["findings"]] + ["error"] * len(shared)
    report: dict[str, Any] = {
        "status": status([item["status"] for item in [*results, *shared]]),
        "summary": {"manifests": len(results), "passed": sum(item["status"] == "passed" for item in results),
                    "errors": severities.count("error"), "warnings": severities.count("warning")},
        "manifests": results,
        "findings": shared,
    }
    binding = selection.snapshot_binding(source, chosen)
    return {**report, "snapshot": binding} if binding else report


def run(args: argparse.Namespace) -> None:
    report = evaluate(args)
    if args.output:
        write_json(args.output, report)
    for result in report["manifests"]:
        print(f"{result['manifest']}: {result['status']}")
        for item in result["findings"]:
            print(f"  {item['severity']} [{item['check']}/{item['code']}] {item['message']}")
            if item.get("suggestion"):
                print(f"    {item['suggestion']}")
    for item in report["findings"]:
        print(f"error [{item['check']}/{item['code']}] {item['message']}")
    summary = report["summary"]
    print(f"Checked {summary['manifests']} manifest(s): {summary['errors']} error(s), {summary['warnings']} warning(s)")
    sys.exit(0 if report["status"] == "passed" else 1)
