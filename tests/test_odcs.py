"""ODCS export against the official JSON Schema, and ODCS schemas as contract input."""

import json
import shutil
from pathlib import Path

import jsonschema
import pytest
import yaml

from dpm import avro, cli, odcs
from dpm.comparison import Contract
from dpm.export import document
from dpm.lib.inputs import InputError
from dpm.sources import LocalSource

ROOT = Path(__file__).parent.parent
MANIFESTS = sorted([*ROOT.glob("examples/**/manifest.yaml"), *ROOT.glob("demo/contracts/**/manifest.yaml")])
TIMESTAMP = {"type": "long", "logicalType": "timestamp-micros"}
MONEY = {"type": "bytes", "logicalType": "decimal", "precision": 18, "scale": 2}


def record(fields, **extra):
    return {"type": "record", "name": "Order", "namespace": "shop.orders", "fields": fields, **extra}


def written(raw, name="orders"):
    """Through YAML text, as a file on disk would be read."""
    item = odcs.schema_object(avro.loads(json.dumps(raw)), name)
    contract = {"apiVersion": odcs.API_VERSION, "kind": "DataContract", "id": "x", "version": "1.0.0", "schema": [item]}
    validate(contract)
    return yaml.safe_dump(contract, sort_keys=False, allow_unicode=True)


def validate(contract):
    official = json.loads((ROOT / "tests/fixtures/odcs-json-schema-v3.2.0.json").read_text())
    jsonschema.Draft201909Validator(official).validate(contract)


@pytest.mark.parametrize("path", MANIFESTS, ids=lambda path: str(path.parent.relative_to(ROOT)))
def test_every_bundled_contract_is_valid_odcs_and_reads_back(path):
    contract = Contract.load(LocalSource(), path)
    exported = yaml.safe_load(yaml.safe_dump(document(contract), allow_unicode=True))
    validate(exported)
    original = avro.loads(contract.resources["schema"].text)
    restored = odcs.loads(yaml.safe_dump(exported), None, "exported")
    assert avro.compare(original, restored)["status"] == "compatible"
    assert restored.native.fullname == original.native.fullname
    before, after = avro.flatten(original.fields), avro.flatten(restored.fields)
    assert before.keys() == after.keys()
    for name, field in before.items():
        other = after[name]
        assert (field["shape"], field.get("default"), "default" in field, field.get("doc"), field.get("pii") is True) == (
            other["shape"], other.get("default"), "default" in other, other.get("doc"), other.get("pii") is True), name


@pytest.mark.parametrize("native", [
    *sorted(avro.PRIMITIVES), MONEY, TIMESTAMP,
    {"type": "long", "logicalType": "timestamp-millis"}, {"type": "int", "logicalType": "time-millis"},
    {"type": "long", "logicalType": "time-micros"}, {"type": "int", "logicalType": "date"},
    {"type": "string", "logicalType": "uuid"},
    {"type": "enum", "name": "Status", "symbols": ["new", "paid"]},
    {"type": "fixed", "name": "Hash", "namespace": "shared", "size": 16},
    {"type": "array", "items": ["null", "string"]}, {"type": "map", "values": MONEY},
    {"type": "array", "items": {"type": "record", "name": "Line", "fields": [
        {"name": "sku", "type": "string"}, {"name": "price", "type": ["null", MONEY], "default": None}]}},
], ids=lambda native: native if isinstance(native, str) else native.get("logicalType", native["type"]))
def test_every_profile_type_survives_the_round_trip(native):
    raw = record([{"name": "plain", "type": native}, {"name": "optional", "type": ["null", "string"], "default": None}])
    assert odcs.loads(written(raw), "orders", "x").raw == raw


@pytest.mark.parametrize("field", [
    {"name": "a", "type": "string", "default": "x"},
    {"name": "a", "type": ["string", "null"], "default": "web"},
    {"name": "a", "type": ["null", "string"]},
    {"name": "a", "type": ["null", "long"], "default": None, "doc": "Число", "pii": True},
])
def test_defaults_privacy_and_descriptions_survive(field):
    raw = record([field], doc="One order")
    assert odcs.loads(written(raw), None, "x").raw == raw


def foreign(*properties, **extra):
    return yaml.safe_dump({"apiVersion": "v3.1.0", "kind": "DataContract", "id": "x", "version": "1", "status": "active",
                           "schema": [{"name": "orders", "properties": list(properties)}], **extra})


@pytest.mark.parametrize("item,expected", [
    ({"logicalType": "integer", "physicalType": "BIGINT"}, "long"),
    ({"logicalType": "integer"}, "int"),
    ({"logicalType": "integer", "logicalTypeOptions": {"format": "u32"}}, "long"),
    ({"logicalType": "number", "physicalType": "NUMERIC(18, 2)"}, MONEY),
    ({"logicalType": "integer", "physicalType": "number(10)"}, {**MONEY, "precision": 10, "scale": 0}),
    ({"logicalType": "number", "physicalType": "double precision"}, "double"),
    ({"logicalType": "timestamp", "physicalType": "timestamptz"}, TIMESTAMP),
    ({"logicalType": "string", "logicalTypeOptions": {"maxLength": 10}}, {"type": "string", "valueLimits": {"maxLength": 10}}),
    ({"logicalType": "string", "enum": [{"value": "new"}]}, {"type": "enum", "name": "orders_x", "symbols": ["new"]}),
    ({"logicalType": "map", "map": {"key": {"logicalType": "string"}, "value": {"logicalType": "boolean", "required": True}}},
     {"type": "map", "values": "boolean"}),
])
def test_contracts_written_by_other_tools(item, expected):
    text = foreign({"name": "x", "required": True, **item})
    assert odcs.loads(text, None, "x").raw["fields"] == [{"name": "x", "type": expected}]


