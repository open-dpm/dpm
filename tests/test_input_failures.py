"""Failures must not become empty successful validation/comparison results."""

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

from dpm.graph import build_graph
from dpm.lib.inputs import InputError, parse_manifest, read_text, run_checked, schema_fields
from dpm.sources import GitSource
from dpm.validators.validate_conformance import ConformanceValidator
from dpm.validators.validate_governance import GovernanceValidator


def command(repo_root, cwd, arguments):
    env = dict(os.environ, PYTHONPATH=str(repo_root / "src"))
    return subprocess.run(
        [sys.executable, "-m", "dpm.cli", *arguments], cwd=cwd, env=env,
        capture_output=True, text=True,
    )


def assert_refused(result, source):
    diagnostic = result.stdout + result.stderr
    assert result.returncode == 1, diagnostic
    assert "cannot_validate" in diagnostic
    assert source in diagnostic
    assert "Traceback" not in diagnostic


@pytest.mark.parametrize("text", ["", "null", "[]", "42", "metadata: []", "metadata: null", "metadata: oops", "schema: null", "lineage: nope", "metadata: {owner: []}", "schema: {fields: [{name: 42, type: string}]}"])
def test_malformed_manifest_containers_are_not_empty_results(tmp_path, text):
    path = tmp_path / "manifest.yaml"
    path.write_text(text)
    with pytest.raises(InputError) as caught:
        parse_manifest(read_text(path), path)
    assert str(path) in caught.value.source
    assert caught.value.stage == "shape"


@pytest.mark.parametrize("schema", [{}, {"type": "record", "fields": {}},
    {"type": "record", "fields": [None]}, {"type": "record", "fields": [{"name": "id"}]},
    {"type": "record", "fields": [{"name": "id", "type": {"type": []}}]},
    {"type": "record", "fields": [{"name": "id", "type": {"type": "array"}}]},
    {"type": "record", "fields": [{"name": "id", "type": ["null", {"type": "record", "fields": ["bad"]}]}]},
])
def test_malformed_schema_containers_refuse_comparison(schema):
    with pytest.raises(InputError, match="shape"):
        schema_fields(schema, "broken.avsc")


def test_cli_boundary_does_not_hide_programming_error():
    def bug():
        raise RuntimeError("programming bug")
    with pytest.raises(RuntimeError, match="programming bug"):
        run_checked(bug)


@pytest.mark.parametrize("arguments", [["check"], ["check", "contracts/a/b"], ["graph"], ["check", "missing"]])
def test_cli_failure_replaces_stale_success(repo_root, tmp_path, arguments):
    scan = tmp_path / "contracts/a/b"
    scan.mkdir(parents=True)
    (scan / "manifest.yaml").write_text("metadata: [")
    output = tmp_path / "result.json"
    output.write_text('{"status":"passed"}')
    result = command(repo_root, tmp_path, [*arguments, "--output", "result.json"])
    assert_refused(result, "missing" if "missing" in arguments else "yaml")
    report = json.loads(output.read_text())
    assert report["status"] == "cannot_validate"


@pytest.mark.parametrize("missing", ["status", "spec_version"])
def test_completed_validation_failure_has_failed_status(repo_root, tmp_path, missing):
    product = tmp_path / "product"
    shutil.copytree(repo_root / "examples/orders/orders", product)
    manifest = product / "manifest.yaml"
    data = yaml.safe_load(manifest.read_text())
    del data[missing]
    del data["metadata"]["conforms_to"]
    manifest.write_text(yaml.safe_dump(data))
    result = command(repo_root, tmp_path, ["check", "product", "--output", "result.json"])
    assert result.returncode == 1
    assert "Traceback" not in result.stdout + result.stderr
    assert "cannot_validate" not in result.stdout + result.stderr
    assert json.loads((tmp_path / "result.json").read_text())["status"] == "failed"


