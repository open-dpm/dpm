"""``dpm init``: files that pass ``dpm check`` before the first edit."""

from __future__ import annotations

import argparse
import datetime
from collections.abc import Collection
from importlib import resources
from pathlib import Path

from dpm import settings
from dpm.comparison import NAME_RE
from dpm.lib.inputs import InputError
from dpm.settings import SETTINGS_PATH
from dpm.sources import LocalSource

CANONICAL_NAMESPACE = "canonical"
AGENT_SKILL = Path(".agents/skills/dpm-contracts")


def _write(kind: str, directory: Path, values: dict[str, str], skipped: Collection[str] = ()) -> list[Path]:
    """Create missing files only; an existing file is never replaced."""
    written = []
    directory.mkdir(parents=True, exist_ok=True)
    for template in sorted(resources.files("dpm").joinpath("templates", kind).iterdir(), key=lambda item: item.name):
        target = directory / template.name
        if template.name in skipped:
            continue
        text = template.read_text(encoding="utf-8")
        for name, value in values.items():
            text = text.replace("{" + name + "}", value)
        try:
            with target.open("x", encoding="utf-8") as stream:
                stream.write(text)
        except FileExistsError:
            continue
        written.append(target)
    return written


def init(repo: str | Path, *, product: str | None = None, model: str | None = None,
         team: str | None = None, email: str | None = None, agent_skill: bool = False) -> list[Path]:
    repo = Path(repo)
    requested = []
    if product is not None:
        namespace, _, name = product.partition("/")
        requested.append(("contract", namespace, name, product, "namespace/name"))
    if model is not None:
        requested.append(("model", CANONICAL_NAMESPACE, model, model, "name"))
    for _, namespace, name, given, shape in requested:
        if not NAME_RE.fullmatch(namespace) or not NAME_RE.fullmatch(name):
            raise InputError(given, "selection", f"expected {shape} in snake_case")
    if requested and not (team and email):
        raise InputError("owner", "selection", "a new contract needs --team and --email")
    if any(char in value for value in (team or "", email or "") for char in '"\\\n{}'):
        raise InputError("owner", "selection", "team and email cannot contain quotes, braces or line breaks")
    repo.mkdir(parents=True, exist_ok=True)
    declared = settings.load(LocalSource(repo))
    folders = {"contract": Path(declared.contracts), "model": Path(declared.models)}
    targets = []
    for kind, namespace, name, given, _ in requested:
        directory = repo / folders[kind] / ((namespace + "/" + name) if kind == "contract" else name) / "v1"
        if directory.exists():
            raise InputError(directory, "selection", f"{given} already exists; nothing was written")
        targets.append((kind, namespace, name, directory))
    # A repository can keep its registry elsewhere, as its own dpm.yaml says.
    skipped = {"consumers.yml"} if declared.consumers != "consumers.yml" else set()
    written = _write("layout", repo, {}, skipped)
    if agent_skill:
        written += _write("agent", repo / AGENT_SKILL, {})
    for kind, namespace, name, directory in targets:
        written += _write(kind, directory, {
            "namespace": namespace, "entity": name, "EntityName": name.title().replace("_", ""),
            "team": team or "", "email": email or "", "date": datetime.date.today().isoformat(),
        })
    return written


def add_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("product", nargs="?", help="New contract, for example sales/orders")
    parser.add_argument("--model", metavar="NAME", help="New canonical model, for example order")
    parser.add_argument("--team", help="Owner team of the new files")
    parser.add_argument("--email", help="Owner email of the new files")
    parser.add_argument("--agent-skill", action="store_true",
                        help=f"Add instructions for AI agents that edit contracts to {AGENT_SKILL}")
    parser.add_argument("--repo-path", default=".", help="Contracts repository (default: current directory)")


def run(args: argparse.Namespace) -> None:
    written = init(args.repo_path, product=args.product, model=args.model, team=args.team, email=args.email,
                   agent_skill=args.agent_skill)
    for path in written:
        print(f"created {path}")
    if not written:
        print(f"{SETTINGS_PATH} and the repository layout already exist; nothing to create")
    elif args.product or args.model:
        print("Replace the TODO texts, then run dpm check.")
