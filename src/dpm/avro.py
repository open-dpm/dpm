"""Native Apache Avro validation and reader/writer checks for DPM's verified profile.

File I/O belongs to Source. Other schema formats are converted to this profile.
"""

from __future__ import annotations

import copy
import json
import math
import warnings
from dataclasses import dataclass
from typing import Any

import avro
import avro.compatibility
import avro.errors
import avro.schema

from dpm.lib.inputs import InputError, UnsupportedInput, parse_json_value, schema_fields

PROFILE = "dpm-avro-v2"
VERSION = avro.__version__
PRIMITIVES = {"string", "boolean", "int", "long", "float", "double", "bytes"}
NUMBERS = {"int", "long", "float", "double"}
NAMED = {"record", "enum", "fixed"}
LOGICAL = {
    "date": {"int"},
    "time-millis": {"int"},
    "time-micros": {"long"},
    "timestamp-millis": {"long"},
    "timestamp-micros": {"long"},
    "decimal": {"bytes", "fixed"},
    "uuid": {"string"},
}
TIMESTAMPS = {"timestamp-millis", "timestamp-micros"}
MAX_DEPTH = 32


def is_null(native_type: Any) -> bool:
    return native_type == "null" or isinstance(native_type, dict) and native_type.get("type") == "null"


def is_nullable(native_type: Any) -> bool:
    """Avro nullability depends on union branches, never default or required."""
    return isinstance(native_type, list) and any(is_null(item) for item in native_type)


def logical_type(native_type: Any) -> str | None:
    if isinstance(native_type, list):
        return next((logical_type(item) for item in native_type if not is_null(item)), None)
    return native_type.get("logicalType") if isinstance(native_type, dict) else None


def value_type(native_type: Any) -> Any:
    """The declared type behind a nullable union and an annotated primitive."""
    if isinstance(native_type, list):
        values = [item for item in native_type if not is_null(item)]
        return value_type(values[0]) if len(values) == 1 else None
    if isinstance(native_type, dict) and isinstance(native_type.get("type"), (dict, list)):
        return value_type(native_type["type"])
    return native_type


def kind(native_type: Any) -> str | None:
    """Avro type name behind a nullable union, e.g. ``bytes`` for a decimal."""
    declared = value_type(native_type)
    return declared.get("type") if isinstance(declared, dict) else declared


def value_limits(native_type: Any) -> Any:
    """Length, range and format limits carried over from ODCS."""
    declared = value_type(native_type)
    return declared.get("valueLimits") if isinstance(declared, dict) else None


def is_numeric(native_type: Any) -> bool:
    """A quantity: a plain number or a decimal, but not a date or timestamp."""
    logical = logical_type(native_type)
    return logical == "decimal" or logical is None and kind(native_type) in NUMBERS


def logical_identity(native_type: Any) -> tuple[Any, ...] | None:
    """Annotation with the parameters that change how stored bytes are read."""
    declared = value_type(native_type)
    if not isinstance(declared, dict) or "logicalType" not in declared:
        return None
    if declared["logicalType"] == "decimal":
        return "decimal", declared.get("precision"), declared.get("scale", 0)
    return (declared["logicalType"],)


def _default_matches(native_type: Any, value: Any) -> bool:
    """Validate JSON defaults against native rules, without bool-as-int."""
    if isinstance(native_type, list):
        return any(_default_matches(branch, value) for branch in native_type)
    name = native_type.get("type") if isinstance(native_type, dict) else native_type
    if isinstance(name, (dict, list)):
        return _default_matches(name, value)
    if name in NUMBERS and isinstance(value, bool):
        return False
    if name in ("float", "double") and isinstance(value, (int, float)):
        try:
            if not math.isfinite(value):
                return False
        except (OverflowError, ValueError):
            return False
    if name in ("bytes", "fixed"):
        return (isinstance(value, str) and all(ord(character) <= 255 for character in value)
                and (name == "bytes" or len(value) == native_type.get("size")))
    if name == "enum":
        return isinstance(value, str) and value in native_type.get("symbols", [])
    if name == "array":
        return isinstance(value, list) and all(_default_matches(native_type["items"], item) for item in value)
    if name == "map":
        return isinstance(value, dict) and all(_default_matches(native_type["values"], item) for item in value.values())
    if name == "record":
        return isinstance(value, dict) and all(
            _default_matches(field["type"], value[field["name"]]) if field["name"] in value else "default" in field
            for field in native_type["fields"])
    if name not in PRIMITIVES | {"null"}:
        return True  # An unknown type name is rejected by the native parser or the profile.
    return bool(avro.schema.PrimitiveSchema(name).validate(value))


