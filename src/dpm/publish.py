"""Publish the accepted main commit as immutable release tags.

This is the ordinary client path: any CI job with permission to push the
``dpm-published`` branch and ``dpm/releases`` tags can run it. The hosting
platform must protect those refs; the command itself cannot authorize an actor.
Everything is planned in a disposable clone and submitted as one atomic push.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import tempfile
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from dpm.comparison import Catalog
from dpm.lib.inputs import InputError, write_json
from dpm.publication_journal import PublicationPolicy, read_checkpoint, require_published
from dpm.publication_plan import (
    PublicationPlan,
    bootstrap_object,
    current_commit,
    plan_publication,
)
from dpm.publication_transport import push_atomic
from dpm.release_history import HISTORY_PREFIX, ReleaseHistory
from dpm.settings import Settings
from dpm.settings import load as load_settings
from dpm.sources import GitSource, _git

CONTEXT = hashlib.sha256(b"dpm publish command context v1").hexdigest()
CHECKPOINT = "refs/heads/dpm-published"


def _remote_url(repo: Path, remote: str) -> str:
    """Accept a configured remote name or an explicit URL/path."""
    if not remote or remote.startswith("-") or "\0" in remote or "\n" in remote:
        raise InputError("publication", "publication", "a remote name or URL is required")
    if remote in _git(repo, "remote").decode().split():
        url = _git(repo, "remote", "get-url", "--push", remote).decode().strip()
    else:
        url = remote
    local = repo / url
    return str(local.resolve()) if "://" not in url and local.exists() else url


def _clone(directory: Path, url: str, target: str) -> bool:
    """Fetch only the refs used by the plan; return whether a journal exists."""
    _git(directory, "init", "-q", "--bare", "--template=", "--initial-branch=main")
    try:
        _git(directory, "config", "remote.origin.url", url)
        refs = {line.split("\t")[1] for line in _git(directory, "ls-remote", "origin").decode().splitlines()}
        if target not in refs:
            raise InputError(target, "publication", "target branch does not exist in the remote repository")
        specs = [f"+{ref}:{ref}" for ref in (target, CHECKPOINT) if ref in refs]
        _git(directory, "fetch", "-q", "--no-tags", "origin", *specs, f"+{HISTORY_PREFIX}*:{HISTORY_PREFIX}*")
    except InputError as error:
        # The URL can contain a CI token, so it never reaches a report.
        raise InputError("publication remote", error.stage, error.cause.replace(url, "<remote>")) from None
    return CHECKPOINT in refs


def _policy(settings: Settings, bootstrap: str, target: str) -> PublicationPolicy:
    return PublicationPolicy(CONTEXT, settings.contracts, settings.models, settings.consumers,
                             bootstrap, target_ref=target, checkpoint_ref=CHECKPOINT)


def _anchor(repo: Path) -> str:
    """The approved starting commit is recorded in the first journal entry."""
    root = _git(repo, "rev-list", "--max-parents=0", CHECKPOINT).decode().split()
    if len(root) != 1:
        raise InputError(CHECKPOINT, "publication", "journal must have exactly one first entry")
    message = _git(repo, "cat-file", "commit", root[0]).decode("utf-8", "replace").partition("\n\n")[2]
    try:
        commit = json.loads(message)["policy"]["bootstrap_commit"]
    except (ValueError, KeyError, TypeError) as error:
        raise InputError(CHECKPOINT, "publication", "branch is not a DPM publication journal") from error
    if not isinstance(commit, str):
        raise InputError(CHECKPOINT, "publication", "journal has no starting commit")
    return commit


@contextmanager
def published_history(repo: str | Path, remote: str = "origin", *, target: str = "main") -> Iterator[ReleaseHistory]:
    """Read the published releases and prove that no tag was added or lost since the journal entry."""
    target_ref = f"refs/heads/{target}"
    with tempfile.TemporaryDirectory(prefix="dpm-history-") as temporary:
        clone = Path(temporary)
        if not _clone(clone, _remote_url(Path(repo), remote), target_ref):
            raise InputError(CHECKPOINT, "published_history", "publication history is not initialized; run dpm publish --init")
        settings = load_settings(GitSource(clone, target_ref))
        history = ReleaseHistory(clone)
        require_published(history, read_checkpoint(clone, _policy(settings, _anchor(clone), target_ref)))
        yield history


def publish(repo: str | Path, remote: str = "origin", *, target: str = "main", init: bool = False,
            push: bool = False) -> dict[str, Any]:
    repo = Path(repo)
    target_ref = f"refs/heads/{target}"
    with tempfile.TemporaryDirectory(prefix="dpm-publish-") as temporary:
        clone = Path(temporary)
        started = _clone(clone, _remote_url(repo, remote), target_ref)
        source = current_commit(clone, target_ref)
        snapshot = GitSource(clone, source)
        settings = load_settings(snapshot)
        report: dict[str, Any] = {"status": "passed", "source_commit": source, "releases": []}
        if init:
            if started:
                raise InputError(CHECKPOINT, "publication", "publication history is already initialized")
            if ReleaseHistory(clone).identities():
                raise InputError(HISTORY_PREFIX, "publication", "release tags exist without a journal; investigate before publishing")
            if snapshot.kind(settings.consumers) == "missing":
                raise InputError(settings.consumers, "publication", "add a consumer registry (consumers: []) before the first publication")
            item = bootstrap_object(clone, _policy(settings, source, target_ref))
            plan = PublicationPlan(source, "0" * len(source), (item,), {})
            catalog = Catalog(snapshot, settings.contracts, settings.models, allow_missing_roots=True)
            report["unpublished_drafts"] = sorted(branch.label for branch in catalog.contracts)
        else:
            if not started:
                raise InputError(CHECKPOINT, "publication", "publication history is not initialized; run dpm publish --init")
            policy = _policy(settings, _anchor(clone), target_ref)
            planned = plan_publication(clone, policy, source)
            if planned is None:
                return {**report, "action": "already_published"}
            plan = planned
            report["releases"] = [item["release"] for item in plan.report["candidate_releases"]]
        if not push:
            return {**report, "action": "dry_run"}
        push_atomic(clone, "origin", plan)
        return {**report, "action": "initialized" if init else "published"}


def add_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--repo-path", default=".", help="Local clone that defines the remote")
    parser.add_argument("--remote", default="origin", help="Remote name or URL to publish to")
    parser.add_argument("--target", default="main", help="Protected branch with accepted contracts")
    parser.add_argument("--init", action="store_true", help="Start the publication history once per repository")
    parser.add_argument("--push", action="store_true", help="Write to the remote; without it nothing changes")
    parser.add_argument("--output", help="Output JSON report")


def run(args: argparse.Namespace) -> None:
    report = publish(args.repo_path, args.remote, target=args.target, init=args.init, push=args.push)
    if args.output:
        write_json(args.output, report)
    print(f"Publication: {report['action']} (commit {report['source_commit'][:12]})")
    for release in report["releases"]:
        print(f"  {release['product']} {release['version']}")
    if report.get("unpublished_drafts"):
        print("Already present contracts are released with their next version change:")
        for label in report["unpublished_drafts"]:
            print(f"  {label}")
    if report["action"] == "dry_run":
        print("Nothing was written. Add --push to publish.")

