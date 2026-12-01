"""Publication objects describe an exact source; they do not modify any refs."""

import copy
import subprocess

import pytest

from dpm.comparison import Contract
from dpm.dependencies import ReleaseId
from dpm.lib.inputs import InputError
from dpm.publication import prepare_release
from dpm.release_history import ReleaseHistory, release_descriptor
from dpm.sources import GitSource


@pytest.fixture
def publication_source(contract_repo):
    root, git, write, checkpoint = contract_repo
    path = write("contracts/orders/v1")
    commit = checkpoint("first contract")
    source = GitSource(root, commit)
    descriptor = release_descriptor(Contract.load(source, path.relative_to(root)))
    return root, git, source, descriptor


def test_deterministic_object_does_not_write_objects_refs_or_worktree(publication_source):
    root, git, source, descriptor = publication_source
    refs = git("show-ref")
    status = git("status", "--porcelain")
    first = prepare_release(source, descriptor)
    assert prepare_release(source, copy.deepcopy(descriptor)) == first
    assert git("show-ref") == refs
    assert git("status", "--porcelain") == status
    result = subprocess.run(["git", "-C", str(root), "cat-file", "-e", first.oid], capture_output=True)
    assert result.returncode != 0  # hash-object without -w has not stored it.
    oid = subprocess.run(["git", "-C", str(root), "hash-object", "-w", "-t", "tag", "--stdin"],
                         input=first.data, capture_output=True, check=True).stdout.decode().strip()
    assert oid == first.oid
    git("update-ref", first.ref, oid)
    released = ReleaseHistory(root).resolve(ReleaseId.parse(descriptor["release"], "test"))
    assert released.contract.source.commit == source.commit
    assert released.digest == descriptor["bundle_digest"]


def test_preparation_ignores_dirty_or_deleted_working_files(publication_source):
    root, git, source, descriptor = publication_source
    expected = prepare_release(source, descriptor)
    git("rm", "-r", "contracts")
    git("commit", "-m", "remove working path")
    assert not (root / descriptor["manifest_path"]).exists()
    assert prepare_release(source, descriptor) == expected


@pytest.mark.parametrize("mutation", ["commit", "identity", "path", "digest", "file", "extra", "large"])
def test_wrong_or_unbounded_descriptor_refused(publication_source, mutation):
    _, _, source, descriptor = publication_source
    descriptor = copy.deepcopy(descriptor)
    if mutation == "commit":
        descriptor["source_commit"] = "0" * 40
    elif mutation == "identity":
        descriptor["release"]["version"] = "1.0.1"
    elif mutation == "path":
        descriptor["manifest_path"] = "../manifest.yaml"
    elif mutation == "digest":
        descriptor["bundle_digest"] = "0" * 64
    elif mutation == "file":
        descriptor["files"]["data.avsc"] = "0" * 64
    elif mutation == "extra":
        descriptor["unexpected"] = "not part of format"
    else:
        descriptor["files"]["x" * 65536] = "0" * 64
    with pytest.raises(InputError):
        prepare_release(source, descriptor)


def test_native_sha256_repository_uses_its_own_object_format(publication_source):
    root, git, _, descriptor = publication_source
    target = root / "sha256"
    target.mkdir()
    git("-C", str(target), "init", "--initial-branch=main", "--object-format=sha256")
    import shutil
    from pathlib import Path
    shutil.copytree(root / "contracts", target / "contracts")
    git("-C", str(target), "add", "-A")
    git("-C", str(target), "commit", "-m", "SHA256 source")
    source = GitSource(target, "HEAD")
    contract = Contract.load(source, Path(descriptor["manifest_path"]))
    prepared = prepare_release(source, release_descriptor(contract))
    assert len(source.commit) == len(prepared.oid) == 64
    oid = subprocess.run(["git", "-C", str(target), "hash-object", "-w", "-t", "tag", "--stdin"],
                         input=prepared.data, capture_output=True, check=True).stdout.decode().strip()
    assert oid == prepared.oid
    git("-C", str(target), "update-ref", prepared.ref, oid)
    history = ReleaseHistory(target)
    assert history.resolve(ReleaseId.parse(descriptor["release"], "test")).contract.source.commit == source.commit
    from dpm.publication_journal import PublicationPolicy, read_checkpoint
    from dpm.publication_plan import bootstrap_object
    policy = PublicationPolicy("a" * 64, "contracts", "models", "consumers.yml", source.commit)
    checkpoint = bootstrap_object(target, policy)
    assert len(checkpoint.oid) == 64
    subprocess.run(["git", "-C", str(target), "hash-object", "-w", "-t", "tree", "--stdin"],
                   input=b"", capture_output=True, check=True)
    oid = subprocess.run(["git", "-C", str(target), "hash-object", "-w", "-t", "commit", "--stdin"],
                         input=checkpoint.data, capture_output=True, check=True).stdout.decode().strip()
    git("-C", str(target), "update-ref", checkpoint.ref, oid)
    assert read_checkpoint(target, policy).source_commit == source.commit


def test_deep_history_json_is_a_typed_refusal(publication_source):
    root, git, source, _ = publication_source
    message = '{"extra":' + '[' * 2000 + '0' + ']' * 2000 + '}'
    git("-c", "tag.gpgsign=false", "tag", "-a", "dpm/releases/data_product/sales/orders/1.0.0",
        "-m", message, source.commit)
    with pytest.raises(InputError):
        ReleaseHistory(root)