def _integer_for_floating(native_type: Any, value: Any) -> bool:
    """The native reader refuses JSON integers for float/double at any depth."""
    if isinstance(native_type, list):
        native_type = native_type[0]
    name = native_type.get("type") if isinstance(native_type, dict) else native_type
    if isinstance(name, (dict, list)):
        return _integer_for_floating(name, value)
    if name in ("float", "double"):
        return type(value) is int
    if name == "array" and isinstance(value, list):
        return any(_integer_for_floating(native_type["items"], item) for item in value)
    if name == "map" and isinstance(value, dict):
        return any(_integer_for_floating(native_type["values"], item) for item in value.values())
    if name == "record" and isinstance(value, dict):
        return any(_integer_for_floating(field["type"], value[field["name"]])
                   for field in native_type["fields"] if field["name"] in value)
    return False


def _profile_field(field: dict[str, Any], path: str, problems: list[str], source: str, depth: int) -> None:
    native_type = field["type"]
    _profile_type(native_type, path, problems, source, depth)
    if "aliases" in field:
        problems.append(f"{path}: field aliases are outside the verified reader profile")
    if "default" not in field:
        return
    if not _default_matches(native_type, field["default"]):
        raise InputError(source, "avro_default", f"invalid JSON default for field {path!r}")
    if isinstance(native_type, list) and not _default_matches(native_type[0], field["default"]):
        problems.append(f"{path}: a default for a later union branch is not supported by native DatumReader")
    elif _integer_for_floating(native_type, field["default"]):
        problems.append(f"{path}: integer JSON defaults for float/double are unsupported by native DatumReader; use a floating JSON value")


def _profile_type(native_type: Any, path: str, problems: list[str], source: str = "Avro schema", depth: int = 0) -> None:
    if depth > MAX_DEPTH:
        problems.append(f"{path}: nesting deeper than {MAX_DEPTH} levels is unsupported")
        return
    if isinstance(native_type, list):
        nonnull = [part for part in native_type if not is_null(part)]
        if any(isinstance(part, dict) and is_null(part) and "logicalType" in part for part in native_type):
            problems.append(f"{path}: logical annotations on null are unsupported")
        if len(native_type) != 2 or len(nonnull) != 1:
            problems.append(f"{path}: only a two-branch nullable union is supported")
            return
        _profile_type(nonnull[0], path, problems, source, depth + 1)
        return
    if not isinstance(native_type, dict):
        if native_type not in PRIMITIVES:
            problems.append(f"{path}: unsupported field type {native_type!r}; declare a repeated named type in place")
        return
    name = native_type.get("type")
    if "logicalType" in native_type:
        logical = native_type["logicalType"]
        if not isinstance(logical, str) or not isinstance(name, str) or name not in LOGICAL.get(logical, ()):
            problems.append(f"{path}: unsupported logicalType {logical!r}; no primitive fallback")
        elif logical == "decimal":
            precision, scale = native_type.get("precision"), native_type.get("scale", 0)
            if (type(precision) is not int or type(scale) is not int or not 0 <= scale <= precision
                    or precision < 1):
                raise InputError(source, "avro_schema", f"{path}: decimal needs integer precision >= 1 and scale from 0 to precision")
            # The largest signed value of the declared size bounds the precision.
            if name == "fixed" and precision > len(str(2 ** (8 * native_type["size"] - 1) - 1)) - 1:
                raise InputError(source, "avro_schema", f"{path}: decimal precision does not fit fixed size")
    if "aliases" in native_type:
        problems.append(f"{path}: aliases are outside the verified reader profile")
    if isinstance(name, (dict, list)):
        _profile_type(name, path, problems, source, depth + 1)
    elif name == "array":
        _profile_type(native_type["items"], f"{path}[]", problems, source, depth + 1)
    elif name == "map":
        _profile_type(native_type["values"], f"{path}{{}}", problems, source, depth + 1)
    elif name == "record":
        for field in native_type["fields"]:
            _profile_field(field, f"{path}.{field['name']}", problems, source, depth + 1)
    elif name == "enum":
        if "default" in native_type:
            problems.append(f"{path}: an enum default is ignored by native DatumReader")
    elif name != "fixed" and name not in PRIMITIVES:
        problems.append(f"{path}: unsupported field type {name!r}")


