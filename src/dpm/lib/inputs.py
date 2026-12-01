"""Read/decode failures shared by CLI checks, distinct from validation findings.

These helpers check the containers consumed by the current code. They do not
implement Avro compatibility or a new manifest/schema type system.
"""

from __future__ import annotations

import json
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any

import yaml


class InputError(Exception):
    """The requested check could not read or interpret its input."""

    status = "cannot_validate"

    def __init__(self, source: str | Path, stage: str, cause: str) -> None:
        self.source = str(source)
        self.stage = stage
        self.cause = cause
        super().__init__(f"{self.status} [{stage}] {source}: {cause}")

    def to_dict(self) -> dict[str, str]:
        return {"code": self.status, "source": self.source,
                "stage": self.stage, "message": self.cause}


class UnsupportedInput(InputError):
    """Input requiring checks outside the explicitly supported profile."""

    status = "unsupported"


def read_text(path: str | Path) -> str:
    try:
        return Path(path).read_text(encoding="utf-8")
    except (OSError, UnicodeError, ValueError) as error:
        raise InputError(path, "read", str(error)) from error


def require_mapping(value: Any, source: str | Path) -> dict[str, Any]:
    if not isinstance(value, dict) or any(not isinstance(k, str) for k in value):
        raise InputError(source, "shape", "expected an object with string keys")
    return value


def parse_yaml(text: str, source: str | Path) -> dict[str, Any]:
    try:
        value = yaml.safe_load(text)
    except (yaml.YAMLError, ValueError, OverflowError, RecursionError) as error:
        raise InputError(source, "parse_yaml", str(error)) from error
    return require_mapping(value, source)


def read_yaml(path: str | Path) -> dict[str, Any]:
    return parse_yaml(read_text(path), path)


def parse_json_value(text: str, source: str | Path) -> Any:
    """Parse JSON syntax without restricting valid schema roots to objects."""
    try:
        return json.loads(text)
    except (json.JSONDecodeError, UnicodeError) as error:
        raise InputError(source, "parse_json", str(error)) from error


def parse_json(text: str, source: str | Path) -> dict[str, Any]:
    return require_mapping(parse_json_value(text, source), source)


def read_json(path: str | Path) -> dict[str, Any]:
    return parse_json(read_text(path), path)


