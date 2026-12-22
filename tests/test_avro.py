"""Native checker decisions are backed by actual binary reader/writer fixtures."""

import datetime
import io
import json
from decimal import Decimal

import avro
import avro.compatibility
import avro.errors
import avro.io
import avro.schema
import pytest

from dpm.avro import check_pair, check_types, compare, is_nullable, loads
from dpm.lib.inputs import InputError, UnsupportedInput
from dpm.release import _schema_minimum


def document(fields, *, name="Contract", namespace="test", **extra):
    return json.dumps({"type": "record", "name": name, "namespace": namespace, "fields": fields, **extra})


def transfer(writer, reader, datum):
    stream = io.BytesIO()
    avro.io.DatumWriter(writer.native).write(datum, avro.io.BinaryEncoder(stream))
    stream.seek(0)
    return avro.io.DatumReader(writer.native, reader.native).read(avro.io.BinaryDecoder(stream))


def test_runtime_dependency_is_the_probed_release():
    assert avro.__version__ == "1.12.2"


def test_new_reader_uses_actual_default_and_reverse_ignores_new_field():
    old = loads(document([{"name": "key", "type": "string"}]), "old")
    new = loads(document([{"name": "key", "type": "string"}, {"name": "count", "type": "int", "default": 42}]), "new")
    result = compare(old, new)
    assert result["backward"]["writer"] == "old" and result["backward"]["reader"] == "new"
    assert result["forward"]["writer"] == "new" and result["forward"]["reader"] == "old"
    assert result["status"] == "compatible"
    assert transfer(old, new, {"key": "kept"}) == {"key": "kept", "count": 42}
    assert transfer(new, old, {"key": "kept", "count": 7}) == {"key": "kept"}


def test_no_reader_default_is_incompatible_even_when_field_nullable():
    old = loads(document([]), "old")
    new = loads(document([{"name": "x", "type": ["null", "string"]}]), "new")
    assert compare(old, new)["backward"]["status"] == "incompatible"
    assert compare(old, new)["forward"]["status"] == "compatible"
    with pytest.raises(avro.errors.SchemaResolutionException):
        transfer(old, new, {})


@pytest.mark.parametrize("writer_type,reader_type,value,compatible", [
    ("int", "long", 2**30, True), ("int", "double", -42, True),
    ("long", "double", 42, True), ("long", "int", 2**40, False),
    ("double", "long", 1.5, False), ("string", "long", "kept", False),
])
def test_native_promotions_with_actual_read(writer_type, reader_type, value, compatible):
    writer = loads(document([{"name": "value", "type": writer_type}]), "writer")
    reader = loads(document([{"name": "value", "type": reader_type}]), "reader")
    assert (check_pair(writer, reader).status == "compatible") is compatible
    if compatible:
        assert transfer(writer, reader, {"value": value}) == {"value": value}
    else:
        with pytest.raises(avro.errors.SchemaResolutionException):
            transfer(writer, reader, {"value": value})


@pytest.mark.parametrize("nullable", [["null", "string"], ["string", "null"], [{"type": "null"}, "string"]])
def test_union_nullability_and_actual_branches(nullable):
    doc = loads(document([{"name": "x", "type": nullable}]))
    assert is_nullable(doc.fields[0]["type"])
    for value in [None, "kept"]:
        assert transfer(doc, doc, {"x": value}) == {"x": value}


def test_timestamp_millis_preserved_in_native_schema_and_binary_value():
    timestamp = {"type": "long", "logicalType": "timestamp-millis"}
    doc = loads(document([{"name": "at", "type": timestamp}]))
    value = datetime.datetime(2026, 1, 1, tzinfo=datetime.UTC)
    assert transfer(doc, doc, {"at": value}) == {"at": value}
    assert doc.native.fields[0].type.get_prop("logicalType") == "timestamp-millis"
    assert check_types(timestamp, timestamp)
    assert not check_types("long", timestamp)
    assert not check_types(timestamp, "long")


@pytest.mark.parametrize("native_type,value", [("int", True), ("long", False), ("double", True), ("int", "1"), ("int", 1.2), ("int", 2**31), ("long", 2**63), ("string", None), (["null", "int"], "bad")])
def test_invalid_defaults_are_schema_failures(native_type, value):
    with pytest.raises(InputError, match="avro_default") as exc:
        loads(document([{"name": "x", "type": native_type, "default": value}]))
    assert exc.value.status == "cannot_validate"


