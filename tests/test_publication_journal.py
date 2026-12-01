"""Exact publication proofs, pending barriers and inventory drift in real Git."""

import json
import subprocess
from dataclasses import replace

import pytest

from dpm.lib.inputs import InputError
from dpm.publication import prepare_release
from dpm.publication_journal import (
    PublicationPolicy,
    next_inventory,
    prepare_checkpoint,
    read_checkpoint,
    require_published,
)
from dpm.release_history import ReleaseHistory, inventory_digest
from dpm.sources import GitSource

POLICY = PublicationPolicy("a" * 64, "contracts", "models", "consumers.yml", "b" * 40)


def store(root, item):
    # Objects are written only by this disposable client-side fixture.
    if item.kind == "commit":
        subprocess.run(["git", "-C", str(root), "hash-object", "-w", "-t", "tree", "--stdin"],
                       input=b"", capture_output=True, check=True)
    oid = subprocess.run(["git", "-C", str(root), "hash-object", "-w", "-t", item.kind, "--stdin"],
                         input=item.data, capture_output=True, check=True).stdout.decode().strip()
    assert oid == item.oid
    subprocess.run(["git", "-C", str(root), "update-ref", item.ref, oid], check=True)


@pytest.fixture
def journal(git_repo):
    root, git = git_repo
    source = GitSource(root, "HEAD")
    empty = inventory_digest({})
    prepared = prepare_checkpoint(source, POLICY, previous=None, before_digest=empty,
                                  after_digest=empty, releases={})
    store(root, prepared)
    return root, git, source, prepared


def test_bootstrap_and_pending_are_distinct(journal):
    root, git, source, prepared = journal
    checkpoint = read_checkpoint(root, POLICY)
    assert checkpoint.oid == prepared.oid
    assert checkpoint.source_commit == source.commit
    assert checkpoint.previous_receipt is None
    assert git("ls-tree", POLICY.checkpoint_ref) == ""  # No copies of source files.
    require_published(ReleaseHistory(root), checkpoint, source_commit=source.commit)
    git("commit", "--allow-empty", "-m", "unpublished merge")
    with pytest.raises(InputError, match="previous main publication"):
        require_published(ReleaseHistory(root), checkpoint, source_commit=git("rev-parse", "HEAD"))


def test_no_release_commit_still_advances_append_only_proof(journal):
    root, git, _, prepared = journal
    old = read_checkpoint(root, POLICY)
    git("commit", "--allow-empty", "-m", "docs or consumer-only merge")
    source = GitSource(root, "HEAD")
    item = prepare_checkpoint(source, POLICY, previous=old.oid, before_digest=old.after_digest,
                              after_digest=old.after_digest, releases={})
    assert prepare_checkpoint(source, POLICY, previous=old.oid, before_digest=old.after_digest,
                              after_digest=old.after_digest, releases={}) == item
    assert item.oid != prepared.oid
    store(root, item)
    assert git("rev-parse", POLICY.checkpoint_ref + "^") == prepared.oid
    require_published(ReleaseHistory(root), read_checkpoint(root, POLICY), source_commit=source.commit)


def test_missing_checkpoint_cannot_be_known_empty(git_repo):
    root, _ = git_repo
    with pytest.raises(InputError):
        read_checkpoint(root, POLICY)


@pytest.mark.parametrize("field,value", [
    ("context_digest", "b" * 64), ("contracts_root", "other"), ("consumer_registry", "other.yml"),
    ("registry_root", "other-models"), ("target_ref", "refs/heads/other"),
])
def test_checkpoint_bound_to_installation_policy(journal, field, value):
    root, _, _, _ = journal
    with pytest.raises(InputError, match="policy mismatch"):
        read_checkpoint(root, replace(POLICY, **{field: value}))


@pytest.mark.parametrize("mutation", ["message", "extra-header", "nonempty-tree", "duplicate-json", "oversized"])
def test_forged_or_noncanonical_checkpoint_refused(journal, mutation):
    root, git, _, item = journal
    raw = item.data
    if mutation == "message":
        raw = raw[:-1] + b" \n"
    elif mutation == "extra-header":
        raw = raw.replace(b"\n\n", b"\nencoding UTF-8\n\n", 1)
    elif mutation == "nonempty-tree":
        raw = raw.replace(raw.splitlines()[0], b"tree " + git("rev-parse", "HEAD^{tree}").encode(), 1)
    elif mutation == "duplicate-json":
        raw = raw.replace(b'"format":', b'"format":"ignored","format":', 1)
    else:
        raw += b" " * 65536
    oid = subprocess.run(["git", "-C", str(root), "hash-object", "-w", "-t", "commit", "--stdin"],
                         input=raw, capture_output=True, check=True).stdout.decode().strip()
    with pytest.raises(InputError):
        read_checkpoint(root, POLICY, oid=oid)


def test_full_inventory_detects_unexpected_release_even_without_pins(journal):
    root, git, _, _ = journal
    checkpoint = read_checkpoint(root, POLICY)
    # A valid annotated release object is unnecessary: inventory mismatch alone
    # must already refuse, before any consumer requests a historical version.
    import yaml

    from dpm.comparison import Contract
    from dpm.release_history import release_descriptor

    folder = root / "contracts/orders/v1"
    folder.mkdir(parents=True)
    (folder / "manifest.yaml").write_text(yaml.safe_dump({
        "metadata": {"name": "orders", "namespace": "sales"}, "manifest_version": "1.0.0",
        "schema": {"file": "schema.avsc"},
    }))
    (folder / "schema.avsc").write_text(json.dumps({"type": "record", "name": "Order", "fields": []}))
    git("add", "-A")
    git("commit", "-m", "unpublished contract")
    source = GitSource(root, "HEAD")
    release = prepare_release(source, release_descriptor(Contract.load(source, folder.relative_to(root) / "manifest.yaml")))
    history = ReleaseHistory(root)
    expected_after = next_inventory(history, (release,))
    store(root, release)
    assert ReleaseHistory(root).digest == expected_after
    with pytest.raises(InputError, match="inventory disagrees"):
        require_published(ReleaseHistory(root), checkpoint)
    with pytest.raises(InputError, match="only add new"):
        next_inventory(ReleaseHistory(root), (release,))
    git("update-ref", "-d", release.ref)
    require_published(ReleaseHistory(root), checkpoint)


@pytest.mark.parametrize("field,value", [
    ("contracts_root", "../contracts"), ("registry_root", "/models"),
    ("target_ref", "refs/heads/a..b"), ("checkpoint_ref", "refs/heads/main"),
    ("context_digest", "mutable"),
])
def test_invalid_policy_refused(field, value):
    with pytest.raises(InputError):
        replace(POLICY, **{field: value})
