"""Open Data Contract Standard schemas, converted to and from the Avro profile.

Reading derives a strict Avro record, so ODCS contracts follow the same
compatibility and release rules as Avro ones. Anything that cannot be derived
without guessing is refused. Writing adds custom properties only where ODCS has
no field for an Avro detail, so an exported schema can be read back.
"""

from __future__ import annotations

import json
import re
from typing import Any

from dpm import avro
from dpm.lib.inputs import InputError, UnsupportedInput, parse_yaml, require_mapping

API_VERSION = "v3.2.0"
READABLE = {"v3.0.0", "v3.0.1", "v3.0.2", "v3.1.0", "v3.2.0"}
NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]*\Z")
DECIMAL = re.compile(r"(?:decimal|numeric|number)\s*\(\s*(\d+)\s*(?:,\s*(\d+)\s*)?\)\Z", re.I)
FIXED = re.compile(r"fixed\((\d+)\)\Z")
INTEGER_FORMATS = {"i8": "int", "i16": "int", "i32": "int", "u8": "int", "u16": "int", "i64": "long", "u32": "long"}
INTEGERS = {"int": "int", "integer": "int", "smallint": "int", "tinyint": "int", "bigint": "long", "long": "long"}
FLOATS = {"float": "float", "real": "float", "double": "double", "double precision": "double", "float64": "double"}


def _custom(item: dict[str, Any], source: str) -> dict[str, Any]:
    result = {}
    for entry in item.get("customProperties") or []:
        entry = require_mapping(entry, source)
        if isinstance(entry.get("property"), str):
            result[entry["property"]] = entry.get("value")
    return result


# ── Reading ─────────────────────────────────────────────────────────────────


