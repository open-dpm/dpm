"""``dpm context``: everything an agent needs to use one contract, in one file.

The text is assembled only from the contract. It needs no network and no model.
"""

from __future__ import annotations

import argparse
import json
import re
from decimal import Decimal
from pathlib import Path
from typing import Any

from dpm import avro, export, iceberg, selection, semantics, skills
from dpm.comparison import Contract
from dpm.dependencies import contract_digest
from dpm.lib.inputs import InputError, parse_yaml
from dpm.sources import GitSource


def _type(native: Any) -> str:
    declared, logical, kind = avro.value_type(native), avro.logical_type(native), avro.kind(native)
    if logical == "decimal":
        return f"decimal({declared['precision']},{declared.get('scale', 0)})"
    if logical:
        return f"{logical}, UTC" if logical in avro.TIMESTAMPS else logical
    if kind == "enum":
        return f"one of {', '.join(declared['symbols'])}"
    if kind == "array":
        return f"list of {_type(declared['items'])}"
    if kind == "map":
        return f"map of {_type(declared['values'])}"
    return str(kind)


def _unit(name: str, unit: dict[str, str]) -> str:
    base = semantics.BASE_UNITS[unit["unit"]]
    text = f"in {base}s" if unit["unit"] != "ratio" else "as a fraction of the whole (1 = 100%)"
    if Decimal(unit["scale"]) != 1:
        text = f"multiply by {unit['scale']} to get " + (f"{base}s" if unit["unit"] != "ratio" else "a fraction (1 = 100%)")
    if unit["unit"] == "currency":
        text += f"; the currency is in `{unit['currency_field']}`"
    return text


def _texts(value: Any) -> list[str]:
    items = value if isinstance(value, list) else [value] if value else []
    return [" ".join(str(item).split()) for item in items]


def build(contract: Contract) -> dict[str, Any]:
    source, manifest, metadata = contract.source, contract.manifest, contract.manifest["metadata"]
    native = export.native_schema(contract)
    meaning, raw = export.meaning(contract, native)
    units = meaning.measurements if meaning else {}
    fields = [{"name": path, "type": _type(field["type"]), "nullable": avro.is_nullable(field["type"]),
               **({"description": " ".join(field["doc"].split())} if field.get("doc") else {}),
               **({"measurement": units[path], "how_to_read": _unit(path, units[path])} if path in units else {}),
               **({"personal_data": True} if field.get("pii") is True else {})}
              for path, field in avro.flatten(native.fields).items()]
    interpretation, hints = raw.get("interpretation") or {}, raw.get("ai_hints") or {}
    rules = []
    if meaning and meaning.grain:
        rules.append(f"Grain: {meaning.grain}.")
    if meaning and meaning.time_basis and meaning.time_basis != "none":
        rules.append(f"Select periods by `{meaning.time_basis}`.")
    for name, unit in units.items():
        rules.append(f"`{name}`: {_unit(name, unit)}.")
        if unit["unit"] == "currency":
            rules.append(f"Never add `{name}` across different values of `{unit['currency_field']}`.")
    nullable = [field["name"] for field in fields if field["nullable"]]
    if nullable:
        rules.append(f"May be empty: {', '.join(f'`{name}`' for name in nullable)}. State how many rows were left out.")
    private = [field["name"] for field in fields if field.get("personal_data")]
    if private:
        rules.append(f"Personal data: {', '.join(f'`{name}`' for name in private)}. Do not show or copy values without permission.")
    elif metadata.get("pii"):
        rules.append("The product contains personal data. Do not show or copy values without permission.")
    rules += _texts(hints.get("safe_aggregation_notes"))
    rules.append("If a question needs a field or a meaning that is not described here, say so and refer to the owner.")
    result: dict[str, Any] = {
        "product": contract.branch.product, "version": contract.version.text, "kind": contract.branch.kind,
        "status": manifest.get("status", "active"),
        "source": {"commit": source.commit} if isinstance(source, GitSource) else {"commit": None},
        "bundle_digest": contract_digest(contract)[0],
        "title": metadata.get("display_name") or metadata["name"],
        "description": " ".join(str(metadata.get("description") or "").split()),
        "owner": {key: metadata["owner"][key] for key in ("team", "email", "mattermost", "on_call")
                  if (metadata.get("owner") or {}).get(key)},
        "rules": rules, "fields": fields,
        "limitations": _texts(interpretation.get("known_limitations")),
        "terms": [{"term": item["name"], "definition": " ".join(str(item.get("definition", "")).split())}
                  for item in raw.get("business_terms") or [] if isinstance(item, dict) and item.get("name")],
        "questions": _texts(raw.get("typical_questions")),
        "service_level": export.promises(contract, metadata["name"]),
        "conforms_to": metadata.get("conforms_to") or [],
    }
    layout = contract.resources.get("physical_layout")
    if layout is not None and layout.path.suffix in (".yml", ".yaml"):
        table = iceberg.table(parse_yaml(layout.text, source.label(layout.path)), source.label(layout.path))
        if table:
            result["iceberg_table"] = table.name
    root = contract.path.parent
    result["skills"] = [{"name": skill.name, "description": skill.description, "file": skill.path.relative_to(root).as_posix()}
                        for skill in (skills.read(source, path) for path in skills.paths(source, contract.path, manifest))]
    if "runbook" in contract.resources:
        result["runbook"] = contract.resources["runbook"].text.strip()
    return result


