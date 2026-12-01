"""Failures must not become empty successful validation/comparison results."""

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

from dpm.comparison import ChangeSet, Contract
from dpm.dependencies import ReleaseId
from dpm.graph import build_graph
from dpm.lib.common import changed_files, get_file_at_ref
from dpm.lib.inputs import InputError, read_manifest, run_checked
from dpm.release_history import release_descriptor, release_ref
from dpm.sources import GitSource
from dpm.validators.analyze_impact import load_breaking_changes_report
from dpm.validators.check_version_bump import get_version_at_ref
from dpm.validators.detect_breaking_changes import detect_changeset, load_avro_fields
from dpm.validators.suggest_version import load_breaking_changes
from dpm.validators.validate_conformance import ConformanceValidator
from dpm.validators.validate_governance import GovernanceValidator


def command(repo_root, cwd, arguments, module="dpm.cli"):
    env = dict(os.environ, PYTHONPATH=str(repo_root / "src"))
    return subprocess.run(
        [sys.executable, "-m", module, *arguments], cwd=cwd, env=env,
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
        read_manifest(path)
    assert str(path) in caught.value.source
    assert caught.value.stage == "shape"


@pytest.mark.parametrize("schema", [[], {}, {"type": "record", "fields": {}},
    {"type": "record", "fields": [None]}, {"type": "record", "fields": [{"name": "id"}]},
    {"type": "record", "fields": [{"name": "id", "type": {"type": []}}]},
    {"type": "record", "fields": [{"name": "id", "type": {"type": "array"}}]},
    {"type": "record", "fields": [{"name": "id", "type": ["null", {"type": "record", "fields": ["bad"]}]}]},
])
def test_malformed_schema_containers_refuse_comparison(schema):
    with pytest.raises(InputError, match="shape"):
        load_avro_fields(json.dumps(schema), source="broken.avsc")


@pytest.mark.parametrize("loader", [load_breaking_changes, load_breaking_changes_report])
@pytest.mark.parametrize("report", [{"status": "cannot_validate", "changes": []},
    {"status": "unknown", "changes": []}, {"changes": None}, {"changes": [None]},
    {"changes": [{"manifest": [], "change_type": "patch"}]},
    {"changes": [{"manifest": "orders", "change_type": "patch", "description": []}]},
    {"changes": [{"manifest": "orders", "field": [], "change_type": "patch"}]},
])
def test_report_consumers_reject_uncompleted_or_malformed_report(tmp_path, loader, report):
    path = tmp_path / "report.json"
    path.write_text(json.dumps(report))
    with pytest.raises(InputError) as caught:
        loader(str(path))
    assert str(path) in caught.value.source


def test_cli_boundary_does_not_hide_programming_error():
    def bug():
        raise RuntimeError("programming bug")
    with pytest.raises(RuntimeError, match="programming bug"):
        run_checked(bug)


@pytest.mark.parametrize("module,arguments", [
    ("dpm.cli", ["validate", "broken.yaml", "--json-output", "result.json"]),
    ("dpm.cli", ["validate-conformance", "broken.yaml", "--registry-path", ".", "--output", "result.json"]),
    ("dpm.validators.validate_governance", ["broken.yaml", "--output", "result.json"]),
    ("dpm.validators.detect_breaking_changes", ["--old", "broken.yaml", "--new", "broken.yaml", "--output", "result.json"]),
    ("dpm.cli", ["graph", "--base-path", ".", "--output", "result.json"]),
    ("dpm.cli", ["conformance-impact", "--entity", "customer", "--version", "1", "--base-path", ".", "--output", "result.json"]),
])
def test_cli_failure_replaces_stale_success(repo_root, tmp_path, module, arguments):
    (tmp_path / "broken.yaml").write_text("metadata: [")
    scan = tmp_path / "examples/a/b"
    scan.mkdir(parents=True)
    (scan / "manifest.yaml").write_text("metadata: [")
    output = tmp_path / "result.json"
    output.write_text('{"status":"passed"}')
    result = command(repo_root, tmp_path, arguments, module)
    assert_refused(result, "yaml")
    report = json.loads(output.read_text())
    assert report["status"] == "cannot_validate"


@pytest.mark.parametrize("module,arguments,missing", [
    ("dpm.cli", ["validate", "product/manifest.yaml", "--json-output", "result.json"], "status"),
    ("dpm.validators.validate_governance", ["product/manifest.yaml", "--output", "result.json"], "spec_version"),
])
def test_completed_validation_failure_has_failed_status(repo_root, tmp_path, module, arguments, missing):
    product = tmp_path / "product"
    shutil.copytree(repo_root / "examples/orders/orders", product)
    manifest = product / "manifest.yaml"
    data = yaml.safe_load(manifest.read_text())
    del data[missing]
    manifest.write_text(yaml.safe_dump(data))
    result = command(repo_root, tmp_path, arguments, module)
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
    data["runbook"] = runbook
    manifest.write_text(yaml.safe_dump(data))
    result = command(repo_root, tmp_path, [str(manifest), "--output", "result.json"], "dpm.validators.validate_governance")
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
    result = command(repo_root, tmp_path, ["validate", str(product / "manifest.yaml"), "--json-output", "result.json"])
    assert result.returncode == 1
    assert "Traceback" not in result.stdout + result.stderr
    assert "cannot_validate" not in result.stdout + result.stderr
    assert json.loads((tmp_path / "result.json").read_text())["status"] == "failed"


@pytest.mark.parametrize("module", ["dpm.validators.suggest_version", "dpm.validators.analyze_impact", "dpm.validators.check_version_bump"])
@pytest.mark.parametrize("content", ['{"status":"cannot_validate","changes":[]}', "{broken", "[]", '{"status":"passed","changes":[{"manifest":"orders","field":[],"change_type":"patch"}]}'])
def test_all_three_cli_report_consumers_refuse(repo_root, tmp_path, module, content):
    (tmp_path / "upstream.json").write_text(content)
    result = command(repo_root, tmp_path, ["--breaking-changes-file", "upstream.json"], module)
    assert_refused(result, "upstream.json")


@pytest.mark.parametrize("module", ["suggest_version", "analyze_impact", "check_version_bump"])
def test_completed_failed_report_is_usable(git_repo, repo_root, module):
    root, _ = git_repo
    product = root / "examples/a/orders"
    shutil.copytree(repo_root / "examples/orders/orders", product)
    path = product / "manifest.yaml"
    data = yaml.safe_load(path.read_text())
    data["metadata"].pop("conforms_to", None)
    path.write_text(yaml.safe_dump(data))
    git = git_repo[1]
    git("add", "examples")
    git("commit", "-m", "base product")
    base = git("rev-parse", "HEAD")
    descriptor = release_descriptor(Contract.load(GitSource(root, base), path.relative_to(root)))
    identity = ReleaseId.parse(descriptor["release"], "fixture")
    git("-c", "tag.gpgsign=false", "tag", "-a", release_ref(identity).removeprefix("refs/tags/"),
        "-m", json.dumps(descriptor), base)
    schema_path = product / "schema.avsc"
    schema = json.loads(schema_path.read_text())
    schema["fields"].pop(0)
    schema_path.write_text(json.dumps(schema))
    manifest = product / "manifest.yaml"
    metadata = yaml.safe_load(manifest.read_text())
    metadata["manifest_version"] = "1.0.1"
    manifest.write_text(yaml.safe_dump(metadata))
    git("add", "examples")
    git("commit", "-m", "breaking field removal")
    comparison = ChangeSet(root, base, "HEAD")
    upstream = root / "upstream.json"
    upstream.write_text(json.dumps({"status": "failed", "comparison": comparison.binding,
                                    "changes": [c.model_dump() for c in detect_changeset(comparison)]}))
    args = ["--breaking-changes-file", str(upstream), "--published-repo", str(root)]
    if module != "check_version_bump":
        args += ["--manifest", str(product / "manifest.yaml"), "--output", "result.json"]
    result = command(repo_root, root, args, "dpm.validators." + module)
    assert result.returncode == 1
    assert "cannot_validate" not in result.stdout + result.stderr
    assert "Traceback" not in result.stdout + result.stderr
    if module == "check_version_bump":
        assert "orders/orders@1" in result.stdout
    else:
        report = json.loads((root / "result.json").read_text())
        assert report["status"] != "passed" and not report["release_allowed"]
        assert any(f["code"] == "requires_new_major" for c in report["contracts"] for f in c["findings"])
        if module == "suggest_version":
            assert report["bump_summary"]["major"] == 1
            assert report["suggestions"][0]["manifest"] == "orders/orders"
        else:
            assert report["assessments"][0]["change_type"] == "breaking"


@pytest.mark.parametrize("module,arguments", [
    ("dpm.cli", ["validate", "product/manifest.yaml", "--json-output", "blocked"]),
    ("dpm.validators.validate_governance", ["product/manifest.yaml", "--output", "blocked"]),
])
def test_report_write_failure_has_no_traceback(repo_root, tmp_path, module, arguments):
    shutil.copytree(repo_root / "examples/orders/orders", tmp_path / "product")
    (tmp_path / "blocked").mkdir()
    result = command(repo_root, tmp_path, arguments, module)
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
def test_invalid_refs_fail_in_real_git(git_repo, base, head):
    with pytest.raises(InputError, match="git"):
        changed_files(base, head)
    with pytest.raises(InputError, match="git"):
        get_version_at_ref("absent.yaml", "bad-ref")


def test_non_repository_is_not_empty_diff(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    with pytest.raises(InputError, match="git"):
        changed_files("HEAD", "HEAD")
    with pytest.raises(InputError, match="git"):
        get_file_at_ref("absent.yaml", "HEAD")


@pytest.mark.parametrize("base,head", [("bad-ref", "HEAD"), ("HEAD", "bad-ref")])
def test_git_cli_failure_replaces_old_report(git_repo, repo_root, base, head):
    root, _ = git_repo
    output = root / "result.json"
    output.write_text('{"status":"passed","changes":[]}')
    result = command(repo_root, root, ["breaking-changes", "--base-ref", base, "--head-ref", head, "--output", str(output)])
    assert_refused(result, "bad-ref")
    report = json.loads(output.read_text())
    assert report["status"] == "cannot_validate"
    assert report["errors"][0]["stage"] == "git"
    assert report["errors"][0]["message"]


def test_empty_old_manifest_is_not_new(git_repo):
    with pytest.raises(InputError, match="shape"):
        get_version_at_ref("empty.yaml", "HEAD")


def test_invalid_utf8_is_an_input_error(tmp_path):
    path = tmp_path / "manifest.yaml"
    path.write_bytes(b"\xff")
    with pytest.raises(InputError, match="read"):
        read_manifest(path)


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
    assert get_file_at_ref("odd\nname.yaml", "HEAD") == "literal"
    assert get_file_at_ref("*.yaml", "HEAD") is None
    with pytest.raises(InputError):
        get_file_at_ref(".", "HEAD")
    with pytest.raises(InputError):
        get_file_at_ref("nested/", "HEAD")
    with pytest.raises(InputError):
        get_file_at_ref(str(repeated) + "/", "HEAD")
    assert get_file_at_ref("./existing.yaml", "HEAD") == "content\n"
    assert get_file_at_ref(str(root / "existing.yaml"), "HEAD") == "content\n"


def test_unavailable_blob_is_not_new_file(git_repo):
    root, git = git_repo
    oid = git("rev-parse", "HEAD:existing.yaml")
    (root / ".git/objects" / oid[:2] / oid[2:]).unlink()
    with pytest.raises(InputError, match="git"):
        get_file_at_ref("existing.yaml", "HEAD")


def test_new_and_unchanged_git_inputs_remain_successful(git_repo, repo_root):
    root, git = git_repo
    base = git("rev-parse", "HEAD")
    assert changed_files(base, base) == []
    output = root / "result.json"
    result = command(repo_root, root, ["breaking-changes", "--base-ref", base, "--head-ref", base, "--output", str(output)])
    assert result.returncode == 0, result.stderr
    assert json.loads(output.read_text())["changes"] == []
    product = root / "examples/a/b"
    shutil.copytree(repo_root / "examples/orders/orders", product)
    git("add", "examples")
    git("commit", "-m", "new product")
    result = command(repo_root, root, ["breaking-changes", "--base-ref", base, "--output", str(output)])
    assert result.returncode == 0, result.stderr
    assert "New manifest" in result.stdout
    head = git("rev-parse", "HEAD")
    result = command(repo_root, root, ["breaking-changes", "--base-ref", head, "--head-ref", head, "--output", str(output)])
    assert result.returncode == 0, result.stderr
    assert json.loads(output.read_text())["changes"] == []
    # A corrupt new schema must not use the new-file short circuit.
    (product / "schema.avsc").write_text("{")
    result = command(repo_root, root, ["breaking-changes", "--base-ref", base, "--output", str(output)])
    assert result.returncode == 0
    git("add", "examples")
    git("commit", "-m", "malformed schema committed")
    result = command(repo_root, root, ["breaking-changes", "--base-ref", base, "--output", str(output)])
    assert_refused(result, "schema.avsc")
    assert json.loads(output.read_text())["status"] == "cannot_validate"


def test_unsupported_schema_path_cannot_compare_another_file(git_repo, repo_root):
    root, git = git_repo
    base = git("rev-parse", "HEAD")
    product = root / "examples/a/b"
    product.mkdir(parents=True)
    (product / "manifest.yaml").write_text("manifest_version: '1.0.0'\nmetadata: {namespace: a, name: b}\nschema: {file: missing.avsc}\n")
    (product / "schema.avsc").write_text('{"type":"record","fields":[]}')
    git("add", "examples")
    git("commit", "-m", "unsupported path")
    result = command(repo_root, root, ["breaking-changes", "--base-ref", base])
    assert_refused(result, "missing.avsc")
    assert "missing" in result.stderr


def test_direct_manifest_comparison_uses_referenced_fields(repo_root, tmp_path):
    for name, fields in [("old", [{"name": "id", "type": "string"}]), ("new", [])]:
        directory = tmp_path / name
        directory.mkdir()
        (directory / "manifest.yaml").write_text("metadata: {name: orders}\nschema: {file: schema.avsc}\n")
        (directory / "schema.avsc").write_text(json.dumps({"type": "record", "name": "Order", "fields": fields}))
    result = command(repo_root, tmp_path, ["--old", "old/manifest.yaml", "--new", "new/manifest.yaml", "--output", "result.json"], "dpm.validators.detect_breaking_changes")
    assert result.returncode == 1
    assert "Traceback" not in result.stdout + result.stderr
    report = json.loads((tmp_path / "result.json").read_text())
    assert report["status"] == "failed"
    assert report["changes"][0]["field"] == "id"


@pytest.mark.parametrize("mode", ["field_removed", "schema_deleted", "manifest_deleted"])
def test_existing_product_git_changes_refuse_or_fail(git_repo, repo_root, mode):
    root, git = git_repo
    product = root / "examples/a/orders"
    shutil.copytree(repo_root / "examples/orders/orders", product)
    git("add", "examples")
    git("commit", "-m", "existing product")
    base = git("rev-parse", "HEAD")
    removed_field = None
    if mode == "field_removed":
        schema = json.loads((product / "schema.avsc").read_text())
        removed_field = schema["fields"].pop(0)["name"]
        (product / "schema.avsc").write_text(json.dumps(schema))
    else:
        (product / ("schema.avsc" if mode == "schema_deleted" else "manifest.yaml")).unlink()
    git("add", "-A", "examples")
    git("commit", "-m", mode)
    result = command(repo_root, root, ["breaking-changes", "--base-ref", base, "--head-ref", "HEAD", "--output", "result.json"])
    report = json.loads((root / "result.json").read_text())
    if mode in ("field_removed", "manifest_deleted"):
        assert result.returncode == 1
        assert report["status"] == "failed"
        assert any(c["field"] == removed_field and c["change_type"] == "breaking" for c in report["changes"])
        if mode == "manifest_deleted":
            assert report["contracts"][0]["status"] == "removed"
    else:
        assert_refused(result, "schema.avsc" if mode == "schema_deleted" else "manifest.yaml")
        assert report["status"] == "cannot_validate"

def test_owner_with_yaml_date_returns_input_error():
    from dpm.lib.inputs import InputError, parse_manifest

    with pytest.raises(InputError, match="owner"):
        parse_manifest("metadata: {owner: {mattermost: 2026-11-30}}", "manifest.yaml")


def test_oversized_semver_component_returns_input_error():
    from dpm.comparison import Version
    from dpm.lib.inputs import InputError

    with pytest.raises(InputError, match="numeric range"):
        Version.parse("9" * 8000 + ".0.0", "manifest.yaml")
