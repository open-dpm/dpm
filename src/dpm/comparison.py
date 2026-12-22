"""Contract identities, catalogues and a shared two-commit change set."""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from dpm.lib.inputs import InputError, parse_json_value, parse_yaml
from dpm.sources import GitSource, Source

NAME_RE = re.compile(r"[a-z][a-z0-9]*(?:_[a-z0-9]+)*\Z")
VERSION_RE = re.compile(
    r"(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)"
    r"(?:-([0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*))?"
    r"(?:\+([0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*))?\Z"
)
ENTITY_REF_RE = re.compile(r"(?P<name>[a-z][a-z0-9]*(?:_[a-z0-9]+)*)@(?P<major>0|[1-9][0-9]*)\Z")
RESOURCE_ROLES = ("schema", "semantics", "sla", "runbook", "physical_layout")


@dataclass(frozen=True)
class Version:
    text: str
    major: int
    minor: int
    patch: int

    @classmethod
    def parse(cls, text: Any, source: str) -> Version:
        match = VERSION_RE.fullmatch(text) if isinstance(text, str) else None
        if not match or any(
            part.isdigit() and len(part) > 1 and part.startswith("0")
            for part in (match.group(4) or "").split(".")
        ):
            raise InputError(source, "identity", f"invalid manifest_version {text!r}; strict SemVer required")
        try:
            return cls(text, int(match[1]), int(match[2]), int(match[3]))
        except ValueError as error:
            raise InputError(source, "identity", "manifest_version component exceeds the supported numeric range") from error


@dataclass(frozen=True, order=True)
class BranchId:
    product: str
    major: int
    kind: str

    @property
    def label(self) -> str:
        return f"{self.product}@{self.major} ({self.kind})"

    def to_dict(self) -> dict[str, Any]:
        return {"product": self.product, "major": self.major, "kind": self.kind}


@dataclass(frozen=True)
class Resource:
    path: Path
    text: str


@dataclass
class Contract:
    source: Source
    path: Path
    manifest: dict[str, Any]
    branch: BranchId
    version: Version
    resources: dict[str, Resource]
    manifest_digest: str = ""

    @classmethod
    def load(cls, source: Source, path: Path) -> Contract:
        manifest = source.manifest(path)
        metadata = manifest.get("metadata", {})
        names = [metadata.get(key) for key in ("namespace", "name")]
        if any(not isinstance(value, str) or not NAME_RE.fullmatch(value) for value in names):
            raise InputError(source.label(path), "identity", "metadata.namespace/name must be explicit snake_case names")
        product = "/".join(names)
        kind = manifest.get("kind", "data_product")
        if kind not in ("data_product", "canonical_entity"):
            raise InputError(source.label(path), "identity", f"unsupported kind {kind!r}")
        version = Version.parse(manifest.get("manifest_version"), source.label(path))
        if re.fullmatch(r"v[0-9]+", path.parent.name) and path.parent.name != f"v{version.major}":
            raise InputError(source.label(path), "identity", "vN directory must match the declared major without leading zeros")
        resources: dict[str, Resource] = {}
        for role in RESOURCE_ROLES:
            reference = manifest.get(role, {}).get("file")
            if reference is None:
                continue
            resource_path = source.resource(path, reference)
            text = source.text(resource_path)
            if role == "schema":
                parse_json_value(text, source.label(resource_path))
            elif role == "semantics" or (role in ("sla", "physical_layout") and resource_path.suffix in (".yml", ".yaml")):
                parse_yaml(text, source.label(resource_path))
            resources[role] = Resource(resource_path, text)
        schema = manifest.get("schema", {})
        if "schema" not in resources and "fields" not in schema:
            raise InputError(source.label(path), "shape", "comparison needs schema.file or schema.fields")
        return cls(source, source.path(path), manifest, BranchId(product, version.major, kind), version, resources,
                   hashlib.sha256(source.read_bytes(path)).hexdigest())

    @property
    def entity_refs(self) -> set[tuple[str, int]]:
        refs = self.manifest.get("metadata", {}).get("conforms_to", [])
        if not isinstance(refs, list):
            raise InputError(self.source.label(self.path), "identity", "conforms_to must be a list")
        result = set()
        for entry in refs:
            match = ENTITY_REF_RE.fullmatch(str(entry.get("entity", ""))) if isinstance(entry, dict) else None
            if not match:
                raise InputError(self.source.label(self.path), "identity", "cannot resolve malformed conforms_to declaration")
            try:
                result.add((match["name"], int(match["major"])))
            except ValueError as error:
                raise InputError(self.source.label(self.path), "identity", "canonical major exceeds the supported numeric range") from error
        return result