def check_manifest_shape(manifest: dict[str, Any], source: str | Path) -> dict[str, Any]:
    """Check consumed containers; missing required values remain validator findings."""
    require_mapping(manifest, source)
    for section in ("metadata", "schema", "semantics", "sla", "lineage", "deprecation", "runbook", "physical_layout"):
        if section in manifest:
            require_mapping(manifest[section], f"{source}#{section}")
    metadata = manifest.get("metadata", {})
    for name in ("kind", "status", "spec_version", "manifest_version"):
        if name in manifest and not isinstance(manifest[name], str):
            raise InputError(f"{source}#{name}", "shape", f"{name} must be a quoted string")
    for name in ("name", "namespace", "description", "data_category"):
        if name in metadata and not isinstance(metadata[name], str):
            raise InputError(f"{source}#metadata.{name}", "shape", "expected a string")
    if "conforms_to" in metadata:
        if not isinstance(metadata["conforms_to"], list):
            raise InputError(f"{source}#metadata.conforms_to", "shape", "conforms_to must be a list, including when empty")
        for i, declaration in enumerate(metadata["conforms_to"]):
            where = f"{source}#metadata.conforms_to[{i}]"
            require_mapping(declaration, where)
            if "rename" in declaration:
                rename = require_mapping(declaration["rename"], where + ".rename")
                if any(not isinstance(v, str) or not v or not k for k, v in rename.items()):
                    raise InputError(where + ".rename", "shape", "rename keys/values must be nonempty field-name strings")
    if "owner" in metadata:
        require_mapping(metadata["owner"], f"{source}#metadata.owner")
        try:
            json.dumps(metadata["owner"], allow_nan=False)
        except (TypeError, ValueError, OverflowError, RecursionError) as error:
            raise InputError(f"{source}#metadata.owner", "shape", "owner must contain JSON-compatible values") from error
        for name in ("team", "email", "mattermost"):
            if name in metadata["owner"] and not isinstance(metadata["owner"][name], str):
                raise InputError(f"{source}#metadata.owner.{name}", "shape", "expected a string")
    if "systems" in metadata:
        require_mapping(metadata["systems"], f"{source}#metadata.systems")
    if "tags" in metadata and not isinstance(metadata["tags"], list):
        raise InputError(f"{source}#metadata.tags", "shape", "expected a list")
    for section in ("schema", "semantics", "sla", "runbook", "physical_layout"):
        value = manifest.get(section, {})
        if "file" in value and (not isinstance(value["file"], str) or not value["file"]):
            raise InputError(f"{source}#{section}.file", "shape", "expected a nonempty path string")
    schema = manifest.get("schema", {})
    if "fields" in schema:
        if not isinstance(schema["fields"], list):
            raise InputError(f"{source}#schema.fields", "shape", "expected a list")
        for i, entry in enumerate(schema["fields"]):
            where = f"{source}#schema.fields[{i}]"
            require_mapping(entry, where)
            if "name" in entry and not isinstance(entry["name"], str):
                raise InputError(where, "shape", "field name must be a string")
    for name in ("upstream", "downstream"):
        lineage = manifest.get("lineage", {})
        if name in lineage and not isinstance(lineage[name], list):
            raise InputError(f"{source}#lineage.{name}", "shape", "expected a list")
    for i, consumer in enumerate(manifest.get("lineage", {}).get("downstream", [])):
        where = f"{source}#lineage.downstream[{i}]"
        if isinstance(consumer, str):
            continue
        require_mapping(consumer, where)
        for key in ("system", "name", "team", "contact", "criticality", "usage"):
            if key in consumer and consumer[key] is not None and not isinstance(consumer[key], str):
                raise InputError(where, "shape", f"{key} must be a string")
    if "changelog" in manifest and not isinstance(manifest["changelog"], list):
        raise InputError(f"{source}#changelog", "shape", "expected a list")
    for i, entry in enumerate(manifest.get("changelog", [])):
        require_mapping(entry, f"{source}#changelog[{i}]")
    return manifest


def parse_manifest(text: str, source: str | Path) -> dict[str, Any]:
    manifest = check_manifest_shape(parse_yaml(text, source), source)
    if not manifest:
        raise InputError(source, "shape", "Manifest is empty")
    return manifest


def read_manifest(path: str | Path) -> dict[str, Any]:
    return parse_manifest(read_text(path), path)


def schema_fields(schema: dict[str, Any], source: str | Path) -> list[dict[str, Any]]:
    """Check field containers before existing field-comparison code consumes them."""
    if schema.get("type") != "record":
        raise InputError(source, "shape", "field checks require a record schema object")
    for key in ("name", "namespace"):
        if key in schema and not isinstance(schema[key], str):
            raise InputError(source, "shape", f"schema.{key} must be a string")
    if "aliases" in schema and (
        not isinstance(schema["aliases"], list)
        or any(not isinstance(alias, str) for alias in schema["aliases"])
    ):
        raise InputError(source, "shape", "schema.aliases must be a list of strings")
    fields = schema.get("fields")
    if not isinstance(fields, list):
        raise InputError(source, "shape", "schema.fields must be a list")
    for i, field in enumerate(fields):
        where = f"{source}#fields[{i}]"
        require_mapping(field, where)
        if not isinstance(field.get("name"), str) or not field["name"] or "type" not in field:
            raise InputError(where, "shape", "field needs a nonempty name and a type")
        if "constraints" in field:
            constraints = require_mapping(field["constraints"], where + ".constraints")
            values = constraints.get("enum", [])
            if not isinstance(values, list) or any(isinstance(v, (dict, list)) for v in values):
                raise InputError(where, "shape", "constraints.enum must be a list of scalar values")
            for key in ("min", "max", "min_length", "max_length"):
                if key in constraints and not isinstance(constraints[key], (int, float)):
                    raise InputError(where, "shape", f"constraints.{key} must be numeric")
        _check_nested_fields(field["type"], where)
    return fields


