"""Schema formats a contract may use; every check works on one Avro document."""

from __future__ import annotations

from typing import Any

from dpm import avro, odcs
from dpm.lib.inputs import UnsupportedInput

FORMATS = ("avro", "odcs")


def schema_format(declaration: dict[str, Any], source: str) -> str:
    chosen = declaration.get("format", "avro")
    if chosen not in FORMATS:
        raise UnsupportedInput(source, "schema_format", f"schema.format {chosen!r} is not one of {list(FORMATS)}")
    return chosen


def load(text: str, declaration: dict[str, Any], source: str, *, supported: bool = True) -> avro.AvroDocument:
    if schema_format(declaration, source) == "odcs":
        return odcs.loads(text, declaration.get("object"), source)
    return avro.loads(text, source, supported=supported)
