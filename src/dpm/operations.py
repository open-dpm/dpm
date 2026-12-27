"""Files used while operating a product: runbook, physical layout and skills."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from dpm import avro, iceberg, skills
from dpm.lib.inputs import InputError
from dpm.manifest_loader import ManifestLoader
from dpm.validators.validate_governance import GovernanceValidator

Problem = tuple[str, str, str]  # severity, code, message

HEADING = re.compile(r"^(#{1,6})\s+(.+?)\s*#*\s*$")
# What someone on call needs. Any heading containing one of the words counts.
SECTIONS = {
    "where the data is produced and stored": ("where it runs", "infrastructure", "architecture", "где работает", "инфраструктура", "архитектура"),
    "incidents": ("incident", "troubleshooting", "инцидент", "сбои", "неисправност"),
    "recovery": ("recovery", "rollback", "restore", "восстановлен", "откат"),
}
ORDERED = {"int", "long", "decimal", "string", "binary", "date", "time", "timestamptz", "uuid", "fixed"}
TRANSFORMS = {
    "identity": ORDERED | {"boolean", "float", "double"},
    "bucket": ORDERED,
    "truncate": {"int", "long", "decimal", "string", "binary"},
    "year": {"date", "timestamptz"}, "month": {"date", "timestamptz"}, "day": {"date", "timestamptz"},
    "hour": {"timestamptz"},
}


def sections(text: str) -> list[tuple[str, str]]:
    """Headings with their own text and everything nested below them."""
    lines, fenced, found = text.splitlines(), False, []
    for index, line in enumerate(lines):
        if line.lstrip().startswith(("```", "~~~")):
            fenced = not fenced
        match = None if fenced else HEADING.match(line)
        if match:
            found.append((index, len(match[1]), match[2]))
    result = []
    for position, (start, level, title) in enumerate(found):
        end = next((index for index, other, _ in found[position + 1:] if other <= level), len(lines))
        content = [line for line in lines[start + 1:end] if line.strip() and not HEADING.match(line)]
        result.append((title, "\n".join(content)))
    return result


def runbook(text: str, *, critical: bool) -> list[Problem]:
    """A critical product needs a usable runbook; others get advice."""
    severity = "error" if critical else "warning"
    present = [(title.casefold(), content) for title, content in sections(text)]
    problems: list[Problem] = []
    for topic, words in SECTIONS.items():
        matching = [content for title, content in present if any(word in title for word in words)]
        if not matching:
            problems.append((severity, "runbook_section", f"the runbook has no section about {topic} (for example {words[0]!r})"))
        elif not any(matching):
            problems.append((severity, "runbook_section", f"the runbook section about {topic} is empty"))
    if "TODO" in text:
        problems.append((severity, "runbook_unfinished", "the runbook still contains TODO"))
    return problems


def _list(raw: Any, *keys: str) -> list[dict[str, Any]]:
    for key in keys:
        raw = raw.get(key) if isinstance(raw, dict) else None
    return [item for item in raw if isinstance(item, dict)] if isinstance(raw, list) else []


def physical_layout(raw: dict[str, Any], fields: list[dict[str, Any]], source: str) -> list[Problem]:
    """Every column the layout names must exist and allow the declared use."""
    problems: list[Problem] = []
    columns = {name: field for name, field in avro.flatten(fields).items() if "[]" not in name and "{}" not in name}

    def column(name: Any, where: str) -> str | None:
        """The Iceberg type of a named column, or None after reporting it."""
        if not isinstance(name, str) or name not in columns:
            problems.append(("error", "layout_column", f"{where} names column {name!r}, which is not in the schema"))
            return None
        if avro.kind(columns[name]["type"]) in ("record", "array", "map"):
            problems.append(("error", "layout_column", f"{where} needs a simple column; {name!r} is nested"))
            return None
        return iceberg.leaf_type(columns[name]["type"]).split("(")[0]

    if raw.get("iceberg") is not None:
        if iceberg.table(raw, source) is None:
            problems.append(("error", "layout_table", "iceberg names no table"))
        problems += [("error", "column_not_representable", problem) for problem in iceberg.representation(fields)]
    for item in _list(raw, "partitioning", "spec"):
        actual = column(item.get("source_column"), "partitioning")
        transform = str(item.get("transform", ""))
        match = re.fullmatch(r"(bucket|truncate)\[([1-9]\d*)\]|(identity|year|month|day|hour)", transform)
        if not match:
            problems.append(("error", "layout_transform", f"unknown partition transform {transform!r}; use identity, "
                             "year, month, day, hour, bucket[N] or truncate[W]"))
        elif actual and actual not in TRANSFORMS[match[1] or match[3]]:
            problems.append(("error", "layout_transform",
                             f"partition transform {transform} cannot be applied to {item['source_column']!r} ({actual})"))
    for item in _list(raw, "sort_order", "fields"):
        column(item.get("column"), "sort_order")
        if item.get("direction", "asc") not in ("asc", "desc"):
            problems.append(("error", "layout_sort", f"sort direction must be asc or desc, got {item['direction']!r}"))
    for section in ("column_compression", "bloom_filters"):
        for item in _list(raw, "parquet", section):
            column(item.get("column"), f"parquet.{section}")
    order = ((raw.get("compaction") or {}).get("z_order") or {}) if isinstance(raw.get("compaction"), dict) else {}
    for name in (order.get("columns") or []) if isinstance(order, dict) else []:
        column(name, "compaction.z_order")
    return problems


def inspect(path: Path, loader: ManifestLoader) -> list[Problem]:
    manifest, source = loader.load_manifest(path), loader.source
    problems: list[Problem] = []
    reference = manifest.get("runbook", {}).get("file")
    if reference is not None:
        tags = manifest.get("metadata", {}).get("tags", [])
        critical = any(tag in GovernanceValidator.CRITICAL_TAGS for tag in tags)
        problems += runbook(source.text(loader.resource(path, reference)), critical=critical)
    reference = manifest.get("physical_layout", {}).get("file")
    if reference is not None and reference.endswith((".yml", ".yaml")):
        resource = loader.resource(path, reference)
        problems += physical_layout(source.yaml(resource), loader.load_manifest_avro(manifest, path).fields, source.label(resource))
    declared = skills.paths(source, path, manifest)
    names = set(avro.flatten(loader.load_manifest_avro(manifest, path).fields)) if declared else set()
    for item in declared:
        folder = item.parent.name
        try:
            errors, warnings = skills.problems(source, skills.read(source, item), source.path(path).parent, names)
        except InputError as error:
            errors, warnings = [error.cause], []
        problems += [("error", "invalid_skill", f"skill {folder}: {text}") for text in errors]
        problems += [("warning", "skill_advice", f"skill {folder}: {text}") for text in warnings]
    return problems