@pytest.mark.parametrize("runbook,expected", [("file", "cannot_validate"), (None, "cannot_validate"), ({"file": None}, "cannot_validate"), ({}, "failed")])
def test_malformed_runbook_cannot_bypass_governance(repo_root, tmp_path, runbook, expected):
    product = tmp_path / "product"
    shutil.copytree(repo_root / "examples/orders/orders", product)
    manifest = product / "manifest.yaml"
    data = yaml.safe_load(manifest.read_text())
    data["metadata"]["tags"] = ["critical"]
    del data["metadata"]["conforms_to"]
    data["runbook"] = runbook
    manifest.write_text(yaml.safe_dump(data))
    result = command(repo_root, tmp_path, ["check", "product", "--output", "result.json"])
    if expected == "cannot_validate":
        assert_refused(result, "runbook")
    else:
        assert result.returncode == 1
        assert "Traceback" not in result.stdout + result.stderr
    assert json.loads((tmp_path / "result.json").read_text())["status"] == expected


def test_missing_schema_declaration_remains_governance_failure(repo_root, tmp_path):
    product = tmp_path / "product"
    shutil.copytree(repo_root / "examples/orders/orders", product)
    manifest = product / "manifest.yaml"
    data = yaml.safe_load(manifest.read_text())
    data["schema"] = {}
    data["metadata"]["pii"] = False
    manifest.write_text(yaml.safe_dump(data))
    report = GovernanceValidator(tmp_path).validate_manifest(manifest)
    assert report.status == "failed"
    assert any(f.rule == "schema_reference" for f in report.findings)


@pytest.mark.parametrize("missing", ["type", "fields"])
def test_missing_schema_header_remains_structure_failure(repo_root, tmp_path, missing):
    product = tmp_path / "product"
    shutil.copytree(repo_root / "examples/orders/orders", product)
    schema_path = product / "schema.avsc"
    schema = json.loads(schema_path.read_text())
    del schema[missing]
    schema_path.write_text(json.dumps(schema))
    result = command(repo_root, tmp_path, ["check", "product", "--output", "result.json"])
    assert result.returncode == 1
    assert "Traceback" not in result.stdout + result.stderr
    findings = json.loads((tmp_path / "result.json").read_text())["manifests"][0]["findings"]
    assert findings[0]["message"] == f"Avro schema missing '{missing}' field"


def test_report_write_failure_has_no_traceback(repo_root, tmp_path):
    shutil.copytree(repo_root / "examples/orders/orders", tmp_path / "product")
    (tmp_path / "blocked").mkdir()
    result = command(repo_root, tmp_path, ["check", "product", "--output", "blocked"])
    assert_refused(result, "blocked")
    assert "write_report" in result.stderr


def write_conformance_pair(tmp_path):
    registry = tmp_path / "canonical"
    entity = registry / "customer/v1"
    entity.mkdir(parents=True)
    (entity / "manifest.yaml").write_text("kind: canonical_entity\nmanifest_version: '1.0.0'\nmetadata: {name: customer, namespace: canonical}\nschema: {file: schema.avsc}\n")
    product = tmp_path / "product"
    product.mkdir()
    manifest = product / "manifest.yaml"
    manifest.write_text("metadata:\n  conforms_to: [{entity: customer@1}]\nschema: {file: schema.avsc}\n")
    schema = '{"type":"record","name":"Customer","fields":[{"name":"id","type":"string"}]}'
    (entity / "schema.avsc").write_text(schema)
    (product / "schema.avsc").write_text(schema)
    return registry, entity, manifest


@pytest.mark.parametrize("target", ["product", "canonical"])
@pytest.mark.parametrize("content", [None, "{broken", "[]", '{"type":"record","fields":{}}'])
def test_product_and_canonical_input_errors_are_not_conformance_pass(tmp_path, target, content):
    registry, entity, manifest = write_conformance_pair(tmp_path)
    path = (manifest.parent if target == "product" else entity) / "schema.avsc"
    if content is None:
        path.unlink()
    else:
        path.write_text(content)
    report = ConformanceValidator(registry).validate_manifest(manifest)
    assert not report.passed
    assert report.status == "cannot_validate"
    assert str(path) in report.findings[-1].message
    if target == "canonical":
        with pytest.raises(InputError):
            build_graph(tmp_path, registry)


