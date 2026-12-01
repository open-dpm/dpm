"""Shared argparse/input selection for existing commands."""

from __future__ import annotations

import argparse
from pathlib import Path
from typing import Any

from dpm.comparison import ChangeSet
from dpm.lib.inputs import InputError
from dpm.manifest_loader import ManifestLoader
from dpm.sources import GitSource, LocalSource


def add_source_arguments(parser: argparse.ArgumentParser, *, compare: bool = False) -> None:
    options = parser._option_string_actions
    if "--repo-path" not in options:
        parser.add_argument("--repo-path", default=".", help="Git repository / local working directory")
    if "--base-path" not in options:
        parser.add_argument("--base-path", default=None if compare else ".", help="Explicit contract catalogue root")
    if "--ref" not in options:
        parser.add_argument("--ref", help="Validate/render one immutable commit instead of local files")
    if "--registry-path" not in options:
        parser.add_argument("--registry-path", help="Canonical catalogue root in the same repository")
    parser.set_defaults(base_path=None)
    if compare:
        if "--base-ref" not in options:
            parser.add_argument("--base-ref", help="Base Git commit/ref")
        if "--head-ref" not in options:
            parser.add_argument("--head-ref", help="Head Git commit/ref")
        if "--registry-path" not in options:
            parser.add_argument("--registry-path", help="Canonical catalogue root in the same repository")
        parser.set_defaults(base_ref=None, head_ref=None, base_path=None)


def loader_from_args(args: argparse.Namespace) -> ManifestLoader:
    source = GitSource(args.repo_path, args.ref) if args.ref else LocalSource(args.repo_path)
    selected = getattr(args, "path", None) or getattr(args, "manifest", None)
    root = Path(args.base_path or ".")
    roots = [source.path(selected).parent if selected and args.base_path is None and not args.ref else root]
    if getattr(args, "registry_path", None) is not None:
        roots.append(Path(args.registry_path))
    return ManifestLoader(Path(args.base_path or "."), source, tuple(roots))


def add_release_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--published-repo", help="Explicit repository of published DPM release tags (local trust selection)")
    parser.add_argument("--release-catalog", help="Removed archive catalog option; reports a migration error")
    parser.add_argument("--consumer-registry", help="Exact consumer pins in both selected Git commits")


def reject_removed_release_catalog(args: argparse.Namespace) -> None:
    path = getattr(args, "release_catalog", None)
    if path is not None:
        raise InputError(path, "release_catalog_removed",
                         "archive catalogs no longer authorize releases; use --published-repo")


def snapshot_binding(loader: ManifestLoader) -> dict[str, Any] | None:
    if isinstance(loader.source, GitSource):
        return {"commit": loader.source.commit, "base_path": loader.source.path(loader.base_path).as_posix(),
                "catalogue_roots": [loader.source.path(root).as_posix() for root in (loader.allowed_roots or (loader.base_path,))]}
    return None


def comparison_from_args(args: argparse.Namespace, report: dict[str, Any] | None = None) -> ChangeSet:
    if args.ref:
        raise InputError("--ref", "selection", "use base/head refs for a two-commit comparison")
    binding = report.get("comparison") if report is not None else None
    if report is not None and binding is None:
        raise InputError("breaking changes report", "snapshot_binding", "unbound report: select explicit local mode or regenerate a Git comparison")
    if binding is not None:
        if not isinstance(binding, dict) or any(
            not isinstance(binding.get(key), str) for key in ["base_commit", "head_commit", "base_path"]
        ) or (binding.get("registry_path") is not None and not isinstance(binding["registry_path"], str)):
            raise InputError("breaking changes report", "snapshot_binding", "malformed comparison binding")
    binding = binding or {}
    return ChangeSet(
        args.repo_path,
        args.base_ref or binding.get("base_commit", "origin/main"),
        args.head_ref or binding.get("head_commit", "HEAD"),
        args.base_path if args.base_path is not None else binding.get("base_path", "."),
        args.registry_path if args.registry_path is not None else binding.get("registry_path"),
    )
