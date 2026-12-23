"""Runbook, physical layout, agent skills and the context assembled from them."""

import json
import shutil
import subprocess
from pathlib import Path

import pytest
import yaml

from dpm import cli, operations, skills
from dpm.check import inspect
from dpm.comparison import Contract
from dpm.context import build, markdown
from dpm.dependencies import contract_digest
from dpm.init import init
from dpm.lib.inputs import InputError
from dpm.manifest_loader import ManifestLoader
from dpm.sources import GitSource, LocalSource

ROOT = Path(__file__).parent.parent
RUNBOOK = "# Runbook\n## Where it runs\nKafka\n## Incidents\n### Late data\nCall us\n## Recovery\nReplay\n"
MONEY = {"type": "bytes", "logicalType": "decimal", "precision": 18, "scale": 2}
FIELDS = [
    {"name": "id", "type": "string"}, {"name": "amount", "type": MONEY}, {"name": "rate", "type": "double"},
    {"name": "day", "type": {"type": "int", "logicalType": "date"}},
    {"name": "at", "type": ["null", {"type": "long", "logicalType": "timestamp-millis"}], "default": None},
    {"name": "tags", "type": {"type": "array", "items": "string"}},
    {"name": "address", "type": {"type": "record", "name": "Address", "fields": [{"name": "city", "type": "string"}]}},
]


@pytest.fixture
def product(tmp_path):
    folder = tmp_path / "orders"
    shutil.copytree(ROOT / "examples/orders/orders", folder)
    return folder


def edit(folder, change):
    path = folder / "manifest.yaml"
    data = yaml.safe_load(path.read_text())
    change(data)
    path.write_text(yaml.safe_dump(data, sort_keys=False))


def findings(folder, **options):
    loader = ManifestLoader(folder, source=LocalSource(folder))
    found = inspect(folder / "manifest.yaml", loader, None, **options)
    return [item for item in found if item["check"] not in ("conformance", "governance")]


def contract(folder):
    return Contract.load(LocalSource(folder), Path("manifest.yaml"))


@pytest.mark.parametrize("old,new,expected", [
    ("", "", None),
    ("## Incidents", "## Сбои и инциденты", None),
    ("## Recovery\nReplay\n", "", "no section about recovery"),
    ("## Recovery\nReplay\n", "```\n## Recovery\nReplay\n```\n", "no section about recovery"),
    ("Replay\n", "", "about recovery is empty"),
    ("Kafka", "TODO: Kafka", "still contains TODO"),
])
def test_runbook_sections(old, new, expected):
    for critical in (True, False):
        found = operations.runbook(RUNBOOK.replace(old, new) if old else RUNBOOK, critical=critical)
        assert [expected in message for _, _, message in found] == ([True] if expected else [])
        assert all(severity == ("error" if critical else "warning") for severity, _, _ in found)


def test_critical_product_needs_a_finished_runbook(product):
    (product / "runbook.md").write_text(RUNBOOK.replace("Replay", "TODO"))
    edit(product, lambda data: data.update(runbook={"file": "runbook.md"}))
    assert [(item["severity"], item["status"]) for item in findings(product)] == [("warning", "passed")]
    edit(product, lambda data: data["metadata"]["tags"].append("critical"))
    assert [(item["code"], item["status"]) for item in findings(product)] == [("runbook_unfinished", "failed")]
    # A published version cannot be corrected, so its readers are not blocked by it.
    assert findings(product, operational=False) == []


@pytest.mark.parametrize("column,transform,code", [
    ("id", "identity", None), ("id", "bucket[16]", None), ("amount", "truncate[10]", None), ("day", "month", None),
    ("at", "hour", None), ("address.city", "truncate[4]", None),
    ("missing", "day", "layout_column"), ("tags", "identity", "layout_column"), (None, "day", "layout_column"),
    ("id", "day", "layout_transform"), ("day", "hour", "layout_transform"), ("rate", "bucket[4]", "layout_transform"),
    ("id", "bucket[0]", "layout_transform"), ("id", "days", "layout_transform"), ("id", None, "layout_transform"),
])
def test_partition_transforms(column, transform, code):
    layout = {"partitioning": {"spec": [{"source_column": column, "transform": transform}]}}
    assert [item[1] for item in operations.physical_layout(layout, FIELDS, "x")] == ([code] if code else [])


