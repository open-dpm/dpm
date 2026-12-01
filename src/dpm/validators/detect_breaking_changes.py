#!/usr/bin/env python3
"""
Detect breaking changes between manifest versions.

Breaking changes:
- Removing a field
- Changing a field's type
- Making an optional field required
- Changing enum values (removing options)
- Tightening constraints (increasing min, decreasing max)

Non-breaking changes:
- Adding a new nullable field
- Adding new enum values
- Relaxing constraints

Usage:
    python detect_breaking_changes.py --base-ref origin/main --head-ref HEAD
    python detect_breaking_changes.py --old old_manifest.yaml --new new_manifest.yaml
"""

import argparse
import json
import sys
from enum import Enum
from pathlib import Path
from typing import Any

from pydantic import BaseModel

from dpm.avro import AvroDocument, compare, loads
from dpm.comparison import ChangeSet, Contract
from dpm.lib.common import changed_files
from dpm.lib.inputs import (
    InputError,
    UnsupportedInput,
    parse_json,
    run_checked,
    schema_fields,
)
from dpm.selection import add_source_arguments, comparison_from_args
from dpm.sources import LocalSource

# Avro type promotion rules (reader can read writer's data)
# https://avro.apache.org/docs/current/specification/#schema-resolution
AVRO_COMPATIBLE_PROMOTIONS = {
    "int": {"long", "float", "double"},
    "long": {"float", "double"},
    "float": {"double"},
    "string": {"bytes"},
    "bytes": {"string"},
}


def is_compatible_type_change(old_type, new_type) -> bool:
    """Check whether the type change is a backward-compatible promotion."""
    old_base = _get_base_type(old_type)
    new_base = _get_base_type(new_type)
    if old_base == new_base:
        return True
    return new_base in AVRO_COMPATIBLE_PROMOTIONS.get(old_base, set())


def _get_base_type(field_type) -> str:
    """Extract the base type from an Avro type definition."""
    if isinstance(field_type, str):
        return field_type
    if isinstance(field_type, dict):
        return field_type.get("type", "")
    if isinstance(field_type, list):
        # Union: return the first non-null type
        for t in field_type:
            if t != "null":
                return _get_base_type(t)
    return ""


class ChangeType(str, Enum):
    BREAKING = "breaking"
    NON_BREAKING = "non_breaking"
    PATCH = "patch"


class Change(BaseModel):
    """Represents a change detected in manifest."""
    manifest: str
    field: str | None
    change_type: ChangeType
    description: str
    major: int | None = None
    kind: str | None = None
    branch_id: dict | None = None
    
    model_config = {
        "use_enum_values": True,
    }


def get_changed_files(base_ref: str, head_ref: str) -> list[str]:
    """Get changed files, refusing invalid refs and Git failures."""
    return changed_files(base_ref, head_ref)


def load_avro_fields(avsc_content: str, recursive: bool = True, *, source: str = "Avro schema") -> list[dict]:
    """Extract fields from an Avro schema, including nested record types."""
    schema = parse_json(avsc_content, source)
    fields = schema_fields(schema, source)
    loads(avsc_content, source, supported=False)
    if not recursive:
        return fields

    all_fields = []
    for field in fields:
        all_fields.append(field)
        # Recurse into nested records
        nested = _extract_nested_fields(field, prefix=field["name"])
        all_fields.extend(nested)
    return all_fields


def _extract_nested_fields(field: dict, prefix: str) -> list[dict]:
    """Recursively extract fields from nested record types."""
    nested = []
    field_type = field.get("type")

    # array of records: {"type": {"type": "array", "items": {"type": "record", ...}}}
    if isinstance(field_type, dict):
        if field_type.get("type") == "array":
            items = field_type.get("items", {})
            if isinstance(items, dict) and items.get("type") == "record":
                for sub_field in items.get("fields", []):
                    prefixed = {**sub_field, "name": f"{prefix}.{sub_field['name']}"}
                    nested.append(prefixed)
                    nested.extend(_extract_nested_fields(sub_field, prefix=prefixed["name"]))
        elif field_type.get("type") == "record":
            for sub_field in field_type.get("fields", []):
                prefixed = {**sub_field, "name": f"{prefix}.{sub_field['name']}"}
                nested.append(prefixed)
                nested.extend(_extract_nested_fields(sub_field, prefix=prefixed["name"]))

    # union types: ["null", {"type": "record", ...}]
    if isinstance(field_type, list):
        for variant in field_type:
            if isinstance(variant, dict) and variant.get("type") == "record":
                for sub_field in variant.get("fields", []):
                    prefixed = {**sub_field, "name": f"{prefix}.{sub_field['name']}"}
                    nested.append(prefixed)
                    nested.extend(_extract_nested_fields(sub_field, prefix=prefixed["name"]))

    return nested


