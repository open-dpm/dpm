"""Tests for manifest_loader.py."""

import json

import pytest
import yaml

from dpm.lib.inputs import InputError
from dpm.manifest_loader import ManifestLoader, find_all_manifests, load_avro_schema, load_manifest

# ═══════════════════════════════════════════════════════════════════════════
# FIXTURES
# ═══════════════════════════════════════════════════════════════════════════


@pytest.fixture
def manifests_tree(tmp_path):
    """An examples/ tree with two manifests."""
    sales = tmp_path / "examples" / "sales" / "orders"
    sales.mkdir(parents=True)
    manifest_data = {"spec_version": "1.0.0", "metadata": {"name": "orders"}}
    with open(sales / "manifest.yaml", "w", encoding="utf-8") as f:
        yaml.dump(manifest_data, f)

    warehouse = tmp_path / "examples" / "warehouse" / "inventory"
    warehouse.mkdir(parents=True)
    manifest_data2 = {"spec_version": "1.0.0", "metadata": {"name": "inventory"}}
    with open(warehouse / "manifest.yaml", "w", encoding="utf-8") as f:
        yaml.dump(manifest_data2, f)

    return tmp_path


@pytest.fixture
def valid_avro_schema_file(tmp_path):
    """A valid .avsc file."""
    schema = {
        "type": "record",
        "name": "TestRecord",
        "namespace": "test",
        "fields": [
            {"name": "id", "type": "string"},
            {"name": "value", "type": "int"},
        ],
    }
    avsc_path = tmp_path / "schema.avsc"
    with open(avsc_path, "w", encoding="utf-8") as f:
        json.dump(schema, f)
    return avsc_path


@pytest.mark.parametrize("domain,names", [
    (None, ["orders", "inventory"]), ("sales", ["orders"]), ("warehouse", ["inventory"])])
def test_find_is_sorted_and_filtered(manifests_tree, domain, names):
    root = manifests_tree / "examples"
    for found in (ManifestLoader(base_path=root).find_all_manifests(domain=domain), find_all_manifests(root, domain)):
        assert [path.parent.name for path in found] == names


def test_find_reads_the_current_tree(manifests_tree):
    root = manifests_tree / "examples"
    nested = root / "d1/d2/d3/entity"
    nested.mkdir(parents=True)
    assert len(find_all_manifests(root)) == 2  # An empty directory adds nothing.
    (nested / "manifest.yaml").write_text("spec_version: 1.0.0\n")
    (nested / "other.yaml").write_text("spec_version: 1.0.0\n")
    assert len(find_all_manifests(root)) == 3


def test_missing_domain_is_refused_and_an_empty_tree_is_not(manifests_tree, tmp_path):
    with pytest.raises(InputError, match="missing"):
        ManifestLoader(base_path=manifests_tree / "examples").find_all_manifests(domain="nonexistent")
    empty = tmp_path / "empty"
    empty.mkdir()
    assert ManifestLoader(base_path=empty).find_all_manifests() == []


def _method(name):
    return lambda path: getattr(ManifestLoader(base_path=path.parent), name)(path)


@pytest.mark.parametrize("read", [_method("load_manifest"), load_manifest], ids=["loader", "module"])
@pytest.mark.parametrize("content,error", [
    (b"---\n", "shape"), (None, "read"), (b"key:\n  - item1\n item2\n", "parse_yaml"), (b"\x80\x81", "cannot_validate")])
def test_unreadable_manifest_is_refused(tmp_path, read, content, error):
    path = tmp_path / "manifest.yaml"
    if content is not None:
        path.write_bytes(content)
    with pytest.raises(InputError, match=error):
        read(path)


@pytest.mark.parametrize("read", [_method("load_avro_schema"), load_avro_schema], ids=["loader", "module"])
@pytest.mark.parametrize("content,error", [(None, "read"), ("{invalid json", "parse_json")])
def test_unreadable_schema_is_refused(tmp_path, read, content, error):
    path = tmp_path / "schema.avsc"
    if content is not None:
        path.write_text(content)
    with pytest.raises(InputError, match=error):
        read(path)


def test_utf8_content_is_kept(tmp_path):
    text = "Üñïçödé 日本語 Ελληνικά العربية"
    manifest, schema = tmp_path / "manifest.yaml", tmp_path / "schema.avsc"
    manifest.write_text(yaml.safe_dump({"metadata": {"description": text}}, allow_unicode=True), encoding="utf-8")
    schema.write_text(json.dumps({"doc": text}, ensure_ascii=False), encoding="utf-8")
    assert load_manifest(manifest)["metadata"]["description"] == text
    assert load_avro_schema(schema)["doc"] == text


def test_manifest_is_cached_per_file_and_loader(manifests_tree):
    root = manifests_tree / "examples"
    orders, inventory = root / "sales/orders/manifest.yaml", root / "warehouse/inventory/manifest.yaml"
    loader = ManifestLoader(base_path=root)
    first = loader.load_manifest(orders)
    assert loader.load_manifest(root / "sales/orders/./manifest.yaml") is first
    assert loader.load_manifest(inventory)["metadata"]["name"] == "inventory"
    assert load_manifest(orders) is not load_manifest(orders)
    assert load_manifest(orders) == first


def test_schema_is_not_cached(valid_avro_schema_file):
    loader = ManifestLoader(base_path=valid_avro_schema_file.parent)
    first, second = (loader.load_avro_schema(valid_avro_schema_file) for _ in range(2))
    assert first == second and first is not second
    assert [field["name"] for field in first["fields"]] == ["id", "value"]
