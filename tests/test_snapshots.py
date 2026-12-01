"""Real two-commit fixtures for common discovery, resources and identities."""

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

from dpm.comparison import ChangeSet
from dpm.lib.inputs import InputError
from dpm.manifest_loader import ManifestLoader
from dpm.sources import GitSource, LocalSource
from dpm.validators.detect_breaking_changes import detect_changeset


def product(root, directory="contracts/deep/orders", *, namespace="sales", name="orders",
            version="1.0.0", schema="assets/order-v1.avsc", kind="data_product"):
    folder = root / directory
    folder.mkdir(parents=True, exist_ok=True)
    manifest = {"spec_version": "1.0.0", "manifest_version": version, "kind": kind,
                "status": "active", "metadata": {"namespace": namespace, "name": name},
                "schema": {"file": schema, "format": "avro"}}
    path = folder / "manifest.yaml"
    path.write_text(yaml.safe_dump(manifest))
    if not schema.startswith(("/", "..", "http", "C:")):
        schema_path = folder / schema
        schema_path.parent.mkdir(parents=True, exist_ok=True)
        schema_path.write_text(json.dumps({"type": "record", "name": "Order", "fields": [{"name": "id", "type": "string"}]}))
    return path


def commit(git, message):
    git("add", "-A")
    git("commit", "-m", message)
    return git("rev-parse", "HEAD")


def report_for(comparison):
    changes = detect_changeset(comparison)
    return {"status": "failed" if any(c.change_type == "breaking" for c in changes) else "passed",
            "comparison": comparison.binding, "changes": [c.model_dump() for c in changes]}


def cli(repo_root, directory, args, module="dpm.cli"):
    return subprocess.run([sys.executable, "-m", module, *args], cwd=directory,
                          env=dict(os.environ, PYTHONPATH=str(repo_root / "src")),
                          capture_output=True, text=True)


def test_unusual_layout_and_deleted_worktree_are_immutable(git_repo, repo_root):
    root, git = git_repo
    path = product(root)
    base = commit(git, "base")
    schema = path.parent / "assets/order-v1.avsc"
    schema.write_text('{"type":"record","name":"Order","fields":[]}')
    head = commit(git, "remove id")
    shutil.rmtree(root / "contracts")
    comparison = ChangeSet(root, base, head, "contracts")
    assert comparison.changed[0].resource_changes == ["schema"]
    changes = detect_changeset(comparison)
    assert any(c.field == "id" and c.change_type == "breaking" for c in changes)
    result = cli(repo_root, root, ["breaking-changes", "--base-ref", base, "--head-ref", head,
                                 "--base-path", "contracts", "--output", "result.json"])
    assert result.returncode == 1, result.stderr
    data = json.loads((root / "result.json").read_text())
    assert data["status"] == "failed"
    assert data["comparison"]["head_commit"] == head
    assert data["changes"][0]["branch_id"]["product"] == "sales/orders"


def test_pin_and_loader_cache_do_not_follow_ref_or_worktree(git_repo):
    root, git = git_repo
    path = product(root)
    base = commit(git, "base")
    old = GitSource(root, base)
    manifest = yaml.safe_load(path.read_text())
    manifest["manifest_version"] = "1.1.0"
    path.write_text(yaml.safe_dump(manifest))
    head = commit(git, "head")
    new = GitSource(root, "HEAD")
    loader = ManifestLoader(Path("contracts"), old)
    first = loader.load_manifest(Path("contracts/deep/orders/manifest.yaml"))
    loader.source = new
    second = loader.load_manifest(Path("contracts/deep/orders/manifest.yaml"))
    assert first["manifest_version"] == "1.0.0"
    assert second["manifest_version"] == "1.1.0"
    path.write_text("broken: [")
    commit(git, "advance ref")
    assert new.commit == head
    assert new.manifest(Path("contracts/deep/orders/manifest.yaml"))["manifest_version"] == "1.1.0"


