"""DPM CLI: data products as code."""

from __future__ import annotations

import argparse

from dpm import check, context, export, graph, init, publish, release_check
from dpm.lib.inputs import run_checked

COMMANDS = {
    "init": (init, "Create the repository layout, a contract or a canonical model"),
    "check": (check, "Check contracts: structure, ownership, meaning, model conformance"),
    "release-check": (release_check, "Decide whether a change can be released and who is affected"),
    "publish": (publish, "Record accepted versions as immutable release tags"),
    "export": (export, "Write a contract in another standard"),
    "context": (context, "Describe one contract for an AI agent or a new reader"),
    "graph": (graph, "Show which products follow which canonical models"),
}


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(prog="dpm", description="Data Product Manifest toolkit")
    commands = parser.add_subparsers(dest="command", required=True)
    for name, (module, text) in COMMANDS.items():
        module.add_arguments(commands.add_parser(name, help=text, description=text))
    args = parser.parse_args(argv)
    run_checked(lambda: COMMANDS[args.command][0].run(args), getattr(args, "output", None))


if __name__ == "__main__":
    main()
