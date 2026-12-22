"""Declared measurement meaning and schema references, without reading records."""

from __future__ import annotations

import re
from dataclasses import dataclass
from decimal import Decimal
from typing import Any

from dpm.avro import is_nullable, logical_type
from dpm.comparison import declarations
from dpm.lib.inputs import InputError, UnsupportedInput, parse_yaml, require_mapping

VERSIONS = {"1.0", "1.1"}
SECTIONS = {
    "version",
    "business_terms",
    "interpretation",
    "typical_questions",
    "ai_hints",
    "measurements",
}
DECIMAL = re.compile(r"(?:0|[1-9][0-9]*)(?:\.[0-9]+)?\Z")


def _base(native_type: Any) -> Any:
    if isinstance(native_type, list):
        values = [value for value in native_type if value != "null" and value != {"type": "null"}]
        return _base(values[0]) if len(values) == 1 else None
    return native_type.get("type") if isinstance(native_type, dict) else native_type


def measurements(
    value: Any, fields: dict[str, Any] | None, source: str
) -> tuple[dict[str, dict[str, str]], list[str]]:
    value = require_mapping(value, source)
    result: dict[str, dict[str, str]] = {}
    errors = []
    for name, declaration in value.items():
        declaration = require_mapping(declaration, f"{source}#{name}")
        if set(declaration) != {"unit", "scale", "currency_field"}:
            raise InputError(
                source,
                "semantics_shape",
                f"measurement {name!r} needs exactly unit, scale and currency_field",
            )
        if declaration["unit"] != "currency":
            raise UnsupportedInput(
                source,
                "semantics_profile",
                f"measurement unit {declaration['unit']!r} is outside the currency profile",
            )
        scale = declaration["scale"]
        if (
            not isinstance(scale, str)
            or len(scale) > 80
            or not DECIMAL.fullmatch(scale)
            or Decimal(scale) <= 0
        ):
            raise InputError(
                source,
                "semantics_shape",
                "scale must be a quoted positive decimal, without an exponent",
            )
        currency = declaration["currency_field"]
        if not isinstance(currency, str) or not currency:
            raise InputError(
                source, "semantics_shape", "currency_field must be a nonempty field name"
            )
        normalised = format(Decimal(scale), "f")
        normalised = normalised.rstrip("0").rstrip(".") if "." in normalised else normalised
        result[name] = {"unit": "currency", "scale": normalised, "currency_field": currency}
        if fields is not None:
            if name not in fields:
                errors.append(f"measurement references missing schema field {name!r}")
            elif (
                _base(fields[name]) not in ("int", "long", "double")
                or logical_type(fields[name]) is not None
            ):
                errors.append(
                    f"measurement {name!r} must refer to a numeric amount, without a timestamp annotation"
                )
            if currency not in fields:
                errors.append(f"currency_field references missing schema field {currency!r}")
            elif _base(fields[currency]) != "string" or is_nullable(fields[currency]):
                errors.append(f"currency_field {currency!r} must be a non-nullable string")
    return result, errors


@dataclass(frozen=True)
class Semantics:
    version: str
    measurements: dict[str, dict[str, str]]
    time_basis: str | None
    grain: str | None
    source: str
    errors: tuple[str, ...]

    @property
    def units_state(self) -> str:
        return "known" if self.measurements else "unknown"