class _Reader:
    def __init__(self, source: str) -> None:
        self.source = source

    def refuse(self, path: str, message: str) -> UnsupportedInput:
        return UnsupportedInput(self.source, "odcs_schema", f"{path}: {message}")

    def named(self, item: dict[str, Any], derived: str) -> dict[str, str]:
        full = _custom(item, self.source).get("avroName", derived)
        namespace, _, name = str(full).rpartition(".")
        return {"name": name, **({"namespace": namespace} if namespace else {})}

    def properties(self, item: dict[str, Any], path: str, name: str) -> list[dict[str, Any]]:
        declared = item.get("properties")
        if not isinstance(declared, list) or not declared:
            raise InputError(self.source, "odcs_schema", f"{path}: needs a non-empty properties list")
        return [self.field(require_mapping(entry, f"{self.source}#{path}"), path, name) for entry in declared]

    def field(self, item: dict[str, Any], parent: str, record: str) -> dict[str, Any]:
        name = item.get("name")
        if not isinstance(name, str) or not NAME.fullmatch(name):
            raise InputError(self.source, "odcs_schema", f"{parent}: property name {name!r} must use letters, digits and underscores")
        path = f"{parent}.{name}"
        custom = _custom(item, self.source)
        native = self.value(item, path, f"{record}_{name}")
        result: dict[str, Any] = {"name": name, "type": native}
        if "avroDefault" in custom:
            result["default"] = custom["avroDefault"]
            if isinstance(native, list) and custom["avroDefault"] is not None:
                result["type"] = [native[1], "null"]  # Avro reads a default with the first branch.
        elif isinstance(native, list) and custom.get("avroHasDefault") is not False:
            result["default"] = None
        if isinstance(item.get("description"), str):
            result["doc"] = item["description"]
        tags = item.get("tags") or []
        if (custom.get("pii") is True or str(item.get("classification", "")).lower() == "pii"
                or isinstance(tags, list) and any(str(tag).lower() == "pii" for tag in tags)):
            result["pii"] = True
        return result

    def value(self, item: dict[str, Any], path: str, name: str) -> Any:
        required = item.get("required", False)
        if not isinstance(required, bool):
            raise InputError(self.source, "odcs_schema", f"{path}: required must be a boolean")
        native = self.type(item, path, name)
        return native if required else ["null", native]

    def type(self, item: dict[str, Any], path: str, name: str) -> Any:
        logical = item.get("logicalType")
        physical = str(item.get("physicalType") or "").strip().lower()
        options = dict(require_mapping(item.get("logicalTypeOptions") or {}, f"{self.source}#{path}"))
        native: Any
        if "enum" in item and logical != "string":
            raise self.refuse(path, "enum is supported only for string values")
        if logical == "object":
            native = {"type": "record", **self.named(item, name), "fields": self.properties(item, path, name)}
        elif logical == "array":
            items = require_mapping(item.get("items"), f"{self.source}#{path}.items")
            native = {"type": "array", "items": self.value(items, f"{path}[]", f"{name}_item")}
        elif logical == "map":
            pair = require_mapping(item.get("map"), f"{self.source}#{path}.map")
            key = require_mapping(pair.get("key"), f"{self.source}#{path}.map.key")
            if key.get("logicalType") != "string":
                raise self.refuse(path, "only maps with string keys are supported")
            values = require_mapping(pair.get("value"), f"{self.source}#{path}.map.value")
            native = {"type": "map", "values": self.value(values, f"{path}{{}}", f"{name}_value")}
        elif logical == "string":
            native = self.string(item, path, name, physical, options)
        elif logical == "boolean":
            native = "boolean"
        elif logical == "date":
            native = {"type": "int", "logicalType": "date"}
        elif logical in ("timestamp", "time"):
            native = self.moment(logical, path, physical, options)
        elif logical in ("integer", "number"):
            native = self.number(logical, path, physical, options)
        else:
            raise self.refuse(path, f"logicalType {logical!r} is not supported; declare an ODCS logicalType")
        if options:
            # Length, range and format limits have no Avro counterpart. They stay
            # with the type, so a changed limit cannot pass as an unchanged field.
            native = {**(native if isinstance(native, dict) else {"type": native}), "valueLimits": options}
        return native

    def string(self, item: dict[str, Any], path: str, name: str, physical: str, options: dict[str, Any]) -> Any:
        if "enum" in item:
            entries = [require_mapping(entry, f"{self.source}#{path}.enum") for entry in item["enum"]]
            symbols = [entry.get("value") for entry in entries]
            if any(not isinstance(symbol, str) or not NAME.fullmatch(symbol) for symbol in symbols):
                raise self.refuse(path, "enum values must be strings of letters, digits and underscores")
            return {"type": "enum", **self.named(item, name), "symbols": symbols}
        fixed = FIXED.fullmatch(physical)
        if fixed:
            options.pop("format", None)
            return {"type": "fixed", **self.named(item, name), "size": int(fixed[1])}
        if options.get("format") == "uuid":
            options.pop("format")
            return {"type": "string", "logicalType": "uuid"}
        if physical == "bytes" or options.get("format") == "binary":
            options.pop("format", None)
            return "bytes"
        return "string"

    def moment(self, logical: str, path: str, physical: str, options: dict[str, Any]) -> Any:
        if logical == "timestamp" and (options.pop("timezone", True) is False or "ntz" in physical
                                       or "without time zone" in physical):
            raise self.refuse(path, "timestamps without a time zone are not supported; readers cannot place them in time")
        millis = "millis" in physical or re.search(r"\(3\)", physical)
        unit = "millis" if millis else "micros"
        return {"type": "int" if logical == "time" and millis else "long", "logicalType": f"{logical}-{unit}"}

    def number(self, logical: str, path: str, physical: str, options: dict[str, Any]) -> Any:
        declared = options.pop("format", None)
        decimal = DECIMAL.fullmatch(physical)
        if decimal:
            if logical == "integer" and int(decimal[2] or 0):
                raise self.refuse(path, f"physicalType {physical!r} has a fraction, but logicalType is integer")
            return {"type": "bytes", "logicalType": "decimal", "precision": int(decimal[1]), "scale": int(decimal[2] or 0)}
        if logical == "integer":
            by_format, by_physical = INTEGER_FORMATS.get(declared or ""), INTEGERS.get(physical)
            if declared is not None and by_format is None:
                raise self.refuse(path, f"integer format {declared!r} does not fit an Avro long")
            default = "int"  # The default format in ODCS is i32.
        else:
            by_format, by_physical = {"f32": "float", "f64": "double"}.get(declared or ""), FLOATS.get(physical)
            default = None
        if by_format and by_physical and by_format != by_physical:
            raise self.refuse(path, f"format {declared!r} contradicts physicalType {physical!r}")
        chosen = by_format or by_physical or default
        if chosen is None:
            raise self.refuse(path, "a number needs physicalType decimal(precision, scale) or format f32/f64")
        return chosen


def loads(text: str, name: str | None, source: str) -> avro.AvroDocument:
    """Derive one Avro record from an ODCS contract."""
    raw = parse_yaml(text, source)
    if raw.get("kind") != "DataContract" or raw.get("apiVersion") not in READABLE:
        raise UnsupportedInput(source, "odcs_schema", f"expected kind DataContract with apiVersion from {sorted(READABLE)}")
    objects = raw.get("schema")
    if not isinstance(objects, list) or not objects:
        raise InputError(source, "odcs_schema", "the contract has no schema objects")
    entries = [require_mapping(item, f"{source}#schema") for item in objects]
    chosen = [item for item in entries if name is None or item.get("name") == name]
    if len(chosen) != 1:
        names = [item.get("name") for item in entries]
        raise InputError(source, "odcs_schema", f"select exactly one schema object with schema.object; available: {names}")
    item = chosen[0]
    title = item.get("name")
    if not isinstance(title, str) or not NAME.fullmatch(title):
        raise InputError(source, "odcs_schema", f"schema object name {title!r} must use letters, digits and underscores")
    reader = _Reader(source)
    record = {"type": "record", **reader.named(item, title), "fields": reader.properties(item, title, title)}
    if isinstance(item.get("description"), str):
        record["doc"] = item["description"]
    try:
        content = json.dumps(record, allow_nan=False)
    except (TypeError, ValueError) as error:
        raise InputError(source, "odcs_schema", f"values must be JSON-compatible: {error}") from error
    return avro.loads(content, source)