def get_manifest_dir_from_file(file_path: str) -> str | None:
    """Legacy path helper; resource ownership requires the common catalogue."""
    path = Path(file_path)
    return str(path.parent) if path.name == "manifest.yaml" else None


def is_avro_nullable(field: dict) -> bool:
    """Check whether a field is nullable in Avro format.

    Nullable: type = ["null", "X"] and default = None/null.
    Also supports the manifest.yaml style: required = false.
    """
    # manifest.yaml style
    if "required" in field:
        return not field["required"]
    # Avro style: union with null and default=null
    field_type = field.get("type")
    if isinstance(field_type, list) and "null" in field_type:
        return field.get("default") is None
    return False


def detect_field_changes(
    old_fields: list[dict],
    new_fields: list[dict],
    manifest_name: str,
) -> list[Change]:
    """Detect changes between old and new field definitions."""
    changes = []
    
    old_fields_dict = {f["name"]: f for f in old_fields}
    new_fields_dict = {f["name"]: f for f in new_fields}
    
    # Check for removed fields (BREAKING)
    for field_name in old_fields_dict:
        if field_name not in new_fields_dict:
            changes.append(Change(
                manifest=manifest_name,
                field=field_name,
                change_type=ChangeType.BREAKING,
                description=f"Field '{field_name}' was removed",
            ))
    
    # Check for new and modified fields
    for field_name, new_field in new_fields_dict.items():
        if field_name not in old_fields_dict:
            # New field — a nullable field is non-breaking
            if is_avro_nullable(new_field):
                changes.append(Change(
                    manifest=manifest_name,
                    field=field_name,
                    change_type=ChangeType.NON_BREAKING,
                    description=f"New optional/nullable field '{field_name}' added",
                ))
            else:
                changes.append(Change(
                    manifest=manifest_name,
                    field=field_name,
                    change_type=ChangeType.BREAKING,
                    description=f"New required field '{field_name}' added",
                ))
        else:
            # Existing field - check for changes
            old_field = old_fields_dict[field_name]
            
            # Type change
            if old_field.get("type") != new_field.get("type"):
                if is_compatible_type_change(old_field.get("type"), new_field.get("type")):
                    changes.append(Change(
                        manifest=manifest_name,
                        field=field_name,
                        change_type=ChangeType.NON_BREAKING,
                        description=f"Field '{field_name}' type promoted from '{old_field.get('type')}' to '{new_field.get('type')}' (compatible)",
                    ))
                else:
                    changes.append(Change(
                        manifest=manifest_name,
                        field=field_name,
                        change_type=ChangeType.BREAKING,
                        description=f"Field '{field_name}' type changed from '{old_field.get('type')}' to '{new_field.get('type')}'",
                    ))
            
            # Required change: false -> true (BREAKING)
            old_required = old_field.get("required", True)
            new_required = new_field.get("required", True)
            if not old_required and new_required:
                changes.append(Change(
                    manifest=manifest_name,
                    field=field_name,
                    change_type=ChangeType.BREAKING,
                    description=f"Field '{field_name}' changed from optional to required",
                ))
            elif old_required and not new_required:
                changes.append(Change(
                    manifest=manifest_name,
                    field=field_name,
                    change_type=ChangeType.NON_BREAKING,
                    description=f"Field '{field_name}' changed from required to optional",
                ))
            
            # Constraint changes
            old_constraints = old_field.get("constraints", {})
            new_constraints = new_field.get("constraints", {})
            
            # Enum values removed (BREAKING)
            old_enum = set(old_constraints.get("enum", []))
            new_enum = set(new_constraints.get("enum", []))
            if old_enum and new_enum:
                removed_values = old_enum - new_enum
                if removed_values:
                    changes.append(Change(
                        manifest=manifest_name,
                        field=field_name,
                        change_type=ChangeType.BREAKING,
                        description=f"Field '{field_name}' enum values removed: {removed_values}",
                    ))
                added_values = new_enum - old_enum
                if added_values:
                    changes.append(Change(
                        manifest=manifest_name,
                        field=field_name,
                        change_type=ChangeType.NON_BREAKING,
                        description=f"Field '{field_name}' enum values added: {added_values}",
                    ))
            
            # min_length increased (BREAKING — old values may become invalid)
            old_min_len = old_constraints.get("min_length")
            new_min_len = new_constraints.get("min_length")
            if old_min_len is not None and new_min_len is not None and new_min_len > old_min_len:
                changes.append(Change(
                    manifest=manifest_name,
                    field=field_name,
                    change_type=ChangeType.BREAKING,
                    description=f"Field '{field_name}' min_length increased from {old_min_len} to {new_min_len}",
                ))
            
            # max_length decreased (BREAKING — old values may become invalid)
            old_max_len = old_constraints.get("max_length")
            new_max_len = new_constraints.get("max_length")
            if old_max_len is not None and new_max_len is not None and new_max_len < old_max_len:
                changes.append(Change(
                    manifest=manifest_name,
                    field=field_name,
                    change_type=ChangeType.BREAKING,
                    description=f"Field '{field_name}' max_length decreased from {old_max_len} to {new_max_len}",
                ))
            
            # pattern changed (BREAKING — may reject previously valid values)
            old_pattern = old_constraints.get("pattern")
            new_pattern = new_constraints.get("pattern")
            if old_pattern and new_pattern and old_pattern != new_pattern:
                changes.append(Change(
                    manifest=manifest_name,
                    field=field_name,
                    change_type=ChangeType.BREAKING,
                    description=f"Field '{field_name}' pattern changed from '{old_pattern}' to '{new_pattern}'",
                ))
            
            # min/max for numeric fields (increasing min or decreasing max — BREAKING)
            old_min = old_constraints.get("min")
            new_min = new_constraints.get("min")
            if old_min is not None and new_min is not None and new_min > old_min:
                changes.append(Change(
                    manifest=manifest_name,
                    field=field_name,
                    change_type=ChangeType.BREAKING,
                    description=f"Field '{field_name}' min value increased from {old_min} to {new_min}",
                ))
            
            old_max = old_constraints.get("max")
            new_max = new_constraints.get("max")
            if old_max is not None and new_max is not None and new_max < old_max:
                changes.append(Change(
                    manifest=manifest_name,
                    field=field_name,
                    change_type=ChangeType.BREAKING,
                    description=f"Field '{field_name}' max value decreased from {old_max} to {new_max}",
                ))
    
    return changes


