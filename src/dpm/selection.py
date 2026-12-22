"""Repository, snapshot and layout options shared by the commands."""

from __future__ import annotations

import argparse
from dataclasses import replace
from pathlib import Path
from typing import Any

from dpm import settings
from dpm.settings import Settings
from dpm.sources import GitSource, LocalSource, Source


def add_arguments(parser: argparse.ArgumentParser, *, snapshot: bool = True) -> None:
    parser.add_argument("--repo-path", default=".", help="Contracts repository (default: current directory)")
    parser.add_argument("--contracts", help="Contracts directory (default: from dpm.yaml)")
    parser.add_argument("--models", help="Canonical models directory (default: from dpm.yaml)")
    if snapshot:
        parser.add_argument("--ref", help="Read one Git commit instead of local files")


def open_source(args: argparse.Namespace) -> Source:
    return GitSource(args.repo_path, args.ref) if args.ref else LocalSource(args.repo_path)


def override(declared: Settings, args: argparse.Namespace) -> Settings:
    chosen = {name: getattr(args, name, None) for name in ("contracts", "models", "consumers")}
    return replace(declared, **{name: value for name, value in chosen.items() if value is not None})


def layout(source: Source, args: argparse.Namespace) -> Settings:
    return override(settings.load(source), args)


def roots(source: Source, selected: Settings) -> tuple[Path, ...]:
    """The models directory is optional until a contract refers to a model."""
    models = () if source.kind(selected.models) == "missing" else (Path(selected.models),)
    return (Path(selected.contracts), *models)


def snapshot_binding(source: Source, selected: Settings) -> dict[str, Any] | None:
    if not isinstance(source, GitSource):
        return None
    return {"commit": source.commit, "contracts": source.path(selected.contracts).as_posix(),
            "models": source.path(selected.models).as_posix()}