@pytest.mark.parametrize("native_type,value", [("int", -2**31), ("long", 2**63-1), ("double", 1.25), ("string", "kept"), (["null", "int"], None), (["int", "null"], 42)])
def test_valid_defaults_are_used_by_real_reader(native_type, value):
    old = loads(document([]))
    new = loads(document([{"name": "x", "type": native_type, "default": value}]))
    assert check_pair(old, new).status == "compatible"
    assert transfer(old, new, {}) == {"x": value}


def test_valid_default_for_second_branch_is_unsupported_not_invalid():
    with pytest.raises(UnsupportedInput, match="later union branch"):
        loads(document([{"name": "x", "type": ["null", "int"], "default": 42}]))


@pytest.mark.parametrize("native_type", [
    "null", ["string", "int"], {"type": "long", "logicalType": "unknown"}, {"type": "long", "logicalType": None},
    {"type": "int", "logicalType": "timestamp-millis"}, {"type": "long", "logicalType": "local-timestamp-millis"},
    {"type": "array", "items": ["string", "int"]}, {"type": "map", "values": {"type": "long", "logicalType": "unknown"}},
    {"type": "enum", "name": "E", "symbols": ["A"], "default": "A"},
    {"type": "enum", "name": "E", "symbols": ["A"], "aliases": ["Old"]},
    {"type": "record", "name": "N", "fields": [{"name": "a", "type": "int", "aliases": ["b"]}]},
])
def test_valid_types_outside_profile_do_not_fall_back_to_primitives(native_type):
    with pytest.raises(UnsupportedInput):
        loads(document([{"name": "x", "type": native_type}]))


@pytest.mark.parametrize("content", ['"string"', '["null","string"]', '{"type":"array","items":"int"}'])
def test_valid_non_record_roots_are_unsupported(content):
    with pytest.raises(UnsupportedInput):
        loads(content)


def test_duplicate_and_unknown_fields_are_invalid_native_schemas():
    for fields in [[{"name": "x", "type": "int"}, {"name": "x", "type": "long"}], [{"name": "x", "type": "unknown"}]]:
        with pytest.raises(InputError) as exc:
            loads(document(fields))
        assert exc.value.status == "cannot_validate"


def test_reader_alias_checker_runtime_disagreement_is_explicitly_unsupported():
    old_text = document([{"name": "old_name", "type": "string"}])
    new_text = document([{"name": "new_name", "type": "string", "aliases": ["old_name"]}])
    old, new = loads(old_text), loads(new_text, supported=False)
    native = avro.compatibility.ReaderWriterCompatibilityChecker().get_compatibility(new.native, old.native)
    assert native.compatibility is avro.compatibility.SchemaCompatibilityType.compatible
    with pytest.raises(avro.errors.SchemaResolutionException):
        transfer(old, new, {"old_name": "must survive"})
    with pytest.raises(UnsupportedInput, match="aliases"):
        check_pair(old, new)
    with pytest.raises(UnsupportedInput):
        check_pair(new, old)
    assert new.raw["fields"][0]["aliases"] == ["old_name"]


def test_fullname_is_preserved_and_native_runtime_match_is_required():
    old = loads(document([], namespace="old"))
    new = loads(document([], namespace="new"))
    assert old.native.fullname == "old.Contract" and new.native.fullname == "new.Contract"
    assert compare(old, new)["status"] == "incompatible"
    with pytest.raises(avro.errors.SchemaResolutionException):
        transfer(old, new, {})


def test_unverified_engine_is_refused_before_parsing(monkeypatch):
    monkeypatch.setattr("dpm.avro.VERSION", "different-release")
    with pytest.raises(UnsupportedInput, match="avro_engine"):
        loads(document([]))


def test_conformance_helper_cannot_ignore_unsupported_logical_types():
    timestamp = {"type": "long", "logicalType": "unknown"}
    with pytest.raises(UnsupportedInput):
        check_types(timestamp, timestamp)


def test_native_cache_is_scoped_to_commit_and_public_dictionary_is_independent(git_repo):
    from dpm.manifest_loader import ManifestLoader
    from dpm.sources import GitSource

    root, git = git_repo
    path = root / "contract.avsc"
    path.write_text(document([{"name": "x", "type": "int"}]))
    git("add", "contract.avsc")
    git("commit", "-m", "int")
    first = git("rev-parse", "HEAD")
    loader = ManifestLoader(source=GitSource(root, first))
    before = loader.load_avro_document(path)
    view = loader.load_avro_schema(path)
    view["fields"][0]["type"] = "string"
    assert loader.load_avro_document(path).fields[0]["type"] == "int"
    path.write_text(document([{"name": "x", "type": "long"}]))
    git("add", "contract.avsc")
    git("commit", "-m", "long")
    loader.source = GitSource(root, "HEAD")
    assert loader.load_avro_document(path).fields[0]["type"] == "long"
    assert before.native.fields[0].type.type == "int"


