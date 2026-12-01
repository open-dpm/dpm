"""A protected, append-only publication journal made of empty-tree Git commits.

Only the platform adapter establishes who may update its checkpoint ref. These
helpers validate exact object bytes and the current release namespace, never
write repository state, and never turn a missing checkpoint into empty history.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from dpm.lib.inputs import InputError
from dpm.publication import PreparedObject
from dpm.release_history import (
    HISTORY_PREFIX,
    MAX_RELEASES,
    ReleaseHistory,
    _object,
    _relative,
    inventory_digest,
)
from dpm.sources import GitSource, _git

JOURNAL_FORMAT = "dpm-publication-v1"
MAX_JOURNAL_BYTES = 64 * 1024
_OID = re.compile(r"(?:[0-9a-f]{40}|[0-9a-f]{64})\Z")
_DIGEST = re.compile(r"[0-9a-f]{64}\Z")


@dataclass(frozen=True)
class PublicationPolicy:
    """Public, pinned installation identity and roots; contains no credentials."""

    context_digest: str
    contracts_root: str
    registry_root: str
    consumer_registry: str
    bootstrap_commit: str
    target_ref: str = "refs/heads/main"
    checkpoint_ref: str = "refs/heads/dpm-published"

    def __post_init__(self) -> None:
        if not _DIGEST.fullmatch(self.context_digest):
            raise InputError("publication policy", "publication", "expected pinned context SHA256")
        if not _OID.fullmatch(self.bootstrap_commit):
            raise InputError("publication policy", "publication", "bootstrap must be a pinned full commit ID")
        for path in (self.contracts_root, self.registry_root, self.consumer_registry):
            if not _relative(path):
                raise InputError(path, "publication", "installation paths must be repository relative")
        for ref in (self.target_ref, self.checkpoint_ref):
            if (not ref.startswith("refs/heads/") or not re.fullmatch(r"[A-Za-z0-9_./-]+", ref)
                    or any(not p or p.startswith(".") or p.endswith((".lock", "."))
                           for p in ref.split("/")) or ".." in ref):
                raise InputError(ref, "publication", "invalid configured branch ref")
        if self.target_ref == self.checkpoint_ref:
            raise InputError("publication policy", "publication", "target and checkpoint must differ")

    def binding(self) -> dict[str, str]:
        return {"context_digest": self.context_digest, "contracts_root": self.contracts_root,
                "registry_root": self.registry_root, "consumer_registry": self.consumer_registry,
                "bootstrap_commit": self.bootstrap_commit,
                "target_ref": self.target_ref, "checkpoint_ref": self.checkpoint_ref}


@dataclass(frozen=True)
class Checkpoint:
    oid: str
    source_commit: str
    previous_receipt: str | None
    before_digest: str
    after_digest: str
    releases: dict[str, str]


def _json(data: Any) -> bytes:
    return json.dumps(data, sort_keys=True, separators=(",", ":"), ensure_ascii=True,
                      allow_nan=False).encode("ascii")


def _commit_object(source: GitSource, policy: PublicationPolicy, data: dict[str, Any]) -> PreparedObject:
    timestamp = _git(source.repo_path, "show", "-s", "--format=%ct", source.commit).strip()
    if not timestamp.isdigit() or len(timestamp) > 20:
        raise InputError(source.commit, "publication", "invalid source commit timestamp")
    tree = _git(source.repo_path, "hash-object", "-t", "tree", "--stdin", input_data=b"").decode().strip()
    parent = data["previous_receipt"]
    headers = f"tree {tree}\n" + (f"parent {parent}\n" if parent else "")
    identity = f"DPM Publisher <publisher@dpm.invalid> {timestamp.decode()} +0000"
    raw = f"{headers}author {identity}\ncommitter {identity}\n\n".encode() + _json(data) + b"\n"
    if len(raw) > MAX_JOURNAL_BYTES:
        raise InputError(policy.checkpoint_ref, "publication", "checkpoint exceeds size limit")
    oid = _git(source.repo_path, "hash-object", "-t", "commit", "--stdin", input_data=raw).decode().strip()
    return PreparedObject(policy.checkpoint_ref, oid, raw, "commit")


def prepare_checkpoint(source: GitSource, policy: PublicationPolicy, *, previous: str | None,
                       before_digest: str, after_digest: str,
                       releases: dict[str, str]) -> PreparedObject:
    """Prepare a canonical receipt; the caller must establish full policy approval."""
    if previous is not None and not _OID.fullmatch(previous):
        raise InputError(policy.checkpoint_ref, "publication", "invalid previous receipt")
    if not _DIGEST.fullmatch(before_digest) or not _DIGEST.fullmatch(after_digest):
        raise InputError(policy.checkpoint_ref, "publication", "invalid inventory digest")
    if len(releases) > MAX_RELEASES or any(
        not isinstance(ref, str) or not ref.startswith(HISTORY_PREFIX)
        or not isinstance(oid, str) or not _OID.fullmatch(oid) for ref, oid in releases.items()
    ):
        raise InputError(policy.checkpoint_ref, "publication", "invalid publication refs")
    data = {"format": JOURNAL_FORMAT, "policy": policy.binding(), "source_commit": source.commit,
            "previous_receipt": previous, "before_digest": before_digest,
            "after_digest": after_digest, "releases": releases}
    return _commit_object(source, policy, data)


def read_checkpoint(repo: str | Path, policy: PublicationPolicy, *, oid: str | None = None) -> Checkpoint:
    """Require a canonical receipt with exact policy and source bindings."""
    repo = Path(repo)
    if oid is None:
        oid = _git(repo, "rev-parse", "--verify", policy.checkpoint_ref).decode().strip()
    if not _OID.fullmatch(oid):
        raise InputError(policy.checkpoint_ref, "publication", "invalid checkpoint object ID")
    try:
        size = int(_git(repo, "cat-file", "-s", oid))
        if size > MAX_JOURNAL_BYTES:
            raise ValueError("checkpoint exceeds size limit")
        raw = _git(repo, "cat-file", "commit", oid)
        _, message = raw.decode("utf-8").split("\n\n", 1)
        data = json.loads(message, object_pairs_hook=_object)
        fields = {"format", "policy", "source_commit", "previous_receipt", "before_digest", "after_digest", "releases"}
        if not isinstance(data, dict) or set(data) != fields or data["format"] != JOURNAL_FORMAT:
            raise ValueError("unsupported checkpoint format/fields")
        if data["policy"] != policy.binding():
            raise ValueError("checkpoint installation policy mismatch")
        source_oid = data["source_commit"]
        if not isinstance(source_oid, str) or not _OID.fullmatch(source_oid):
            raise ValueError("checkpoint source must be a full commit ID")
        if (data["previous_receipt"] is not None and not isinstance(data["previous_receipt"], str)
                or not isinstance(data["before_digest"], str) or not isinstance(data["after_digest"], str)
                or not isinstance(data["releases"], dict)):
            raise ValueError("invalid checkpoint values")
        source = GitSource(repo, source_oid)
        expected = prepare_checkpoint(source, policy, previous=data["previous_receipt"],
                                      before_digest=data["before_digest"], after_digest=data["after_digest"],
                                      releases=data["releases"])
        if expected.data != raw or expected.oid != oid:
            raise ValueError("checkpoint is not the canonical publication object")
        return Checkpoint(oid, source.commit, data["previous_receipt"], data["before_digest"],
                          data["after_digest"], dict(data["releases"]))
    except (ValueError, TypeError, KeyError, UnicodeError, RecursionError) as error:
        raise InputError(policy.checkpoint_ref, "publication", str(error)) from error


def require_published(history: ReleaseHistory, checkpoint: Checkpoint, *, source_commit: str | None = None) -> None:
    """Fail closed on pending publication or any reserved namespace drift."""
    if history.digest != checkpoint.after_digest:
        raise InputError("publication journal", "history_changed", "release inventory disagrees with checkpoint")
    if source_commit is not None and checkpoint.source_commit != source_commit:
        raise InputError("publication journal", "publication_pending", "previous main publication must finish first")
    history.assert_unchanged()


def next_inventory(history: ReleaseHistory, objects: tuple[PreparedObject, ...]) -> str:
    """Compute the after digest while refusing overwrite and namespace overflow."""
    refs = history.ref_inventory()
    for item in objects:
        if item.kind != "tag" or not item.ref.startswith(HISTORY_PREFIX) or item.ref in refs:
            raise InputError(item.ref, "publication", "publication must only add new release tags")
        refs[item.ref] = item.oid, "tag"
    if len(refs) > MAX_RELEASES:
        raise InputError("publication", "publication", "too many published releases")
    return inventory_digest(refs)
