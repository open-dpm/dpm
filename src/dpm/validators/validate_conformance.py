"""
Validate that a data product conforms to the canonical entities it declares.

A data product opts in to the Enterprise Data Model by declaring, in its
manifest, which canonical entities it represents:

    metadata:
      conforms_to:
        - entity: customer@1            # pin by MAJOR version
          rename: {customer_id: cust_id}   # canonical attribute -> physical field

For every declared entity this validator resolves the canonical definition
from the registry (``<registry>/<entity>/v<major>/``), reads its mandatory
attributes (the non-nullable fields of the entity's Avro schema) and checks
that the product's schema carries each one, under its physical name, with a
compatible type. A product without ``conforms_to`` is outside the EDM and
produces no findings.

"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from dpm.avro import check_types, is_nullable
from dpm.comparison import Catalog, declarations
from dpm.lib.inputs import InputError
from dpm.manifest_loader import ManifestLoader
from dpm.sources import GitSource
from dpm.validators.report import Finding, Severity, ValidationReport
from dpm.validators.validate_manifest import CANONICAL_ENTITY_KIND

# A conforms_to entity reference pins a MAJOR version only: "name@N".
ENTITY_REF_RE = re.compile(r"^(?P<name>[a-z][a-z0-9_]*)@(?P<major>\d+)$")


class ConformanceValidator:
    """Validates data products against canonical entity definitions."""

    def __init__(self, registry_base: Path, loader: ManifestLoader | None = None, *,
                 product_loader: ManifestLoader | None = None) -> None:
        """Initialize with the canonical registry base directory.

        Args:
            registry_base: Explicit canonical catalogue; layout is unrestricted.
        """
        self.registry_base = registry_base
        self.loader = loader or ManifestLoader()
        self.product_loader = product_loader or self.loader
        self._registry: Catalog | None = None
        self._registry_key: tuple | None = None

    def validate_manifest(self, manifest_path: Path) -> ValidationReport:
        report = ValidationReport(manifest_path=str(manifest_path))
        try:
            self._validate_manifest(manifest_path, report)
        except InputError as error:
            report.add_input_error(error)
        return report

    def _validate_manifest(self, manifest_path: Path, report: ValidationReport) -> None:
        manifest = self.product_loader.load_manifest(manifest_path)

        # A canonical entity does not conform to anything; nothing to check.
        if manifest.get("kind") == CANONICAL_ENTITY_KIND:
            return

        try:
            conforms_to = declarations(manifest, str(manifest_path))
        except InputError as error:
            report.add_finding(Finding(rule="conforms_to_malformed", severity=Severity.ERROR, message=error.cause, path="metadata.conforms_to"))
            return
        if not conforms_to:
            # Outside the EDM: a plain contract, no conformance to enforce.
            return

        if not isinstance(conforms_to, list):
            report.add_finding(
                Finding(
                    rule="conforms_to_malformed",
                    severity=Severity.ERROR,
                    message="metadata.conforms_to must be a list of entity declarations",
                    path="metadata.conforms_to",
                    suggestion="Use a list: 'conforms_to: [{entity: customer@1}]'",
                )
            )
            return

        if self.loader.source.kind(self.registry_base) != "directory":
            raise InputError(self.registry_base, "read", "canonical registry directory is unavailable")

        product_fields = self.product_loader.load_manifest_avro(manifest, manifest_path).fields
        product_by_name: dict[str, dict[str, Any]] = {}
        for fld in product_fields:
            fname = fld.get("name")
            if isinstance(fname, str):
                product_by_name[fname] = fld

        for index, entry in enumerate(conforms_to):
            self._validate_entry(entry, index, product_by_name, report)

        return

    def _validate_entry(
        self,
        entry: Any,
        index: int,
        product_by_name: dict[str, dict[str, Any]],
        report: ValidationReport,
    ) -> None:
        """Validate a single ``conforms_to`` entry against the registry."""
        path = f"metadata.conforms_to[{index}]"

        if not isinstance(entry, dict) or "entity" not in entry:
            report.add_finding(
                Finding(
                    rule="conforms_to_malformed",
                    severity=Severity.ERROR,
                    message="Each conforms_to entry must be an object with an 'entity' key",
                    path=path,
                    suggestion="Use '{entity: customer@1, rename: {...}}'",
                )
            )
            return

        ref = str(entry["entity"])
        match = ENTITY_REF_RE.match(ref)
        if not match:
            report.add_finding(
                Finding(
                    rule="conforms_to_malformed",
                    severity=Severity.ERROR,
                    message=f"Invalid entity reference '{ref}', expected 'name@MAJOR' (e.g. customer@1)",
                    path=f"{path}.entity",
                    suggestion="Pin the major version only, e.g. 'customer@1'",
                )
            )
            return

        name = match.group("name")
        major = match.group("major")
        rename = entry.get("rename", {})
        if not isinstance(rename, dict) or any(
            not isinstance(k, str) or not isinstance(v, str) for k, v in rename.items()
        ):
            report.add_finding(
                Finding(
                    rule="conforms_to_malformed",
                    severity=Severity.ERROR,
                    message=f"'rename' for entity '{ref}' must be a mapping of canonical->physical names",
                    path=f"{path}.rename",
                )
            )
            return

        registry_key = (self.loader.source.identity, self.loader.source.path(self.registry_base))
        if not isinstance(self.loader.source, GitSource) or self._registry_key != registry_key:
            self._registry = Catalog(self.loader.source, self.registry_base, self.registry_base)
            self._registry_key = registry_key
        assert self._registry is not None
        entity = self._registry.canonical.get((name, int(major)))
        if entity is None:
            known_name = any(key[0] == name for key in self._registry.canonical)
            report.add_finding(Finding(
                rule="conforms_to_unresolved_version" if known_name else "conforms_to_unknown_entity",
                severity=Severity.ERROR,
                message=f"Canonical entity {name}@{major} is absent from selected registry snapshot",
                path=f"{path}.entity",
            ))
            return
        entity_manifest = entity.manifest
        entity_dir = entity.path.parent
        if entity_manifest.get("kind") != CANONICAL_ENTITY_KIND:
            report.add_finding(
                Finding(
                    rule="conforms_to_unknown_entity",
                    severity=Severity.ERROR,
                    message=f"Registry target '{ref}' is not a canonical_entity",
                    path=f"{path}.entity",
                )
            )
            return

        # A deprecated entity version still resolves, but the product should
        # migrate before its sunset date.
        if entity_manifest.get("status") == "deprecated":
            sunset = entity_manifest.get("deprecation", {}).get("sunset_date", "unknown")
            report.add_finding(
                Finding(
                    rule="conforms_to_deprecated",
                    severity=Severity.WARNING,
                    message=f"Canonical entity '{ref}' is deprecated (sunset: {sunset})",
                    path=f"{path}.entity",
                    suggestion="Plan migration to the next major version",
                )
            )

        self._check_attributes(ref, entity_manifest, entity_dir, rename, product_by_name, path, report)

    def _check_attributes(
        self,
        ref: str,
        entity_manifest: dict[str, Any],
        entity_dir: Path,
        rename: dict[str, str],
        product_by_name: dict[str, dict[str, Any]],
        path: str,
        report: ValidationReport,
    ) -> None:
        """Check the product carries every mandatory attribute, compatibly typed."""
        entity_fields = self._load_schema_fields(entity_manifest, entity_dir / "manifest.yaml")
        attributes = {field["name"] for field in entity_fields}
        if any(key not in attributes or value not in product_by_name for key, value in rename.items()):
            report.add_finding(Finding(rule="conformance_invalid_rename", severity=Severity.ERROR,
                message="rename must map existing canonical attributes to existing product fields", path=path + ".rename"))
        mandatory_targets = [rename.get(field["name"], field["name"]) for field in entity_fields if not is_nullable(field.get("type"))]
        if len(mandatory_targets) != len(set(mandatory_targets)):
            report.add_finding(Finding(rule="conformance_noninjective_rename", severity=Severity.ERROR,
                message="mandatory canonical attributes must map to distinct physical fields", path=path + ".rename"))

        # Mandatory canonical attributes are the non-nullable top-level fields.
        for attr in entity_fields:
            attr_name = attr.get("name")
            if not attr_name or is_nullable(attr.get("type")):
                continue

            physical_name = rename.get(attr_name, attr_name)
            product_field = product_by_name.get(physical_name)

            if product_field is None:
                hint = (
                    f"Add field '{physical_name}'"
                    if physical_name != attr_name
                    else f"Add field '{attr_name}' (or map it via rename)"
                )
                report.add_finding(
                    Finding(
                        rule="conformance_missing_attribute",
                        severity=Severity.ERROR,
                        message=f"'{ref}' requires mandatory attribute '{attr_name}', "
                        f"expected as field '{physical_name}'",
                        path=f"{path}.entity",
                        suggestion=hint,
                    )
                )
                continue

            if not check_types(product_field.get("type"), attr.get("type")):
                report.add_finding(
                    Finding(
                        rule="conformance_type_mismatch",
                        severity=Severity.ERROR,
                        message=f"Field '{physical_name}' type is not compatible with "
                        f"canonical attribute '{attr_name}' of '{ref}'",
                        path=f"{path}.entity",
                        suggestion=f"Use a type compatible with the canonical '{attr_name}'",
                    )
                )

            # A mandatory canonical attribute cannot be satisfied by a nullable
            # field: that would allow the attribute to be absent, contradicting
            # the entity's guarantee.
            if is_nullable(product_field.get("type")):
                report.add_finding(
                    Finding(
                        rule="conformance_nullable_attribute",
                        severity=Severity.ERROR,
                        message=f"Field '{physical_name}' is nullable but canonical attribute "
                        f"'{attr_name}' of '{ref}' is mandatory",
                        path=f"{path}.entity",
                        suggestion=f"Make '{physical_name}' non-nullable to satisfy '{attr_name}'",
                    )
                )

    def _load_schema_fields(self, manifest: dict[str, Any], manifest_path: Path) -> list[dict[str, Any]]:
        return self.loader.load_manifest_avro(manifest, manifest_path).fields
