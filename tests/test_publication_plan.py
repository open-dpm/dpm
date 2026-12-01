"""Fresh checks bind main, complete history and the exact atomic batch."""

import shutil
import subprocess
from dataclasses import replace

import pytest

from dpm.lib.inputs import InputError
from dpm.publication_journal import PublicationPolicy, read_checkpoint
from dpm.publication_plan import (
    bootstrap_object,
    check_main_update,
    check_publication_updates,
    plan_publication,
)
from dpm.publication_transport import push_atomic
from dpm.release_history import ReleaseHistory


def write_objects(root, objects):
    subprocess.run(["git", "-C", str(root), "hash-object", "-w", "-t", "tree", "--stdin"],
                   input=b"", capture_output=True, check=True)
    for item in objects:
        result = subprocess.run(["git", "-C", str(root), "hash-object", "-w", "-t", item.kind, "--stdin"],
                                input=item.data, capture_output=True, check=True)
        assert result.stdout.decode().strip() == item.oid


def install(root, git, objects):
    write_objects(root, objects)
    for item in objects:
        git("update-ref", item.ref, item.oid)


@pytest.fixture
def client(git_repo, repo_root):
    root, git = git_repo
    shutil.copytree(repo_root / "examples/canonical/order/v1", root / "models/order/v1")
    (root / "contracts").mkdir()
    (root / "contracts/.keep").touch()
    (root / "consumers.yml").write_text('version: "1.0"\nconsumers: []\n')
    git("add", "-A")
    git("commit", "-m", "explicit root-approved bootstrap")
    base = git("rev-parse", "HEAD")
    policy = PublicationPolicy("a" * 64, "contracts", "models", "consumers.yml", base)
    install(root, git, (bootstrap_object(root, policy),))

    def candidate(message="first product"):
        git("checkout", "-B", "candidate", "main")
        shutil.copytree(repo_root / "demo/contracts/orders/v1", root / "contracts/orders/v1", dirs_exist_ok=True)
        git("add", "-A")
        git("commit", "-m", message)
        head = git("rev-parse", "HEAD")
        git("checkout", "main")
        return head

    return root, git, policy, base, candidate


def test_full_merge_publication_exact_retry_and_no_release_checkpoint(client):
    root, git, policy, base, candidate = client
    source = candidate()
    preview = check_main_update(root, policy, base, source)
    assert preview.source_commit == source
    assert preview.report["status"] == "passed"
    assert len(preview.objects) >= 2
    assert not git("for-each-ref", "--format=%(refname)", "refs/tags/dpm/releases/")
    git("update-ref", policy.target_ref, source, base)
    plan = plan_publication(root, policy, source)
    assert plan == preview
    assert check_publication_updates(root, policy, list(plan.updates())) == plan
    install(root, git, plan.objects)
    assert plan_publication(root, policy, source) is None
    assert read_checkpoint(root, policy).source_commit == source
    assert all(item["source_commit"] == source for item in ReleaseHistory(root).evidence()["releases"])
    git("reset", "--hard", source)
    git("checkout", "-b", "docs")
    (root / "README.md").write_text("Only documentation\n")
    git("add", "README.md")
    git("commit", "-m", "docs only")
    docs = git("rev-parse", "HEAD")
    git("checkout", "main")
    no_release = check_main_update(root, policy, source, docs)
    assert no_release.report["candidate_releases"] == []
    assert len(no_release.objects) == 1
    git("update-ref", policy.target_ref, docs, source)
    install(root, git, no_release.objects)
    assert plan_publication(root, policy, docs) is None
    assert read_checkpoint(root, policy).previous_receipt == plan.objects[-1].oid


def test_pending_blocks_next_main_update_and_repeated_plan_is_exact(client):
    root, git, policy, base, candidate = client
    source = candidate()
    preview = check_main_update(root, policy, base, source)
    git("update-ref", policy.target_ref, source, base)
    git("checkout", "-b", "later", source)
    git("commit", "--allow-empty", "-m", "next merge")
    later = git("rev-parse", "HEAD")
    git("checkout", "main")
    with pytest.raises(InputError, match="publication must finish"):
        check_main_update(root, policy, source, later)
    assert plan_publication(root, policy, source) == preview
    # A failed publication has not advanced journal or created any release.
    assert read_checkpoint(root, policy).source_commit == base
    assert ReleaseHistory(root).identities() == ()


@pytest.mark.parametrize("mutation", ["omit-tag", "extra", "old-checkpoint", "wrong-oid", "duplicate", "mixed-main"])
def test_publication_rejects_any_nonexact_batch(client, mutation):
    root, git, policy, base, candidate = client
    source = candidate()
    git("update-ref", policy.target_ref, source, base)
    plan = plan_publication(root, policy, source)
    updates = list(plan.updates())
    if mutation == "omit-tag":
        updates.pop(0)
    elif mutation == "extra":
        updates.append(("0" * 40, source, "refs/tags/extra"))
    elif mutation == "old-checkpoint":
        old, new, ref = updates[-1]
        updates[-1] = "0" * len(old), new, ref
    elif mutation == "wrong-oid":
        old, _, ref = updates[0]
        updates[0] = old, source, ref
    elif mutation == "duplicate":
        updates.append(updates[0])
    else:
        updates.append((base, source, policy.target_ref))
    with pytest.raises(InputError, match="incoming batch differs"):
        check_publication_updates(root, policy, updates)