def parse(content: str, fields: dict[str, Any] | None, source: str) -> Semantics:
    raw = parse_yaml(content, source)
    version = raw.get("version")
    if not isinstance(version, str):
        raise InputError(
            source, "semantics_format", "semantics.version must be a quoted format version"
        )
    if version not in VERSIONS:
        raise UnsupportedInput(
            source, "semantics_format", f"unsupported semantics format {version!r}"
        )
    errors = [f"unknown semantics section {key!r}" for key in raw.keys() - SECTIONS]
    for section, expected in [
        ("business_terms", list),
        ("interpretation", dict),
        ("typical_questions", list),
        ("ai_hints", dict),
    ]:
        if section in raw and not isinstance(raw[section], expected):
            raise InputError(source, "semantics_shape", f"{section} must be a {expected.__name__}")
    interpretation = raw.get("interpretation", {})
    hints = raw.get("ai_hints", {})
    for declaration, key in [(interpretation, "time_basis"), (hints, "default_time_field")]:
        if key not in declaration:
            continue
        value = declaration[key]
        if not isinstance(value, str) or not value:
            raise InputError(source, "semantics_shape", f"{key} must be a field name or 'none'")
        if fields is None or value == "none":
            continue
        if value not in fields:
            errors.append(f"{key} references missing schema field {value!r}")
        elif logical_type(fields[value]) != "timestamp-millis" or _base(fields[value]) != "long":
            errors.append(f"{key} requires an Avro timestamp-millis field, got {value!r}")
    grain = interpretation.get("grain")
    if grain is not None and (not isinstance(grain, str) or not grain.strip()):
        raise InputError(source, "semantics_shape", "grain must be a nonempty string")
    if "measurements" in raw and version != "1.1":
        raise UnsupportedInput(
            source, "semantics_format", "structured measurements require semantics.version '1.1'"
        )
    units, unit_errors = measurements(raw.get("measurements", {}), fields, source)
    return Semantics(
        version,
        units,
        interpretation.get("time_basis"),
        grain.strip() if grain else None,
        source,
        tuple(errors + unit_errors),
    )


def semantic_key(field: str, manifest: dict, canonical_fields: dict[str, set[str]]) -> str:
    """Follow explicit canonical rename declarations; never guess a new name."""
    identities = []
    for entry in declarations(manifest, "semantic canonical mapping"):
        entity = entry["entity"]
        rename = entry.get("rename", {})
        for attribute in canonical_fields.get(entity, set()):
            if rename.get(attribute, attribute) == field:
                identities.append(f"{entity}:{attribute}")
    if len(identities) > 1:
        raise InputError(
            field, "semantics_identity", "measurement maps to more than one canonical attribute"
        )
    return identities[0] if identities else f"field:{field}"


def _normalise(
    doc: Semantics, manifest: dict, canonical_fields: dict[str, set[str]]
) -> dict[str, dict[str, str]]:
    return {
        semantic_key(field, manifest, canonical_fields): {
            **value,
            "currency_field": semantic_key(value["currency_field"], manifest, canonical_fields),
        }
        for field, value in doc.measurements.items()
    }