def detect_avro_metadata_changes(
    old_schema: dict,
    new_schema: dict,
    manifest_name: str,
) -> list[Change]:
    """Detect breaking changes in top-level Avro schema metadata.

    The following are classified as breaking changes:
    - Change of top-level ``namespace``
    - Change of top-level ``name``
    - Change of ``aliases``

    Args:
        old_schema: Parsed old Avro schema dict.
        new_schema: Parsed new Avro schema dict.
        manifest_name: Human-readable manifest identifier for reports.

    Returns:
        List of detected changes.
    """
    changes: list[Change] = []

    old_namespace = old_schema.get("namespace")
    new_namespace = new_schema.get("namespace")
    if old_namespace is not None and old_namespace != new_namespace:
        changes.append(Change(
            manifest=manifest_name,
            field=None,
            change_type=ChangeType.BREAKING,
            description=(
                f"Avro namespace changed from '{old_namespace}' to '{new_namespace}'"
            ),
        ))

    old_name = old_schema.get("name")
    new_name = new_schema.get("name")
    if old_name is not None and old_name != new_name:
        changes.append(Change(
            manifest=manifest_name,
            field=None,
            change_type=ChangeType.BREAKING,
            description=(
                f"Avro schema name changed from '{old_name}' to '{new_name}'"
            ),
        ))

    old_aliases = old_schema.get("aliases")
    new_aliases = new_schema.get("aliases")
    if old_aliases is not None and old_aliases != new_aliases:
        changes.append(Change(
            manifest=manifest_name,
            field=None,
            change_type=ChangeType.BREAKING,
            description=(
                f"Avro aliases changed from {old_aliases} to {new_aliases}"
            ),
        ))

    return changes


