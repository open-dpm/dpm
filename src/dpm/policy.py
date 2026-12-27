"""Company release requirements read from ``dpm-policy.yaml`` in the repository root.

The path is fixed on purpose: a job option could otherwise redirect the check to
a weaker file. A change must satisfy the policy of both compared commits, so a
merge request cannot relax the rules that apply to itself, and a new rule that
existing contracts violate is reported before it reaches the main branch.
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from dpm.comparison import ENTITY_REF_RE
from dpm.lib.inputs import InputError, UnsupportedInput
from dpm.semantics import measurements
from dpm.sources import Source

POLICY_PATH = Path("dpm-policy.yaml")
_PRODUCT = re.compile(r"[a-z][a-z0-9_]*/[a-z][a-z0-9_]*")


@dataclass(frozen=True)
class Requirement:
    """A canonical entity a product must keep, with optional measurement meaning.

    Measurement and currency names are canonical attributes; each contract maps
    them to its own fields through ``conforms_to[].rename``.
    """

    entity: str
    measurements: dict[str, dict[str, str]]


@dataclass(frozen=True)
class ReleasePolicy:
    id: str | None
    digest: str | None
    products: dict[str, Requirement]

    def evidence(self) -> dict[str, Any]:
        return {"state": "declared" if self.digest else "absent", "id": self.id, "digest": self.digest}


def _shape(source: str, message: str) -> InputError:
    return InputError(source, "policy_shape", message)


def load(source: Source) -> ReleasePolicy:
    """A missing file means no company requirements; a malformed one is refused."""
    if source.kind(POLICY_PATH) == "missing":
        return ReleasePolicy(None, None, {})
    label = source.label(POLICY_PATH)
    raw = source.yaml(POLICY_PATH)
    if raw.get("version") != "1.0":
        raise UnsupportedInput(label, "policy_format", "policy version must be '1.0'")
    if set(raw) != {"version", "id", "products"}:
        raise _shape(label, "policy needs exactly version, id and products")
    if not isinstance(raw["id"], str) or not raw["id"].strip():
        raise _shape(label, "policy id must be a nonempty string")
    if not isinstance(raw["products"], dict):
        raise _shape(label, "products must be a mapping of namespace/name")
    products = {}
    for product, rule in raw["products"].items():
        if not isinstance(product, str) or not _PRODUCT.fullmatch(product):
            raise _shape(label, f"invalid product name {product!r}, expected namespace/name")
        if not isinstance(rule, dict) or not {"entity"} <= set(rule) <= {"entity", "measurements"}:
            raise _shape(label, f"{product} needs entity and optional measurements")
        if not isinstance(rule["entity"], str) or not ENTITY_REF_RE.fullmatch(rule["entity"]):
            raise _shape(label, f"{product} entity must be an exact entity@major")
        declared, _ = measurements(rule.get("measurements", {}), None, f"{label}#{product}")
        products[product] = Requirement(rule["entity"], declared)
    return ReleasePolicy(raw["id"], hashlib.sha256(source.read_bytes(POLICY_PATH)).hexdigest(), products)