def test_preexisting_exact_tag_is_conflict_not_partial_success(client):
    root, git, policy, base, candidate = client
    source = candidate()
    git("update-ref", policy.target_ref, source, base)
    plan = plan_publication(root, policy, source)
    install(root, git, plan.objects[:1])
    with pytest.raises(InputError, match="inventory disagrees"):
        plan_publication(root, policy, source)


def test_terminal_receipt_must_match_recomputed_core_plan(client):
    root, git, policy, base, candidate = client
    source = candidate()
    git("update-ref", policy.target_ref, source, base)
    plan = plan_publication(root, policy, source)
    install(root, git, plan.objects)
    receipt = plan.objects[-1]
    from dpm.publication_journal import prepare_checkpoint
    from dpm.sources import GitSource
    # Canonical bytes and valid source/current digest alone are insufficient.
    cp = read_checkpoint(root, policy)
    forged = prepare_checkpoint(GitSource(root, source), policy, previous=cp.previous_receipt,
                                 before_digest="b" * 64, after_digest=cp.after_digest,
                                 releases=cp.releases)
    install(root, git, (forged,))
    with pytest.raises(InputError, match="exact replay"):
        plan_publication(root, policy, source)
    git("update-ref", policy.checkpoint_ref, receipt.oid)
    assert plan_publication(root, policy, source) is None


def test_stale_job_and_wrong_bootstrap_do_not_get_success(client):
    root, git, policy, base, candidate = client
    source = candidate()
    git("update-ref", policy.target_ref, source, base)
    with pytest.raises(InputError, match="no longer current main"):
        plan_publication(root, policy, base)
    wrong = replace(policy, bootstrap_commit=source)
    with pytest.raises(InputError):
        plan_publication(root, wrong, source)


def test_native_atomic_push_rolls_back_all_refs_when_one_update_fails(client, tmp_path):
    root, git, policy, base, candidate = client
    source = candidate()
    git("update-ref", policy.target_ref, source, base)
    plan = plan_publication(root, policy, source)
    server = tmp_path / "server.git"
    git("clone", "--bare", str(root), str(server))
    hook = server / "hooks/update"
    hook.write_text('#!/bin/sh\ncase "$1" in refs/heads/dpm-published) exit 1 ;; esac\nexit 0\n')
    hook.chmod(0o755)
    before = subprocess.check_output(["git", "-C", str(server), "show-ref"])
    with pytest.raises(InputError):
        push_atomic(root, str(server), plan)
    assert subprocess.check_output(["git", "-C", str(server), "show-ref"]) == before
    hook.unlink()
    push_atomic(root, str(server), plan)
    assert plan_publication(server, policy, source) is None


def test_transport_does_not_fall_back_when_server_has_no_atomic_capability(client, tmp_path):
    root, git, policy, base, candidate = client
    source = candidate()
    git("update-ref", policy.target_ref, source, base)
    plan = plan_publication(root, policy, source)
    server = tmp_path / "no-atomic.git"
    git("clone", "--bare", str(root), str(server))
    git("-C", str(server), "config", "receive.advertiseAtomic", "false")
    before = subprocess.check_output(["git", "-C", str(server), "show-ref"])
    with pytest.raises(InputError, match="atomic"):
        push_atomic(root, str(server), plan)
    assert subprocess.check_output(["git", "-C", str(server), "show-ref"]) == before


def test_bootstrap_cannot_name_an_annotated_tag_object(client):
    root, git, policy, base, _ = client
    git("-c", "tag.gpgsign=false", "tag", "-a", "bootstrap-pointer", "-m", "indirect source", base)
    oid = git("rev-parse", "refs/tags/bootstrap-pointer")
    with pytest.raises(InputError, match="directly name"):
        bootstrap_object(root, replace(policy, bootstrap_commit=oid))


@pytest.mark.parametrize("field,value", [("tree_oid", "0" * 40), ("source_commit", "0" * 40), ("root", "absent")])
def test_publisher_refuses_wrong_same_commit_canonical_snapshot(client, field, value):
    root, _, policy, base, candidate = client
    source = candidate()
    plan = check_main_update(root, policy, base, source)
    import copy

    from dpm.publication import prepare_release
    from dpm.sources import GitSource
    descriptor = copy.deepcopy(next(d for d in plan.report["candidate_releases"] if d["release"]["kind"] == "data_product"))
    descriptor["canonical_registry"][field] = value
    with pytest.raises(InputError):
        prepare_release(GitSource(root, source), descriptor)


def test_real_consumer_pin_only_publishes_checkpoint_without_a_new_tag(client, repo_root):
    root, git, policy, base, candidate = client
    source = candidate()
    git("update-ref", policy.target_ref, source, base)
    first = plan_publication(root, policy, source)
    install(root, git, first.objects)
    inventory = ReleaseHistory(root).digest
    git("reset", "--hard", source)
    git("checkout", "-b", "consumer-pin")
    import yaml
    consumers = yaml.safe_load((repo_root / "demo/consumers.yml").read_text())
    consumers["consumers"] = consumers["consumers"][:1]
    (root / "consumers.yml").write_text(yaml.safe_dump(consumers))
    git("add", "consumers.yml")
    git("commit", "-m", "first real consumer pins published v1")
    pin = git("rev-parse", "HEAD")
    git("checkout", "main")
    plan = check_main_update(root, policy, source, pin)
    assert plan.report["transition_allowed"]
    assert plan.report["candidate_releases"] == []
    assert len(plan.objects) == 1
    git("update-ref", policy.target_ref, pin, source)
    install(root, git, plan.objects)
    assert ReleaseHistory(root).digest == inventory
    assert plan_publication(root, policy, pin) is None
