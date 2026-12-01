"""Fresh, platform-independent release plans for merge and publication gates."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

from dpm.comparison import ChangeSet
from dpm.lib.inputs import InputError
from dpm.publication import PreparedObject, prepare_release
from dpm.publication_journal import (
    Checkpoint,
    PublicationPolicy,
    next_inventory,
    prepare_checkpoint,
    read_checkpoint,
    require_published,
)
from dpm.release import ReleaseDecision
from dpm.release_history import ReleaseHistory, inventory_digest
from dpm.sources import GitSource, _git

MAX_TRANSACTION_REFS = 64
MAX_TRANSACTION_BYTES = 16384


@dataclass(frozen=True)
class PublicationPlan:
    source_commit: str
    previous_checkpoint: str
    objects: tuple[PreparedObject, ...]
    report: dict[str, Any]

    def updates(self) -> tuple[tuple[str, str, str], ...]:
        return tuple((self.previous_checkpoint if item.kind == "commit" else "0" * len(item.oid),
                      item.oid, item.ref) for item in self.objects)


def current_commit(repo: Path, ref: str) -> str:
    return _git(repo, "rev-parse", "--verify", f"{ref}^{{commit}}").decode().strip()


def _fresh(repo: Path, policy: PublicationPolicy, target: str, checkpoint: Checkpoint,
           history: ReleaseHistory) -> None:
    if (current_commit(repo, policy.target_ref) != target
            or current_commit(repo, policy.checkpoint_ref) != checkpoint.oid):
        raise InputError("publication", "target_changed", "target/checkpoint changed; fetch and recheck")
    history.assert_unchanged()


def _plan(repo: Path, policy: PublicationPolicy, source: str, checkpoint: Checkpoint,
          history: ReleaseHistory) -> PublicationPlan:
    changes = ChangeSet(repo, checkpoint.source_commit, source, policy.contracts_root, policy.registry_root)
    if changes.head_source.commit != source:
        raise InputError(source, "publication", "source must be a full exact commit ID")
    _git(repo, "merge-base", "--is-ancestor", checkpoint.source_commit, source)
    report = ReleaseDecision(changes, published_history=history, consumer_registry=policy.consumer_registry,
                             full=True).evaluate()
    if report["status"] != "passed":
        reasons = sorted({item["code"] for item in report["findings"]})
        raise InputError(source, "release_check_failed", ", ".join(reasons) or "full release check refused")
    objects = tuple(sorted((prepare_release(changes.head_source, descriptor)
                            for descriptor in report["candidate_releases"]), key=lambda item: item.ref))
    if history.digest is None:
        raise InputError("publication", "publication", "published inventory is unknown")
    after_digest = next_inventory(history, objects)
    checkpoint_object = prepare_checkpoint(
        changes.head_source, policy, previous=checkpoint.oid, before_digest=history.digest,
        after_digest=after_digest, releases={item.ref: item.oid for item in objects},
    )
    plan = PublicationPlan(source, checkpoint.oid, (*objects, checkpoint_object), report)
    raw = "".join(f"{old} {new} {ref}\n" for old, new, ref in plan.updates()).encode()
    if len(plan.objects) > MAX_TRANSACTION_REFS or len(raw) > MAX_TRANSACTION_BYTES:
        raise InputError(source, "publication", "release batch exceeds atomic transaction limit")
    return plan


def bootstrap_object(repo: str | Path, policy: PublicationPolicy) -> PreparedObject:
    """Root-approved installation anchor, not inferred from a missing history."""
    empty = inventory_digest({})
    source = GitSource(repo, policy.bootstrap_commit)
    if source.commit != policy.bootstrap_commit:
        raise InputError("publication bootstrap", "publication", "bootstrap must directly name the approved commit")
    return prepare_checkpoint(source, policy, previous=None,
                              before_digest=empty, after_digest=empty, releases={})


def verify_terminal(repo: Path, policy: PublicationPolicy, checkpoint: Checkpoint,
                    history: ReleaseHistory) -> None:
    """Rebuild the last batch, including its exact receipt and tag OIDs.

    Earlier batches derive authority from the installed anchor and protected
    append-only checkpoint: the gate checks each terminal batch before advancing.
    This is not an import/audit API for arbitrary untrusted journal histories.
    """
    require_published(history, checkpoint)
    anchor = bootstrap_object(repo, policy)
    if checkpoint.previous_receipt is None:
        if checkpoint.oid != anchor.oid:
            raise InputError("publication", "publication", "checkpoint is not the installed bootstrap anchor")
        return
    _git(repo, "merge-base", "--is-ancestor", anchor.oid, checkpoint.oid)
    previous = read_checkpoint(repo, policy, oid=checkpoint.previous_receipt)
    before = history.before_publication(checkpoint.releases)
    require_published(before, previous)
    expected = _plan(repo, policy, checkpoint.source_commit, previous, before)
    if expected.objects[-1].oid != checkpoint.oid:
        raise InputError("publication", "publication", "completed checkpoint differs from exact replay")


def check_main_update(repo: str | Path, policy: PublicationPolicy, old: str, new: str) -> PublicationPlan:
    """Actual-old/new pre-receive check, including publication feasibility.

    This performs no writes. A failed compare-and-swap leaves no approved receipt.
    """
    repo = Path(repo)
    checkpoint = read_checkpoint(repo, policy)
    history = ReleaseHistory(repo)
    require_published(history, checkpoint, source_commit=old)
    verify_terminal(repo, policy, checkpoint, history)
    if current_commit(repo, policy.target_ref) != old or new == old:
        raise InputError(policy.target_ref, "target_changed", "main old value does not match current target")
    plan = _plan(repo, policy, new, checkpoint, history)
    _fresh(repo, policy, old, checkpoint, history)
    return plan


def plan_publication(repo: str | Path, policy: PublicationPolicy, source: str) -> PublicationPlan | None:
    """Fresh postmerge plan; None means exact verified idempotent completion.

    An obsolete queued job is rejected explicitly. It cannot publish a different
    commit under the requested source or claim an intermediate version existed.
    """
    repo = Path(repo)
    target = current_commit(repo, policy.target_ref)
    checkpoint = read_checkpoint(repo, policy)
    history = ReleaseHistory(repo)
    verify_terminal(repo, policy, checkpoint, history)
    if target != source:
        raise InputError(source, "stale_publication", "requested source is no longer current main; no writes")
    if checkpoint.source_commit == source:
        _fresh(repo, policy, target, checkpoint, history)
        return None
    plan = _plan(repo, policy, source, checkpoint, history)
    _fresh(repo, policy, target, checkpoint, history)
    return plan


def check_publication_updates(repo: str | Path, policy: PublicationPolicy,
                              updates: list[tuple[str, str, str]]) -> PublicationPlan:
    """Verify exactly the predicted batch, after adapter-authenticated actor check."""
    repo = Path(repo)
    source = current_commit(repo, policy.target_ref)
    plan = plan_publication(repo, policy, source)
    if plan is None:
        raise InputError("publication", "publication", "current main is already published")
    if len(updates) != len(set(ref for _, _, ref in updates)) or sorted(updates) != sorted(plan.updates()):
        raise InputError("publication", "publication", "incoming batch differs from exact approved publication")
    return plan