@pytest.mark.parametrize("layout,code", [
    ({"sort_order": {"fields": [{"column": "gone"}]}}, "layout_column"),
    ({"sort_order": {"fields": [{"column": "id", "direction": "up"}]}}, "layout_sort"),
    ({"parquet": {"bloom_filters": [{"column": "gone"}]}}, "layout_column"),
    ({"compaction": {"z_order": {"columns": ["id", "gone"]}}}, "layout_column"),
    ({"iceberg": {"format_version": 2}}, "layout_table"),
    ({"parquet": {"bloom_filters": None}, "compaction": {"small_files": {}}}, None),
])
def test_other_layout_references(layout, code):
    assert [item[1] for item in operations.physical_layout(layout, FIELDS, "x")] == ([code] if code else [])


SKILL = "skills/daily-revenue/SKILL.md"


@pytest.mark.parametrize("old,new,expected", [
    ("name: daily-revenue", "name: other", "must match the directory"),
    ("name: daily-revenue", "name: Daily_Revenue", "lowercase"),
    ("description: Calculate", "about: Calculate", "description must have"),
    ("dpm-fields: order_id", "dpm-fields: order_number order_id", "field 'order_number' is not in the schema"),
    ("# Daily revenue", "See [rules](references/rules.md)", "file 'references/rules.md' does not exist"),
    ("# Daily revenue", "Run scripts/report.py", "file 'scripts/report.py' does not exist"),
    ("# Daily revenue", "See [outside](../../../secret.md)", "does not exist inside the contract"),
    ("---\nname", "name", "must start with YAML frontmatter"),
])
def test_broken_skill_is_refused(product, old, new, expected):
    (product.parent / "secret.md").write_text("outside")
    path = product / SKILL
    assert findings(product) == [] and old in path.read_text()
    path.write_text(path.read_text().replace(old, new, 1))
    found = findings(product)
    assert [item["code"] for item in found] == ["invalid_skill"] and expected in found[0]["message"]


@pytest.mark.parametrize("old,new,expected", [
    (" currency placed_at", " placed_at", "list the fields currency"),
    ("metadata:\n", "allowed-tools: Bash\nmetadata:\n", "allowed-tools"),
])
def test_skill_advice_does_not_block(product, old, new, expected):
    path = product / SKILL
    path.write_text(path.read_text().replace(old, new, 1))
    found = findings(product)
    assert [(item["code"], item["status"]) for item in found] == [("skill_advice", "passed")]
    assert expected in found[0]["message"]


def test_removed_field_breaks_the_skill_that_uses_it(product):
    schema = json.loads((product / "schema.avsc").read_text())
    schema["fields"] = [field for field in schema["fields"] if field["name"] != "status"]
    (product / "schema.avsc").write_text(json.dumps(schema))
    assert ["field 'status' is not in the schema" in item["message"] for item in findings(product)] == [True]


@pytest.mark.parametrize("declared", [
    "x", ["x"], [{"file": 1}], [{"file": SKILL, "name": "x"}], [{"file": SKILL}, {"file": SKILL}],
    [{"file": "sla.yml"}], [{"file": "skills/none/SKILL.md"}],
])
def test_malformed_skill_declaration(product, declared):
    edit(product, lambda data: data.update(skills=declared))
    with pytest.raises(InputError):
        contract(product)
    assert any(item["status"] != "passed" for item in findings(product))