class Catalog:
    """One manifest per product/major branch, plus a selected canonical registry."""

    def __init__(self, source: Source, base_path: str | Path, registry_path: str | Path | None = None,
                 *, allow_missing_roots: bool = False) -> None:
        self.source = source
        self.root = source.path(base_path)
        self.registry_root = source.path(registry_path) if registry_path is not None else None
        self.contracts: dict[BranchId, Contract] = {}
        self.canonical: dict[tuple[str, int], Contract] = {}
        self.root_present = source.kind(self.root) == "directory"
        self.registry_present = self.registry_root is not None and source.kind(self.registry_root) == "directory"
        paths: set[Path] = set()
        for root in dict.fromkeys([self.root, *([self.registry_root] if self.registry_root is not None else [])]):
            if source.kind(root) == "missing" and allow_missing_roots:
                continue
            paths.update(source.find_manifests(root))
        for path in sorted(paths):
            contract = Contract.load(source, path)
            key = contract.branch
            in_registry = self.registry_root is not None and path.is_relative_to(self.registry_root)
            expected_kind = "canonical_entity" if in_registry else "data_product"
            if key.kind != expected_kind:
                raise InputError(source.label(path), "identity", f"{key.kind} is outside its selected catalogue zone; expected {expected_kind}")
            if key in self.contracts:
                previous = self.contracts[key]
                raise InputError(source.label(path), "identity", f"ambiguous branch {key.label}; also declared at {previous.path}")
            self.contracts[key] = contract
            if in_registry:
                if key.kind != "canonical_entity":
                    raise InputError(source.label(path), "identity", "registry contains a non-canonical declaration")
                entity_key = (contract.manifest["metadata"]["name"], key.major)
                if entity_key in self.canonical:
                    raise InputError(source.label(path), "identity", f"ambiguous canonical name@major {entity_key}")
                self.canonical[entity_key] = contract


@dataclass
class ContractDelta:
    branch: BranchId
    old: Contract | None
    new: Contract | None
    resource_changes: list[str]

    @property
    def status(self) -> str:
        if self.old is None:
            return "added"
        if self.new is None:
            return "removed"
        if self.old.path != self.new.path:
            return "moved"
        if self.old.manifest != self.new.manifest or self.resource_changes or self.old.manifest_digest != self.new.manifest_digest:
            return "modified"
        return "unchanged"

    def to_dict(self) -> dict[str, Any]:
        return {
            "branch_id": self.branch.to_dict(),
            "manifest": self.branch.product, "major": self.branch.major, "kind": self.branch.kind,
            "status": self.status,
            "old_path": self.old.path.as_posix() if self.old else None,
            "new_path": self.new.path.as_posix() if self.new else None,
            "old_version": self.old.version.text if self.old else None,
            "new_version": self.new.version.text if self.new else None,
            "resources_changed": self.resource_changes,
        }