def flatten(fields: list[dict[str, Any]], prefix: str = "") -> dict[str, dict[str, Any]]:
    """Every declared field by path, so nested edits follow the top-level rules.

    ``shape`` is the field's own declaration: nested record fields are replaced
    by a marker because they have entries of their own.
    """
    result: dict[str, dict[str, Any]] = {}

    def shape(native_type: Any, path: str) -> Any:
        if isinstance(native_type, list):
            return [shape(part, path) for part in native_type]
        if not isinstance(native_type, dict):
            return native_type
        name = native_type.get("type")
        if isinstance(name, (dict, list)):
            return shape(name, path)
        if name == "record":
            result.update(flatten(native_type["fields"], f"{path}."))
            return {"type": "record", "name": native_type.get("name")}
        inner = dict(native_type)
        if name == "array":
            inner["items"] = shape(native_type["items"], f"{path}[]")
        elif name == "map":
            inner["values"] = shape(native_type["values"], f"{path}{{}}")
        return inner

    for field in fields:
        path = prefix + field["name"]
        result[path] = {**field, "shape": shape(field["type"], path)}
    return result


def _reading_problems(writer: Any, reader: Any, path: str) -> list[str]:
    """Differences the native checker accepts although values cannot be read safely.

    Each rule is backed by a binary fixture in tests/test_avro.py.
    """
    if is_null(writer) or is_null(reader):
        return []
    if logical_identity(writer) != logical_identity(reader):
        return [f"{path}: logical type differs: {logical_identity(writer)} -> {logical_identity(reader)}"]
    old, new = kind(writer), kind(reader)
    old_type, new_type = value_type(writer), value_type(reader)
    if {old, new} == {"string", "bytes"}:
        return [f"{path}: native DatumReader does not convert {old} to {new}"]
    if old != new:
        return []  # Remaining kind changes are decided by the native checker.
    if old == "enum":
        missing = [item for item in old_type["symbols"] if item not in new_type["symbols"]]
        return [f"{path}: reader does not know enum symbols {missing}"] if missing else []
    if old in ("array", "map"):
        key, mark = ("items", "[]") if old == "array" else ("values", "{}")
        before, after = old_type[key], new_type[key]
        if kind(before) != kind(after):
            return [f"{path}{mark}: native DatumReader does not promote {kind(before)} to {kind(after)}"]
        return _reading_problems(before, after, path + mark)
    if old == "record":
        return _record_problems(old_type["fields"], new_type["fields"], path + ".")
    return []


def _record_problems(writer: list[dict[str, Any]], reader: list[dict[str, Any]], prefix: str = "") -> list[str]:
    written = {field["name"]: field for field in writer}
    return [problem for field in reader if field["name"] in written
            for problem in _reading_problems(written[field["name"]]["type"], field["type"], prefix + field["name"])]


@dataclass(frozen=True)
class AvroDocument:
    raw: dict[str, Any]
    native: avro.schema.RecordSchema
    source: str
    profile_problems: tuple[str, ...]

    @property
    def fields(self) -> list[dict[str, Any]]:
        return copy.deepcopy(self.raw["fields"])

    def require_supported(self) -> AvroDocument:
        if self.profile_problems:
            raise UnsupportedInput(self.source, "avro_profile", "; ".join(self.profile_problems))
        return self


