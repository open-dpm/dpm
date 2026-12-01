"""Versioned demo requirements supplied by DPM, outside author manifests."""

from __future__ import annotations

import hashlib
import json
from typing import Any

from dpm.comparison import ENTITY_REF_RE
from dpm.lib.inputs import InputError

RULES: dict[str, Any] = {
    "id": "dpm-demo-release-v1",
    "products": {
        "orders/orders": {
            "entity": "order@1",
            "amount": "total_amount",
            "currency": "currency",
            "unit": "currency",
            "scale": "1",
        }
    },
    "provider_removal": "forbidden",
    "released_content": "immutable",
    "compatibility": "both_directions_within_major",
}


def identity(manifest: dict) -> str:
    metadata = manifest.get("metadata", {})
    return f"{metadata.get('namespace', '')}/{metadata.get('name', '')}"


def evidence() -> dict[str, str]:
    return {
        "id": str(RULES["id"]),
        "digest": hashlib.sha256(json.dumps(RULES, sort_keys=True).encode()).hexdigest(),
        "trust": "installed DPM policy; CI protection is a separate deployment requirement",
    }


def requirement(product: str) -> dict[str, str] | None:
    products: dict[str, Any] = RULES["products"]
    return products.get(product)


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
