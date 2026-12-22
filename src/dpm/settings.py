"""Repository layout declared once in ``dpm.yaml`` instead of repeated options."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from dpm.lib.inputs import InputError, UnsupportedInput
from dpm.release_history import _relative
from dpm.sources import Source

SETTINGS_PATH = Path("dpm.yaml")


@dataclass(frozen=True)
class Settings:
    contracts: str = "contracts"
    models: str = "models"
    consumers: str = "consumers.yml"


def load(source: Source) -> Settings:
    """Defaults apply when the file is absent; unknown keys are never ignored."""
    if source.kind(SETTINGS_PATH) == "missing":
        return Settings()
    label = source.label(SETTINGS_PATH)
    raw = source.yaml(SETTINGS_PATH)
    if raw.pop("version", None) != "1.0":
        raise UnsupportedInput(label, "settings_format", "settings version must be '1.0'")
    unknown = raw.keys() - {"contracts", "models", "consumers"}
    if unknown:
        raise InputError(label, "settings_shape", f"unknown settings: {sorted(map(str, unknown))}")
    for name, value in raw.items():
        if not _relative(value):
            raise InputError(label, "settings_shape", f"{name} must be a repository-relative path")
    return Settings(**raw)