# ── Writing ─────────────────────────────────────────────────────────────────


def custom(**values: Any) -> list[dict[str, Any]]:
    return [{"property": name, "value": value, "vendor": "dpm"} for name, value in values.items() if value is not None]


def _full_name(native: dict[str, Any], derived: str) -> str | None:
    full = ".".join(part for part in (native.get("namespace"), native["name"]) if part)
    return None if full == derived else full


def _write_type(native: Any, name: str) -> tuple[dict[str, Any], dict[str, Any]]:
    """ODCS keys for a type, and the custom properties needed to restore it."""
    if isinstance(native, list):
        native = next(part for part in native if not avro.is_null(part))
    if isinstance(native, dict) and isinstance(native.get("type"), (dict, list)):
        return _write_type(native["type"], name)
    kind = native["type"] if isinstance(native, dict) else native
    logical = native.get("logicalType") if isinstance(native, dict) else None
    limits = dict(native.get("valueLimits", {})) if isinstance(native, dict) else {}

    def described(logical_type: str, physical: str, extra: dict[str, Any] | None = None, **options: Any) -> dict[str, Any]:
        merged = {**options, **limits}
        return {"logicalType": logical_type, "physicalType": physical,
                **({"logicalTypeOptions": merged} if merged else {}), **(extra or {})}

    if kind == "record":
        return described("object", "record", {"properties": [_write_field(field, name) for field in native["fields"]]}), {
            "avroName": _full_name(native, name)}
    if kind == "array":
        return described("array", "array", {"items": _write_value(native["items"], f"{name}_item")}), {}
    if kind == "map":
        return described("map", "map", {"map": {
            "key": {"logicalType": "string", "physicalType": "string", "required": True},
            "value": _write_value(native["values"], f"{name}_value")}}), {}
    if kind == "enum":
        return described("string", "enum", {"enum": [{"value": symbol} for symbol in native["symbols"]]}), {
            "avroName": _full_name(native, name)}
    if logical == "decimal":
        if kind == "fixed":
            # ODCS cannot say how a decimal is stored; the value itself is unaffected.
            raise UnsupportedInput(name, "odcs_export", "decimal stored as fixed cannot be exported without loss; use bytes")
        return described("number", f"decimal({native['precision']},{native.get('scale', 0)})"), {}
    if kind == "fixed":
        return described("string", f"fixed({native['size']})", format="binary"), {"avroName": _full_name(native, name)}
    if logical == "date":
        return described("date", "date"), {}
    if logical == "uuid":
        return described("string", "string", format="uuid"), {}
    if logical and logical.startswith("timestamp"):
        return described("timestamp", logical, timezone=True), {}
    if logical:
        return described("time", logical), {}
    return {
        "string": lambda: described("string", "string"),
        "bytes": lambda: described("string", "bytes", format="binary"),
        "boolean": lambda: described("boolean", "boolean"),
        "int": lambda: described("integer", "int", format="i32"),
        "long": lambda: described("integer", "long", format="i64"),
        "float": lambda: described("number", "float", format="f32"),
        "double": lambda: described("number", "double", format="f64"),
    }[kind](), {}


def _write_value(native: Any, name: str) -> dict[str, Any]:
    keys, extra = _write_type(native, name)
    properties = custom(**extra)
    return {**keys, "required": not avro.is_nullable(native), **({"customProperties": properties} if properties else {})}


def _write_field(field: dict[str, Any], record: str) -> dict[str, Any]:
    name = field["name"]
    keys, extra = _write_type(field["type"], f"{record}_{name}")
    nullable = avro.is_nullable(field["type"])
    result = {"name": name, **keys, "required": not nullable}
    if field.get("doc"):
        result["description"] = field["doc"]
    properties = custom(**extra, pii=True if field.get("pii") is True else None)
    if "default" in field and not (nullable and field["default"] is None):
        properties.append({"property": "avroDefault", "value": field["default"], "vendor": "dpm"})
    elif nullable and "default" not in field:
        properties += custom(avroHasDefault=False)
    return {**result, **({"customProperties": properties} if properties else {})}


def schema_object(document: avro.AvroDocument, name: str) -> dict[str, Any]:
    """One ODCS schema object that ``loads`` turns back into the same record."""
    raw = document.raw
    result: dict[str, Any] = {"name": name, "logicalType": "object", "physicalType": "record"}
    if raw.get("doc"):
        result["description"] = raw["doc"]
    result["properties"] = [_write_field(field, name) for field in raw["fields"]]
    properties = custom(avroName=_full_name(raw, name))
    return {**result, **({"customProperties": properties} if properties else {})}