def test_semantic_failure_is_distinct_from_input_error(tmp_path):
    registry, _, manifest = write_conformance_pair(tmp_path)
    (manifest.parent / "schema.avsc").write_text('{"type":"record","name":"Product","fields":[]}')
    report = ConformanceValidator(registry).validate_manifest(manifest)
    assert report.status == "failed"
    assert report.findings[0].rule == "conformance_missing_attribute"


def test_unreadable_schema_preserves_governance_findings(tmp_path, monkeypatch):
    _, _, manifest = write_conformance_pair(tmp_path)
    schema = manifest.parent / "schema.avsc"
    original = Path.read_bytes
    def deny(path, *args, **kwargs):
        if path == schema:
            raise PermissionError(13, "permission denied", str(path))
        return original(path, *args, **kwargs)
    monkeypatch.setattr(Path, "read_bytes", deny)
    report = GovernanceValidator(tmp_path).validate_manifest(manifest)
    assert report.status == "cannot_validate"
    assert any(f.rule == "version_spec" for f in report.findings)
    assert "permission denied" in report.findings[-1].message


@pytest.mark.parametrize("base,head", [("bad-ref", "HEAD"), ("HEAD", "bad-ref")])
def test_git_cli_failure_replaces_old_report(git_repo, repo_root, base, head):
    root, _ = git_repo
    output = root / "result.json"
    output.write_text('{"status":"passed","changes":[]}')
    result = command(repo_root, root, ["release-check", "--base-ref", base, "--head-ref", head, "--output", str(output)])
    assert_refused(result, "bad-ref")
    report = json.loads(output.read_text())
    assert report["status"] == "cannot_validate"
    assert report["errors"][0]["stage"] == "git"
    assert report["errors"][0]["message"]


def test_invalid_utf8_is_an_input_error(tmp_path):
    path = tmp_path / "manifest.yaml"
    path.write_bytes(b"\xff")
    with pytest.raises(InputError, match="read"):
        parse_manifest(read_text(path), path)


def test_literal_filename_and_directory_object(git_repo):
    root, git = git_repo
    (root / "odd\nname.yaml").write_text("literal")
    (root / "nested").mkdir()
    (root / "nested/only.yaml").write_text("child")
    repeated = root / root.name
    repeated.mkdir()
    (repeated / root.name).write_text("child with matching suffix")
    git("add", ".")
    git("commit", "-m", "literal path")
    source = GitSource(root, "HEAD")
    assert source.text("odd\nname.yaml") == "literal"
    assert source.kind("*.yaml") == "missing"
    with pytest.raises(InputError):
        source.text(".")
    with pytest.raises(InputError):
        source.text("nested/")
    with pytest.raises(InputError):
        source.text(str(repeated) + "/")
    assert source.text("./existing.yaml") == "content\n"
    assert source.text(str(root / "existing.yaml")) == "content\n"


def test_unavailable_blob_is_not_new_file(git_repo):
    root, git = git_repo
    oid = git("rev-parse", "HEAD:existing.yaml")
    (root / ".git/objects" / oid[:2] / oid[2:]).unlink()
    with pytest.raises(InputError, match="git"):
        GitSource(root, "HEAD").text("existing.yaml")


def test_owner_with_yaml_date_returns_input_error():
    from dpm.lib.inputs import InputError, parse_manifest

    with pytest.raises(InputError, match="owner"):
        parse_manifest("metadata: {owner: {mattermost: 2026-11-30}}", "manifest.yaml")


def test_oversized_semver_component_returns_input_error():
    from dpm.comparison import Version
    from dpm.lib.inputs import InputError

    with pytest.raises(InputError, match="numeric range"):
        Version.parse("9" * 8000 + ".0.0", "manifest.yaml")