def test_a_property_is_optional_unless_required():
    document = odcs.loads(foreign({"name": "x", "logicalType": "date", "tags": ["PII"]}), None, "x")
    assert document.raw["fields"] == [
        {"name": "x", "type": ["null", {"type": "int", "logicalType": "date"}], "default": None, "pii": True}]


@pytest.mark.parametrize("item,message", [
    ({"logicalType": "number"}, "needs physicalType decimal"),
    ({"logicalType": "number", "physicalType": "decimal"}, "needs physicalType decimal"),
    ({"logicalType": "number", "physicalType": "float", "logicalTypeOptions": {"format": "f64"}}, "contradicts"),
    ({"logicalType": "integer", "physicalType": "numeric(10,2)"}, "has a fraction"),
    ({"logicalType": "integer", "logicalTypeOptions": {"format": "u64"}}, "does not fit"),
    ({"logicalType": "timestamp", "logicalTypeOptions": {"timezone": False}}, "without a time zone"),
    ({"logicalType": "timestamp", "physicalType": "TIMESTAMP_NTZ"}, "without a time zone"),
    ({"logicalType": "vector", "logicalTypeOptions": {"dimensions": 3}}, "not supported"),
    ({"physicalType": "varchar"}, "not supported"),
    ({"logicalType": "string", "enum": [{"value": "in progress"}]}, "enum values"),
    ({"logicalType": "integer", "enum": [{"value": 1}]}, "only for string"),
    ({"logicalType": "object"}, "non-empty properties"),
    ({"logicalType": "map", "map": {"key": {"logicalType": "integer"}, "value": {"logicalType": "date"}}}, "string keys"),
    ({"logicalType": "date", "name": "order id"}, "letters, digits"),
])
def test_ambiguous_or_unsupported_properties_are_refused(item, message):
    with pytest.raises(InputError, match=message):
        odcs.loads(foreign({"name": "x", "required": True, **item}), None, "x")


def test_the_object_must_be_unambiguous():
    items = [{"name": name, "properties": [{"name": "x", "logicalType": "date"}]} for name in ("a", "b")]
    text = foreign(schema=items)
    assert odcs.loads(text, "b", "x").native.name == "b"
    for name in (None, "c"):
        with pytest.raises(InputError, match="schema.object"):
            odcs.loads(text, name, "x")
    with pytest.raises(InputError, match="apiVersion"):
        odcs.loads(foreign(apiVersion="v2.2.2"), None, "x")


def test_export_carries_meaning_promises_and_owner():
    item = document(Contract.load(LocalSource(), ROOT / "demo/contracts/orders/v1/manifest.yaml"))
    amount = next(entry for entry in item["schema"][0]["properties"] if entry["name"] == "total_amount")
    values = {entry["property"]: entry["value"] for entry in amount["customProperties"]}
    assert values == {"unit": "currency", "scale": "1", "currencyField": "currency"}
    assert amount["physicalType"] == "decimal(18,2)" and amount["required"]
    promises = {entry["property"]: entry for entry in item["slaProperties"]}
    assert (promises["latency"]["value"], promises["latency"]["unit"]) == (5, "minutes")
    assert item["id"] == "orders.orders.v1" and item["team"]["name"]


@pytest.fixture
def odcs_contract(git_repo):
    """The demo contract with its Avro file replaced by the exported ODCS file."""
    root, _ = git_repo
    folder = root / "contracts/orders/v1"
    shutil.copytree(ROOT / "demo/contracts/orders/v1", folder)
    shutil.copytree(ROOT / "examples/canonical", root / "models")
    cli.main(["export", "odcs", "contracts/orders/v1", "--repo-path", str(root), "--output", str(folder / "contract.odcs.yaml")])
    (folder / "schema.avsc").unlink()
    manifest = yaml.safe_load((folder / "manifest.yaml").read_text())
    manifest["schema"] = {"file": "contract.odcs.yaml", "format": "odcs"}
    (folder / "manifest.yaml").write_text(yaml.safe_dump(manifest, sort_keys=False))
    return root, folder


def check(root):
    output = root / "report.json"
    with pytest.raises(SystemExit) as stopped:
        cli.main(["check", "--repo-path", str(root), "--output", str(output)])
    return stopped.value.code, json.loads(output.read_text())


def test_a_contract_can_use_an_odcs_schema(odcs_contract):
    root, folder = odcs_contract
    assert check(root)[0] == 0
    path = folder / "contract.odcs.yaml"
    path.write_text(path.read_text().replace("physicalType: decimal(18,2)", "physicalType: money"))
    code, report = check(root)
    assert code == 1 and report["status"] == "unsupported"


def test_failed_export_does_not_leave_a_stale_file(odcs_contract, capsys):
    root, folder = odcs_contract
    output = root / "out.yaml"
    output.write_text("stale: true")
    (folder / "semantics.yml").write_text("version: '1.1'\ninterpretation: {time_basis: missing}\n")
    with pytest.raises(SystemExit) as stopped:
        cli.main(["export", "odcs", "contracts/orders/v1", "--repo-path", str(root), "--output", str(output)])
    assert stopped.value.code == 1 and "stale" not in output.read_text()
    assert "missing schema field" in capsys.readouterr().err
