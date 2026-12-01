"""Exact consumer pins and locally available immutable release snapshots."""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from dpm.comparison import NAME_RE, BranchId, Contract, Version
from dpm.lib.inputs import InputError, UnsupportedInput
from dpm.sources import GitSource, Source

if TYPE_CHECKING:
    from dpm.release_history import ReleaseHistory


@dataclass(frozen=True, order=True)
class ReleaseId:
    product: str
    version: str
    kind: str = "data_product"

    @classmethod
    def parse(cls, value: Any, source: str) -> ReleaseId:
        if not isinstance(value, dict):
            raise InputError(source, "release_identity", "release identity must be an object")
        product = value.get("product")
        if (
            not isinstance(product, str)
            or len(product.split("/")) != 2
            or any(not NAME_RE.fullmatch(part) for part in product.split("/"))
        ):
            raise InputError(source, "release_identity", "product must be an exact namespace/name")
        version = Version.parse(value.get("version"), source).text
        kind = value.get("kind", "data_product")
        if kind not in ("data_product", "canonical_entity"):
            raise InputError(source, "release_identity", "unsupported release kind")
        return cls(product, version, kind)

    def to_dict(self) -> dict[str, str]:
        return {"product": self.product, "version": self.version, "kind": self.kind}


def contract_digest(contract: Contract) -> tuple[str, dict[str, str]]:
    paths = {contract.path, *(resource.path for resource in contract.resources.values())}
    files = {
        path.relative_to(contract.path.parent).as_posix(): hashlib.sha256(
            contract.source.read_bytes(path)
        ).hexdigest()
        for path in sorted(paths)
    }
    roles = {
        "manifest": contract.path,
        **{role: resource.path for role, resource in contract.resources.items()},
    }
    payload = [
        {
            "role": role,
            "path": path.relative_to(contract.path.parent).as_posix(),
            "sha256": files[path.relative_to(contract.path.parent).as_posix()],
        }
        for role, path in sorted(roles.items())
    ]
    digest = hashlib.sha256(
        json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()
    return digest, files


@dataclass(frozen=True)
class Released:
    identity: ReleaseId
    contract: Contract
    digest: str
    files: dict[str, str]


class ConsumerRegistry:
    def __init__(
        self,
        source: Source,
        path: str | None,
        releases: ReleaseHistory,
        *,
        allow_absent: bool = False,
    ) -> None:
        self.source = source
        self.path = source.path(path) if path is not None else None
        self.records: dict[str, dict[str, Any]] = {}
        self.known = path is not None
        self.digest: str | None = None
        if path is None:
            return
        if allow_absent and source.kind(path) == "missing":
            self.known = False
            return
        raw = source.yaml(path)
        if raw.get("version") != "1.0":
            raise UnsupportedInput(
                source.label(path), "consumer_registry", "consumer registry version must be '1.0'"
            )
        if set(raw) != {"version", "consumers"} or not isinstance(raw["consumers"], list):
            raise InputError(
                source.label(path), "consumer_registry", "registry needs a consumers list"
            )
        for row in raw["consumers"]:
            identity = ReleaseId.parse(row, source.label(path))
            if set(row) - {"id", "product", "version", "kind", "team", "contact", "criticality"}:
                raise InputError(
                    source.label(path), "consumer_registry", "unknown consumer properties"
                )
            if identity.kind != "data_product":
                raise InputError(
                    source.label(path),
                    "consumer_registry",
                    "consumers pin data products, not canonical declarations",
                )
            consumer_id = row.get("id")
            if (
                not isinstance(consumer_id, str)
                or not NAME_RE.fullmatch(consumer_id)
                or consumer_id in self.records
            ):
                raise InputError(
                    source.label(path),
                    "consumer_registry",
                    "consumer id must be unique stable snake_case",
                )
            for field in ["team", "contact"]:
                if not isinstance(row.get(field), str) or not row[field].strip():
                    raise InputError(
                        source.label(path),
                        "consumer_registry",
                        f"consumer {consumer_id} needs {field}",
                    )
            criticality = row.get("criticality", "normal")
            if criticality not in ("normal", "critical"):
                raise InputError(
                    source.label(path),
                    "consumer_registry",
                    "criticality must be normal or critical",
                )
            released = releases.resolve(identity)
            self.records[consumer_id] = {
                "id": consumer_id,
                **identity.to_dict(),
                "team": row["team"],
                "contact": row["contact"],
                "criticality": criticality,
                "bundle_digest": released.digest,
            }
        self.digest = hashlib.sha256(source.read_bytes(path)).hexdigest()

    def for_product(self, product: str) -> list[dict[str, Any]]:
        return [
            record for _, record in sorted(self.records.items()) if record["product"] == product
        ]

    def for_branch(self, branch: BranchId) -> list[dict[str, Any]]:
        """Select declared pins for one supported major, not its sibling branches."""
        if branch.kind != "data_product":
            return []
        return [
            record
            for record in self.for_product(branch.product)
            if Version.parse(record["version"], "consumer pin").major == branch.major
        ]

    def evidence(self) -> dict[str, Any]:
        return {
            "state": "known_registry" if self.known else "unknown",
            "coverage": "declared consumers only; runtime lineage is not inferred",
            "path": str(self.path) if self.path else None,
            "revision": self.source.commit
            if isinstance(self.source, GitSource)
            else self.source.identity,
            "digest": self.digest,
            "consumers": list(self.records.values()),
        }

    def transition_from(self, old: ConsumerRegistry) -> tuple[list[dict[str, Any]], list[str]]:
        if not old.known and self.known:
            return [], [
                "base consumer registry is unknown; added registrations and migrations cannot be established"
            ]
        errors = []
        changes: list[dict[str, Any]] = []
        for consumer_id, record in old.records.items():
            current = self.records.get(consumer_id)
            if current is None:
                errors.append(
                    f"consumer {consumer_id} lost its pin; removal is not a supported migration"
                )
            elif current["product"] != record["product"]:
                errors.append(
                    f"consumer {consumer_id} cannot change product identity during a version migration"
                )
            elif (current["product"], current["version"]) != (record["product"], record["version"]):
                changes.append({"id": consumer_id, "old": record, "new": current})
        for consumer_id in sorted(self.records.keys() - old.records.keys()):
            changes.append({"id": consumer_id, "old": None, "new": self.records[consumer_id]})
        return changes, errors
