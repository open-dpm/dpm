"""Deterministic publication objects; preparing an object does not authorize it.

No refs or objects are written here. A trusted adapter must separately perform
the full release check and publish through its authenticated Git transport.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from dpm.comparison import Contract
from dpm.dependencies import ReleaseId
from dpm.lib.inputs import InputError
from dpm.release_history import (
    MAX_DESCRIPTOR_BYTES,
    ReleaseHistory,
    release_descriptor,
    release_ref,
)
from dpm.sources import GitSource, _git


@dataclass(frozen=True)
class PreparedObject:
    """Exact bytes and native object ID, without modifying the repository."""

    ref: str
    oid: str
    data: bytes
    kind: str


def prepare_release(source: GitSource, descriptor: dict[str, Any]) -> PreparedObject:
    """Serialize only a descriptor that exactly describes its source snapshot.

    Identity and time are fixed by the format and source commit, so retrying on
    another worker produces exactly the same tag. This is not a release-policy
    check: only the trusted caller can decide that this snapshot may be released.
    """
    try:
        identity = ReleaseId.parse(descriptor["release"], "publication")
        ref = release_ref(identity)
        if descriptor["source_commit"] != source.commit:
            raise ValueError("descriptor does not describe the selected source commit")
        timestamp = _git(source.repo_path, "show", "-s", "--format=%ct", source.commit).strip()
        if not timestamp.isdigit() or len(timestamp) > 20:
            raise ValueError("invalid source commit timestamp")
        message = json.dumps(descriptor, sort_keys=True, separators=(",", ":"),
                             ensure_ascii=True, allow_nan=False).encode("ascii")
        raw = (f"object {source.commit}\ntype commit\ntag {ref.removeprefix('refs/tags/')}\n"
               f"tagger DPM Publisher <publisher@dpm.invalid> {timestamp.decode('ascii')} +0000\n\n"
               ).encode("ascii") + message + b"\n"
        if len(raw) > MAX_DESCRIPTOR_BYTES:
            raise ValueError("release descriptor exceeds size limit")
        parsed = ReleaseHistory._parse(ref, source.commit, raw)
        contract = Contract.load(source, Path(parsed.manifest_path))
        canonical_root = parsed.canonical_registry["root"] if parsed.canonical_registry else None
        actual = release_descriptor(contract, canonical_root=canonical_root)
        if actual != descriptor:
            raise ValueError("descriptor disagrees with the selected source snapshot")
        oid = _git(source.repo_path, "hash-object", "-t", "tag", "--stdin", input_data=raw).decode().strip()
        return PreparedObject(ref, oid, raw, "tag")
    except (KeyError, TypeError, ValueError, UnicodeError, RecursionError) as error:
        raise InputError("publication", "publication", str(error)) from error