def compare(
    old: Semantics,
    new: Semantics,
    old_manifest: dict,
    new_manifest: dict,
    old_fields: dict[str, Any],
    new_fields: set[str],
    canonical_fields: dict[str, set[str]],
    *,
    cross_major: bool = False,
    old_canonical_fields: dict[str, set[str]] | None = None,
) -> dict[str, Any]:
    old_registry = canonical_fields if old_canonical_fields is None else old_canonical_fields
    # A new canonical declaration must not turn an existing physical field
    # into a supposedly new field. Bridge identities through unchanged names.
    bridges = {
        semantic_key(field, old_manifest, old_registry): semantic_key(
            field, new_manifest, canonical_fields
        )
        for field in old_fields.keys() & new_fields
    }

    def old_key(field: str) -> str:
        key = semantic_key(field, old_manifest, old_registry)
        return bridges.get(key, key)

    def old_units(units: dict[str, dict[str, str]]) -> dict[str, dict[str, str]]:
        return {
            old_key(field): {**value, "currency_field": old_key(value["currency_field"])}
            for field, value in units.items()
        }

    before = old_units(old.measurements)
    after = _normalise(new, new_manifest, canonical_fields)
    old_field_keys = {old_key(field) for field in old_fields}
    new_field_keys = {semantic_key(field, new_manifest, canonical_fields) for field in new_fields}
    removed_measurements = {old_key(field) for field in old.measurements if field not in new_fields}
    removed_amount = any(
        field not in new_fields
        and _base(native_type) in ("int", "long", "double")
        and logical_type(native_type) is None
        for field, native_type in old_fields.items()
    )
    unresolved = False
    changes: list[dict[str, Any]] = []
    failures = list(old.errors + new.errors)
    unknown = set()
    breaking = False
    previous: Any
    current: Any
    for key in sorted(before.keys() | after.keys()):
        previous, current = before.get(key), after.get(key)
        if previous == current:
            continue
        state = (
            "removed_measurement"
            if current is None and cross_major and key in removed_measurements and key not in new_field_keys
            else "known_to_unknown"
            if current is None
            else "unknown_to_known"
            if previous is None and key in old_field_keys
            else "new_measurement"
            if previous is None
            else "changed"
        )
        changes.append({"property": key, "state": state, "old": previous, "new": current})
        if state == "new_measurement" and cross_major and removed_amount:
            unresolved = True
            failures.append(
                "cross-major measurement correspondence is unknown; preserve a physical name or a common canonical mapping"
            )
        if state == "unknown_to_known":
            unknown.add(key)
        elif state in ("known_to_unknown", "changed", "removed_measurement"):
            breaking = True
            if state == "known_to_unknown":
                failures.append(f"known measurement meaning cannot be removed: {key}")
    for name in ["grain", "time_basis"]:
        previous, current = getattr(old, name), getattr(new, name)
        if name == "time_basis":
            previous = old_key(previous) if previous not in (None, "none") else previous
            current = (
                semantic_key(current, new_manifest, canonical_fields)
                if current not in (None, "none")
                else current
            )
        if previous != current:
            state = (
                "unknown_to_known"
                if previous is None
                else "known_to_unknown"
                if current is None
                else "changed"
            )
            changes.append({"property": name, "state": state, "old": previous, "new": current})
            if state == "unknown_to_known":
                unknown.add(name)
            else:
                breaking = True
                if state == "known_to_unknown":
                    failures.append(f"known interpretation cannot be removed: {name}")
    confirmed = False
    if unknown:
        confirmation = new_manifest.get("semantic_confirmation")
        if isinstance(confirmation, dict):
            origin = confirmation.get("from")
            metadata = old_manifest["metadata"]
            product = f"{metadata['namespace']}/{metadata['name']}"
            expected = {"product": product, "version": old_manifest["manifest_version"]}
            if (
                origin == expected
                and isinstance(confirmation.get("rationale"), str)
                and confirmation["rationale"].strip()
            ):
                declared, declaration_errors = measurements(
                    confirmation.get("previous_measurements", {}), old_fields, new.source
                )
                declared = old_units(declared)
                interpretation = confirmation.get("previous_interpretation", {})
                targets = {"grain": new.grain, "time_basis": new.time_basis}
                current_time = new.time_basis
                if current_time is not None and current_time != "none":
                    targets["time_basis"] = semantic_key(
                        current_time, new_manifest, canonical_fields
                    )
                previous_interpretation = (
                    dict(interpretation) if isinstance(interpretation, dict) else {}
                )
                field = previous_interpretation.get("time_basis")
                if field not in (None, "none"):
                    if not isinstance(field, str) or field not in old_fields:
                        declaration_errors.append(
                            "previous time_basis must reference the base schema"
                        )
                    else:
                        previous_interpretation["time_basis"] = old_key(field)
                if isinstance(previous_interpretation.get("grain"), str):
                    previous_interpretation["grain"] = previous_interpretation["grain"].strip()
                confirmed = (
                    isinstance(interpretation, dict)
                    and not declaration_errors
                    and all(key in after and value == after[key] for key, value in declared.items())
                    and all(
                        declared.get(key) == after.get(key)
                        if key not in ("grain", "time_basis")
                        else previous_interpretation.get(key) == targets[key]
                        for key in unknown
                    )
                )
                failures.extend("previous declaration: " + error for error in declaration_errors)
        if not confirmed:
            failures.append(
                "previous meaning is unknown; an exact-base semantic_confirmation with rationale is required"
            )
    minimum = (
        "major"
        if breaking
        else "minor"
        if any(c["state"] == "new_measurement" for c in changes)
        else "patch"
        if changes
        else "none"
    )
    return {
        "status": "cannot_validate"
        if unresolved or unknown and not confirmed
        else "failed"
        if failures
        else "passed",
        "old_units": old.units_state,
        "new_units": new.units_state,
        "state": "unverified"
        if unresolved or unknown and not confirmed
        else "confirmed_by_declaration"
        if confirmed
        else "changed"
        if breaking
        else "preserved"
        if not changes
        else "declared",
        "changes": changes,
        "minimum_bump": minimum,
        "breaking": breaking,
        "confirmation_is_observed_data": False,
        "errors": failures,
    }