def test_object_null_branch_does_not_hide_logical_annotation_or_timestamp():
    from dpm.avro import logical_type

    native_type = [{"type": "null"}, {"type": "long", "logicalType": "timestamp-millis"}]
    doc = loads(document([{"name": "at", "type": native_type, "default": None}]))
    assert logical_type(doc.fields[0]["type"]) == "timestamp-millis"
    with pytest.raises(UnsupportedInput, match="logical annotations on null"):
        loads(document([{"name": "x", "type": [{"type": "null", "logicalType": "unknown"}, "string"]}]))


def test_timestamp_json_default_value_and_native_annotation_are_both_preserved():
    old = loads(document([]))
    new = loads(document([{"name": "at", "type": {"type": "long", "logicalType": "timestamp-millis"}, "default": 42}]))
    assert check_pair(old, new).status == "compatible"
    # Native default decoding returns the JSON millisecond value; the schema
    # retains its logical annotation. DPM does not rewrite runtime records.
    assert transfer(old, new, {}) == {"at": 42}
    assert new.native.fields[0].type.get_prop("logicalType") == "timestamp-millis"


def test_local_native_cache_cannot_hide_equal_length_edit_with_restored_mtime(tmp_path):
    import os

    from dpm.manifest_loader import ManifestLoader

    path = tmp_path / "schema.avsc"
    path.write_text(document([{"name": "x", "type": "string"}]))
    loader = ManifestLoader(tmp_path)
    old = loader.load_avro_document(path)
    stat = path.stat()
    path.write_text(document([{"name": "x", "type": "double"}]))
    os.utime(path, ns=(stat.st_atime_ns, stat.st_mtime_ns))
    assert path.stat().st_size == stat.st_size
    assert loader.load_avro_document(path).fields[0]["type"] == "double"
    assert old.fields[0]["type"] == "string"


def test_integer_double_default_is_spec_valid_but_native_reader_unsupported():
    old = loads(document([]))
    new = loads(document([{"name": "x", "type": "double", "default": 1}]), supported=False)
    native = avro.compatibility.ReaderWriterCompatibilityChecker().get_compatibility(new.native, old.native)
    assert native.compatibility is avro.compatibility.SchemaCompatibilityType.compatible
    with pytest.raises(avro.errors.InvalidDefaultException):
        transfer(old, new, {})
    with pytest.raises(UnsupportedInput, match="integer JSON defaults for float/double"):
        check_pair(old, new)
    supported = loads(document([{"name": "x", "type": "double", "default": 1.0}]))
    assert check_pair(old, supported).status == "compatible"
    assert transfer(old, supported, {}) == {"x": 1.0}


@pytest.mark.parametrize("native_type,value", [("boolean", "false"), ("float", "wrong"), ("bytes", 42)])
def test_invalid_primitive_defaults_are_invalid_even_outside_profile(native_type, value):
    with pytest.raises(InputError) as exc:
        loads(document([{"name": "x", "type": native_type, "default": value}]))
    assert exc.value.status == "cannot_validate" and exc.value.stage == "avro_default"


DECIMAL = {"type": "bytes", "logicalType": "decimal", "precision": 10, "scale": 2}
MICROS = {"type": "long", "logicalType": "timestamp-micros"}
NOTE = {"name": "note", "type": ["null", "string"], "default": None}


def enum(*symbols):
    return {"type": "enum", "name": "State", "symbols": list(symbols)}


def record(*fields):
    return {"type": "record", "name": "Address", "fields": [{"name": "city", "type": "string"}, *fields]}


def one(native_type, source="schema", **options):
    return loads(document([{"name": "x", "type": native_type, **options}]), source)


@pytest.mark.parametrize("native_type,value", [
    ("boolean", True), ("float", 1.5), ("bytes", b"ab"), (DECIMAL, Decimal("-12.34")),
    ({**DECIMAL, "type": "fixed", "name": "Money", "size": 8}, Decimal("12.34")),
    ({"type": "int", "logicalType": "date"}, datetime.date(2026, 1, 2)),
    ({"type": "int", "logicalType": "time-millis"}, datetime.time(1, 2, 3)),
    ({"type": "long", "logicalType": "time-micros"}, datetime.time(1, 2, 3)),
    (MICROS, datetime.datetime(2026, 1, 2, tzinfo=datetime.UTC)),
    (enum("NEW", "PAID"), "PAID"), ({"type": "array", "items": "string"}, ["a"]),
    ({"type": "map", "values": DECIMAL}, {"a": Decimal("1.20")}), (record(NOTE), {"city": "Omsk", "note": None}),
    ({"type": "array", "items": record()}, [{"city": "Omsk"}]), (["null", record()], None),
])
def test_supported_types_round_trip_and_are_compatible_with_themselves(native_type, value):
    doc = one(native_type)
    assert check_pair(doc, doc).status == "compatible" and check_types(native_type, native_type)
    assert transfer(doc, doc, {"x": value}) == {"x": value}


