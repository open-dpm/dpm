"""``dpm export odcs``: one contract as an Open Data Contract Standard document."""

from __future__ import annotations

import argparse
import re
from pathlib import Path
from typing import Any

import yaml

from dpm import avro, odcs, schema, selection, semantics
from dpm.comparison import Contract
from dpm.lib.inputs import InputError, parse_yaml
from dpm.sources import Source

DURATION = re.compile(r"P(?:(\d+)Y|(\d+)M|(\d+)D|T(?:(\d+)H|(\d+)M|(\d+)S))\Z")
UNITS = ("years", "months", "days", "hours", "minutes", "seconds")


def _duration(text: str) -> dict[str, Any]:
    match = DURATION.fullmatch(text)
    if match is None:
        return {"value": text, "unit": "ISO 8601 duration"}
    return next({"value": int(value), "unit": unit} for value, unit in zip(match.groups(), UNITS, strict=True) if value)


def promises(contract: Contract, name: str) -> list[dict[str, Any]]:
    resource = contract.resources.get("sla")
    if resource is None or resource.path.suffix not in (".yml", ".yaml"):
        return []
    raw = parse_yaml(resource.text, contract.source.label(resource.path))
    result = []
    freshness, availability = raw.get("freshness") or {}, raw.get("availability") or {}
    production = (raw.get("retention") or {}).get("prod") or {}
    if freshness.get("max_age"):
        field = freshness.get("timestamp_field")
        result.append({"property": "latency", **_duration(freshness["max_age"]),
                       **({"element": f"{name}.{field}"} if field else {})})
    if availability.get("target"):
        number = availability["target"].rstrip("%")
        result.append({"property": "availability", "value": float(number) if "." in number else int(number), "unit": "%"})
    if production.get("duration"):
        result.append({"property": "retention", **_duration(production["duration"])})
    return result


def _describe(target: dict[str, Any], values: dict[str, Any]) -> None:
    properties = odcs.custom(**values)
    if properties:
        target.setdefault("customProperties", []).extend(properties)


def native_schema(contract: Contract) -> avro.AvroDocument:
    resource = contract.resources.get("schema")
    if resource is None:
        raise InputError(contract.source.label(contract.path), "export", "export needs schema.file")
    return schema.load(resource.text, contract.manifest["schema"], contract.source.label(resource.path))


def meaning(contract: Contract, native: avro.AvroDocument) -> tuple[semantics.Semantics | None, dict[str, Any]]:
    """Checked declarations and the raw file; a broken reference is never exported."""
    resource = contract.resources.get("semantics")
    if resource is None:
        return None, {}
    source = contract.source.label(resource.path)
    parsed = semantics.parse(resource.text, {field["name"]: field["type"] for field in native.fields}, source)
    if parsed.errors:
        raise InputError(source, "export", "; ".join(parsed.errors))
    return parsed, parse_yaml(resource.text, source)


def document(contract: Contract) -> dict[str, Any]:
    manifest, metadata = contract.manifest, contract.manifest["metadata"]
    native = native_schema(contract)
    name = metadata["name"]
    table = odcs.schema_object(native, name)
    parsed, raw = meaning(contract, native)
    if parsed:
        if parsed.grain:
            table["dataGranularityDescription"] = parsed.grain
        _describe(table, {"timeBasis": parsed.time_basis, "businessTerms": raw.get("business_terms")})
        for item in table["properties"]:
            unit = parsed.measurements.get(item["name"])
            if unit:
                _describe(item, {"unit": unit["unit"], "scale": unit["scale"], "currencyField": unit.get("currency_field")})
    result: dict[str, Any] = {
        "apiVersion": odcs.API_VERSION, "kind": "DataContract",
        "id": f"{metadata['namespace']}.{name}.v{contract.branch.major}",
        "name": metadata.get("display_name") or name, "version": contract.version.text,
        "status": manifest.get("status", "active"), "domain": metadata["namespace"],
    }
    if metadata.get("tags"):
        result["tags"] = [str(tag) for tag in metadata["tags"]]
    limits = (raw.get("interpretation") or {}).get("known_limitations") or []
    description = {"purpose": str(metadata.get("description") or "").strip(),
                   "limitations": "\n".join(map(str, limits)) if isinstance(limits, list) else str(limits)}
    if any(description.values()):
        result["description"] = {key: value for key, value in description.items() if value}
    questions = [{"question": str(item)} for item in raw.get("typical_questions") or []]
    notes = (raw.get("ai_hints") or {}).get("safe_aggregation_notes") or []
    if questions or notes:
        result["context"] = {**({"instructions": "\n".join(map(str, notes))} if notes else {}),
                             **({"verifiedStatements": questions} if questions else {})}
    result["schema"] = [table]
    level = promises(contract, name)
    if level:
        result["slaProperties"] = level
    owner = metadata.get("owner") or {}
    if owner.get("team"):
        result["team"] = {"name": owner["team"]}
    if owner.get("email"):
        result["support"] = [{"channel": "email", "tool": "email", "url": f"mailto:{owner['email']}"}]
    _describe(result, {"product": contract.branch.product, "productKind": contract.branch.kind,
                       "conformsTo": metadata.get("conforms_to"), "predecessor": manifest.get("predecessor"),
                       "pii": metadata.get("pii")})
    return result


def select(source: Source, value: str) -> Contract:
    path = source.path(value)
    if source.kind(path) == "directory":
        found = source.find_manifests(path)
        if len(found) != 1:
            raise InputError(source.label(path), "discover", f"select one contract; found {len(found)} manifests here")
        path = found[0]
    return Contract.load(source, path)


def add_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("format", choices=["odcs"], help="Target standard")
    parser.add_argument("contract", help="Contract directory or manifest")
    parser.add_argument("--repo-path", default=".", help="Contracts repository (default: current directory)")
    parser.add_argument("--ref", help="Read one Git commit instead of local files")
    parser.add_argument("--output", help="Output YAML file (default: standard output)")


def run(args: argparse.Namespace) -> None:
    contract = select(selection.open_source(args), args.contract)
    text = yaml.safe_dump(document(contract), sort_keys=False, allow_unicode=True, width=100)
    if not args.output:
        print(text, end="")
        return
    try:
        Path(args.output).write_text(text, encoding="utf-8")
    except OSError as error:
        raise InputError(args.output, "write_output", str(error)) from error
    print(f"Exported {contract.branch.product} {contract.version.text} as ODCS {odcs.API_VERSION}: {args.output}")
