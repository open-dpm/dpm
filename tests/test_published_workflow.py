"""Ordinary release workflow: edit one working branch, resolve historical pins."""

import json
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

from dpm.comparison import BranchId, ChangeSet, Contract
from dpm.dependencies import ReleaseId
from dpm.lib.inputs import InputError
from dpm.release import ReleaseDecision
from dpm.release_history import ReleaseHistory, release_descriptor, release_ref
from dpm.sources import GitSource


def read(path):
    return yaml.safe_load(path.read_text())


def write(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(yaml.safe_dump(data, sort_keys=False))


@pytest.fixture
def workflow(git_repo, repo_root):
    root, git = git_repo
    shutil.copytree(repo_root / "demo/contracts/orders/v1", root / "contracts/orders/v1")
    shutil.copytree(repo_root / "examples/canonical/order/v1", root / "models/order/v1")
    pins = read(repo_root / "demo/consumers.yml")
    pins["consumers"] = pins["consumers"][:1]
    write(root / "consumers.yml", pins)

    def commit(message="change"):
        git("add", "-A")
        git("commit", "-m", message)
        return git("rev-parse", "HEAD")

    def publish(path="contracts/orders/v1/manifest.yaml", ref="HEAD"):
        contract = Contract.load(GitSource(root, ref), Path(path))
        descriptor = release_descriptor(contract, canonical_root="models")
        identity = ReleaseId.parse(descriptor["release"], "fixture")
        git("-c", "tag.gpgsign=false", "tag", "-a", release_ref(identity).removeprefix("refs/tags/"),
            "-m", json.dumps(descriptor), descriptor["source_commit"])
        return identity

    def edit(version="1.0.1"):
        path = root / "contracts/orders/v1/manifest.yaml"
        data = read(path)
        data["manifest_version"] = version
        data["metadata"]["description"] += " Clarified."
        write(path, data)
        return path.parent

    def decision(base, *, full=True, registry="models"):
        return ReleaseDecision(ChangeSet(root, base, "HEAD", "contracts", registry),
            published_repo=root, consumer_registry="consumers.yml", full=full).evaluate()

    base = commit("existing provider publication")
    publish()
    return root, git, base, commit, publish, edit, decision


def codes(report):
    return {f["code"] for item in report["contracts"] + report["checks"] for f in item["findings"]} | {
        f["code"] for f in report["findings"]}


def test_patch_is_a_candidate_not_a_published_copy(workflow):
    root, _, base, commit, _, edit, check = workflow
    edit()
    commit()
    result = check(base)
    assert result["status"] == "passed" and result["release_allowed"], result
    assert [(r["release"]["product"], r["release"]["version"]) for r in result["candidate_releases"]] == [
        ("orders/orders", "1.0.1")]
    assert result["candidate_releases"][0]["manifest_path"] == "contracts/orders/v1/manifest.yaml"
    assert ReleaseHistory(root).latest(BranchId("orders/orders", 1, "data_product")).identity.version == "1.0.0"
    assert not (root / "releases").exists()
    assert not list(root.rglob("catalog.yml"))


def test_proposed_version_cannot_be_pinned_until_publication(workflow):
    root, _, base, commit, publish, edit, check = workflow
    edit()
    candidate_commit = commit()
    pins = read(root / "consumers.yml")
    pins["consumers"][0]["version"] = "1.0.1"
    write(root / "consumers.yml", pins)
    commit("attempted candidate pin")
    with pytest.raises(InputError, match="not published"):
        check(base)
    publish(ref=candidate_commit)
    result = check(candidate_commit)
    assert result["status"] == "passed" and result["transition_allowed"], result
    assert not result["release_allowed"] and result["contracts"] == []


@pytest.mark.parametrize("change,minimum", [("optional", "minor"), ("remove", "major")])
def test_accumulated_changes_are_compared_to_publication_not_mr_base(workflow, change, minimum):
    root, _, _, commit, _, edit, check = workflow
    path = root / "contracts/orders/v1/schema.avsc"
    schema = json.loads(path.read_text())
    if change == "optional":
        schema["fields"].append({"name": "note", "type": ["null", "string"], "default": None})
    else:
        schema["fields"] = [f for f in schema["fields"] if f["name"] != "status"]
    path.write_text(json.dumps(schema))
    mr_base = commit("unpublished earlier change")
    edit()
    commit("current MR only clarifies description and proposes patch")
    result = check(mr_base)
    assert not result["release_allowed"] and result["status"] != "passed", result
    item = result["contracts"][0]
    assert item["old_version"] == "1.0.0" and item["minimum_bump"] == minimum
    if minimum == "minor":
        edit("1.1.0")
        commit("correct aggregate version")
        assert check(mr_base)["release_allowed"]


def test_unrelated_unpublished_draft_is_not_released_or_governed(workflow):
    root, _, _, commit, _, edit, check = workflow
    folder = root / "contracts/unrelated/v1"
    shutil.copytree(root / "contracts/orders/v1", folder)
    data = read(folder / "manifest.yaml")
    data["metadata"].update(namespace="other", name="draft", owner={})
    data["spec_version"] = "9.0.0"
    write(folder / "manifest.yaml", data)
    base = commit("unrelated unfinished draft")
    edit()
    commit()
    result = check(base)
    assert result["release_allowed"], result
    assert {r["release"]["product"] for r in result["candidate_releases"]} == {"orders/orders"}


def test_publication_pending_outside_mr_diff_is_still_a_candidate(workflow):
    _, git, _, commit, _, edit, check = workflow
    edit()
    base = commit("contract changed in a previous unpublished commit")
    git("commit", "--allow-empty", "-m", "unrelated MR")
    result = check(base)
    assert result["release_allowed"] and result["contracts"][0]["old_version"] == "1.0.0"


def test_accumulated_canonical_change_keeps_dependent_impact(workflow):
    root, git, base, commit, publish, _, check = workflow
    publish("models/order/v1/manifest.yaml", base)
    path = root / "models/order/v1/manifest.yaml"
    data = read(path)
    data["manifest_version"] = "1.0.1"
    data["metadata"]["description"] += " Clarified."
    write(path, data)
    mr_base = commit("earlier unpublished canonical patch")
    git("commit", "--allow-empty", "-m", "empty current MR")
    result = check(mr_base)
    assert result["release_allowed"], result
    assert [(c["release"]["kind"], c["release"]["version"]) for c in result["candidate_releases"]] == [
        ("canonical_entity", "1.0.1")]
    output = root / "impact.json"
    cli = subprocess.run([sys.executable, "-m", "dpm.cli", "analyze-impact",
        "--repo-path", str(root), "--base-ref", mr_base, "--head-ref", "HEAD",
        "--base-path", "contracts", "--registry-path", "models", "--published-repo", str(root),
        "--consumer-registry", "consumers.yml", "--output", str(output)], capture_output=True, text=True)
    assert cli.returncode == 0, cli.stdout + cli.stderr
    impact = json.loads(output.read_text())
    assert impact["contracts"][0]["kind"] == "canonical_entity"
    item = impact["assessments"][0]
    assert item["canonical_entities"] == ["order@1"] and item["notification_required"]
    assert {c["id"] for c in item["affected_consumers"]} == {"reporting"}


def test_working_path_move_requires_no_release_and_keeps_old_pin(workflow):
    root, git, base, _, _, _, check = workflow
    git("mv", "contracts/orders/v1", "contracts/relocated")
    git("commit", "-m", "organizational move")
    result = check(base)
    assert result["status"] == "passed" and result["operation"] == "no_release_changes", result
    assert not result["release_allowed"] and not result["candidate_releases"]
    assert result["organizational_moves"][0]["old_path"] == "contracts/orders/v1/manifest.yaml"
    assert ReleaseHistory(root).resolve(ReleaseId("orders/orders", "1.0.0")).contract.path == Path("contracts/orders/v1/manifest.yaml")


def test_same_version_different_content_is_never_overwritten(workflow):
    _, _, base, commit, _, edit, check = workflow
    edit("1.0.0")
    commit()
    result = check(base)
    assert "immutable_release" in codes(result) and not result["release_allowed"]


def test_physical_layout_is_in_diff_and_descriptor(workflow):
    root, _, base, commit, publish, edit, check = workflow
    folder = edit()
    data = read(folder / "manifest.yaml")
    data["physical_layout"] = {"file": "physical.yml"}
    write(folder / "manifest.yaml", data)
    write(folder / "physical.yml", {"table": "orders"})
    commit()
    first = check(base)
    assert first["release_allowed"] and "physical.yml" in first["candidate_releases"][0]["files"]
    publish()
    base = first["comparison"]["head_commit"]
    data = read(folder / "manifest.yaml")
    data["manifest_version"] = "1.0.2"
    write(folder / "manifest.yaml", data)
    write(folder / "physical.yml", {"table": "orders_new"})
    commit()
    result = check(base)
    assert result["release_allowed"] and result["contracts"][0]["minimum_bump"] == "patch"
    assert "physical_layout" in result["contracts"][0]["resources_changed"]


@pytest.mark.parametrize("declaration", [None, "nope", {"file": None}, {"file": ""}, {"file": []}])
@pytest.mark.parametrize("module", ["dpm.cli", "dpm.validators.check_release"])
def test_malformed_physical_layout_is_a_structured_refusal(workflow, declaration, module):
    root, _, base, commit, _, edit, _ = workflow
    folder = edit()
    data = read(folder / "manifest.yaml")
    data["physical_layout"] = declaration
    write(folder / "manifest.yaml", data)
    commit()
    output = root / "result.json"
    output.write_text('{"status":"passed"}')
    command = ["check-release"] if module == "dpm.cli" else []
    result = subprocess.run([sys.executable, "-m", module, *command,
        "--repo-path", str(root), "--base-ref", base, "--head-ref", "HEAD",
        "--base-path", "contracts", "--registry-path", "models", "--published-repo", str(root),
        "--consumer-registry", "consumers.yml", "--output", str(output)], capture_output=True, text=True)
    assert result.returncode == 1 and "Traceback" not in result.stdout + result.stderr
    report = json.loads(output.read_text())
    assert report["status"] == "cannot_validate" and report["errors"][0]["stage"] == "shape"
    assert "physical_layout" in report["errors"][0]["source"]


def test_historical_canonical_snapshot_is_bound_without_standalone_tags(workflow):
    root, _, base, commit, _, edit, check = workflow
    history = ReleaseHistory(root)
    original = history.canonical_fields(ReleaseId("orders/orders", "1.0.0"))
    schema_path = root / "models/order/v1/schema.avsc"
    schema = json.loads(schema_path.read_text())
    schema["fields"].append({"name": "extra_note", "type": ["null", "string"], "default": None})
    schema_path.write_text(json.dumps(schema))
    path = root / "models/order/v1/manifest.yaml"
    data = read(path)
    data["manifest_version"] = "1.1.0"
    write(path, data)
    edit()
    commit()
    result = check(base)
    assert result["release_allowed"], result
    assert "extra_note" not in original["order@1"]
    assert history.canonical_fields(ReleaseId("orders/orders", "1.0.0")) == original
    provider = next(c for c in result["candidate_releases"] if c["release"]["kind"] == "data_product")
    assert provider["canonical_registry"]["source_commit"] == result["comparison"]["head_commit"]
    assert result["published_history"]["canonical_snapshots"]


def test_ref_change_after_decision_construction_cannot_produce_approval(workflow):
    root, _, base, commit, publish, edit, _ = workflow
    edit()
    commit()
    checker = ReleaseDecision(ChangeSet(root, base, "HEAD", "contracts", "models"),
                              published_repo=root, consumer_registry="consumers.yml", full=True)
    publish()
    with pytest.raises(InputError, match="changed during validation"):
        checker.evaluate()


def test_ref_change_during_descriptor_build_cannot_pass_final_barrier(workflow, monkeypatch):
    root, git, base, commit, _, edit, _ = workflow
    edit()
    commit()
    original = release_descriptor

    def change_refs(*args, **kwargs):
        descriptor = original(*args, **kwargs)
        git("tag", "-d", release_ref(ReleaseId("orders/orders", "1.0.0")).removeprefix("refs/tags/"))
        return descriptor

    monkeypatch.setattr("dpm.release.release_descriptor", change_refs)
    checker = ReleaseDecision(ChangeSet(root, base, "HEAD", "contracts", "models"),
                              published_repo=root, consumer_registry="consumers.yml", full=True)
    with pytest.raises(InputError, match="changed during validation"):
        checker.evaluate()


def test_published_branch_deleted_before_mr_base_still_fails(workflow):
    root, git, _, commit, _, _, check = workflow
    git("rm", "-r", "contracts")
    (root / "contracts").mkdir()
    (root / "contracts/.keep").write_text("remaining catalogue root")
    base = commit("earlier unsupported removal")
    git("commit", "--allow-empty", "-m", "unrelated MR")
    result = check(base)
    assert "branch_removed" in codes(result) and not result["release_allowed"]
    assert ReleaseHistory(root).resolve(ReleaseId("orders/orders", "1.0.0"))


def test_registry_move_does_not_reinterpret_old_provider(workflow):
    root, git, base, commit, _, edit, check = workflow
    original = ReleaseHistory(root).canonical_fields(ReleaseId("orders/orders", "1.0.0"))
    git("mv", "models", "definitions")
    edit()
    commit("move registry and clarify provider")
    result = check(base, registry="definitions")
    assert result["release_allowed"], json.dumps(result, indent=2)
    assert ReleaseHistory(root).canonical_fields(ReleaseId("orders/orders", "1.0.0")) == original
    descriptor = next(c for c in result["candidate_releases"] if c["release"]["kind"] == "data_product")
    assert descriptor["canonical_registry"]["root"] == "definitions"


def test_each_provider_release_keeps_its_own_canonical_snapshot(workflow):
    root, _, base, commit, publish, edit, check = workflow
    schema_path = root / "models/order/v1/schema.avsc"
    schema = json.loads(schema_path.read_text())
    schema["fields"].append({"name": "note", "type": ["null", "string"], "default": None})
    schema_path.write_text(json.dumps(schema))
    path = root / "models/order/v1/manifest.yaml"
    data = read(path)
    data["manifest_version"] = "1.1.0"
    write(path, data)
    edit()
    commit()
    assert check(base)["release_allowed"]
    publish()
    history = ReleaseHistory(root)
    old, new = ReleaseId("orders/orders", "1.0.0"), ReleaseId("orders/orders", "1.0.1")
    assert "note" not in history.canonical_fields(old)["order@1"]
    assert "note" in history.canonical_fields(new)["order@1"]
    assert history.canonical_snapshot(old)["tree_oid"] != history.canonical_snapshot(new)["tree_oid"]


def test_conflicting_exact_canonical_version_cannot_enter_history(workflow):
    root, _, _, commit, publish, edit, _ = workflow
    path = root / "models/order/v1/schema.avsc"
    path.write_text(path.read_text() + "\n")
    edit()
    commit("changed canonical bytes but reused its exact version")
    publish()
    with pytest.raises(InputError, match="conflicting canonical snapshots"):
        ReleaseHistory(root).identities()


def test_full_decision_reads_history_from_bare_repo_without_writing_tags(workflow):
    root, git, base, commit, _, edit, _ = workflow
    edit()
    commit()
    bare = root / "publication.git"
    git("clone", "--bare", str(root), str(bare))
    before = git("--git-dir", str(bare), "for-each-ref", "--format=%(refname) %(objectname)")
    checker = ReleaseDecision(ChangeSet(root, base, "HEAD", "contracts", "models"),
                              published_repo=bare, consumer_registry="consumers.yml", full=True)
    result = checker.evaluate()
    assert result["release_allowed"], result
    assert before == git("--git-dir", str(bare), "for-each-ref", "--format=%(refname) %(objectname)")


def test_corporate_required_measurement_cannot_be_removed_in_new_major(workflow):
    root, _, base, commit, _, _, check = workflow
    new = root / "contracts/orders/v2"
    shutil.copytree(root / "contracts/orders/v1", new)
    data = read(new / "manifest.yaml")
    data["manifest_version"] = "2.0.0"
    data["predecessor"] = {"product": "orders/orders", "version": "1.0.0"}
    write(new / "manifest.yaml", data)
    schema = json.loads((new / "schema.avsc").read_text())
    schema["fields"] = [f for f in schema["fields"] if f["name"] != "total_amount"]
    (new / "schema.avsc").write_text(json.dumps(schema))
    meaning = read(new / "semantics.yml")
    del meaning["measurements"]["total_amount"]
    write(new / "semantics.yml", meaning)
    commit()
    result = check(base)
    assert not result["release_allowed"]
    assert any(f["check"] == "conformance" for c in result["checks"] for f in c["findings"])


@pytest.mark.parametrize("mutation,allowed", [
    ("remove", True), ("unit_only", False), ("rename", False),
    ("remove_one_of_two", True), ("remove_two", True), ("lose_retained_unit", False),
])
def test_explicit_field_removal_in_new_major_preserves_other_meaning_guards(
    git_repo, repo_root, mutation, allowed
):
    root, git = git_repo
    old = root / "contracts/v1"
    shutil.copytree(repo_root / "demo/contracts/orders/v1", old)
    data = read(old / "manifest.yaml")
    data["metadata"].update(namespace="inventory", name="items", conforms_to=[])
    write(old / "manifest.yaml", data)
    if mutation in {"remove_one_of_two", "remove_two", "lose_retained_unit"}:
        schema = json.loads((old / "schema.avsc").read_text())
        schema["fields"].append({"name": "tax_amount", "type": "double"})
        (old / "schema.avsc").write_text(json.dumps(schema))
        meaning = read(old / "semantics.yml")
        meaning["measurements"]["tax_amount"] = dict(meaning["measurements"]["total_amount"])
        write(old / "semantics.yml", meaning)
    pins = read(repo_root / "demo/consumers.yml")
    pins["consumers"] = pins["consumers"][:1]
    pins["consumers"][0]["product"] = "inventory/items"
    write(root / "consumers.yml", pins)
    git("add", "-A")
    git("commit", "-m", "published generic v1")
    base = git("rev-parse", "HEAD")
    old_contract = Contract.load(GitSource(root, base), Path("contracts/v1/manifest.yaml"))
    descriptor = release_descriptor(old_contract)
    git("-c", "tag.gpgsign=false", "tag", "-a", release_ref(ReleaseId("inventory/items", "1.0.0")).removeprefix("refs/tags/"), "-m", json.dumps(descriptor))
    new = root / "contracts/v2"
    shutil.copytree(old, new)
    manifest = read(new / "manifest.yaml")
    manifest["manifest_version"] = "2.0.0"
    manifest["predecessor"] = {"product": "inventory/items", "version": "1.0.0"}
    write(new / "manifest.yaml", manifest)
    schema = json.loads((new / "schema.avsc").read_text())
    if mutation in {"remove", "remove_one_of_two", "remove_two", "lose_retained_unit"}:
        schema["fields"] = [f for f in schema["fields"] if f["name"] != "total_amount"]
        if mutation == "remove_two":
            schema["fields"] = [f for f in schema["fields"] if f["name"] != "tax_amount"]
    elif mutation == "rename":
        next(f for f in schema["fields"] if f["name"] == "total_amount")["name"] = "amount"
    (new / "schema.avsc").write_text(json.dumps(schema))
    meaning = read(new / "semantics.yml")
    previous = meaning["measurements"].pop("total_amount")
    if mutation in {"remove_two", "lose_retained_unit"}:
        meaning["measurements"].pop("tax_amount")
    if mutation == "rename":
        meaning["measurements"]["amount"] = previous
    write(new / "semantics.yml", meaning)
    git("add", "-A")
    git("commit", "-m", mutation)
    result = ReleaseDecision(ChangeSet(root, base, "HEAD", "contracts"), published_repo=root,
                             consumer_registry="consumers.yml", full=True).evaluate()
    assert result["release_allowed"] == allowed, result
    semantic = result["contracts"][0]["semantics"]
    if mutation == "lose_retained_unit":
        assert semantic["status"] != "passed" and semantic["errors"]
        assert any(c["state"] == "known_to_unknown" for c in semantic["changes"])
    elif mutation in {"remove_one_of_two", "remove_two"}:
        assert semantic["status"] == "passed" and not semantic["errors"]
    assert old.exists() and ReleaseHistory(root).resolve(ReleaseId("inventory/items", "1.0.0")).digest == descriptor["bundle_digest"]
