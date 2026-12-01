"""Published releases resolve immutable Git content, never archive copies in HEAD."""

import json
import shutil

import pytest
import yaml

from dpm.comparison import BranchId, Contract
from dpm.dependencies import ReleaseId
from dpm.lib.inputs import InputError
from dpm.release_history import ReleaseHistory, release_descriptor, release_ref
from dpm.sources import GitSource


@pytest.fixture
def published_contract(git_repo):
    root, git = git_repo
    folder = root / "contracts/orders/v1"
    folder.mkdir(parents=True)
    path = folder / "manifest.yaml"
    path.write_text(yaml.safe_dump({
        "metadata": {"namespace": "sales", "name": "orders"},
        "manifest_version": "1.0.0", "schema": {"file": "schema.avsc"},
    }))
    (folder / "schema.avsc").write_text(json.dumps({
        "type": "record", "name": "Order", "fields": [{"name": "id", "type": "string"}],
    }))
    git("add", "-A")
    git("commit", "-m", "first contract")
    commit = git("rev-parse", "HEAD")
    contract = Contract.load(GitSource(root, commit), path.relative_to(root))
    descriptor = release_descriptor(contract)
    return root, git, contract, descriptor


def tag(git, descriptor, *, ref=None, commit=None):
    identity = ReleaseId.parse(descriptor["release"], "fixture")
    ref = ref or release_ref(identity)
    git("-c", "tag.gpgsign=false", "tag", "-a", ref.removeprefix("refs/tags/"),
        "-m", json.dumps(descriptor), commit or descriptor["source_commit"])
    return identity, ref


def test_pin_reads_old_commit_after_working_path_is_removed(published_contract):
    root, git, contract, descriptor = published_contract
    identity, _ = tag(git, descriptor)
    path = contract.path
    git("rm", "-r", str(path.parent))
    git("commit", "-m", "working path no longer exists")
    released = ReleaseHistory(root).resolve(identity)
    assert released.contract.source.commit == descriptor["source_commit"]
    assert released.contract.manifest["manifest_version"] == "1.0.0"
    assert released.files == descriptor["files"]
    assert not (root / path).exists()


def test_missing_history_is_not_an_explicitly_empty_repository(published_contract):
    root, _, _, _ = published_contract
    unknown = ReleaseHistory(None)
    assert not unknown.known and unknown.evidence()["state"] == "unknown"
    with pytest.raises(InputError, match="published-repo"):
        unknown.identities()
    with pytest.raises(InputError, match="published-repo"):
        unknown.latest(BranchId("sales/orders", 1, "data_product"))
    empty = ReleaseHistory(root)
    assert empty.known and empty.identities() == ()
    assert empty.latest(BranchId("sales/orders", 1, "data_product")) is None


def test_lightweight_tag_is_not_a_published_descriptor(published_contract):
    root, git, _, descriptor = published_contract
    identity = ReleaseId.parse(descriptor["release"], "fixture")
    git("tag", release_ref(identity).removeprefix("refs/tags/"))
    with pytest.raises(InputError, match="annotated"):
        ReleaseHistory(root)


@pytest.mark.parametrize("field", ["bundle_digest", "files", "identity", "manifest", "target"])
def test_rejects_descriptors_that_do_not_describe_the_target(published_contract, field):
    root, git, _, descriptor = published_contract
    ref = None
    if field == "bundle_digest":
        descriptor["bundle_digest"] = "0" * 64
    elif field == "files":
        descriptor["files"]["schema.avsc"] = "0" * 64
    elif field == "identity":
        descriptor["release"]["version"] = "1.0.1"
    elif field == "manifest":
        descriptor["manifest_path"] = "../manifest.yaml"
    else:
        git("commit", "--allow-empty", "-m", "a different commit")
        descriptor["source_commit"] = git("rev-parse", "HEAD")
        # Tag deliberately targets the first commit, not its descriptor commit.
    commit = git("rev-parse", "HEAD~1") if field == "target" else None
    identity, _ = tag(git, descriptor, ref=ref, commit=commit)
    with pytest.raises(InputError):
        ReleaseHistory(root).resolve(identity)


