#!/usr/bin/env python3
"""
Unified module for loading and discovering data manifests.

Provides shared helpers for CI scripts:
- find_all_manifests() — discover manifest.yaml under an explicit root
- load_manifest() — load and parse YAML with caching
- load_avro_schema() — load an .avsc file

Removes the duplicated find_all_manifests in manifest and governance validators.
"""

import copy
from pathlib import Path
from typing import Any

from dpm.avro import AvroDocument, loads
from dpm.lib.inputs import InputError, parse_json_value
from dpm.schema import load, schema_format
from dpm.sources import LocalSource, Source

REMOVED_QUALITY_RULES_MESSAGE = (
    "quality_rules_removed: quality_rules is no longer supported. Migration: remove the quality_rules "
    "section from the manifest and delete its rules file."
)

__all__ = [
    "ManifestLoader",
    "find_all_manifests",
    "load_manifest",
    "load_avro_schema",
]


class ManifestLoader:
    """Manifest loader with caching.

    To cache across calls, create an instance explicitly.
    The module-level functions (find_all_manifests, load_manifest,
    load_avro_schema) create a fresh instance on each call and do not cache.

    Args:
        base_path: Explicit catalogue directory; no implicit examples/ fallback.
    """

    def __init__(self, base_path: Path = Path("."), source: Source | None = None,
                 allowed_roots: tuple[Path, ...] | None = None) -> None:
        self.base_path = base_path
        self.source = source or LocalSource()
        self.allowed_roots = allowed_roots
        self._cache: dict[tuple, dict[str, Any]] = {}
        self._avro_cache: dict[tuple, AvroDocument] = {}

    def find_all_manifests(self, domain: str | None = None) -> list[Path]:
        """Find all manifest.yaml files.

        Searches the selected catalogue roots directly, at any depth.

        Args:
            domain: Filter by domain (e.g. 'sales'). None means all domains.

        Returns:
            Sorted list of paths to manifest.yaml files.
        """
        if domain is not None:
            if not domain or domain in (".", "..") or any(char in domain for char in ("/", "\\", ":", "\0")):
                raise InputError(domain, "selection", "domain must be one directory name inside the catalogue")
            return self.source.find_manifests(self.base_path / domain)
        roots = self.allowed_roots or (self.base_path,)
        return sorted({path for root in roots for path in self.source.find_manifests(root)})

    def load_manifest(self, path: Path) -> dict[str, Any]:
        """Load and parse a YAML manifest with caching.

        Args:
            path: Path to manifest.yaml.

        Returns:
            Parsed manifest dictionary.

        Raises:
            InputError: Unreadable/invalid YAML or unusable manifest containers.
        """
        self._check_root(path)
        key = self.source.cache_key(path)
        if key in self._cache:
            return self._cache[key]

        data = self.source.manifest(path)

        self._cache[key] = data
        return data

    def load_avro_schema(self, avsc_path: Path) -> dict[str, Any]:
        """Load an Avro schema (.avsc file).

        Args:
            avsc_path: Path to the .avsc file.

        Returns:
            Parsed JSON dictionary of the Avro schema.

        Raises:
            InputError: Unreadable/invalid JSON or a non-object schema root.
        """
        self._check_root(avsc_path)
        data = parse_json_value(self.source.text(avsc_path), self.source.label(avsc_path))
        if not isinstance(data, dict):
            return copy.deepcopy(self.load_avro_document(avsc_path).raw)
        if "type" not in data or data.get("type") == "record" and "fields" not in data:
            # Structure validation reports these missing headers as semantic
            # findings. Consumers needing fields call load_avro_document.
            return data
        return copy.deepcopy(self.load_avro_document(avsc_path).raw)

    def load_manifest_avro(self, manifest: dict[str, Any], manifest_path: Path) -> AvroDocument:
        declaration = manifest.get("schema", {})
        chosen = schema_format(declaration, self.source.label(manifest_path))
        if not declaration.get("file"):
            raise InputError(self.source.label(manifest_path), "shape", "schema.file is required to read native Avro fields")
        path = self.resource(manifest_path, declaration["file"])
        if chosen == "avro":
            return self.load_avro_document(path)
        self._check_root(path)
        key = (*self.source.cache_key(path), declaration.get("object"))
        if key not in self._avro_cache:
            self._avro_cache[key] = load(self.source.text(path), declaration, self.source.label(path))
        return self._avro_cache[key]

    def load_schema(self, manifest: dict[str, Any], manifest_path: Path) -> dict[str, Any]:
        """The declared schema as Avro JSON; a missing Avro header stays a finding."""
        declaration = manifest["schema"]
        if schema_format(declaration, self.source.label(manifest_path)) == "avro":
            return self.load_avro_schema(self.resource(manifest_path, declaration.get("file", "")))
        return copy.deepcopy(self.load_manifest_avro(manifest, manifest_path).raw)

    def load_avro_document(self, path: Path) -> AvroDocument:
        self._check_root(path)
        key = self.source.cache_key(path)
        if key not in self._avro_cache:
            self._avro_cache[key] = loads(self.source.text(path), self.source.label(path), supported=False)
        return self._avro_cache[key].require_supported()

    def resource(self, manifest_path: Path, reference: str) -> Path:
        """Read a resource through the source and the contract directory boundary."""
        self._check_root(manifest_path)
        return self.source.resource(manifest_path, reference)

    def _check_root(self, path: Path) -> None:
        if self.allowed_roots is None:
            return
        path = self.source.path(path)
        for root in self.allowed_roots:
            root = self.source.path(root)
            if path.is_relative_to(root):
                current = self.source.require(root, "directory")
                for component in path.relative_to(root).parts[:-1]:
                    current = self.source.require(current / component, "directory")
                return
        raise InputError(self.source.label(path), "resolve_resource", "file is outside the selected catalogue roots")


# ═══════════════════════════════════════════════════════════════════════════
# Module-level functions (convenient API without instantiation)
# ═══════════════════════════════════════════════════════════════════════════


def find_all_manifests(
    base_path: Path = Path("."), domain: str | None = None
) -> list[Path]:
    """Find all manifest.yaml files under the explicitly selected root.

    Args:
        base_path: Project root directory.
        domain: Filter by domain (e.g. 'sales'). None means all domains.

    Returns:
        Sorted list of paths to manifest.yaml.
    """
    loader = ManifestLoader(base_path=base_path)
    return loader.find_all_manifests(domain=domain)


def load_manifest(path: Path) -> dict[str, Any]:
    """Load and parse a YAML manifest.

    No caching. For caching, use ManifestLoader directly.

    Args:
        path: Path to manifest.yaml.

    Returns:
        Parsed manifest dictionary.

    Raises:
        InputError: Unreadable/invalid YAML or unusable manifest containers.
    """
    loader = ManifestLoader()
    return loader.load_manifest(path)


def load_avro_schema(avsc_path: Path) -> dict[str, Any]:
    """Load an Avro schema (.avsc file).

    Args:
        avsc_path: Path to the .avsc file.

    Returns:
        Parsed JSON dictionary of the Avro schema.

    Raises:
        InputError: Unreadable/invalid JSON or a non-object schema root.
    """
    loader = ManifestLoader()
    return loader.load_avro_schema(avsc_path)