class ChangeSet:
    """The common discovery/matching result for all Git comparison consumers."""

    def __init__(self, repo_path: str | Path, base_ref: str, head_ref: str,
                 base_path: str | Path = ".", registry_path: str | Path | None = None) -> None:
        self.base_source = GitSource(repo_path, base_ref)
        self.head_source = GitSource(repo_path, head_ref)
        self.base = Catalog(self.base_source, base_path, registry_path, allow_missing_roots=True)
        self.head = Catalog(self.head_source, base_path, registry_path, allow_missing_roots=True)
        if not self.base.root_present and not self.head.root_present:
            raise InputError(base_path, "discover", "catalogue root is absent from both commits")
        if registry_path is not None and not self.base.registry_present and not self.head.registry_present:
            raise InputError(registry_path, "discover", "registry root is absent from both commits")
        self.entries: list[ContractDelta] = []
        for key in sorted(self.base.contracts.keys() | self.head.contracts.keys()):
            old, new = self.base.contracts.get(key), self.head.contracts.get(key)
            changed = []
            for role in RESOURCE_ROLES:
                before = old.resources.get(role) if old else None
                after = new.resources.get(role) if new else None
                if before != after:
                    changed.append(role)
            self.entries.append(ContractDelta(key, old, new, changed))

    @property
    def changed(self) -> list[ContractDelta]:
        return [entry for entry in self.entries if entry.status != "unchanged"]

    @property
    def binding(self) -> dict[str, Any]:
        return {
            "base_commit": self.base_source.commit, "head_commit": self.head_source.commit,
            "base_path": self.base.root.as_posix(),
            "registry_path": self.base.registry_root.as_posix() if self.base.registry_root is not None else None,
        }

    def affected_conformers(self) -> list[dict[str, Any]]:
        changed_entities = set()
        for entry in self.changed:
            if entry.branch.kind == "canonical_entity":
                contract = entry.new or entry.old
                assert contract is not None
                changed_entities.add((contract.manifest["metadata"]["name"], entry.branch.major))
        result = []
        for entry in self.entries:
            if entry.branch.kind == "canonical_entity":
                continue
            refs = set()
            for contract in [entry.old, entry.new]:
                if contract:
                    refs |= contract.entity_refs
            affected = refs & changed_entities
            if affected:
                result.append({"manifest": entry.branch.product, "major": entry.branch.major,
                               "entities": [f"{name}@{major}" for name, major in sorted(affected)]})
        return result

    def match_changes(self, report: dict[str, Any]) -> dict[BranchId, list[dict[str, Any]]]:
        binding = report.get("comparison")
        if binding is None:
            raise InputError("breaking changes report", "snapshot_binding", "unbound report requires explicit standalone-local mode; regenerate a Git report")
        if binding != self.binding:
            raise InputError("breaking changes report", "snapshot_binding", "report comparison does not match the selected commits/roots")
        matched: dict[BranchId, list[dict[str, Any]]] = {}
        keys = {entry.branch for entry in self.changed}
        for change in report["changes"]:
            name = change["manifest"]
            identity = change.get("branch_id")
            if not isinstance(identity, dict) or set(identity) != {"product", "major", "kind"}:
                raise InputError(name, "identity", "bound changes need a structured branch_id")
            if not isinstance(identity["product"], str) or type(identity["major"]) is not int or identity["kind"] not in ("data_product", "canonical_entity"):
                raise InputError(name, "identity", "malformed branch_id")
            key = BranchId(identity["product"], identity["major"], identity["kind"])
            if (name != key.product or change.get("major", key.major) != key.major
                    or change.get("kind", key.kind) != key.kind):
                raise InputError(name, "identity", "change fields disagree with branch_id")
            candidates = [key] if key in keys else []
            if len(candidates) != 1:
                raise InputError(name, "identity", "upstream change target is missing or ambiguous; use namespace/name, major and kind")
            matched.setdefault(candidates[0], []).append(change)
        if set(matched) != keys:
            raise InputError("breaking changes report", "snapshot_binding", "report change coverage does not match the selected changed branches")
        return matched


def declarations(manifest: dict, source: str) -> list[dict[str, Any]]:
    """A present empty mapping/list rename is never converted by truthiness."""
    metadata = manifest.get("metadata", {})
    refs = metadata.get("conforms_to", [])
    if not isinstance(refs, list):
        raise InputError(source, "conformance_shape", "conforms_to must be a list")
    result = []
    seen = set()
    for entry in refs:
        if (
            not isinstance(entry, dict)
            or not isinstance(entry.get("entity"), str)
            or not ENTITY_REF_RE.fullmatch(entry["entity"])
        ):
            raise InputError(
                source, "conformance_shape", "each declaration needs an exact entity@major"
            )
        if entry["entity"] in seen:
            raise InputError(source, "conformance_shape", "duplicate canonical declaration")
        seen.add(entry["entity"])
        rename = entry.get("rename", {})
        if not isinstance(rename, dict) or any(
            not isinstance(k, str) or not isinstance(v, str) or not k or not v
            for k, v in rename.items()
        ):
            raise InputError(
                source,
                "conformance_shape",
                "rename must be an object of nonempty field-name strings",
            )
        result.append({"entity": entry["entity"], "rename": rename})
    return result