def test_tag_name_must_match_descriptor_identity(published_contract):
    root, git, _, descriptor = published_contract
    tag(git, descriptor, ref="refs/tags/dpm/releases/data_product/other/orders/1.0.0")
    with pytest.raises(InputError, match="identity disagree"):
        ReleaseHistory(root)


def test_duplicate_json_fields_are_not_silently_overwritten(published_contract):
    root, git, _, descriptor = published_contract
    identity = ReleaseId.parse(descriptor["release"], "fixture")
    raw = json.dumps(descriptor).replace('"format":', '"format":"ignored", "format":', 1)
    git("-c", "tag.gpgsign=false", "tag", "-a", release_ref(identity).removeprefix("refs/tags/"),
        "-m", raw)
    with pytest.raises(InputError, match="duplicate"):
        ReleaseHistory(root)


@pytest.mark.parametrize("mutation", ["delete", "move", "add"])
def test_changed_refs_invalidate_the_captured_history(published_contract, mutation):
    root, git, _, descriptor = published_contract
    identity, ref = tag(git, descriptor)
    history = ReleaseHistory(root)
    if mutation == "delete":
        git("tag", "-d", ref.removeprefix("refs/tags/"))
    elif mutation == "move":
        git("commit", "--allow-empty", "-m", "other commit")
        git("tag", "-f", ref.removeprefix("refs/tags/"))
    else:
        descriptor["release"]["version"] = "1.0.1"
        tag(git, descriptor)
    # Resolving the original snapshot is stable, but no fresh approval can use it.
    assert history.resolve(identity).identity == identity
    with pytest.raises(InputError, match="changed during validation"):
        history.assert_unchanged()


def test_bare_repository_and_ambient_namespace_do_not_change_the_source(published_contract, tmp_path, monkeypatch):
    root, git, _, descriptor = published_contract
    identity, _ = tag(git, descriptor)
    bare = tmp_path / "published.git"
    git("clone", "--bare", str(root), str(bare))
    monkeypatch.setenv("GIT_NAMESPACE", "hidden")
    monkeypatch.setenv("GIT_DIR", str(tmp_path / "nonexistent.git"))
    released = ReleaseHistory(bare).resolve(identity)
    assert released.contract.version.text == "1.0.0"
    assert released.contract.source.repo_path == bare


def test_bare_history_preserves_quarantine_and_alternate_object_stores(published_contract, tmp_path, monkeypatch):
    root, git, _, descriptor = published_contract
    identity, ref = tag(git, descriptor)
    oid = git("rev-parse", ref)
    bare = tmp_path / "published.git"
    git("clone", "--bare", str(root), str(bare))
    alternate = tmp_path / "alternate-objects"
    (bare / "objects").rename(alternate)
    (bare / "objects").mkdir()
    quarantine = tmp_path / "quarantine-objects"
    (quarantine / oid[:2]).mkdir(parents=True)
    shutil.move(alternate / oid[:2] / oid[2:], quarantine / oid[:2] / oid[2:])
    monkeypatch.setenv("GIT_OBJECT_DIRECTORY", str(quarantine))
    monkeypatch.setenv("GIT_ALTERNATE_OBJECT_DIRECTORIES", str(alternate))
    released = ReleaseHistory(bare).resolve(identity)
    assert released.digest == descriptor["bundle_digest"]


