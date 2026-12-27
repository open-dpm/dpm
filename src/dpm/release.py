"""One snapshot-based decision for version, semantics, conformance and pins."""

from __future__ import annotations

import copy
from typing import Any

import yaml

from dpm import avro, iceberg, policy, schema, semantics, sla, versioning
from dpm.check import input_issue, inspect, issue, status
from dpm.comparison import (
    BranchId,
    ChangeSet,
    Contract,
    ContractDelta,
    Version,
    declarations,
    resource_roles,
)
from dpm.dependencies import ConsumerRegistry, ReleaseId, contract_digest
from dpm.lib.inputs import InputError, UnsupportedInput, parse_yaml
from dpm.manifest_loader import ManifestLoader
from dpm.release_history import ReleaseHistory, release_descriptor


def _document(contract: Contract) -> avro.AvroDocument:
    if contract.manifest.get("spec_version", "1.0.0") != "1.0.0":
        raise UnsupportedInput(
            contract.source.label(contract.path),
            "manifest_format",
            "unsupported manifest spec_version",
        )
    declaration = contract.manifest.get("schema", {})
    resource = contract.resources.get("schema")
    if not resource:
        raise UnsupportedInput(
            contract.source.label(contract.path),
            "avro_profile",
            "release policy requires schema.file",
        )
    return schema.load(resource.text, declaration, contract.source.label(resource.path))


def _table(contract: Contract) -> iceberg.Table | None:
    resource = contract.resources.get("physical_layout")
    if resource is None or resource.path.suffix not in (".yml", ".yaml"):
        return None
    label = contract.source.label(resource.path)
    return iceberg.table(parse_yaml(resource.text, label), label)


def _meaning(contract: Contract, document: avro.AvroDocument) -> semantics.Semantics:
    resource = contract.resources.get("semantics")
    if resource is None:
        return semantics.Semantics(
            "unknown", {}, None, None, contract.source.label(contract.path), ()
        )
    return semantics.parse(
        resource.text,
        {f["name"]: f["type"] for f in document.fields},
        contract.source.label(resource.path),
    )


def _sla_document(contract: Contract) -> sla.Document:
    resource = contract.resources.get("sla")
    return sla.parse(resource.text if resource else None,
                     contract.source.label(resource.path if resource else contract.path),
                     yaml_format=resource is None or resource.path.suffix in (".yml", ".yaml"))


def _sla_comparison(previous: Contract | None, current: Contract) -> dict[str, Any]:
    try:
        return sla.compare(_sla_document(previous) if previous else None, _sla_document(current))
    except InputError as error:
        return {"profile": sla.PROFILE, "status": "cannot_validate", "minimum_bump": "none",
                "changes": [], "errors": [str(error)], "reasons": []}


def _content(manifest: dict) -> dict:
    result = copy.deepcopy(manifest)
    for key in ["manifest_version", "predecessor", "semantic_confirmation"]:
        result.pop(key, None)
    return result


def _manifest_content(text: str) -> str:
    """Keep formatting/comments while excluding top-level release bookkeeping."""
    node = yaml.compose(text, Loader=yaml.SafeLoader)
    if isinstance(node, yaml.MappingNode):
        for key, value in reversed(node.value):
            if key.value in {"manifest_version", "predecessor", "semantic_confirmation"}:
                text = text[: key.start_mark.index] + text[value.end_mark.index :]
    return "\n".join(line for line in text.splitlines() if line.strip())


def _payload_changed(old: Contract, new: Contract) -> bool:
    def resources(contract: Contract) -> dict:
        return {
            role: (resource.path.relative_to(contract.path.parent).as_posix(), resource.text)
            for role, resource in contract.resources.items()
        }

    return (
        _content(old.manifest) != _content(new.manifest)
        or _manifest_content(old.source.text(old.path))
        != _manifest_content(new.source.text(new.path))
        or resources(old) != resources(new)
    )