def test_move_matches_identity_and_keeps_resource_paths(git_repo):
    root, git = git_repo
    product(root)
    base = commit(git, "base")
    git("mv", "contracts/deep/orders", "contracts/relocated")
    head = commit(git, "move")
    change_set = ChangeSet(root, base, head, "contracts")
    assert len(change_set.changed) == 1
    entry = change_set.changed[0]
    assert entry.status == "moved"
    assert entry.old.path != entry.new.path
    assert entry.branch.product == "sales/orders"
    assert all(c.change_type == "patch" for c in detect_changeset(change_set))


def test_identity_change_is_removal_and_addition(git_repo):
    root, git = git_repo
    path = product(root)
    base = commit(git, "base")
    manifest = yaml.safe_load(path.read_text())
    manifest["metadata"]["name"] = "renamed"
    path.write_text(yaml.safe_dump(manifest))
    head = commit(git, "identity")
    assert {entry.status for entry in ChangeSet(root, base, head, "contracts").changed} == {"removed", "added"}


def test_namespaces_and_majors_are_not_merged(git_repo):
    root, git = git_repo
    base = git("rev-parse", "HEAD")
    product(root, "contracts/a/v1", namespace="a")
    product(root, "contracts/b/v1", namespace="b")
    product(root, "contracts/a/v2", namespace="a", version="2.0.0")
    head = commit(git, "three branches")
    comparison = ChangeSet(root, base, head, "contracts")
    assert len(comparison.changed) == 3
    matched = comparison.match_changes(report_for(comparison))
    assert len(matched) == 3
    assert {(key.product, key.major) for key in matched} == {("a/orders", 1), ("a/orders", 2), ("b/orders", 1)}


@pytest.mark.parametrize("other_version", ["1.0.0", "1.2.0"])
def test_duplicate_branch_or_release_is_error(git_repo, other_version):
    root, git = git_repo
    base = git("rev-parse", "HEAD")
    product(root, "contracts/legacy")
    product(root, "contracts/another/v1", version=other_version)
    head = commit(git, "ambiguous")
    with pytest.raises(InputError, match="ambiguous branch"):
        ChangeSet(root, base, head, "contracts")


@pytest.mark.parametrize("version", [None, "1.0", "01.2.3", "1.2.3-01", "bad", 1.2])
def test_invalid_version_never_becomes_zero(git_repo, version):
    root, git = git_repo
    base = git("rev-parse", "HEAD")
    product(root, version=version)
    head = commit(git, "invalid version")
    with pytest.raises(InputError):
        ChangeSet(root, base, head, "contracts")


def test_full_release_suffix_is_preserved(git_repo):
    root, git = git_repo
    base = git("rev-parse", "HEAD")
    product(root, version="1.2.3-rc.1+build.42")
    head = commit(git, "suffix")
    assert ChangeSet(root, base, head, "contracts").changed[0].new.version.text == "1.2.3-rc.1+build.42"


@pytest.mark.parametrize("reference", ["../escape.avsc", "/tmp/out.avsc", "C:\\out.avsc", "https://example.test/schema"])
def test_unsupported_resource_paths_fail_in_commit(git_repo, reference):
    root, git = git_repo
    base = git("rev-parse", "HEAD")
    product(root, schema=reference)
    head = commit(git, "bad reference")
    with pytest.raises(InputError, match="resolve_resource"):
        ChangeSet(root, base, head, "contracts")


@pytest.mark.parametrize("intermediate", [False, True])
def test_symlinks_are_not_followed(git_repo, intermediate):
    root, git = git_repo
    path = product(root)
    base = commit(git, "base")
    if intermediate:
        (path.parent / "shortcut").symlink_to("assets", target_is_directory=True)
        document = yaml.safe_load(path.read_text())
        document["schema"]["file"] = "shortcut/order-v1.avsc"
        path.write_text(yaml.safe_dump(document))
    else:
        schema = path.parent / "assets/order-v1.avsc"
        schema.rename(path.parent / "assets/real.avsc")
        schema.symlink_to("real.avsc")
    head = commit(git, "link")
    with pytest.raises(InputError, match="symlink"):
        ChangeSet(root, base, head, "contracts")
    with pytest.raises(InputError, match="symlink"):
        ManifestLoader(root / "contracts").find_all_manifests()