def test_missing_promised_blob_fails_without_lazy_fetch(published_contract, tmp_path, monkeypatch):
    root, git, contract, descriptor = published_contract
    identity, _ = tag(git, descriptor)
    bare = tmp_path / "partial.git"
    git("clone", "--bare", str(root), str(bare))
    blob = git("rev-parse", f"HEAD:{contract.path.parent}/schema.avsc")
    missing = bare / "objects" / blob[:2] / blob[2:]
    missing.unlink()
    git("--git-dir", str(bare), "config", "remote.origin.url", root.as_uri())
    git("--git-dir", str(bare), "config", "remote.origin.promisor", "true")
    git("--git-dir", str(bare), "config", "extensions.partialClone", "origin")
    monkeypatch.setenv("GIT_NO_LAZY_FETCH", "0")
    with pytest.raises(InputError):
        ReleaseHistory(bare).resolve(identity)
    assert not missing.exists()
    # Positive fixture control: ordinary Git really can obtain the promised blob
    # from this local-only remote when the reader's no-fetch override is absent.
    assert git("--git-dir", str(bare), "cat-file", "blob", blob)


def test_shallow_repository_is_not_an_authoritative_empty_history(published_contract, tmp_path):
    root, git, _, descriptor = published_contract
    tag(git, descriptor)
    shallow = tmp_path / "shallow"
    git("-c", "protocol.file.allow=always", "clone", "--depth=1", root.as_uri(), str(shallow))
    with pytest.raises(InputError, match="shallow"):
        ReleaseHistory(shallow)


def test_latest_uses_semver_not_tag_creation_order(published_contract):
    root, git, contract, descriptor = published_contract
    tag(git, descriptor)
    path = root / contract.path
    data = yaml.safe_load(path.read_text())
    data["manifest_version"] = "1.1.0"
    path.write_text(yaml.safe_dump(data))
    git("add", "-A")
    git("commit", "-m", "minor release")
    latest = Contract.load(GitSource(root, "HEAD"), contract.path)
    tag(git, release_descriptor(latest))
    history = ReleaseHistory(root)
    assert history.latest(contract.branch).identity.version == "1.1.0"


def test_build_metadata_does_not_silently_choose_a_latest(published_contract):
    root, git, contract, _ = published_contract
    for version in ["1.0.0+first", "1.0.0+second"]:
        path = root / contract.path
        data = yaml.safe_load(path.read_text())
        data["manifest_version"] = version
        path.write_text(yaml.safe_dump(data))
        git("add", "-A")
        git("commit", "-m", version)
        tag(git, release_descriptor(Contract.load(GitSource(root, "HEAD"), contract.path)))
    with pytest.raises(InputError, match="ambiguous"):
        ReleaseHistory(root).latest(contract.branch)


def test_evidence_distinguishes_descriptor_from_validated_content(published_contract):
    root, git, _, descriptor = published_contract
    identity, _ = tag(git, descriptor)
    history = ReleaseHistory(root)
    assert not history.evidence()["releases"][0]["content_validated"]
    history.resolve(identity)
    assert history.evidence()["releases"][0]["content_validated"]


@pytest.mark.parametrize("mutation", ["tree", "commit", "missing"])
def test_canonical_snapshot_must_match_the_original_commit(published_contract, mutation):
    root, git, _, _ = published_contract
    path = root / "contracts/orders/v1/manifest.yaml"
    data = yaml.safe_load(path.read_text())
    data["metadata"]["conforms_to"] = [{"entity": "order@1"}]
    path.write_text(yaml.safe_dump(data))
    model = root / "models/order"
    model.mkdir(parents=True)
    (model / "manifest.yaml").write_text(yaml.safe_dump({
        "kind": "canonical_entity", "metadata": {"namespace": "canonical", "name": "order"},
        "manifest_version": "1.0.0", "schema": {"file": "schema.avsc"},
    }))
    (model / "schema.avsc").write_text((path.parent / "schema.avsc").read_text())
    git("add", "-A")
    git("commit", "-m", "canonical dependency")
    contract = Contract.load(GitSource(root, "HEAD"), path.relative_to(root))
    descriptor = release_descriptor(contract, canonical_root="models")
    if mutation == "missing":
        descriptor["canonical_registry"] = None
    else:
        descriptor["canonical_registry"]["tree_oid" if mutation == "tree" else "source_commit"] = "0" * 40
    identity, _ = tag(git, descriptor)
    with pytest.raises(InputError):
        ReleaseHistory(root).resolve(identity)