def _schema_minimum(
    old: avro.AvroDocument, new: avro.AvroDocument, technical: dict
) -> tuple[str, list[str]]:
    before, after = avro.flatten(old.fields), avro.flatten(new.fields)

    def outermost(paths: set[str]) -> set[str]:
        """A new or removed record is one change; its inner fields are not extra ones."""
        return {path for path in paths
                if not any(path != other and path.startswith((f"{other}.", f"{other}[]", f"{other}{{}}"))
                           for other in paths)}

    reasons = []
    minimum = "none"
    if technical["status"] != "compatible":
        minimum = "major"
        reasons.append("one or both native Avro reading directions are incompatible")
    if before.keys() - after.keys():
        minimum = "major"
        reasons.append("schema fields were removed")
    for name in outermost(after.keys() - before.keys()):
        field = after[name]
        level = "minor" if avro.is_nullable(field["type"]) and "default" in field else "major"
        minimum = versioning.maximum(minimum, level)
        reasons.append(f"new {'optional' if level == 'minor' else 'required'} field {name}")
    for name in before.keys() & after.keys():
        previous, current = before[name], after[name]
        if ("default" in previous, previous.get("default")) != (
            "default" in current,
            current.get("default"),
        ):
            minimum = "major"
            reasons.append(
                f"default changed for {name}; equivalent business meaning is not assumed"
            )
        elif avro.logical_identity(previous["type"]) != avro.logical_identity(current["type"]):
            minimum = "major"
            reasons.append(f"logical annotation changed for {name}")
        elif avro.value_limits(previous["type"]) != avro.value_limits(current["type"]):
            minimum = "major"
            reasons.append(f"declared value limits changed for {name}; readers may rely on them")
        elif previous["shape"] != current["shape"]:
            minimum = versioning.maximum(minimum, "minor")
            reasons.append(f"type declaration changed for {name}")
    return minimum, sorted(reasons)