def detect_breaking_changes(old_manifest: dict, new_manifest: dict) -> list[Change]:
    """Detect all changes between old and new manifest."""
    changes = []

    manifest_name = new_manifest.get("metadata", {}).get("name", "unknown")

    old_fields = old_manifest.get("schema", {}).get("fields", [])
    new_fields = new_manifest.get("schema", {}).get("fields", [])
    schema_fields({"type": "record", "fields": old_fields}, "old manifest#schema")
    schema_fields({"type": "record", "fields": new_fields}, "new manifest#schema")

    changes.extend(detect_field_changes(old_fields, new_fields, manifest_name))

    # Check for description-only changes (PATCH)
    if not changes:
        if old_manifest != new_manifest:
            changes.append(Change(
                manifest=manifest_name,
                field=None,
                change_type=ChangeType.PATCH,
                description="Non-schema changes (description, metadata, etc.)",
            ))

    return changes


def contract_fields(contract: Contract) -> list[dict]:
    resource = contract.resources.get("schema")
    if resource:
        return load_avro_fields(resource.text, source=contract.source.label(resource.path))
    fields = contract.manifest.get("schema", {}).get("fields", [])
    return schema_fields({"type": "record", "fields": fields}, contract.source.label(contract.path))


def detect_changeset(comparison: ChangeSet) -> list[Change]:
    """Apply existing comparison rules to already matched immutable resources."""
    changes: list[Change] = []
    for entry in comparison.changed:
        name = entry.branch.product
        before_count = len(changes)
        if entry.new is None:
            changes.append(Change(manifest=name, field=None, change_type=ChangeType.BREAKING,
                                  description=f"Contract branch {entry.branch.major} was removed"))
        elif entry.old is None:
            contract_fields(entry.new)
            print(f"New manifest: {entry.new.path} ({entry.branch.label})")
            changes.append(Change(manifest=name, field=None, change_type=ChangeType.NON_BREAKING,
                                  description=f"Contract branch {entry.branch.major} was added"))
        else:
            changes.extend(detect_field_changes(contract_fields(entry.old), contract_fields(entry.new), name))
            old_schema = entry.old.resources.get("schema")
            new_schema = entry.new.resources.get("schema")
            if old_schema and new_schema:
                changes.extend(detect_avro_metadata_changes(
                    parse_json(old_schema.text, entry.old.source.label(old_schema.path)),
                    parse_json(new_schema.text, entry.new.source.label(new_schema.path)), name,
                ))
            if len(changes) == before_count:
                changes.append(Change(manifest=name, field=None, change_type=ChangeType.PATCH,
                                      description=f"Contract {entry.status}; changed resources: {', '.join(entry.resource_changes) or 'manifest/path'}"))
        for change in changes[before_count:]:
            change.major = entry.branch.major
            change.kind = entry.branch.kind
            change.branch_id = entry.branch.to_dict()
    return changes


def contract_document(contract: Contract) -> AvroDocument:
    schema = contract.manifest.get("schema", {})
    if schema.get("format", "avro") != "avro":
        raise UnsupportedInput(contract.source.label(contract.path), "avro_profile", "native compatibility currently supports Avro only")
    resource = contract.resources.get("schema")
    if resource:
        return loads(resource.text, contract.source.label(resource.path), supported=False)
    if schema.get("type") != "record" or not schema.get("name"):
        raise UnsupportedInput(contract.source.label(contract.path), "avro_profile", "manifest-style inline fields have no native Avro identity; use schema.file with a complete Avro record")
    return loads(json.dumps(schema), contract.source.label(contract.path), supported=False)


def comparison_result(old: AvroDocument | None, new: AvroDocument | None, name: str) -> dict:
    result: dict[str, Any]
    problems = [problem for doc in (old, new) if doc for problem in doc.profile_problems]
    if problems:
        result = {"status": "unsupported", "messages": problems,
                  "backward": {"writer": old.source if old else None, "reader": new.source if new else None, "status": "unsupported"},
                  "forward": {"writer": new.source if new else None, "reader": old.source if old else None, "status": "unsupported"}}
    elif old is not None and new is not None:
        result = compare(old, new)
    else:
        result = {"status": "not_applicable", "reason": "no paired release; lifecycle policy is not evaluated"}
    result["manifest"] = name
    metadata = []
    if old and new:
        before = {field["name"]: field for field in old.fields}
        after = {field["name"]: field for field in new.fields}
        for field in sorted(before.keys() & after.keys()):
            for attribute in ("default", "doc", "type"):
                if (attribute in before[field], before[field].get(attribute)) != (attribute in after[field], after[field].get(attribute)):
                    metadata.append({"field": field, "attribute": attribute,
                        "old_present": attribute in before[field], "old": before[field].get(attribute),
                        "new_present": attribute in after[field], "new": after[field].get(attribute)})
    result["metadata_changes"] = metadata
    return result