def _check_nested_fields(value: Any, source: str) -> None:
    if isinstance(value, list):
        if not value:
            raise InputError(source, "shape", "field type union must not be empty")
        for i, variant in enumerate(value):
            _check_nested_fields(variant, f"{source}.type[{i}]")
    elif isinstance(value, dict):
        if not isinstance(value.get("type"), str) or not value["type"]:
            raise InputError(source, "shape", "type object needs a nonempty string type")
        if value.get("type") == "record":
            schema_fields(value, source)
        elif value.get("type") == "array":
            _check_nested_fields(value.get("items"), source)
        elif value.get("type") == "map":
            _check_nested_fields(value.get("values"), source)
    elif not isinstance(value, str) or not value:
        raise InputError(source, "shape", "field type must be a string, object or nonempty union")


def write_json(path: str | Path, value: Any) -> None:
    try:
        Path(path).write_text(json.dumps(value, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    except (OSError, UnicodeError) as error:
        raise InputError(path, "write_report", str(error)) from error


def read_changes_report(path: str | Path) -> dict[str, Any]:
    report = read_json(path)
    if "status" in report and report["status"] not in ("passed", "failed"):
        raise InputError(path, "upstream", f"report status is {report['status']!r}; check did not complete")
    changes = report.get("changes")
    if not isinstance(changes, list):
        raise InputError(path, "shape", "report.changes must be a list")
    if "has_breaking_changes" in report and not isinstance(report["has_breaking_changes"], bool):
        raise InputError(path, "shape", "report.has_breaking_changes must be boolean")
    for i, change in enumerate(changes):
        require_mapping(change, f"{path}#changes[{i}]")
        if not isinstance(change.get("manifest"), str) or not change["manifest"]:
            raise InputError(f"{path}#changes[{i}]", "shape", "manifest must be a nonempty string")
        if "description" in change and not isinstance(change["description"], str):
            raise InputError(f"{path}#changes[{i}]", "shape", "description must be a string")
        if "field" in change and change["field"] is not None and not isinstance(change["field"], str):
            raise InputError(f"{path}#changes[{i}]", "shape", "field must be a string or null")
        if change.get("major") is not None and (type(change["major"]) is not int or change["major"] < 0):
            raise InputError(f"{path}#changes[{i}]", "shape", "major must be a nonnegative integer")
        if change.get("kind") is not None and change["kind"] not in ("data_product", "canonical_entity"):
            raise InputError(f"{path}#changes[{i}]", "shape", "unknown contract kind")
        if change.get("branch_id") is not None:
            identity = require_mapping(change["branch_id"], f"{path}#changes[{i}].branch_id")
            if (set(identity) != {"product", "major", "kind"}
                    or not isinstance(identity["product"], str) or identity["product"] != change["manifest"]
                    or type(identity["major"]) is not int or identity["major"] < 0
                    or identity["kind"] not in ("data_product", "canonical_entity")
                    or change.get("major", identity["major"]) != identity["major"]
                    or change.get("kind", identity["kind"]) != identity["kind"]):
                raise InputError(f"{path}#changes[{i}]", "shape", "malformed or inconsistent branch_id")
        if change.get("change_type") not in ("breaking", "non_breaking", "patch"):
            raise InputError(f"{path}#changes[{i}]", "shape", "unknown or missing change_type")
    return report


def fail_input(error: InputError, output: str | Path | None = None) -> None:
    """Emit a distinct failed-check result and attempt to replace any prior report."""
    print(str(error), file=sys.stderr)
    if output:
        try:
            write_json(output, {"status": error.status, "errors": [error.to_dict()]})
        except InputError as report_error:
            print(str(report_error), file=sys.stderr)
    raise SystemExit(1)


def run_checked(function: Callable[[], Any], output: str | Path | None = None) -> None:
    """CLI boundary for expected input/IO failures; programming errors stay visible."""
    try:
        function()
    except InputError as error:
        fail_input(error, output)
    except (OSError, UnicodeError) as error:
        source = getattr(error, "filename", None) or "input/output"
        fail_input(InputError(source, "io", str(error)), output)