class ReleaseDecision:
    def __init__(
        self,
        comparison: ChangeSet,
        history: ReleaseHistory,
        consumer_registry: str | None = None,
    ) -> None:
        self.comparison = comparison
        self.base_policy = policy.load(comparison.base_source)
        self.head_policy = policy.load(comparison.head_source)
        self.releases = history
        # An omitted history must never be treated as an empty first publication.
        self.releases.identities()
        self.old_consumers = ConsumerRegistry(
            comparison.base_source, consumer_registry, self.releases, allow_absent=True
        )
        self.new_consumers = ConsumerRegistry(
            comparison.head_source, consumer_registry, self.releases
        )
        roots = tuple(root for root in (comparison.head.root, comparison.head.registry_root)
                      if root is not None)
        self.head_loader = ManifestLoader(comparison.head.root, comparison.head_source, roots)
        self.baselines: dict[BranchId, Contract] = {}
        self.organizational_moves: list[dict[str, Any]] = []
        self.entries = self._release_entries()
        needed = set()
        for branch, contract in comparison.head.contracts.items():
            if branch in self.baselines or any(e.branch == branch for e in self.entries):
                needed |= contract.entity_refs
        self.canonical_fields: dict[str, set[str]] = {}
        for (name, major), contract in comparison.head.canonical.items():
            if (name, major) in needed:
                fields = self.head_loader.load_manifest_avro(contract.manifest, contract.path).fields
                self.canonical_fields[f"{name}@{major}"] = {field["name"] for field in fields}

    def _release_entries(self) -> list[ContractDelta]:
        touched = {
            entry.branch for entry in self.comparison.changed
            if not (entry.old is not None and entry.new is not None
                    and contract_digest(entry.old)[0] == contract_digest(entry.new)[0])
        }
        selected = self.comparison.base.contracts.keys() | self.comparison.head.contracts.keys()
        identities = self.releases.identities()
        branches = {BranchId(i.product, Version.parse(i.version, "published release").major, i.kind)
                    for i in identities}
        for branch in sorted(branches):
            released = self.releases.latest(branch)
            assert released is not None
            root = (self.comparison.head.registry_root if branch.kind == "canonical_entity"
                    else self.comparison.head.root)
            if branch in selected or (root is not None and released.contract.path.is_relative_to(root)):
                self.baselines[branch] = released.contract
        entries = []
        for branch in sorted(self.baselines.keys() | selected):
            old = self.baselines.get(branch)
            new = self.comparison.head.contracts.get(branch)
            if old is None and (new is None or branch not in touched):
                continue  # Do not release or retire someone else's unpublished draft.
            if old is not None and new is not None and contract_digest(old)[0] == contract_digest(new)[0]:
                if old.path != new.path:
                    self.organizational_moves.append({**branch.to_dict(),
                        "old_path": old.path.as_posix(), "new_path": new.path.as_posix(),
                        "source": old.source.label(old.path), "bundle_digest": contract_digest(old)[0]})
                continue
            changes = []
            for role in resource_roles(old, new):
                before = old.resources.get(role) if old else None
                after = new.resources.get(role) if new else None
                previous = (before.path.relative_to(old.path.parent), before.text) if before and old else None
                current = (after.path.relative_to(new.path.parent), after.text) if after and new else None
                if previous != current:
                    changes.append(role)
            entries.append(ContractDelta(branch, old, new, changes))
        return entries

    def _affected_conformers(self) -> list[dict[str, Any]]:
        changed = {(e.branch.product.split("/")[1], e.branch.major) for e in self.entries
                   if e.branch.kind == "canonical_entity"}
        active = self.baselines.keys() | {e.branch for e in self.entries}
        affected = []
        for branch in sorted(active):
            if branch.kind != "data_product":
                continue
            refs = set()
            for contract in (self.baselines.get(branch), self.comparison.head.contracts.get(branch)):
                if contract is not None:
                    refs |= contract.entity_refs
            matches = refs & changed
            if matches:
                affected.append({"manifest": branch.product, "major": branch.major,
                                 "entities": [f"{name}@{major}" for name, major in sorted(matches)]})
        return affected

    def _predecessor(self, entry: ContractDelta) -> Contract | None:
        current = entry.new
        assert current is not None
        known = [i for i in self.releases.identities()
                 if i.product == entry.branch.product and i.kind == entry.branch.kind]
        declared = current.manifest.get("predecessor")
        if not known and declared is None:
            siblings = [e for e in self.entries if e.branch.product == entry.branch.product
                        and e.branch.kind == entry.branch.kind and e.new is not None]
            if len(siblings) > 1:
                raise InputError(entry.branch.label, "predecessor",
                                 "simultaneous first branches have no published predecessor")
            return None
        if not isinstance(declared, dict):
            raise InputError(entry.branch.label, "predecessor", "new major needs an exact published predecessor")
        identity = ReleaseId.parse({**declared, "kind": declared.get("kind", entry.branch.kind)},
                                   current.source.label(current.path))
        if identity.product != entry.branch.product or identity.kind != entry.branch.kind:
            raise InputError(entry.branch.label, "predecessor", "predecessor belongs to a different product/kind")
        predecessor = self.releases.resolve(identity).contract
        if predecessor.manifest.get("status", "active") == "retired":
            raise InputError(entry.branch.label, "predecessor", "retired release cannot serve as a supported predecessor")
        return predecessor

    def _requirements(self, contract: Contract) -> list[policy.Requirement]:
        """Rules of both commits: a change cannot relax the policy it is checked by."""
        if contract.branch.kind != "data_product":
            return []
        found = [rules.products.get(contract.branch.product)
                 for rules in (self.base_policy, self.head_policy)]
        unique = []
        for item in found:
            if item is not None and item not in unique:
                unique.append(item)
        return unique

    def _policy_issues(
        self, contract: Contract, doc: semantics.Semantics
    ) -> list[dict[str, str]]:
        issues = []
        declared = {entry["entity"]: entry["rename"]
                    for entry in declarations(contract.manifest, str(contract.path))}
        for required in self._requirements(contract):
            rename = declared.get(required.entity)
            if rename is None:
                issues.append(issue("conformance", "policy_required_entity",
                                     f"company policy requires {required.entity}"))
                continue
            for name, rule in required.measurements.items():
                physical = rename.get(name, name)
                expected = dict(rule)
                if "currency_field" in expected:
                    currency = expected["currency_field"]
                    expected["currency_field"] = rename.get(currency, currency)
                actual = doc.measurements.get(physical)
                if actual is None:
                    issues.append(issue("semantics", "unit_unknown",
                                         f"declared unit/scale for {physical} is unknown", "cannot_validate"))
                elif actual != expected:
                    issues.append(issue(
                        "semantics", "canonical_unit_mismatch",
                        f"company policy for {required.entity} requires {expected['unit']} "
                        f"with scale {expected['scale']} for {physical}"))
        return [item for index, item in enumerate(issues) if item not in issues[:index]]

    def _static(self, contract: Contract, *, release_policy: bool) -> list[dict[str, str]]:
        loader = ManifestLoader(contract.path.parent, contract.source, (contract.path.parent,))
        issues = [item for item in inspect(contract.path, loader, self.comparison.head.registry_root, self.head_loader,
                                                operational=release_policy)
                  if item["severity"] == "error"]
        if release_policy:
            try:
                issues.extend(self._policy_issues(contract, _meaning(contract, _document(contract))))
            except InputError as error:
                if not any(item["message"] == str(error) for item in issues):
                    issues.append(input_issue(error))
        return issues

    def _consumers(self, branch: BranchId) -> dict[str, Any]:
        registered = self.new_consumers.for_product(branch.product)
        previous = self.old_consumers.for_product(branch.product)
        branch_registered = self.new_consumers.for_branch(branch)
        branch_previous = self.old_consumers.for_branch(branch)
        return {
            "state": "registered"
            if registered
            else "not_registered"
            if self.new_consumers.known
            else "unknown",
            "registered": registered,
            "base": previous,
            "branch_state": "registered"
            if branch_registered
            else "not_registered"
            if self.new_consumers.known
            else "unknown",
            "branch_registered": branch_registered,
            "branch_base": branch_previous,
            "context_sufficient": self.old_consumers.known and self.new_consumers.known,
            "unregistered_consumers": "unknown",
            "risk": "normal" if branch_registered or branch_previous else "unknown",
        }

    def _version(self, entry: ContractDelta) -> dict[str, Any]:
        result: dict[str, Any] = {
            **entry.to_dict(),
            "status": "passed",
            "minimum_bump": "none",
            "suggested_version": None,
            "findings": [],
        }
        issues = result["findings"]
        contract = entry.new or entry.old
        assert contract is not None
        result["owner"] = contract.manifest.get("metadata", {}).get("owner", {})
        if entry.branch.kind == "data_product":
            result["consumers"] = self._consumers(entry.branch)
        if entry.new is None:
            issues.append(
                issue(
                    "lifecycle",
                    "branch_removed",
                    "removing a supported branch is forbidden; a new major must coexist with the old one",
                )
            )
            result.update(status="failed", lifecycle="removed", minimum_bump="major")
            if "consumers" in result and result["consumers"]["risk"] != "unknown":
                result["consumers"]["risk"] = "high"
            return result
        current = entry.new
        required_sla_missing = entry.branch.kind == "data_product" and "sla" not in current.resources
        if required_sla_missing:
            issues.append(issue("structure", "sla_required", "data product requires an SLA resource; restore it before choosing a release version"))
        identity = ReleaseId(current.branch.product, current.version.text, current.branch.kind)
        if identity in self.releases.identities():
            published = self.releases.resolve(identity)
            if published.digest != contract_digest(current)[0]:
                issues.append(issue("releases", "immutable_release", "an exact published version cannot be reused for different content"))
        if current.manifest.get("status") == "retired" and (
            entry.old is None or entry.old.manifest.get("status") != "retired"
        ):
            issues.append(
                issue(
                    "lifecycle",
                    "retirement_not_supported",
                    "retirement requires a separate support policy",
                )
            )
        try:
            predecessor = entry.old if entry.old is not None else self._predecessor(entry)
            sla_result = _sla_comparison(predecessor, current)
            result["sla"] = sla_result
            issues.extend(issue("sla", "sla_unverified", error, "cannot_validate")
                          for error in sla_result["errors"])
            new_doc = _document(current)
            new_meaning = _meaning(current, new_doc)
            result["semantics"] = {
                "state": new_meaning.units_state,
                "format_version": new_meaning.version,
                "status": "not_applicable" if not new_meaning.measurements else "passed",
            }
            issues.extend(
                issue("semantics", "invalid_semantics", error) for error in new_meaning.errors
            )
            if predecessor is None:
                result.update(
                    lifecycle="first_release",
                    minimum_bump="none",
                    suggested_version=current.version.text,
                    compatibility={
                        "status": "not_applicable",
                        "reason": "first release has no predecessor",
                    },
                )
            else:
                old_doc = _document(predecessor)
                old_meaning = _meaning(predecessor, old_doc)
                cross_major = entry.old is None
                result["predecessor"] = {
                    **ReleaseId(
                        predecessor.branch.product,
                        predecessor.version.text,
                        predecessor.branch.kind,
                    ).to_dict(),
                    "source": predecessor.source.label(predecessor.path),
                    "bundle_digest": contract_digest(predecessor)[0],
                    "canonical_registry": self.releases.canonical_snapshot(ReleaseId(
                        predecessor.branch.product, predecessor.version.text, predecessor.branch.kind)),
                }
                meaning = semantics.compare(
                    old_meaning,
                    new_meaning,
                    predecessor.manifest,
                    current.manifest,
                    {field["name"]: field["type"] for field in old_doc.fields},
                    {field["name"] for field in new_doc.fields},
                    self.canonical_fields,
                    cross_major=cross_major,
                    old_canonical_fields=self.releases.canonical_fields(
                        ReleaseId(predecessor.branch.product, predecessor.version.text, predecessor.branch.kind)
                    ),
                )
                if (
                    not old_meaning.measurements
                    and not new_meaning.measurements
                    and not meaning["changes"]
                ):
                    meaning.update(
                        status="not_applicable",
                        state="unknown",
                        reason="legacy document has no declared measurement policy; no equivalence is claimed",
                    )
                result["semantics"] = meaning
                target = _table(current)
                evolution = iceberg.compare(_table(predecessor) if target else None, target,
                                            old_doc.fields, new_doc.fields)
                result["iceberg"] = evolution
                issues.extend(issue("iceberg", "table_cannot_follow", f"{evolution['table']}: {problem}")
                              for problem in evolution["problems"])
                for error in meaning["errors"]:
                    result_state = (
                        meaning["status"]
                        if meaning["status"] in ("failed", "cannot_validate")
                        else "failed"
                    )
                    issues.append(issue("semantics", "meaning_unverified", error, result_state))
                if cross_major:
                    if not _payload_changed(predecessor, current):
                        issues.append(
                            issue(
                                "version",
                                "version_only",
                                "a separate major also needs a meaningful contract change",
                            )
                        )
                    result.update(
                        lifecycle="new_major",
                        minimum_bump="major",
                        suggested_version=versioning.suggested(predecessor.version, "major"),
                        compatibility={
                            "status": "not_applicable",
                            "reason": "separate major; old release and canonical requirements must remain available",
                        },
                    )
                    if (
                        current.version.major <= predecessor.version.major
                        or current.version.minor
                        or current.version.patch
                    ):
                        issues.append(
                            issue(
                                "version",
                                "invalid_new_major",
                                "new major must exceed predecessor major and reset minor/patch",
                            )
                        )
                    supported = self.comparison.head.contracts.get(predecessor.branch)
                    if supported is None or supported.manifest.get("status") == "retired":
                        issues.append(
                            issue(
                                "lifecycle",
                                "predecessor_branch_missing",
                                "predecessor branch must remain supported beside the new major",
                            )
                        )
                else:
                    technical = avro.compare(old_doc, new_doc)
                    result["compatibility"] = technical
                    minimum, reasons = _schema_minimum(old_doc, new_doc, technical)
                    minimum = versioning.maximum(minimum, meaning["minimum_bump"], sla_result["minimum_bump"], "patch")
                    reasons.extend(sla_result["reasons"])
                    if (
                        predecessor.manifest.get("status") != "deprecated"
                        and current.manifest.get("status") == "deprecated"
                    ):
                        minimum = versioning.maximum(minimum, "minor")
                    if minimum == "major":
                        issues.append(
                            issue(
                                "compatibility",
                                "requires_new_major",
                                "; ".join(reasons)
                                or "declared business meaning changed; create a separate major instead of replacing this branch",
                            )
                        )
                    meaningful = (
                        _payload_changed(predecessor, current)
                    )
                    if current.version.text != predecessor.version.text and not meaningful:
                        issues.append(
                            issue(
                                "version",
                                "version_only",
                                "version bookkeeping alone is not a meaningful provider change",
                            )
                        )
                    valid, message = versioning.check(predecessor.version, current.version, minimum)
                    result.update(
                        lifecycle=entry.status,
                        minimum_bump=minimum,
                        version_valid=valid,
                        version_message=message,
                        suggested_version=versioning.suggested(predecessor.version, minimum)
                        if sla_result["status"] != "cannot_validate" else None,
                        reasons=reasons,
                    )
                    if not valid:
                        issues.append(issue("version", "insufficient_bump", message))
        except InputError as error:
            issues.append(input_issue(error))
        if required_sla_missing or result.get("sla", {}).get("status") == "cannot_validate":
            result["suggested_version"] = None
        if "consumers" in result:
            consumers = result["consumers"]
            if not consumers["context_sufficient"]:
                issues.append(
                    issue(
                        "consumers",
                        "consumers_unknown",
                        "the consumer registry is missing in one of the compared commits",
                        "cannot_validate",
                    )
                )
            elif not consumers["registered"]:
                # The registry lists critical readers only, so an empty list is no obstacle.
                issues.append({**issue("consumers", "no_registered_consumers",
                                       "no consumer is registered for this product; other readers are not known to DPM",
                                       "passed"), "severity": "warning"})
        if (
            "consumers" in result
            and result["minimum_bump"] == "major"
            and result["consumers"]["risk"] != "unknown"
        ):
            result["consumers"]["risk"] = "high"
        result["status"] = status([item["status"] for item in issues])
        return result

    def evaluate(self) -> dict[str, Any]:
        findings = []
        if not self.new_consumers.known:
            findings.append(issue("consumers", "registry_unknown", "add the consumer registry file named in dpm.yaml", "cannot_validate"))
        migrations, errors = self.new_consumers.transition_from(self.old_consumers)
        findings.extend(
            issue("consumers", "missing_pin", error, "cannot_validate") for error in errors
        )
        results = [self._version(entry) for entry in self.entries]
        affected = self._affected_conformers()
        branch_results = {
            entry.branch: result
            for entry, result in zip(self.entries, results, strict=True)
        }
        canonical_changes: dict[str, str] = {}
        for branch, result in branch_results.items():
            if branch.kind == "canonical_entity":
                entity = f"{branch.product.split('/')[1]}@{branch.major}"
                canonical_changes[entity] = versioning.maximum(
                    canonical_changes.get(entity, "none"), result["minimum_bump"]
                )
        for item in affected:
            branch = BranchId(item["manifest"], item["major"], "data_product")
            contract = (
                self.comparison.head.contracts.get(branch) or self.baselines[branch]
            )
            canonical_minimum = versioning.maximum(
                "none", *[canonical_changes[entity] for entity in item["entities"]]
            )
            consumers = self._consumers(branch)
            own_result = branch_results.get(branch)
            if own_result is not None:
                consumers["context_sufficient"] = own_result["consumers"]["context_sufficient"]
            if consumers["risk"] != "unknown" and canonical_minimum == "major":
                consumers["risk"] = "high"
            item.update(
                branch_id=branch.to_dict(),
                manifest_version=contract.version.text,
                minimum_bump=canonical_minimum,
                canonical_changes=[
                    {"entity": entity, "minimum_bump": canonical_changes[entity]}
                    for entity in item["entities"]
                ],
                consumers=consumers,
            )
            if not consumers["context_sufficient"]:
                findings.append(
                    issue(
                        "consumers",
                        "consumers_unknown",
                        f"canonical change affects {branch.product}, whose registered consumers are unavailable",
                        "cannot_validate",
                    )
                )
        checked = []
        active = self.baselines.keys() | {e.branch for e in self.entries}
        for branch, contract in self.comparison.head.contracts.items():
            if branch not in active:
                continue
            issues = self._static(contract, release_policy=True)
            checked.append(
                {
                    "branch_id": contract.branch.to_dict(),
                    "status": status([item["status"] for item in issues]),
                    "findings": issues,
                }
            )
        # Registered versions can differ from the current branch manifest.
        for record in self.new_consumers.records.values():
            released = self.releases.resolve(ReleaseId.parse(record, "consumer pin"))
            issues = self._static(released.contract, release_policy=False)
            checked.append(
                {
                    "consumer": record["id"],
                    "release": released.identity.to_dict(),
                    "status": status([item["status"] for item in issues]),
                    "findings": issues,
                }
            )
        # Proposed versions are not published inventory entries. Old pins have
        # already resolved through frozen refs; descriptor creation is read-only.
        self.releases.assert_unchanged()
        states = (
            [result["status"] for result in results]
            + [item["status"] for item in checked]
            + [finding["status"] for finding in findings]
        )
        overall = status(states)
        operation = (
            "provider_release"
            if results
            else "consumer_transition"
            if migrations
            else "no_release_changes"
        )
        candidates = []
        if overall == "passed":
            candidates = [release_descriptor(entry.new, canonical_root=self.comparison.head.registry_root)
                          for entry in self.entries if entry.new is not None]
        self.releases.assert_unchanged()
        return {
            "status": overall,
            "scope": "release_policy",
            "release_allowed": bool(results) and overall == "passed",
            "transition_allowed": bool(migrations) and overall == "passed",
            "operation": operation,
            "comparison": self.comparison.binding,
            "policy": {
                "path": policy.POLICY_PATH.as_posix(),
                "base": self.base_policy.evidence(),
                "head": self.head_policy.evidence(),
                "changed": self.base_policy.digest != self.head_policy.digest,
            },
            "version_baseline": "published snapshots",
            "published_history": self.releases.evidence(),
            "candidate_releases": candidates,
            "organizational_moves": self.organizational_moves,
            "contracts": results,
            "checks": checked,
            "affected_conformers": affected,
            "findings": findings,
            "consumer_migrations": migrations,
            "registries": {
                "base_consumers": self.old_consumers.evidence(),
                "head_consumers": self.new_consumers.evidence(),
            },
            "semantic_scope": "declared measurements, grain/time basis, defaults and canonical requirements; no data observations or natural-language inference",
        }