def main(argv=None):
    parser = argparse.ArgumentParser(description="Detect breaking changes in manifests")
    parser.add_argument("--base-ref", help="Base git ref (e.g., origin/main)")
    parser.add_argument("--head-ref", default="HEAD", help="Head git ref")
    parser.add_argument("--old", help="Path to old manifest file")
    parser.add_argument("--new", help="Path to new manifest file")
    parser.add_argument("--output", help="Output file for JSON report")
    
    add_source_arguments(parser, compare=True)
    args = parser.parse_args(argv)
    run_checked(lambda: _run(args, parser), args.output)


def _run(args, parser):
    
    all_changes = []
    comparison = None
    avro_results = []
    direct = args.old is not None or args.new is not None
    if direct and (not (args.old and args.new) or any((args.base_ref, args.head_ref, args.ref, args.base_path, args.registry_path))):
        raise InputError("--old/--new", "selection", "direct-file mode needs both files and cannot be mixed with Git refs or catalogue selectors")
    
    if direct:
        # Compare two specific files
        local = LocalSource(args.repo_path)
        old_path = local.path(args.old)
        new_path = local.path(args.new)
        
        # Determine file type by extension
        if old_path.suffix == ".avsc" and new_path.suffix == ".avsc":
            # Direct comparison of Avro schemas
            old_avsc_content = local.text(old_path)
            new_avsc_content = local.text(new_path)
            avro_results.append(comparison_result(loads(old_avsc_content, str(old_path), supported=False),
                loads(new_avsc_content, str(new_path), supported=False), new_path.stem))

            old_fields = load_avro_fields(old_avsc_content, source=str(old_path))
            new_fields = load_avro_fields(new_avsc_content, source=str(new_path))

            old_schema_dict = parse_json(old_avsc_content, old_path)
            new_schema_dict = parse_json(new_avsc_content, new_path)
            manifest_name = new_schema_dict.get("name", new_path.stem)

            changes = detect_field_changes(old_fields, new_fields, manifest_name)
            all_changes.extend(changes)

            # Detect namespace/name/aliases changes
            all_changes.extend(
                detect_avro_metadata_changes(old_schema_dict, new_schema_dict, manifest_name)
            )
        else:
            # Comparison of manifest.yaml files
            old_manifest = local.manifest(old_path)
            new_manifest = local.manifest(new_path)
            external_schemas = []
            documents = []
            for manifest, path in ((old_manifest, old_path), (new_manifest, new_path)):
                if manifest.get("schema", {}).get("format", "avro") != "avro":
                    raise UnsupportedInput(path, "avro_profile", "native compatibility currently supports Avro only")
                schema_file = manifest.get("schema", {}).get("file")
                if schema_file:
                    schema_path = local.resource(path, schema_file)
                    content = local.text(schema_path)
                    documents.append(loads(content, str(schema_path), supported=False))
                    external_schemas.append((
                        load_avro_fields(content, source=str(schema_path)),
                        parse_json(content, schema_path),
                    ))
            if len(external_schemas) == 1:
                raise UnsupportedInput(new_path, "compare", "comparison between inline and referenced schemas is not supported yet")
            if external_schemas:
                avro_results.append(comparison_result(documents[0], documents[1], new_manifest.get("metadata", {}).get("name", "unknown")))
                (old_fields, old_schema), (new_fields, new_schema) = external_schemas
                manifest_name = new_manifest.get("metadata", {}).get("name", "unknown")
                all_changes.extend(detect_field_changes(old_fields, new_fields, manifest_name))
                all_changes.extend(detect_avro_metadata_changes(old_schema, new_schema, manifest_name))
                if old_manifest != new_manifest:
                    all_changes.extend(detect_breaking_changes(old_manifest, new_manifest))
            else:
                native_inline = []
                for manifest, path in ((old_manifest, old_path), (new_manifest, new_path)):
                    schema = manifest.get("schema", {})
                    if schema.get("type") != "record" or not schema.get("name"):
                        raise UnsupportedInput(path, "avro_profile", "manifest-style inline fields are not native Avro; use schema.file")
                    native_inline.append(loads(json.dumps(schema), str(path), supported=False))
                avro_results.append(comparison_result(native_inline[0], native_inline[1], new_manifest.get("metadata", {}).get("name", "unknown")))
                all_changes.extend(detect_breaking_changes(old_manifest, new_manifest))

    elif args.base_ref or args.head_ref or not (args.old or args.new):
        comparison = comparison_from_args(args)
        for entry in comparison.changed:
            old_doc = contract_document(entry.old) if entry.old else None
            new_doc = contract_document(entry.new) if entry.new else None
            result = comparison_result(old_doc, new_doc, entry.branch.product)
            result["branch_id"] = entry.branch.to_dict()
            avro_results.append(result)
        all_changes = detect_changeset(comparison)
    
    else:
        parser.print_help()
        sys.exit(1)
    
    # Output results
    for result in avro_results:
        if result.get("backward", {}).get("status") == "incompatible":
            identity = result.get("branch_id")
            all_changes.append(Change(manifest=result["manifest"], field=None, change_type=ChangeType.BREAKING,
                description="Native Avro backward incompatibility: new reader cannot read old writer",
                branch_id=identity, major=identity["major"] if identity else None, kind=identity["kind"] if identity else None))
        for change in result.get("metadata_changes", []):
            if change["attribute"] == "default":
                identity = result.get("branch_id")
                all_changes.append(Change(manifest=result["manifest"], field=change["field"], change_type=ChangeType.PATCH,
                    description="Avro default changed; business meaning is not evaluated by schema compatibility",
                    branch_id=identity, major=identity["major"] if identity else None, kind=identity["kind"] if identity else None))
    has_breaking = any(c.change_type == ChangeType.BREAKING for c in all_changes)
    unsupported = any(r["status"] == "unsupported" for r in avro_results)
    native_incompatible = any(r["status"] == "incompatible" for r in avro_results)
    
    report = {
        "status": "unsupported" if unsupported else "failed" if has_breaking or native_incompatible else "passed",
        "native_incompatible": native_incompatible,
        "avro_compatibility": avro_results,
        "change_classification": "DPM classification; native pairs are reported separately; no release authorization",
        "has_breaking_changes": has_breaking,
        "total_changes": len(all_changes),
        "changes": [c.model_dump() for c in all_changes],
    }
    
    if comparison is not None:
        report["comparison"] = comparison.binding
        report["contracts"] = [entry.to_dict() for entry in comparison.changed]
        report["affected_conformers"] = comparison.affected_conformers()

    if args.output:
        with open(args.output, "w", encoding="utf-8") as f:
            json.dump(report, f, indent=2)
        print(f"Report written to {args.output}")
    
    # Print summary
    print(f"\n{'=' * 50}")
    print("CHANGE DETECTION REPORT")
    print(f"{'=' * 50}")
    
    breaking_changes = [c for c in all_changes if c.change_type == ChangeType.BREAKING]
    non_breaking_changes = [c for c in all_changes if c.change_type == ChangeType.NON_BREAKING]
    patch_changes = [c for c in all_changes if c.change_type == ChangeType.PATCH]
    
    if breaking_changes:
        print(f"\n🔴 BREAKING CHANGES ({len(breaking_changes)}):")
        for change in breaking_changes:
            print(f"   - {change.description}")
    
    if non_breaking_changes:
        print(f"\n🟡 Non-breaking changes ({len(non_breaking_changes)}):")
        for change in non_breaking_changes:
            print(f"   - {change.description}")
    
    if patch_changes:
        print(f"\n🟢 Patch changes ({len(patch_changes)}):")
        for change in patch_changes:
            print(f"   - {change.description}")
    
    if not all_changes:
        print("\n✅ No changes detected")
    
    # Exit with error if breaking changes found
    if unsupported:
        print("Unsupported Avro profile; compatibility was not established", file=sys.stderr)
        sys.exit(1)
    if has_breaking:
        print("\n⚠️  Breaking changes require MAJOR version bump!")
        sys.exit(1)
    if native_incompatible:
        print("Native Avro reader/writer pair failed; version and risk policy are evaluated separately", file=sys.stderr)
        sys.exit(1)
    
    sys.exit(0)


if __name__ == "__main__":
    main()
