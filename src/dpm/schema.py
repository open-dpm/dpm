"""Logical schema normalization and format-specific schema adapters."""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from typing import Any, Literal, Protocol


class SchemaError(ValueError):
    """Raised when a native schema cannot be normalized without losing semantics."""


@dataclass(frozen=True)
class LogicalField:
    name: str
    type: str
    nullable: bool = False
    has_default: bool = False
    default: Any = None
    doc: str | None = None
    native_id: int | None = None
    classifications: frozenset[str] = frozenset()
    properties: dict[str, str] = field(default_factory=dict)


@dataclass(frozen=True)
class LogicalSchema:
    source_format: str
    fields: tuple[LogicalField, ...]
    source_digest: str
    name: str | None = None
    schema_id: int | None = None


class SchemaAdapter(Protocol):
    source_format: str

    def loads(self, content: str | bytes) -> LogicalSchema:
        """Parse and normalize one immutable schema document."""
        ...


def _digest(content: str | bytes) -> str:
    raw = content.encode("utf-8") if isinstance(content, str) else content
    return hashlib.sha256(raw).hexdigest()


def _load_json(content: str | bytes) -> dict[str, Any]:
    try:
        value = json.loads(content)
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise SchemaError(f"Invalid schema JSON: {exc}") from exc
    if not isinstance(value, dict):
        raise SchemaError("Schema root must be a JSON object")
    return value


def _field_list(schema: dict[str, Any]) -> list[dict[str, Any]]:
    fields = schema.get("fields")
    if not isinstance(fields, list) or not fields:
        raise SchemaError("Schema must contain a non-empty fields array")
    if not all(isinstance(item, dict) for item in fields):
        raise SchemaError("Every schema field must be a JSON object")
    return fields


class AvroSchemaAdapter:
    source_format = "avro"

    _PRIMITIVES = {
        "boolean": "boolean",
        "bytes": "bytes",
        "double": "float64",
        "float": "float32",
        "int": "int32",
        "long": "int64",
        "string": "string",
    }

    def loads(self, content: str | bytes) -> LogicalSchema:
        schema = _load_json(content)
        if schema.get("type") != "record":
            raise SchemaError("Only Avro record schemas are supported")
        name = schema.get("name")
        if not isinstance(name, str) or not name:
            raise SchemaError("Avro record schema must have a name")
        fields = tuple(self._field(item) for item in _field_list(schema))
        return LogicalSchema(
            source_format=self.source_format,
            fields=fields,
            source_digest=_digest(content),
            name=name,
        )

    def _field(self, schema: dict[str, Any]) -> LogicalField:
        name = schema.get("name")
        if not isinstance(name, str) or not name:
            raise SchemaError("Every Avro field must have a name")
        if "type" not in schema:
            raise SchemaError(f"Avro field {name!r} has no type")
        normalized, nullable, properties = self._type(schema["type"])
        classifications = frozenset(
            key for key in ("pii",) if schema.get(key) is True
        )
        return LogicalField(
            name=name,
            type=normalized,
            nullable=nullable,
            has_default="default" in schema,
            default=schema.get("default"),
            doc=schema.get("doc") if isinstance(schema.get("doc"), str) else None,
            classifications=classifications,
            properties=properties,
        )

    def _type(self, native: Any) -> tuple[str, bool, dict[str, str]]:
        if isinstance(native, list):
            non_null = [item for item in native if item != "null"]
            if len(non_null) != 1 or len(native) != 2 or "null" not in native:
                raise SchemaError(f"Unsupported Avro union: {native!r}")
            normalized, _, properties = self._type(non_null[0])
            return normalized, True, properties
        if isinstance(native, str):
            if native == "null":
                raise SchemaError("A standalone Avro null field is not supported")
            try:
                return self._PRIMITIVES[native], False, {}
            except KeyError as exc:
                raise SchemaError(f"Unsupported Avro type: {native!r}") from exc
        if isinstance(native, dict):
            base = native.get("type")
            logical = native.get("logicalType")
            if base == "long" and logical == "timestamp-millis":
                return "timestamp", False, {"precision": "millis", "timezone": "UTC"}
            if base == "long" and logical == "timestamp-micros":
                return "timestamp", False, {"precision": "micros", "timezone": "UTC"}
            if logical == "decimal":
                return "decimal", False, {"precision": str(native["precision"]), "scale": str(native.get("scale", 0))}
            if logical is not None:
                raise SchemaError(f"Unsupported Avro logical type: {logical!r}")
            return self._type(base)
        raise SchemaError(f"Unsupported Avro type value: {native!r}")


