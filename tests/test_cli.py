"""Tests for the dpm CLI dispatch."""

from __future__ import annotations

import shutil
import sys

import pytest
import yaml

from dpm import cli


@pytest.fixture(autouse=True)
def _preserve_argv():
    """cli.main() rewrites sys.argv; restore it after each test."""
    saved = sys.argv[:]
    yield
    sys.argv = saved


@pytest.mark.parametrize(
    "argv, target",
    [
        (["validate", "m.yaml"], "dpm.validators.validate_manifest.main"),
        (["validate", "--all"], "dpm.validators.validate_manifest.main"),
        (["governance", "m.yaml"], "dpm.validators.validate_governance.main"),
        (["breaking-changes"], "dpm.validators.detect_breaking_changes.main"),
        (
            ["suggest-version", "--breaking-changes-file", "b.json"],
            "dpm.validators.suggest_version.main",
        ),
        (
            ["validate-conformance", "m.yaml", "--registry-path", "canonical"],
            "dpm.validators.validate_conformance.main",
        ),
        (
            ["validate-conformance", "--all", "--registry-path", "canonical"],
            "dpm.validators.validate_conformance.main",
        ),
        (
            ["conformance-impact", "--entity", "customer", "--version", "1"],
            "dpm.validators.conformance_impact.main",
        ),
        (["graph"], "dpm.graph.main"),
    ],
)
def test_cli_dispatches_to_subcommand(argv, target, mocker):
    """Each subcommand calls the matching validator entry point exactly once."""
    entry = mocker.patch(target)
    cli.main(argv)
    entry.assert_called_once()


def test_cli_requires_a_subcommand():
    """Invoking dpm with no subcommand exits with an error."""
    with pytest.raises(SystemExit):
        cli.main([])


@pytest.mark.parametrize("command", ["validate", "governance"])
def test_cli_requires_path_or_all(command, mocker):
    """validate/governance need a path or --all."""
    mocker.patch("dpm.validators.validate_manifest.main")
    mocker.patch("dpm.validators.validate_governance.main")
    with pytest.raises(SystemExit):
        cli.main([command])


@pytest.mark.parametrize("command", ["validate", "governance"])
def test_cli_all_runs_end_to_end_on_examples(command, repo_root):
    """`--base-path` is forwarded and accepted by the validator (no argparse error).

    Runs the real validator over the bundled examples; a wrong flag name would
    surface as SystemExit(2) from argparse instead of a clean 0.
    """
    with pytest.raises(SystemExit) as exc:
        cli.main([command, "--all", "--base-path", str(repo_root / "examples")])
    assert exc.value.code == 0


def test_cli_validate_conformance_requires_path_or_all(mocker):
    """validate-conformance needs a path or --all even with a registry."""
    mocker.patch("dpm.validators.validate_conformance.main")
    with pytest.raises(SystemExit):
        cli.main(["validate-conformance", "--registry-path", "canonical"])


def test_cli_suggest_version_requires_report(mocker):
    """Historical test ID: Git suggestion can now recompute without a report."""
    entry = mocker.patch("dpm.validators.suggest_version.main")
    cli.main(["suggest-version", "--base-ref", "BASE", "--head-ref", "HEAD"])
    assert "--breaking-changes-file" not in entry.call_args.args[0]
    assert "BASE" in entry.call_args.args[0]


def test_cli_validate_forwards_json_output(mocker):
    """--json-output is forwarded to the underlying validator argv."""
    entry = mocker.patch("dpm.validators.validate_manifest.main")
    cli.main(["validate", "--all", "--json-output", "out.json"])
    entry.assert_called_once()
    assert "--json-output" in entry.call_args.args[0]
    assert "out.json" in entry.call_args.args[0]


def test_cli_graph_forwards_format_and_output(mocker):
    """graph forwards --format and --output to the underlying module argv."""
    entry = mocker.patch("dpm.graph.main")
    cli.main(["graph", "--format", "json", "--output", "out.json"])
    entry.assert_called_once()
    assert "--format" in entry.call_args.args[0]
    assert "json" in entry.call_args.args[0]
    assert "--output" in entry.call_args.args[0]
    assert "out.json" in entry.call_args.args[0]


def test_cli_rejects_removed_command(capsys):
    with pytest.raises(SystemExit) as exc:
        cli.main(["validate-rules", "rules.yml"])
    assert exc.value.code == 2
    assert "invalid choice" in capsys.readouterr().err


def test_cli_help_omits_removed_command(capsys):
    with pytest.raises(SystemExit) as exc:
        cli.main(["--help"])
    assert exc.value.code == 0
    assert "validate-rules" not in capsys.readouterr().out


@pytest.mark.parametrize("command", ["validate", "governance"])
@pytest.mark.parametrize("kind", ["data_product", "canonical_entity"])
@pytest.mark.parametrize("value", [None, {}, [], {"file": "removed.yml"}])
def test_cli_rejects_legacy_manifest(command, kind, value, tmp_path, repo_root, capsys, caplog):
    product = tmp_path / "product"
    shutil.copytree(repo_root / "examples/orders/orders", product)
    path = product / "manifest.yaml"
    manifest = yaml.safe_load(path.read_text())
    manifest["kind"] = kind
    manifest["quality_rules"] = value
    path.write_text(yaml.safe_dump(manifest), encoding="utf-8")
    with pytest.raises(SystemExit) as exc:
        cli.main([command, str(path)])
    assert exc.value.code == 1
    captured = capsys.readouterr()
    # Manifest diagnostics use logging; governance prints its report.
    if command == "governance":
        assert "quality_rules_removed" in captured.out
        assert "Migration: remove the quality_rules section" in captured.out
    else:
        assert any(
            record.levelname == "ERROR"
            and "quality_rules_removed" in record.getMessage()
            and "Migration: remove the quality_rules section" in record.getMessage()
            for record in caplog.records
        )
