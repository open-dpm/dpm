"""Read published contract snapshots from an explicitly selected Git repository.

The platform must protect the reserved refs and configure the authoritative repo.
Object/digest validation here does not establish publisher identity or tag ACLs.
This module does not create refs, publish candidates or consult working files.
The descriptor format accepts ordinary annotated-tag metadata and JSON layout;
the trusted publisher profile separately enforces its deterministic object IDs.
"""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass
from pathlib import Path, PurePosixPath, PureWindowsPath
from typing import Any

from dpm import versioning
from dpm.comparison import BranchId, Catalog, Contract, Version
from dpm.dependencies import Released, ReleaseId, contract_digest
from dpm.lib.inputs import InputError
from dpm.manifest_loader import ManifestLoader
from dpm.sources import GitSource, _git

HISTORY_PREFIX = "refs/tags/dpm/releases/"
DESCRIPTOR_FORMAT = "dpm-release-v1"
MAX_RELEASES = 1024
MAX_DESCRIPTOR_BYTES = 64 * 1024
_OID = re.compile(r"(?:[0-9a-f]{40}|[0-9a-f]{64})\Z")
_DIGEST = re.compile(r"[0-9a-f]{64}\Z")


def inventory_digest(refs: dict[str, tuple[str, str]]) -> str:
    """Digest of the complete reserved namespace, including object types."""
    return hashlib.sha256(json.dumps(refs, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def release_ref(identity: ReleaseId) -> str:
    identity = ReleaseId.parse(identity.to_dict(), "release ref")
    return f"{HISTORY_PREFIX}{identity.kind}/{identity.product}/{identity.version}"


def _relative(path: Any) -> bool:
    return (
        isinstance(path, str)
        and bool(path)
        and not PurePosixPath(path).is_absolute()
        and not PureWindowsPath(path).drive
        and not any(char in path for char in ("\\", ":", "\0"))
        and all(part not in ("", ".", "..") for part in path.split("/"))
    )


def release_descriptor(contract: Contract, *, canonical_root: str | Path | None = None) -> dict[str, Any]:
    """Describe an existing commit, without writing a tag or changing that commit."""
    if not isinstance(contract.source, GitSource):
        raise InputError(contract.path, "published_history", "release needs a pinned Git source")
    digest, files = contract_digest(contract)
    canonical = None
    if contract.entity_refs:
        if canonical_root is None:
            raise InputError(contract.path, "published_history", "canonical references require a registry snapshot")
        root = contract.source.path(canonical_root)
        canonical = {"source_commit": contract.source.commit, "root": root.as_posix(),
                     "tree_oid": contract.source.tree_oid(root)}
        registry = Catalog(contract.source, root, root)
        if any(ref not in registry.canonical for ref in contract.entity_refs):
            raise InputError(contract.path, "published_history", "canonical reference is absent from its snapshot")
    return {
        "format": DESCRIPTOR_FORMAT,
        "release": ReleaseId(contract.branch.product, contract.version.text, contract.branch.kind).to_dict(),
        "source_commit": contract.source.commit,
        "manifest_path": contract.path.as_posix(),
        "bundle_digest": digest,
        "files": files,
        "canonical_registry": canonical,
    }


def _object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"duplicate descriptor key {key!r}")
        result[key] = value
    return result


@dataclass(frozen=True)
class PublishedReference:
    identity: ReleaseId
    ref: str
    tag_oid: str
    source_commit: str
    manifest_path: str
    digest: str
    files: dict[str, str]
    canonical_registry: dict[str, str] | None


class ReleaseHistory:
    """One frozen ref snapshot; contract contents are resolved lazily by exact OID."""

    def __init__(self, repo_path: str | Path | None, *, _exclude: dict[str, str] | None = None) -> None:
        self.known = repo_path is not None
        self.repo_path: Path | None = None
        self.digest: str | None = None
        self._refs: dict[str, tuple[str, str]] = {}
        self._observed_refs: dict[str, tuple[str, str]] = {}
        self._records: dict[ReleaseId, PublishedReference] = {}
        self._sources: dict[str, GitSource] = {}
        self._resolved: dict[ReleaseId, Released] = {}
        self._registries: dict[tuple[str, str], Catalog] = {}
        self._canonical: dict[ReleaseId, Released] = {}
        self._canonical_origins: dict[ReleaseId, PublishedReference] = {}
        self._canonical_ready = False
        if repo_path is None:
            return
        self.repo_path = Path(repo_path).absolute()
        if _git(self.repo_path, "rev-parse", "--is-shallow-repository").strip() != b"false":
            raise InputError(repo_path, "published_history", "published repository must not be shallow")
        self._observed_refs = self._read_refs()
        self._refs = dict(self._observed_refs)
        for ref, oid in (_exclude or {}).items():
            if self._refs.get(ref) != (oid, "tag"):
                raise InputError(ref, "published_history", "receipt release does not match actual inventory")
            del self._refs[ref]
        for ref, (oid, kind) in self._refs.items():
            if kind != "tag":
                raise InputError(ref, "published_history", "published ref must be an annotated tag")
            size = int(_git(self.repo_path, "cat-file", "-s", oid))
            if size > MAX_DESCRIPTOR_BYTES:
                raise InputError(ref, "published_history", "release descriptor exceeds size limit")
            raw = _git(self.repo_path, "cat-file", "tag", oid)
            record = self._parse(ref, oid, raw)
            self._records[record.identity] = record
        self.digest = inventory_digest(self._refs)

    def _read_refs(self) -> dict[str, tuple[str, str]]:
        assert self.repo_path is not None
        raw = _git(self.repo_path, "for-each-ref", "--sort=refname",
                   "--format=%(refname)%00%(objectname)%00%(objecttype)", HISTORY_PREFIX)
        rows = raw.splitlines()
        if len(rows) > MAX_RELEASES:
            raise InputError(self.repo_path, "published_history", "too many published releases")
        refs = {}
        for row in rows:
            try:
                ref, oid, kind = row.decode("utf-8").split("\0")
            except (UnicodeError, ValueError) as error:
                raise InputError(self.repo_path, "published_history", "malformed ref inventory") from error
            if not ref.startswith(HISTORY_PREFIX) or not _OID.fullmatch(oid):
                raise InputError(ref, "published_history", "invalid published ref")
            refs[ref] = (oid, kind)
        return refs

    @staticmethod
    def _parse(ref: str, oid: str, raw: bytes) -> PublishedReference:
        try:
            header, message = raw.decode("utf-8").split("\n\n", 1)
            fields = {}
            for line in header.splitlines():
                key, value = line.split(" ", 1)
                if key in fields:
                    raise ValueError("duplicate tag header")
                fields[key] = value
            data = json.loads(message, object_pairs_hook=_object)
            expected = {"format", "release", "source_commit", "manifest_path", "bundle_digest", "files", "canonical_registry"}
            if not isinstance(data, dict) or set(data) != expected or data["format"] != DESCRIPTOR_FORMAT:
                raise ValueError("unsupported descriptor format/fields")
            release = data["release"]
            if not isinstance(release, dict) or set(release) != {"product", "version", "kind"}:
                raise ValueError("invalid descriptor identity")
            identity = ReleaseId.parse(release, ref)
            commit = data["source_commit"]
            if not isinstance(commit, str) or not _OID.fullmatch(commit):
                raise ValueError("source_commit must be a full object ID")
            if fields.get("type") != "commit" or fields.get("object") != commit:
                raise ValueError("tag must directly target source_commit")
            if release_ref(identity) != ref or fields.get("tag") != ref.removeprefix("refs/tags/"):
                raise ValueError("tag name and release identity disagree")
            manifest = data["manifest_path"]
            digest, files = data["bundle_digest"], data["files"]
            if not _relative(manifest) or not isinstance(digest, str) or not _DIGEST.fullmatch(digest):
                raise ValueError("invalid manifest path or bundle digest")
            if not isinstance(files, dict) or not files or any(
                not _relative(path) or not isinstance(value, str) or not _DIGEST.fullmatch(value)
                for path, value in files.items()
            ):
                raise ValueError("invalid file digest inventory")
            canonical = data["canonical_registry"]
            if canonical is not None and (
                not isinstance(canonical, dict)
                or set(canonical) != {"source_commit", "root", "tree_oid"}
                or canonical["source_commit"] != commit
                or not (canonical["root"] == "." or _relative(canonical["root"]))
                or not isinstance(canonical["tree_oid"], str)
                or not _OID.fullmatch(canonical["tree_oid"])
            ):
                raise ValueError("invalid canonical snapshot")
            return PublishedReference(identity, ref, oid, commit, manifest, digest, files, canonical)
        except (ValueError, TypeError, KeyError, UnicodeError, RecursionError) as error:
            raise InputError(ref, "published_history", str(error)) from error

    def identities(self) -> tuple[ReleaseId, ...]:
        if not self.known:
            raise InputError("published history", "published_history", "provide --published-repo")
        self._ensure_canonical()
        return tuple(sorted(self._records.keys() | self._canonical.keys()))

    def resolve(self, identity: ReleaseId) -> Released:
        if not self.known:
            raise InputError("published history", "published_history", "provide --published-repo")
        record = self._records.get(identity)
        if record is None:
            if identity.kind == "canonical_entity":
                self._ensure_canonical()
                if identity in self._canonical:
                    return self._canonical[identity]
            raise InputError(str(identity), "release_resolution", "exact version is not published")
        if identity not in self._resolved:
            assert self.repo_path is not None
            if record.source_commit not in self._sources:
                self._sources[record.source_commit] = GitSource(self.repo_path, record.source_commit)
            contract = Contract.load(self._sources[record.source_commit], Path(record.manifest_path))
            actual = ReleaseId(contract.branch.product, contract.version.text, contract.branch.kind)
            digest, files = contract_digest(contract)
            if actual != identity or digest != record.digest or files != record.files:
                raise InputError(record.ref, "published_history", "published snapshot disagrees with descriptor")
            self._registry(record, contract)
            self._resolved[identity] = Released(identity, contract, digest, files)
        return self._resolved[identity]

    def _registry(self, record: PublishedReference, contract: Contract) -> Catalog | None:
        snapshot = record.canonical_registry
        if snapshot is None:
            if contract.entity_refs:
                raise InputError(record.ref, "published_history", "canonical snapshot is missing")
            return None
        source = contract.source
        assert isinstance(source, GitSource)
        root = snapshot["root"]
        if source.tree_oid(root) != snapshot["tree_oid"]:
            raise InputError(record.ref, "published_history", "canonical tree disagrees with descriptor")
        key = source.commit, root
        if key not in self._registries:
            self._registries[key] = Catalog(source, root, root)
        registry = self._registries[key]
        if any(ref not in registry.canonical for ref in contract.entity_refs):
            raise InputError(record.ref, "published_history", "canonical reference is absent from its snapshot")
        return registry

    def _ensure_canonical(self) -> None:
        if self._canonical_ready:
            return
        # A provider publishes the canonical definitions it actually uses as an
        # immutable dependency snapshot, even without standalone canonical tags.
        for identity, record in self._records.items():
            if identity.kind != "data_product":
                continue
            released = self.resolve(identity)
            registry = self._registry(record, released.contract)
            if registry is None:
                continue
            for ref in released.contract.entity_refs:
                contract = registry.canonical[ref]
                key = ReleaseId(contract.branch.product, contract.version.text, contract.branch.kind)
                digest, files = contract_digest(contract)
                previous = self._canonical.get(key)
                direct = self._records.get(key)
                if (previous is not None and previous.digest != digest) or (direct is not None and direct.digest != digest):
                    raise InputError(record.ref, "published_history", "conflicting canonical snapshots for one exact version")
                self._canonical[key] = Released(key, contract, digest, files)
                self._canonical_origins[key] = record
        self._canonical_ready = True

    def canonical_fields(self, identity: ReleaseId) -> dict[str, set[str]]:
        released = self.resolve(identity)
        record = self._records.get(identity)
        if record is None:
            return {}
        registry = self._registry(record, released.contract)
        if registry is None:
            return {}
        loader = ManifestLoader(registry.root, registry.source)
        return {f"{name}@{major}": {field["name"] for field in loader.load_manifest_avro(c.manifest, c.path).fields}
                for (name, major), c in registry.canonical.items()
                if (name, major) in released.contract.entity_refs}

    def canonical_snapshot(self, identity: ReleaseId) -> dict[str, str] | None:
        record = self._records.get(identity)
        return dict(record.canonical_registry) if record and record.canonical_registry else None

    def latest(self, branch: BranchId) -> Released | None:
        if not self.known:
            raise InputError("published history", "published_history", "provide --published-repo")
        matches = [i for i in self.identities() if i.product == branch.product and i.kind == branch.kind
                   and Version.parse(i.version, "published release").major == branch.major]
        if not matches:
            return None
        ordered = sorted(matches, key=lambda i: versioning.precedence(Version.parse(i.version, "published release")))
        last = ordered[-1]
        if len(ordered) > 1 and versioning.precedence(Version.parse(ordered[-2].version, "published release")) == versioning.precedence(Version.parse(last.version, "published release")):
            raise InputError(branch.label, "published_history", "latest release has ambiguous SemVer precedence")
        return self.resolve(last)

    def assert_unchanged(self) -> None:
        if self.known and self._read_refs() != self._observed_refs:
            raise InputError("published history", "history_changed", "release refs changed during validation; recheck")

    def ref_inventory(self) -> dict[str, tuple[str, str]]:
        """Copy of the frozen inventory; callers cannot alter this snapshot."""
        if not self.known:
            raise InputError("published history", "published_history", "provide --published-repo")
        return dict(self._refs)

    def before_publication(self, releases: dict[str, str]) -> ReleaseHistory:
        """Reconstruct the previous inventory for exact terminal replay only.

        Every excluded ref must currently have its exact receipt OID. Freshness
        still observes the entire actual namespace, including the excluded refs.
        This never changes refs in the selected repository.
        """
        if self.repo_path is None:
            raise InputError("published history", "published_history", "provide --published-repo")
        self.assert_unchanged()
        return ReleaseHistory(self.repo_path, _exclude=releases)

    def evidence(self) -> dict[str, Any]:
        return {
            "state": "known" if self.known else "unknown",
            "scope": "selected local repository refs; platform provenance is not verified",
            "namespace": HISTORY_PREFIX,
            "repository": str(self.repo_path) if self.repo_path is not None else None,
            "descriptor_format": DESCRIPTOR_FORMAT,
            "digest": self.digest,
            "releases": [
                {**r.identity.to_dict(), "tag_oid": r.tag_oid, "source_commit": r.source_commit,
                 "manifest_path": r.manifest_path, "bundle_digest": r.digest,
                 "canonical_registry": r.canonical_registry,
                 "content_validated": r.identity in self._resolved}
                for _, r in sorted(self._records.items())
            ],
            "canonical_snapshots": [
                {**i.to_dict(), "bundle_digest": r.digest, "source_commit": self._canonical_origins[i].source_commit,
                 "manifest_path": r.contract.path.as_posix(), "via": self._canonical_origins[i].ref}
                for i, r in sorted(self._canonical.items())
            ],
        }