class IcebergSchemaAdapter:
    source_format = "iceberg"

    _PRIMITIVES = {
        "boolean": "boolean",
        "binary": "bytes",
        "double": "float64",
        "float": "float32",
        "int": "int32",
        "long": "int64",
        "string": "string",
        "date": "date",
        "timestamp": "timestamp",
        "timestamptz": "timestamp",
    }

    def loads(self, content: str | bytes) -> LogicalSchema:
        schema = _load_json(content)
        if schema.get("type") != "struct":
            raise SchemaError("Only Iceberg struct schemas are supported")
        schema_id = schema.get("schema-id")
        if not isinstance(schema_id, int) or isinstance(schema_id, bool):
            raise SchemaError("Iceberg schema must have an integer schema-id")
        fields = tuple(self._field(item) for item in _field_list(schema))
        return LogicalSchema(
            source_format=self.source_format,
            fields=fields,
            source_digest=_digest(content),
            schema_id=schema_id,
        )

    def _field(self, schema: dict[str, Any]) -> LogicalField:
        name = schema.get("name")
        native_id = schema.get("id")
        required = schema.get("required")
        if not isinstance(name, str) or not name:
            raise SchemaError("Every Iceberg field must have a name")
        if not isinstance(native_id, int) or isinstance(native_id, bool):
            raise SchemaError(f"Iceberg field {name!r} must have an integer id")
        if not isinstance(required, bool):
            raise SchemaError(f"Iceberg field {name!r} must have a boolean required flag")
        native_type = schema.get("type")
        if not isinstance(native_type, str):
            raise SchemaError(f"Unsupported Iceberg type for field {name!r}: {native_type!r}")
        try:
            normalized = self._PRIMITIVES[native_type]
        except KeyError as exc:
            raise SchemaError(f"Unsupported Iceberg type: {native_type!r}") from exc
        properties = {"precision": "micros"}
        if native_type == "timestamptz":
            properties["timezone"] = "UTC"
        return LogicalField(
            name=name,
            type=normalized,
            nullable=not required,
            doc=schema.get("doc") if isinstance(schema.get("doc"), str) else None,
            native_id=native_id,
            properties=properties,
        )


ChangeKind = Literal["added", "removed", "renamed", "type_changed", "nullability_changed"]


@dataclass(frozen=True)
class SchemaChange:
    kind: ChangeKind
    before: LogicalField | None
    after: LogicalField | None


def diff_schemas(before: LogicalSchema, after: LogicalSchema) -> list[SchemaChange]:
    """Report structural changes without classifying consumer compatibility."""
    use_ids = before.source_format == after.source_format == "iceberg"
    before_fields = {
        field.native_id if use_ids else field.name: field for field in before.fields
    }
    after_fields = {
        field.native_id if use_ids else field.name: field for field in after.fields
    }
    changes: list[SchemaChange] = []
    for identity in sorted(set(before_fields) | set(after_fields), key=str):
        old = before_fields.get(identity)
        new = after_fields.get(identity)
        if old is None and new is not None:
            changes.append(SchemaChange("added", None, new))
            continue
        if new is None and old is not None:
            changes.append(SchemaChange("removed", old, None))
            continue
        if old is None or new is None:
            continue
        if old.name != new.name:
            changes.append(SchemaChange("renamed", old, new))
        if old.type != new.type or old.properties != new.properties:
            changes.append(SchemaChange("type_changed", old, new))
        if old.nullable != new.nullable:
            changes.append(SchemaChange("nullability_changed", old, new))
    return changes


_ADAPTERS: dict[str, SchemaAdapter] = {
    "avro": AvroSchemaAdapter(),
    "iceberg": IcebergSchemaAdapter(),
}


def load_schema(content: str | bytes, source_format: str) -> LogicalSchema:
    try:
        adapter = _ADAPTERS[source_format]
    except KeyError as exc:
        raise SchemaError(f"Unsupported schema format: {source_format!r}") from exc
    return adapter.loads(content)
