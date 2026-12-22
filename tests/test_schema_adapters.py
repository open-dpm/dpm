"""Contract tests for logical schema adapters and structural diffs."""

import json
from pathlib import Path

import pytest

from dpm.schema import SchemaError, diff_schemas, load_schema

EXAMPLES = Path(__file__).parent.parent / "examples"


def test_avro_adapter_loads_current_catalog():
    paths = sorted(EXAMPLES.rglob("schema.avsc"))
    schemas = [load_schema(path.read_bytes(), "avro") for path in paths]

    assert len(paths) == 17
    assert len(schemas) == 17
    assert all(schema.source_format == "avro" for schema in schemas)
    assert all(len(schema.source_digest) == 64 for schema in schemas)


def test_avro_adapter_preserves_nullability_and_timestamp_semantics():
    schema = load_schema((EXAMPLES / "orders/orders/schema.avsc").read_bytes(), "avro")
    fields = {field.name: field for field in schema.fields}

    assert fields["total_amount"].type == "decimal"
    assert fields["total_amount"].properties == {"precision": "18", "scale": "2"}
    assert fields["total_amount"].nullable is False
    assert fields["placed_at"].type == "timestamp"
    assert fields["placed_at"].properties == {"precision": "millis", "timezone": "UTC"}
    assert fields["status"].type == "string"
    assert fields["status"].nullable is True
    assert fields["status"].has_default is True
    assert fields["status"].default is None


def test_avro_adapter_preserves_manual_pii_classification():
    content = json.dumps(
        {
            "type": "record",
            "name": "Customer",
            "fields": [{"name": "email", "type": "string", "pii": True}],
        }
    )

    schema = load_schema(content, "avro")

    assert schema.fields[0].classifications == frozenset({"pii"})


@pytest.mark.parametrize(
    "native_type",
    [
        "unknown",
        {"type": "array", "items": "string"},
        ["null", "string", "int"],
        {"type": "long", "logicalType": "local-timestamp-millis"},
    ],
)
def test_avro_adapter_rejects_unsupported_types(native_type):
    content = json.dumps(
        {"type": "record", "name": "Probe", "fields": [{"name": "x", "type": native_type}]}
    )

    with pytest.raises(SchemaError):
        load_schema(content, "avro")


def iceberg_document(fields):
    return json.dumps({"type": "struct", "schema-id": 1, "fields": fields})


def test_iceberg_adapter_preserves_ids_and_required_flags():
    schema = load_schema(
        iceberg_document(
            [
                {"id": 1, "name": "order_id", "required": True, "type": "string"},
                {"id": 2, "name": "total_amount", "required": True, "type": "double"},
                {"id": 3, "name": "status", "required": False, "type": "string"},
                {"id": 4, "name": "placed_at", "required": True, "type": "timestamptz"},
            ]
        ),
        "iceberg",
    )
    fields = {field.name: field for field in schema.fields}

    assert schema.schema_id == 1
    assert fields["order_id"].native_id == 1
    assert fields["order_id"].nullable is False
    assert fields["total_amount"].type == "float64"
    assert fields["status"].nullable is True
    assert fields["placed_at"].type == "timestamp"
    assert fields["placed_at"].properties == {"precision": "micros", "timezone": "UTC"}


def test_iceberg_diff_uses_field_ids_and_does_not_claim_compatibility():
    before = load_schema(
        iceberg_document(
            [
                {"id": 1, "name": "order_id", "required": True, "type": "string"},
                {"id": 2, "name": "amount", "required": True, "type": "int"},
                {"id": 3, "name": "status", "required": False, "type": "string"},
            ]
        ),
        "iceberg",
    )
    after = load_schema(
        iceberg_document(
            [
                {"id": 1, "name": "order_key", "required": True, "type": "string"},
                {"id": 2, "name": "amount", "required": False, "type": "long"},
                {"id": 4, "name": "currency", "required": True, "type": "string"},
            ]
        ),
        "iceberg",
    )

    changes = diff_schemas(before, after)

    assert [change.kind for change in changes] == [
        "renamed",
        "type_changed",
        "nullability_changed",
        "removed",
        "added",
    ]
    assert changes[0].before.native_id == changes[0].after.native_id == 1


def test_avro_rename_is_removal_and_addition_without_field_ids():
    before = load_schema(
        json.dumps(
            {"type": "record", "name": "Order", "fields": [{"name": "order_id", "type": "string"}]}
        ),
        "avro",
    )
    after = load_schema(
        json.dumps(
            {"type": "record", "name": "Order", "fields": [{"name": "order_key", "type": "string"}]}
        ),
        "avro",
    )

    assert [change.kind for change in diff_schemas(before, after)] == ["removed", "added"]


def test_unknown_format_and_malformed_json_fail():
    with pytest.raises(SchemaError, match="Unsupported schema format"):
        load_schema("{}", "protobuf")
    with pytest.raises(SchemaError, match="Invalid schema JSON"):
        load_schema("not-json", "avro")
    with pytest.raises(SchemaError, match="root must be a JSON object"):
        load_schema("[]", "iceberg")