def _nested(text: str) -> str:
    """Runbook headings go below the section that contains them."""
    lines, fenced = [], False
    for line in text.splitlines():
        if line.lstrip().startswith(("```", "~~~")):
            fenced = not fenced
        lines.append(re.sub(r"^(#{1,4})(?=\s)", r"##\1", line) if not fenced else line)
    return "\n".join(lines)


def _cell(text: str) -> str:
    return text.replace("|", "\\|")


def markdown(context: dict[str, Any]) -> str:
    commit = context["source"]["commit"]
    origin = f"commit `{commit}`" if commit else "local files, not a published version"
    lines = [f"# {context['title']} (`{context['product']}` {context['version']})", "", context["description"], "",
             f"- Status: {context['status']}", f"- Source: {origin}"]
    owner = context["owner"]
    if owner:
        lines.append("- Owner: " + ", ".join(str(value) for value in owner.values()))
    if context.get("iceberg_table"):
        lines.append(f"- Iceberg table: `{context['iceberg_table']}`")
    for entry in context["conforms_to"]:
        renamed = ", ".join(f"`{name}` is `{field}` here" for name, field in (entry.get("rename") or {}).items())
        lines.append(f"- Follows the shared model `{entry['entity']}`" + (f": {renamed}" if renamed else ""))
    lines += ["", "## Rules", "", *(f"- {rule}" for rule in context["rules"]), "", "## Fields", "",
              "| Field | Type | Empty values | Meaning |", "| --- | --- | --- | --- |"]
    for field in context["fields"]:
        meaning = "; ".join(filter(None, [field.get("description", "").rstrip("."), field.get("how_to_read"),
                                          "personal data" if field.get("personal_data") else None]))
        lines.append(f"| `{field['name']}` | {_cell(field['type'])} | {'yes' if field['nullable'] else 'no'} | {_cell(meaning)} |")
    if context["limitations"]:
        lines += ["", "## Known limitations", "", *(f"- {item}" for item in context["limitations"])]
    if context["terms"]:
        lines += ["", "## Terms", "", *(f"- **{item['term']}**: {item['definition']}" for item in context["terms"])]
    if context["questions"]:
        lines += ["", "## Typical questions", "", *(f"- {item}" for item in context["questions"])]
    if context["service_level"]:
        lines += ["", "## Service level", "", "These are promises, not the current state.", ""]
        for item in context["service_level"]:
            unit = item["unit"] if item["unit"] == "%" else f" {item['unit']}"
            lines.append(f"- {item['property']}: {item['value']}{unit}")
    if context["skills"]:
        lines += ["", "## Skills", "", "Read the file before doing the task it describes.", ""]
        lines += [f"- `{item['file']}`: {item['description']}" for item in context["skills"]]
    if context.get("runbook"):
        lines += ["", "## Runbook", "", _nested(context["runbook"])]
    return "\n".join(lines) + "\n"


def add_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("contract", help="Contract directory or manifest")
    parser.add_argument("--repo-path", default=".", help="Contracts repository (default: current directory)")
    parser.add_argument("--ref", help="Read one Git commit instead of local files")
    parser.add_argument("--format", choices=["markdown", "json"], default="markdown")
    parser.add_argument("--output", help="Output file (default: standard output)")


def run(args: argparse.Namespace) -> None:
    context = build(export.select(selection.open_source(args), args.contract))
    text = markdown(context) if args.format == "markdown" else json.dumps(context, indent=2, ensure_ascii=False) + "\n"
    if not args.output:
        print(text, end="")
        return
    try:
        Path(args.output).write_text(text, encoding="utf-8")
    except OSError as error:
        raise InputError(args.output, "write_output", str(error)) from error
    print(f"Wrote the context of {context['product']} {context['version']}: {args.output}")
