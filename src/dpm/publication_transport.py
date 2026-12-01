"""Client-side object storage and one atomic Git push, without force fallback.

Call only on a disposable trusted publisher clone, never the server repository.
The server must independently authorize the actor and exact transaction. A lost
acknowledgement requires a fresh fetch and terminal replay by the adapter.
"""

from __future__ import annotations

from pathlib import Path

from dpm.lib.inputs import InputError
from dpm.publication_plan import PublicationPlan
from dpm.sources import _git


def push_atomic(repo: str | Path, remote: str, plan: PublicationPlan) -> None:
    """Store prepared objects in a client clone, then submit exactly one batch."""
    repo = Path(repo)
    if not remote or remote.startswith("-") or "\0" in remote:
        raise InputError("publication transport", "publication", "explicit configured Git remote required")
    # A receipt uses an empty tree; native receive-pack needs that object too.
    _git(repo, "hash-object", "-w", "-t", "tree", "--stdin", input_data=b"")
    for item in plan.objects:
        oid = _git(repo, "hash-object", "-w", "-t", item.kind, "--stdin", input_data=item.data).decode().strip()
        if oid != item.oid:
            raise InputError(item.ref, "publication", "stored object does not match prepared object ID")
    _git(repo, "-c", "push.followTags=false", "push", "--atomic", "--porcelain", "--no-follow-tags",
         "--no-verify", "--", remote, *(f"{item.oid}:{item.ref}" for item in plan.objects))
