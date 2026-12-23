"""Schema changes that readers accept but an existing Iceberg table cannot follow."""

import json

import pytest
import yaml

from dpm import avro, iceberg
from dpm.lib.inputs import InputError

TABLE = iceberg.Table("shop.orders", 2)


def table(text):
    return iceberg.table(yaml.safe_load(text), "x")


def money(precision, scale=2):
    return {"type": "bytes", "logicalType": "decimal", "precision": precision, "scale": scale}


def fields(*items):
    raw = {"type": "record", "name": "Order", "fields": [{"name": "id", "type": "string"}, *items]}
    return avro.loads(json.dumps(raw)).fields


def problems(old, new, version=2):
    table = iceberg.Table("shop.orders", version)
    return iceberg.compare(table, table, fields(*old), fields(*new))["problems"]


def nested(native, wrap):
    if wrap == "list":
        return {"type": "array", "items": native}
    if wrap == "map":
        return {"type": "map", "values": native}
    if wrap == "struct":
        return {"type": "record", "name": "Inner", "fields": [{"name": "value", "type": native}]}
    return native


@pytest.mark.parametrize("wrap", ["column", "list", "map", "struct"])
@pytest.mark.parametrize("old,new,allowed", [
    ("int", "long", True), ("float", "double", True), (money(10), money(18), True),
    ("string", {"type": "enum", "name": "E", "symbols": ["a"]}, True),
    ("long", "int", False), ("double", "float", False), ("int", "double", False), ("int", "string", False),
    (money(18), money(10), False), (money(10, 2), money(18, 3), False), ("double", money(18), False),
    ("string", "bytes", False), ("long", {"type": "long", "logicalType": "timestamp-micros"}, False),
    ("int", {"type": "int", "logicalType": "date"}, False), ({"type": "int", "logicalType": "date"}, "long", False),
    ("string", ["null", "string"], True), (["null", "string"], "string", False),
])
def test_type_promotions_of_the_specification(old, new, allowed, wrap):
    found = problems([{"name": "x", "type": nested(old, wrap)}], [{"name": "x", "type": nested(new, wrap)}])
    assert (found == []) == allowed, found


@pytest.mark.parametrize("field,v2,v3", [
    ({"name": "x", "type": ["null", "string"], "default": None}, True, True),
    ({"name": "x", "type": "string"}, False, False),
    ({"name": "x", "type": ["string", "null"], "default": "web"}, False, True),
    ({"name": "x", "type": "string", "default": "web"}, False, True),
    ({"name": "x", "type": {"type": "array", "items": "string"}, "default": []}, False, False),
])
def test_added_columns(field, v2, v3):
    assert (problems([], [field], 2) == []) == v2
    assert (problems([], [field], 3) == []) == v3


def test_a_rename_is_a_lost_column_for_sinks_that_match_by_name():
    found = problems([{"name": "total", "type": "long"}], [{"name": "amount", "type": "long"}])
    assert len(found) == 2 and "total" in found[0] and "disappear" in found[0]


def test_a_separate_table_is_not_altered():
    result = iceberg.compare(TABLE, iceberg.Table("shop.orders_v2", 2), fields({"name": "x", "type": "int"}), fields())
    assert result["status"] == "not_applicable" and "separate table" in result["reason"]
    assert iceberg.compare(None, TABLE, fields(), fields())["status"] == "not_applicable"
    assert iceberg.compare(iceberg.Table("a", 3), iceberg.Table("a", 2), fields(), fields())["status"] == "failed"


def test_declared_table():
    assert table("iceberg: {namespace: [lake, shop], table: orders, format_version: 3}") == iceberg.Table("lake.shop.orders", 3)
    assert table("iceberg: {namespace: shop, table: orders}") == TABLE
    assert table("partitioning: {}") is None and table("iceberg: {format_version: 2}") is None
    assert table("iceberg: {catalog: {table: orders}, namespace: [shop]}") == TABLE  # 0.3 template
    for text in ("iceberg: {table: a, namespace: 1}", "iceberg: {table: a, format_version: 4}", "iceberg: []"):
        with pytest.raises(InputError):
            table(text)


def test_precision_beyond_the_table_format():
    assert iceberg.representation(fields({"name": "x", "type": money(38)})) == []
    found = iceberg.representation(fields({"name": "x", "type": {"type": "array", "items": ["null", money(39)]}}))
    assert len(found) == 1 and "38" in found[0]
