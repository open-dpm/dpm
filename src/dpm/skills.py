"""Agent Skills that ship with a contract (https://agentskills.io/specification).

A skill is a directory. All its files belong to the release, so instructions for
an agent cannot change without a new contract version.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from dpm.lib.inputs import InputError, parse_yaml
from dpm.sources import Source

NAME = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*\Z")
FRONTMATTER = re.compile(r"---\r?\n(.*?)\r?\n---[ \t]*(?:\r?\n|\Z)", re.S)
FIELDS_KEY = "dpm-fields"
LINK = re.compile(r"\[[^\]\n]*\]\(<?([^)\s>#]+)[^)\n]*\)")
BUNDLED = re.compile(r"(?<![\w/.-])((?:scripts|references|assets)/[\w./-]*\w)")
CODE = re.compile(r"`([^`\n]+)`")


@dataclass(frozen=True)
class Skill:
    path: Path
    header: dict[str, Any]
    body: str

    @property
    def name(self) -> str:
        return str(self.header.get("name") or self.path.parent.name)

    @property
    def description(self) -> str:
        return " ".join(str(self.header.get("description") or "").split())

    @property
    def fields(self) -> list[str]:
        metadata = self.header.get("metadata")
        declared = metadata.get(FIELDS_KEY) if isinstance(metadata, dict) else None
        return declared.replace(",", " ").split() if isinstance(declared, str) else []


def paths(source: Source, manifest_path: Path, manifest: dict[str, Any]) -> list[Path]:
    """The declared SKILL.md files."""
    result = []
    for entry in manifest.get("skills", []):
        path = source.resource(manifest_path, entry["file"])
        if path.name != "SKILL.md" or path.parent == source.path(manifest_path).parent:
            raise InputError(source.label(path), "skills", "a skill is a separate directory with a SKILL.md file")
        if path in result:
            raise InputError(source.label(path), "skills", "the skill is declared twice")
        result.append(path)
    return result


def files(source: Source, path: Path) -> list[Path]:
    """Every file of the skill directory, except hidden and compiled ones."""
    root = path.parent
    return [item for item in source.files(root)
            if not any(part.startswith(".") or part == "__pycache__" for part in item.relative_to(root).parts)]


def read(source: Source, path: Path) -> Skill:
    text = source.text(path)
    match = FRONTMATTER.match(text)
    if match is None:
        raise InputError(source.label(path), "skills", "SKILL.md must start with YAML frontmatter between --- lines")
    return Skill(path, parse_yaml(match[1], source.label(path)), text[match.end():])


def problems(source: Source, skill: Skill, contract_root: Path, schema_fields: set[str]) -> tuple[list[str], list[str]]:
    """Errors and warnings: the format, the referenced files and the fields used."""
    errors, warnings = [], []
    name, description = skill.header.get("name"), skill.header.get("description")
    if not isinstance(name, str) or len(name) > 64 or not NAME.fullmatch(name):
        errors.append("name must be 1-64 lowercase letters, digits and single hyphens")
    elif name != skill.path.parent.name:
        errors.append(f"name {name!r} must match the directory {skill.path.parent.name!r}")
    if not isinstance(description, str) or not description.strip() or len(description) > 1024:
        errors.append("description must have 1-1024 characters and say when to use the skill")
    if not skill.body.strip():
        errors.append("SKILL.md has no instructions")

    references = {match for match in LINK.findall(skill.body) if ":" not in match}
    references |= set(BUNDLED.findall(skill.body))
    for reference in sorted(references):
        # Links are relative to the skill, but may point at files of the contract.
        folder = skill.path.parent.relative_to(contract_root).as_posix()
        try:
            source.resource(contract_root / "manifest.yaml", f"{folder}/{reference}")
        except InputError:
            errors.append(f"file {reference!r} does not exist inside the contract")

    declared = skill.fields
    for field in declared:
        if field not in schema_fields:
            errors.append(f"field {field!r} is not in the schema")
    mentioned = {word for code in CODE.findall(skill.body) for word in re.findall(r"[A-Za-z_][\w.]*", code)}
    missing = sorted(mentioned & schema_fields - set(declared))
    if missing:
        warnings.append(f"list the fields {', '.join(missing)} in metadata.{FIELDS_KEY}, so that their removal is noticed")
    elif not declared:
        warnings.append(f"metadata.{FIELDS_KEY} is empty: DPM cannot tell whether a schema change breaks this skill")
    if skill.header.get("allowed-tools"):
        warnings.append("allowed-tools pre-approves tools in the reader's agent; review it like code")
    return errors, warnings
