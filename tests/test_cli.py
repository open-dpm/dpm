"""The public commands on real files and commits, from outside the repository."""

import json
import os
import shutil
import subprocess
import sys

import pytest
import yaml

from dpm import cli
from dpm.check import evaluate


@pytest.fixture
def dpm(repo_root, tmp_path_factory):
    outside = tmp_path_factory.mktemp("outside")

    def run(*arguments, cwd=outside):
        """A stale successful report must never survive a refusal."""
        output = outside / "report.json"
        output.write_text('{"status":"stale"}')
        result = subprocess.run([sys.executable, "-m", "dpm.cli", *map(str, arguments), "--output", str(output)],
                                cwd=cwd, env=dict(os.environ, PYTHONPATH=str(repo_root / "src")),
                                capture_output=True, text=True)
        assert "Traceback" not in result.stdout + result.stderr, result.stderr
        return result, json.loads(output.read_text())

    return run


@pytest.fixture
def catalogue(git_repo, repo_root):
    root, git = git_repo
    shutil.copytree(repo_root / "examples/orders/orders", root / "contracts/deep/orders")
    shutil.copytree(repo_root / "examples/canonical", root / "models")
    git("add", "-A")
    git("commit", "-m", "catalogue")
    return root, git


def edit(path, change):
    data = yaml.safe_load(path.read_text())
    change(data)
    path.write_text(json.dumps(data) if path.suffix == ".avsc" else yaml.safe_dump(data))


def rules(report):
    return {item["code"] for entry in report["manifests"] for item in entry["findings"] if item["severity"] == "error"}


def test_help_lists_only_the_current_commands(capsys):
    with pytest.raises(SystemExit):
        cli.main(["--help"])
    text = capsys.readouterr().out
    assert all(name in text for name in cli.COMMANDS)
    for removed in ("validate", "governance", "breaking-changes", "suggest-version", "check-release"):
        with pytest.raises(SystemExit) as caught:
            cli.main([removed])
        assert caught.value.code == 2


def test_check_and_graph_read_a_commit_after_the_files_are_gone(catalogue, dpm):
    root, git = catalogue
    head = git("rev-parse", "HEAD")
    shutil.rmtree(root / "contracts")
    shutil.rmtree(root / "models")
    for command in (["check"], ["graph", "--format", "json"]):
        result, report = dpm(*command, "--repo-path", root, "--ref", head)
        assert result.returncode == 0, result.stdout + result.stderr
        assert report["snapshot"] == {"commit": head, "contracts": "contracts", "models": "models"}


def test_layout_comes_from_settings_and_can_be_overridden(catalogue, dpm):
    root, _ = catalogue
    (root / "contracts").rename(root / "products")
    result, report = dpm("check", "--repo-path", root)
    assert result.returncode == 1 and report["status"] == "cannot_validate"
    assert dpm("check", "--repo-path", root, "--contracts", "products")[1]["status"] == "passed"
    (root / "dpm.yaml").write_text("version: '1.0'\ncontracts: products\n")
    assert dpm("check", "--repo-path", root)[1]["summary"]["manifests"] == 7


def test_check_reports_every_kind_of_problem_at_once(catalogue, dpm):
    root, _ = catalogue
    folder = root / "contracts/deep/orders"

    def damage(data):
        data["status"] = "unknown"
        data["metadata"]["owner"].pop("email")
        data["metadata"]["conforms_to"] = [{"entity": "customer@2"}]

    edit(folder / "manifest.yaml", damage)
    edit(folder / "sla.yml", lambda data: data["availability"].update(target="very high"))
    result, report = dpm("check", folder, "--repo-path", root)
    assert result.returncode == 1
    assert {"invalid_manifest", "owner_required", "conformance_missing_attribute"} <= rules(report)
    assert any(item["check"].startswith("sla") for item in report["manifests"][0]["findings"])


def test_contract_can_follow_a_model_only_when_models_exist(catalogue, dpm):
    root, _ = catalogue
    shutil.rmtree(root / "models")
    result, report = dpm("check", "--repo-path", root)
    assert result.returncode == 1 and report["status"] == "cannot_validate"
    edit(root / "contracts/deep/orders/manifest.yaml", lambda data: data["metadata"].pop("conforms_to"))
    assert dpm("check", "--repo-path", root)[1]["status"] == "passed"


def test_duplicate_product_is_found_across_valid_files(catalogue, dpm):
    root, _ = catalogue
    shutil.copytree(root / "contracts/deep/orders", root / "contracts/copy")
    result, report = dpm("check", "--repo-path", root)
    assert result.returncode == 1 and "ambiguous branch" in report["findings"][0]["message"]


@pytest.mark.parametrize("variant,rule,status", [
    (["null", "string"], "conformance_nullable_attribute", "failed"),
    (["string", "null"], "conformance_nullable_attribute", "failed"),
    ("long", "conformance_type_mismatch", "failed"),
    ({"type": "long", "logicalType": "timestamp-micros"}, "conformance_type_mismatch", "failed"),
    ({"type": "long", "logicalType": "made-up"}, "unsupported", "unsupported"),
])
def test_model_conformance_keeps_nullability_and_logical_type(catalogue, dpm, variant, rule, status):
    root, _ = catalogue
    name = "order_id" if isinstance(variant, list) else "placed_at"

    def change(schema):
        field = next(field for field in schema["fields"] if field["name"] == name)
        field.pop("default", None)
        field["type"] = variant

    edit(root / "contracts/deep/orders/schema.avsc", change)
    result, report = dpm("check", "contracts/deep/orders", "--repo-path", root)
    assert result.returncode == 1 and report["status"] == status
    assert rule in rules(report)


@pytest.mark.parametrize("command", ["check", "graph"])
@pytest.mark.parametrize("content", ['"string"', '["null","string"]', '{"type":"record","name":"X","fields":[{"name":"a","type":{"type":"long","logicalType":"unknown"}}]}'])
def test_unsupported_canonical_schema_is_not_a_success(catalogue, dpm, command, content):
    root, _ = catalogue
    (root / "models/order/v1/schema.avsc").write_text(content)
    result, report = dpm(command, "--repo-path", root)
    assert result.returncode == 1 and report["status"] == "unsupported"


@pytest.mark.parametrize("kind", ["data_product", "canonical_entity"])
@pytest.mark.parametrize("value", [None, {}, [], {"file": "removed.yml"}])
def test_removed_quality_rules_are_refused_with_migration_advice(catalogue, capsys, kind, value):
    root, _ = catalogue
    edit(root / "contracts/deep/orders/manifest.yaml", lambda data: data.update(kind=kind, quality_rules=value))
    with pytest.raises(SystemExit) as caught:
        cli.main(["check", "contracts/deep/orders", "--repo-path", str(root)])
    text = capsys.readouterr().out
    assert caught.value.code == 1 and "remove the quality_rules section" in text


@pytest.mark.parametrize("reference", ["missing/../deep/orders", "link/orders", "../outside"])
def test_hidden_missing_or_linked_directories_are_refused(catalogue, dpm, reference):
    root, _ = catalogue
    (root / "contracts/link").symlink_to("deep", target_is_directory=True)
    result, report = dpm("check", f"contracts/{reference}", "--repo-path", root)
    assert result.returncode == 1 and report["status"] == "cannot_validate"


def test_examples_pass(repo_root):
    class Options:
        paths, repo_path, contracts, models, ref = [], str(repo_root), "examples", "examples/canonical", None

    assert evaluate(Options)["status"] == "passed"