@pytest.mark.parametrize("writer,reader,reason", [
    (DECIMAL, {**DECIMAL, "scale": 3}, "logical type differs"),
    (DECIMAL, {**DECIMAL, "precision": 12}, "logical type differs"),
    (DECIMAL, "bytes", "logical type differs"),
    (MICROS, {**MICROS, "logicalType": "timestamp-millis"}, "logical type differs"),
    ("bytes", "string", "does not convert"), ("string", "bytes", "does not convert"),
    ({"type": "array", "items": "int"}, {"type": "array", "items": "long"}, "does not promote"),
    ({"type": "array", "items": DECIMAL}, {"type": "array", "items": {**DECIMAL, "scale": 3}}, "logical type differs"),
    (record({"name": "sum", "type": DECIMAL}), record({"name": "sum", "type": {**DECIMAL, "scale": 0}}),
     "x.sum: logical type differs"),
])
def test_differences_the_native_checker_accepts_are_refused(writer, reader, reason):
    old, new = one(writer, "old"), one(reader, "new")
    native = avro.compatibility.ReaderWriterCompatibilityChecker().get_compatibility(new.native, old.native)
    assert native.compatibility is avro.compatibility.SchemaCompatibilityType.compatible
    result = check_pair(old, new)
    assert result.status == "incompatible" and any(reason in message for message in result.messages)
    assert not check_types(writer, reader)


def test_new_enum_symbol_breaks_existing_readers_only():
    old, new = one(enum("NEW"), "old"), one(enum("NEW", "PAID"), "new")
    assert (check_pair(old, new).status, check_pair(new, old).status) == ("compatible", "incompatible")
    with pytest.raises(avro.errors.SchemaResolutionException):
        transfer(new, old, {"x": "PAID"})


def test_nested_optional_field_is_readable_in_both_directions():
    old, new = one(record(), "old"), one(record(NOTE), "new")
    assert compare(old, new)["status"] == "compatible"
    assert transfer(old, new, {"x": {"city": "Omsk"}}) == {"x": {"city": "Omsk", "note": None}}


@pytest.mark.parametrize("native_type", [
    {**DECIMAL, "scale": 11}, {**DECIMAL, "precision": 0}, {**DECIMAL, "precision": "10"}, {**DECIMAL, "scale": -1},
    {**DECIMAL, "type": "fixed", "name": "Money", "size": 2},
    {"type": "bytes", "logicalType": "decimal"},
])
def test_invalid_decimal_is_an_invalid_schema(native_type):
    with pytest.raises(InputError) as error:
        one(native_type)
    assert error.value.status == "cannot_validate"


@pytest.mark.parametrize("native_type,default", [
    ("boolean", False), ("float", 1.5), (enum("NEW"), "NEW"), ({"type": "array", "items": "int"}, [1]),
    ({"type": "map", "values": "int"}, {}), (record(), {"city": "Omsk"}),
])
def test_complex_defaults_are_used_by_the_real_reader(native_type, default):
    old, new = loads(document([])), one(native_type, default=default)
    assert check_pair(old, new).status == "compatible"
    assert transfer(old, new, {}) == {"x": default}


@pytest.mark.parametrize("native_type,default", [
    (enum("NEW"), "PAID"), ({"type": "array", "items": "int"}, ["a"]), (record(), {}), (record(), {"city": 1}),
])
def test_invalid_complex_defaults_are_refused(native_type, default):
    with pytest.raises(InputError, match="avro_default"):
        one(native_type, default=default)


@pytest.mark.parametrize("before,after,level", [
    (record(), record(NOTE), "minor"),
    (record(NOTE), record(), "major"),
    (record(), record({"name": "zip", "type": "string", "default": ""}), "major"),
    (enum("NEW"), enum("NEW", "PAID"), "major"),
    (DECIMAL, {**DECIMAL, "precision": 12}, "major"),
    (record(), {**record(), "doc": "Postal address"}, "none"),
])
def test_version_rules_cover_nested_declarations(before, after, level):
    old, new = one(before), one(after)
    assert _schema_minimum(old, new, compare(old, new))[0] == level


def test_adding_an_optional_record_counts_as_one_optional_field():
    old = loads(document([]))
    new = one(["null", record()], default=None)
    assert _schema_minimum(old, new, compare(old, new)) == ("minor", ["new optional field x"])
