"""Can the Iceberg table named in physical_layout.yml follow a schema change?

Rules: "Schema Evolution" in https://iceberg.apache.org/spec/. Fields are matched
by name, as Flink and Kafka Connect sinks do, so a rename is a removal and an
addition. The check reads declarations; it does not connect to a catalog.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from dpm import avro
from dpm.lib.inputs import InputError, UnsupportedInput, require_mapping

MAX_PRECISION = 38
PRIMITIVES = {"boolean": "boolean", "int": "int", "long": "long", "float": "float", "double": "double",
              "bytes": "binary", "string": "string", "enum": "string"}
PROMOTIONS = {("int", "long"), ("float", "double")}


@dataclass(frozen=True)
class Table:
    name: str
    format_version: int


def table(layout: dict[str, Any], source: str) -> Table | None:
    """The declared Iceberg table, or None when the layout names no table."""
    declared = layout.get("iceberg")
    if declared is None:
        return None
    declared = require_mapping(declared, f"{source}#iceberg")
    version, name = declared.get("format_version", 2), declared.get("table")
    catalog = declared.get("catalog")
    if name is None and isinstance(catalog, dict):
        name = catalog.get("table")  # The place used by the 0.3 template.
    if name is None:
        return None
    namespace = declared.get("namespace", [])
    parts = [namespace] if isinstance(namespace, str) else namespace
    if not isinstance(name, str) or not name or not isinstance(parts, list) or any(not isinstance(part, str) for part in parts):
        raise InputError(source, "iceberg_layout", "iceberg needs a table name and a namespace of strings")
    if type(version) is not int or version not in (1, 2, 3):
        raise UnsupportedInput(source, "iceberg_layout", f"iceberg.format_version must be 1, 2 or 3, got {version!r}")
    return Table(".".join([*parts, name]), version)


def leaf_type(native: Any) -> str:
    """Iceberg type of a leaf value, following the Avro mapping of the specification."""
    declared, logical = avro.value_type(native), avro.logical_type(native)
    if logical == "decimal":
        return f"decimal({declared['precision']}, {declared.get('scale', 0)})"
    if logical:
        return "timestamptz" if logical in avro.TIMESTAMPS else logical.split("-")[0]
    kind = avro.kind(native)
    return f"fixed({declared['size']})" if kind == "fixed" else PRIMITIVES.get(kind or "", str(kind))


def representation(fields: list[dict[str, Any]]) -> list[str]:
    """Declared types that no Iceberg column can hold."""
    problems = []
    for path, field in avro.flatten(fields).items():
        native = avro.value_type(field["type"])
        while avro.kind(native) in ("array", "map"):
            native = avro.value_type(native["items" if avro.kind(native) == "array" else "values"])
        if avro.logical_type(native) == "decimal" and native["precision"] > MAX_PRECISION:
            problems.append(f"{path}: Iceberg stores at most {MAX_PRECISION} decimal digits, declared {native['precision']}")
    return problems


def _value(old: Any, new: Any, path: str, version: int) -> list[str]:
    problems = []
    if avro.is_nullable(old) and not avro.is_nullable(new):
        problems.append(f"{path}: an optional column cannot become required")
    before, after = avro.kind(old), avro.kind(new)
    nested = {"record", "array", "map"}
    if before == after and before in nested:
        first, second = avro.value_type(old), avro.value_type(new)
        if before == "record":
            return problems + _fields(first["fields"], second["fields"], f"{path}.", version)
        key, mark = ("items", "[]") if before == "array" else ("values", "{}")
        return problems + _value(first[key], second[key], path + mark, version)
    source, target = leaf_type(old), leaf_type(new)
    if source == target or (source, target) in PROMOTIONS and not nested & {before, after}:
        return problems
    if avro.logical_type(old) == avro.logical_type(new) == "decimal":
        first, second = avro.value_type(old), avro.value_type(new)
        if first.get("scale", 0) == second.get("scale", 0) and first["precision"] < second["precision"]:
            return problems
    return [*problems, f"{path}: the column cannot change from {source} to {target}"]


def _added(field: dict[str, Any], path: str, version: int) -> list[str]:
    default = field.get("default")
    if default is None:
        return [] if avro.is_nullable(field["type"]) else [
            f"{path}: a required column cannot be added to a table with rows unless it has a default"]
    if version < 3:
        return [f"{path}: format version {version} has no column defaults, so older rows would read null "
                f"instead of {default!r}"]
    if avro.kind(field["type"]) in ("record", "array", "map"):
        return [f"{path}: a non-null default for a nested column is not verified"]
    return []


def _fields(old: list[dict[str, Any]], new: list[dict[str, Any]], prefix: str, version: int) -> list[str]:
    before, after = ({field["name"]: field for field in fields} for fields in (old, new))
    problems = [f"{prefix}{name}: the column would disappear for readers of the supported version"
                for name in before if name not in after]
    for name, field in after.items():
        if name in before:
            problems += _value(before[name]["type"], field["type"], prefix + name, version)
        else:
            problems += _added(field, prefix + name, version)
    return problems


def compare(old: Table | None, new: Table | None, old_fields: list[dict[str, Any]],
            new_fields: list[dict[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {"status": "not_applicable", "table": new.name if new else None, "problems": []}
    if new is None or old is None:
        return {**result, "reason": "both versions must name an Iceberg table"}
    if old.name != new.name:
        return {**result, "reason": f"the new version uses a separate table; {old.name} is not altered"}
    problems = _fields(old_fields, new_fields, "", new.format_version)
    if new.format_version < old.format_version:
        problems.append(f"format version cannot be lowered from {old.format_version} to {new.format_version}")
    return {**result, "status": "failed" if problems else "passed", "format_version": new.format_version,
            "problems": problems}
