"""Native Apache Avro validation and reader/writer checks for DPM's demo profile.

File I/O belongs to Source. The format-neutral prototype in dpm.schema remains
independent; its normalized representation is not a compatibility oracle.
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

PROFILE = "dpm-avro-demo-v1"
VERSION = avro.__version__
PRIMITIVES = {"string", "int", "long", "double"}


def _is_null(native_type: Any) -> bool:
    return native_type == "null" or isinstance(native_type, dict) and native_type.get("type") == "null"


def is_nullable(native_type: Any) -> bool:
    """Avro nullability depends on union branches, never default or required."""
    return isinstance(native_type, list) and any(_is_null(item) for item in native_type)


def logical_type(native_type: Any) -> str | None:
    if isinstance(native_type, list):
        return next((logical_type(item) for item in native_type if not _is_null(item)), None)
    return native_type.get("logicalType") if isinstance(native_type, dict) else None


def _default_matches(native_type: Any, value: Any) -> bool:
    """Validate JSON defaults against native primitive rules, without bool-as-int."""
    if isinstance(native_type, list):
        return any(_default_matches(branch, value) for branch in native_type)
    kind = native_type.get("type") if isinstance(native_type, dict) else native_type
    if kind in ("int", "long", "float", "double") and isinstance(value, bool):
        return False
    if kind in ("float", "double") and isinstance(value, (int, float)):
        try:
            if not math.isfinite(value):
                return False
        except (OverflowError, ValueError):
            return False
    if kind == "bytes":
        return isinstance(value, str) and all(ord(character) <= 255 for character in value)
    if kind not in PRIMITIVES | {"null", "boolean", "float"}:
        return True  # Valid complex types are handled by the profile refusal.
    return bool(avro.schema.PrimitiveSchema(kind).validate(value))


def _profile_type(native_type: Any, path: str, problems: list[str]) -> None:
    if isinstance(native_type, list):
        nonnull = [part for part in native_type if not _is_null(part)]
        if any(isinstance(part, dict) and _is_null(part) and "logicalType" in part for part in native_type):
            problems.append(f"{path}: logical annotations on null are unsupported")
        if len(native_type) != 2 or len(nonnull) != 1:
            problems.append(f"{path}: only a two-branch nullable union is supported")
            return
        _profile_type(nonnull[0], path, problems)
        return
    if isinstance(native_type, dict):
        logical = native_type.get("logicalType")
        if "logicalType" in native_type and (logical != "timestamp-millis" or native_type.get("type") != "long"):
            problems.append(f"{path}: unsupported logicalType {logical!r}; no primitive fallback")
        if "aliases" in native_type:
            problems.append(f"{path}: aliases are outside the verified reader profile")
        native_type = native_type.get("type")
    if not isinstance(native_type, str) or native_type not in PRIMITIVES:
        problems.append(f"{path}: unsupported field type {native_type!r}")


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
        name, native_type = field["name"], field["type"]
        if "default" in field and not _default_matches(native_type, field["default"]):
            raise InputError(source, "avro_default", f"invalid JSON default for field {name!r}")
        _profile_type(native_type, name, problems)
        if "aliases" in field:
            problems.append(f"{name}: field aliases are outside the verified reader profile")
        if "default" in field and isinstance(native_type, list) and not _default_matches(native_type[0], field["default"]):
            problems.append(f"{name}: a default for a later union branch is not supported by native DatumReader")
        effective = native_type[0] if isinstance(native_type, list) else native_type
        effective = effective.get("type") if isinstance(effective, dict) else effective
        if effective == "double" and type(field.get("default")) is int:
            problems.append(f"{name}: integer JSON defaults for double are unsupported by native DatumReader; use a floating JSON value")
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
    return PairResult(writer.source, reader.source, "compatible" if compatible else "incompatible",
                      tuple(sorted(messages)), tuple(sorted(result.locations)))


def check_types(writer_type: Any, reader_type: Any) -> bool:
    """Conformance: product writes, canonical reads, with logical identity policy."""
    problems: list[str] = []
    _profile_type(writer_type, "product field", problems)
    _profile_type(reader_type, "canonical field", problems)
    if problems:
        raise UnsupportedInput("conformance field", "avro_profile", "; ".join(problems))
    if logical_type(writer_type) != logical_type(reader_type):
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
