"""Native checker decisions are backed by actual binary reader/writer fixtures."""

import datetime
import io
import json

import avro
import avro.compatibility
import avro.errors
import avro.io
import avro.schema
import pytest

from dpm.avro import check_pair, check_types, compare, is_nullable, loads
from dpm.lib.inputs import InputError, UnsupportedInput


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


@pytest.mark.parametrize("native_type", ["boolean", "bytes", "float", "null", ["string", "int"], {"type": "array", "items": "string"}, {"type": "map", "values": "int"}, {"type": "enum", "name": "E", "symbols": ["A"]}, {"type": "fixed", "name": "F", "size": 1}, {"type": "record", "name": "Nested", "fields": []}, {"type": "long", "logicalType": "timestamp-micros"}, {"type": "long", "logicalType": "unknown"}, {"type": "long", "logicalType": None}])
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
    with pytest.raises(UnsupportedInput, match="integer JSON defaults for double"):
        check_pair(old, new)
    supported = loads(document([{"name": "x", "type": "double", "default": 1.0}]))
    assert check_pair(old, supported).status == "compatible"
    assert transfer(old, supported, {}) == {"x": 1.0}


@pytest.mark.parametrize("native_type,value", [("boolean", "false"), ("float", "wrong"), ("bytes", 42)])
def test_invalid_primitive_defaults_are_invalid_even_outside_profile(native_type, value):
    with pytest.raises(InputError) as exc:
        loads(document([{"name": "x", "type": native_type, "default": value}]))
    assert exc.value.status == "cannot_validate" and exc.value.stage == "avro_default"