def test_every_skill_file_belongs_to_the_release(product):
    folder = product / "skills/daily-revenue"
    (folder / "references").mkdir()
    (folder / "references/zones.md").write_text("UTC")
    (folder / ".DS_Store").write_bytes(b"\xff")
    (folder / "__pycache__").mkdir()
    (folder / "__pycache__/x.pyc").write_bytes(b"\xff")
    digest, files = contract_digest(contract(product))
    assert {name for name in files if name.startswith("skills/")} == {SKILL, "skills/daily-revenue/references/zones.md"}

    def git(*arguments):
        return subprocess.run(["git", "-c", "user.name=T", "-c", "user.email=t@example.test", *arguments],
                              cwd=product, check=True, capture_output=True, text=True).stdout.strip()

    git("init", "-q")
    git("add", "-A", "-f")
    git("commit", "-q", "-m", "x")
    committed = Contract.load(GitSource(product, git("rev-parse", "HEAD")), Path("manifest.yaml"))
    assert contract_digest(committed) == (digest, files)
    (folder / "references/zones.md").write_text("Europe/Berlin")
    assert contract_digest(contract(product))[0] != digest


def test_context_contains_what_an_agent_needs(product):
    (product / "runbook.md").write_text(RUNBOOK)
    (product / "physical_layout.yml").write_text("iceberg: {namespace: [shop], table: orders}\n")
    edit(product, lambda data: data.update(runbook={"file": "runbook.md"}, physical_layout={"file": "physical_layout.yml"}))
    context = build(contract(product))
    assert context["source"] == {"commit": None} and context["iceberg_table"] == "shop.orders"
    assert [item["name"] for item in context["skills"]] == ["daily-revenue"]
    amount = next(item for item in context["fields"] if item["name"] == "total_amount")
    assert amount["type"] == "decimal(18,2)" and amount["measurement"]["currency_field"] == "currency"
    text = markdown(context)
    for expected in ("not a published version", "Select periods by `placed_at`", "Never add `total_amount`",
                     "`created_at` is `placed_at` here", SKILL, "### Runbook", "#### Incidents", "promises, not the current state"):
        assert expected in text


@pytest.mark.parametrize("unit,scale,expected", [
    ("mass", "0.001", "multiply by 0.001 to get kilograms"), ("ratio", "0.01", "multiply by 0.01 to get a fraction"),
    ("ratio", "1", "as a fraction of the whole"), ("currency", "0.01", "multiply by 0.01"),
])
def test_context_explains_units(product, unit, scale, expected):
    path = product / "semantics.yml"
    data = yaml.safe_load(path.read_text())
    entry = {"unit": unit, "scale": scale, **({"currency_field": "currency"} if unit == "currency" else {})}
    data["measurements"] = {"total_amount": entry}
    path.write_text(yaml.safe_dump(data))
    rules = build(contract(product))["rules"]
    assert any(expected in rule for rule in rules)
    assert any("Never add" in rule for rule in rules) == (unit == "currency")


def test_context_warns_about_personal_data(product):
    schema = json.loads((product / "schema.avsc").read_text())
    schema["fields"][1]["pii"] = True
    (product / "schema.avsc").write_text(json.dumps(schema))
    assert any(rule.startswith("Personal data: `customer_id`") for rule in build(contract(product))["rules"])


def test_context_command(product, monkeypatch, capsys, tmp_path):
    def call(*arguments):
        monkeypatch.setattr("sys.argv", ["dpm", "context", str(product), "--repo-path", str(tmp_path), *arguments])
        cli.main()

    call()
    assert capsys.readouterr().out.startswith("# Orders (`orders/orders` 1.0.0)")
    call("--format", "json", "--output", str(tmp_path / "context.json"))
    assert json.loads((tmp_path / "context.json").read_text())["product"] == "orders/orders"


def test_author_skill_is_valid_and_names_real_codes(tmp_path):
    created = init(tmp_path, agent_skill=True)
    path = tmp_path / ".agents/skills/dpm-contracts/SKILL.md"
    assert path in created and init(tmp_path, agent_skill=True) == []
    source = LocalSource(tmp_path)
    skill = skills.read(source, source.path(path))
    assert skills.problems(source, skill, source.path("."), set())[0] == []
    code = "".join(item.read_text() for item in (ROOT / "src/dpm").rglob("*.py"))
    table = [line for line in skill.body.splitlines() if line.startswith("| `")]
    for name in (name for line in table for name in line.split("|")[1].replace("`", "").replace("*", "").split(",")):
        assert name.strip() in code, name