def test_gitlink_and_cancelled_intermediate_are_rejected(git_repo):
    root, git = git_repo
    product(root)
    base = commit(git, "base")
    git("update-index", "--add", "--cacheinfo", f"160000,{base},contracts/foreign")
    git("commit", "-m", "gitlink")
    head = git("rev-parse", "HEAD")
    with pytest.raises(InputError, match="submodule"):
        ChangeSet(root, base, head, "contracts")
    source = GitSource(root, head)
    with pytest.raises(InputError, match="traversal"):
        source.find_manifests("contracts/foreign/../deep")


@pytest.mark.parametrize("role", ["schema", "semantics", "sla"])
def test_resource_only_change_and_deletion(git_repo, role):
    root, git = git_repo
    path = product(root)
    manifest = yaml.safe_load(path.read_text())
    if role != "schema":
        manifest[role] = {"file": f"assets/{role}.yml"}
        (path.parent / f"assets/{role}.yml").write_text("version: '1.0.0'\n")
        path.write_text(yaml.safe_dump(manifest))
    base = commit(git, "base")
    resource = path.parent / manifest[role]["file"]
    resource.write_text(resource.read_text() + "\n")
    head = commit(git, "resource only")
    entry = ChangeSet(root, base, head, "contracts").changed[0]
    assert entry.status == "modified" and entry.resource_changes == [role]
    resource.unlink()
    missing = commit(git, "missing resource")
    with pytest.raises(InputError, match="missing"):
        ChangeSet(root, head, missing, "contracts")


def test_whole_catalogue_removal_is_visible(git_repo):
    root, git = git_repo
    product(root)
    base = commit(git, "base")
    git("rm", "-r", "contracts")
    head = commit(git, "remove catalogue")
    comparison = ChangeSet(root, base, head, "contracts")
    assert comparison.changed[0].status == "removed"
    assert detect_changeset(comparison)[0].change_type == "breaking"
    with pytest.raises(InputError, match="absent from both"):
        ChangeSet(root, head, head, "contracts")


def test_registry_change_keeps_unchanged_product_dependents(git_repo):
    root, git = git_repo
    path = product(root)
    document = yaml.safe_load(path.read_text())
    document["metadata"]["conforms_to"] = [{"entity": "order@1"}]
    path.write_text(yaml.safe_dump(document))
    canonical = product(root, "models/anywhere/v1", namespace="canonical", name="order", kind="canonical_entity")
    base = commit(git, "base")
    schema = canonical.parent / "assets/order-v1.avsc"
    schema.write_text('{"type":"record","name":"Order","fields":[]}')
    head = commit(git, "canonical schema")
    comparison = ChangeSet(root, base, head, "contracts", "models")
    assert len(comparison.changed) == 1
    assert comparison.affected_conformers() == [{"manifest": "sales/orders", "major": 1, "entities": ["order@1"]}]


def test_bound_reports_cannot_switch_commits_roots_or_identity(git_repo):
    root, git = git_repo
    base = git("rev-parse", "HEAD")
    product(root)
    head = commit(git, "product")
    comparison = ChangeSet(root, base, head, "contracts")
    report = report_for(comparison)
    assert comparison.match_changes(report)
    with pytest.raises(InputError, match="unbound"):
        comparison.match_changes({"changes": []})
    wrong = {**report, "comparison": {**report["comparison"], "head_commit": base}}
    with pytest.raises(InputError, match="snapshot_binding"):
        comparison.match_changes(wrong)
    wrong = {**report, "changes": [{**report["changes"][0], "manifest": "another/orders"}]}
    with pytest.raises(InputError, match="disagree"):
        comparison.match_changes(wrong)


def test_local_resource_cannot_hide_a_link_with_parent_component(tmp_path):
    path = product(tmp_path)
    (path.parent / "shortcut").symlink_to("assets", target_is_directory=True)
    with pytest.raises(InputError, match="symlink"):
        LocalSource().resource(path, "shortcut/../assets/order-v1.avsc")


@pytest.mark.parametrize("parent", ["v2", "v01"])
def test_version_directory_must_match_strict_declared_major(git_repo, parent):
    root, git = git_repo
    product(root, f"contracts/orders/{parent}")
    head = commit(git, "mismatched version directory")
    with pytest.raises(InputError, match="vN directory"):
        ChangeSet(root, head, head, "contracts")