def loads(content: str, source: str = "Avro schema", *, supported: bool = True) -> AvroDocument:
    """Keep the complete native schema; validity and supported profile are separate."""
    if VERSION != "1.12.2":
        raise UnsupportedInput(source, "avro_engine", f"verified engine is Apache Avro 1.12.2; installed {VERSION}")
    raw = parse_json_value(content, source)
    if raw == []:
        raise InputError(source, "avro_schema", "an Avro union cannot be empty")
    if isinstance(raw, dict) and raw.get("type") == "record":
        schema_fields(raw, source)
    try:
        with warnings.catch_warnings():
            # Unknown logical annotations are inspected below, not accepted via
            # the library's warned fallback to the underlying primitive.
            warnings.simplefilter("ignore", avro.errors.IgnoredLogicalType)
            native = avro.schema.parse(json.dumps(raw, allow_nan=False))
    except (avro.errors.AvroException, ValueError, TypeError) as error:
        raise InputError(source, "avro_schema", str(error)) from error
    if not isinstance(native, avro.schema.RecordSchema):
        raise UnsupportedInput(source, "avro_profile", "only a top-level Avro record is supported")
    problems: list[str] = []
    if "logicalType" in raw:
        problems.append("logical annotations on the record are outside the verified profile")
    if "aliases" in raw:
        problems.append("record aliases are outside the verified reader profile")
    for field in raw["fields"]:
        _profile_field(field, field["name"], problems, source, 0)
    document = AvroDocument(raw, native, str(source), tuple(problems))
    return document.require_supported() if supported else document


@dataclass(frozen=True)
class PairResult:
    writer: str
    reader: str
    status: str
    messages: tuple[str, ...]
    locations: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return {"writer": self.writer, "reader": self.reader, "status": self.status,
                "messages": list(self.messages), "locations": list(self.locations),
                "engine": f"Apache Avro {VERSION}", "profile": PROFILE}


def check_pair(writer: AvroDocument, reader: AvroDocument) -> PairResult:
    """Check writer -> reader with native compatibility AND runtime name matching."""
    writer.require_supported()
    reader.require_supported()
    result = avro.compatibility.ReaderWriterCompatibilityChecker().get_compatibility(reader.native, writer.native)
    messages = set(result.messages)
    compatible = result.compatibility is avro.compatibility.SchemaCompatibilityType.compatible
    # Native checker compares unqualified record names, DatumReader matches the
    # full name. Both must agree before DPM can report a supported reading pair.
    if not reader.native.match(writer.native):
        compatible = False
        messages.add(f"native DatumReader fullname mismatch: {writer.native.fullname} -> {reader.native.fullname}")
    differences = _record_problems(writer.raw["fields"], reader.raw["fields"])
    if differences:
        compatible = False
        messages.update(differences)
    return PairResult(writer.source, reader.source, "compatible" if compatible else "incompatible",
                      tuple(sorted(messages)), tuple(sorted(result.locations)))


def check_types(writer_type: Any, reader_type: Any) -> bool:
    """Conformance: product writes, canonical reads, with logical identity policy."""
    problems: list[str] = []
    _profile_type(writer_type, "product field", problems)
    _profile_type(reader_type, "canonical field", problems)
    if problems:
        raise UnsupportedInput("conformance field", "avro_profile", "; ".join(problems))
    if _reading_problems(writer_type, reader_type, "field"):
        return False
    writer = avro.schema.make_avsc_object(writer_type)
    reader = avro.schema.make_avsc_object(reader_type)
    result = avro.compatibility.ReaderWriterCompatibilityChecker().get_compatibility(reader, writer)
    return result.compatibility is avro.compatibility.SchemaCompatibilityType.compatible


def compare(old: AvroDocument, new: AvroDocument) -> dict[str, Any]:
    backward, forward = check_pair(old, new), check_pair(new, old)
    return {"backward": backward.to_dict(), "forward": forward.to_dict(),
            "status": "compatible" if backward.status == forward.status == "compatible" else "incompatible",
            "required_directions": ["old_writer_new_reader", "new_writer_old_reader"],
            "business_semantics": "not_evaluated"}