def test_major_change_has_no_guessed_predecessor(git_repo):
    root, git = git_repo
    path = product(root)
    base = commit(git, "base")
    document = yaml.safe_load(path.read_text())
    document["manifest_version"] = "2.0.0"
    path.write_text(yaml.safe_dump(document))
    head = commit(git, "major")
    assert {(e.branch.major, e.status) for e in ChangeSet(root, base, head, "contracts").changed} == {(1, "removed"), (2, "added")}


@pytest.mark.parametrize("wrong_zone", ["product_in_registry", "canonical_outside_registry", "ambiguous_canonical"])
def test_catalogue_zones_and_canonical_names_are_unambiguous(git_repo, wrong_zone):
    root, git = git_repo
    product(root)
    if wrong_zone == "product_in_registry":
        product(root, "models/order")
    else:
        product(root, "models/order", kind="canonical_entity", namespace="canonical")
        if wrong_zone == "canonical_outside_registry":
            product(root, "contracts/canonical", kind="canonical_entity", namespace="canonical")
        else:
            product(root, "models/other", kind="canonical_entity", namespace="another")
    head = commit(git, "invalid zones")
    with pytest.raises(InputError, match="catalogue zone|ambiguous canonical"):
        ChangeSet(root, head, head, "contracts", "models")


def test_nested_registry_is_discovered_once(git_repo):
    root, git = git_repo
    product(root)
    product(root, "contracts/models/order", kind="canonical_entity", namespace="canonical")
    head = commit(git, "nested registry")
    comparison = ChangeSet(root, head, head, "contracts", "contracts/models")
    assert len(comparison.head.contracts) == 2
    assert len(comparison.head.canonical) == 1


def test_selected_local_root_rejects_intermediate_symlink_and_domain_escape(tmp_path):
    path = product(tmp_path)
    (tmp_path / "contracts/shortcut").symlink_to("deep", target_is_directory=True)
    loader = ManifestLoader(tmp_path / "contracts", LocalSource(), (tmp_path / "contracts",))
    with pytest.raises(InputError, match="symlink"):
        loader.load_manifest(tmp_path / "contracts/shortcut/orders/manifest.yaml")
    with pytest.raises(InputError, match="domain"):
        loader.find_all_manifests("../contracts")
    assert loader.load_manifest(path)["manifest_version"] == "1.0.0"


@pytest.mark.parametrize("component", ["missing", "shortcut", "regular"])
def test_local_parent_component_cannot_hide_an_invalid_directory(tmp_path, component):
    path = product(tmp_path)
    (path.parent / "shortcut").symlink_to("assets", target_is_directory=True)
    (path.parent / "regular").write_text("file")
    loader = ManifestLoader(tmp_path / "contracts", LocalSource(tmp_path), (Path("contracts"),))
    with pytest.raises(InputError, match="path traversal"):
        loader.load_manifest(path.parent / component / ".." / "manifest.yaml")


def test_local_discovery_root_and_direct_reader_reject_intermediate_link(tmp_path):
    product(tmp_path, "real/contracts/p")
    (tmp_path / "shortcut").symlink_to("real", target_is_directory=True)
    source = LocalSource(tmp_path)
    with pytest.raises(InputError, match="symlink"):
        source.find_manifests("shortcut/contracts")
    with pytest.raises(InputError, match="symlink"):
        source.manifest("shortcut/contracts/p/manifest.yaml")
    with pytest.raises(InputError, match="symlink"):
        LocalSource(tmp_path / "shortcut/contracts")


def test_bound_report_rejects_rows_for_unchanged_branch(git_repo):
    root, git = git_repo
    product(root)
    head = commit(git, "contract")
    comparison = ChangeSet(root, head, head, "contracts")
    branch = next(iter(comparison.head.contracts))
    with pytest.raises(InputError, match="upstream change target"):
        comparison.match_changes({"comparison": comparison.binding, "changes": [{
            "manifest": branch.product, "branch_id": branch.to_dict(), "change_type": "patch"}]})
