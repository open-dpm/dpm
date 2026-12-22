"""The existing Source/CLI pipeline must preserve native Avro conclusions."""

import json
import os
import shutil
import subprocess
import sys

import pytest


def run(repo_root, cwd, arguments, module="dpm.cli"):
    return subprocess.run([sys.executable, "-m", module, *arguments], cwd=cwd,
        env=dict(os.environ, PYTHONPATH=str(repo_root / "src")), capture_output=True, text=True)


@pytest.fixture
def avro_history(git_repo, repo_root):
    root, git = git_repo
    folder = root / "contracts/deep/orders"
    shutil.copytree(repo_root / "examples/orders/orders", folder)
    shutil.copytree(repo_root / "examples/canonical", root / "canonical")
    schema = folder / "schema.avsc"
    data = json.loads(schema.read_text())
    data["fields"].append({"name": "probe", "type": "int", "default": 0})
    schema.write_text(json.dumps(data))
    git("add", "contracts", "canonical")
    git("commit", "-m", "base")
    outside = root.parent / (root.name + "_avro_outside")
    outside.mkdir()
    return {"root": root, "git": git, "base": git("rev-parse", "HEAD"), "folder": folder,
        "schema": schema, "data": data, "outside": outside}


def changes(history, repo_root, data, *, delete_worktree=False):
    root, git = history["root"], history["git"]
    history["schema"].write_text(json.dumps(data))
    git("add", "contracts")
    git("commit", "-m", "head")
    head = git("rev-parse", "HEAD")
    if delete_worktree:
        shutil.rmtree(root / "contracts")
        shutil.rmtree(root / "canonical")
    result = run(repo_root, history["outside"], ["breaking-changes", "--repo-path", str(root),
        "--base-path", "contracts", "--registry-path", "canonical", "--base-ref", history["base"],
        "--head-ref", head, "--output", "changes.json"])
    assert "Traceback" not in result.stderr, result.stderr
    report = json.loads((history["outside"] / "changes.json").read_text())
    return result, report


def test_native_pairs_from_commits_survive_deleted_worktree(avro_history, repo_root):
    data = avro_history["data"]
    data["fields"].append({"name": "optional", "type": ["null", "string"], "default": None})
    result, report = changes(avro_history, repo_root, data, delete_worktree=True)
    assert result.returncode == 0, result.stdout + result.stderr
    pair = report["avro_compatibility"][0]
    assert pair["status"] == "compatible"
    assert pair["backward"]["writer"].startswith("git:")
    assert avro_history["base"] in pair["backward"]["writer"]
    assert report["comparison"]["head_commit"] in pair["forward"]["writer"]
    assert pair["business_semantics"] == "not_evaluated"


def test_backward_safe_promotion_still_fails_required_forward_read(avro_history, repo_root):
    data = avro_history["data"]
    data["fields"][-1]["type"] = "long"
    result, report = changes(avro_history, repo_root, data)
    pair = report["avro_compatibility"][0]
    assert pair["backward"]["status"] == "compatible"
    assert pair["forward"]["status"] == "incompatible"
    assert result.returncode == 1 and report["status"] == "failed"
    assert report["native_incompatible"] is True
    assert report["has_breaking_changes"] is False
    assert all(c["change_type"] != "breaking" for c in report["changes"])


def test_default_only_change_is_visible_separately_from_reading_compatibility(avro_history, repo_root):
    data = avro_history["data"]
    data["fields"][-1]["default"] = 42
    result, report = changes(avro_history, repo_root, data)
    assert result.returncode == 0
    pair = report["avro_compatibility"][0]
    assert pair["status"] == "compatible" and pair["business_semantics"] == "not_evaluated"
    assert pair["metadata_changes"][0]["attribute"] == "default"
    assert pair["metadata_changes"][0]["old"] == 0 and pair["metadata_changes"][0]["new"] == 42
    assert any(c["field"] == "probe" and "default" in c["description"] for c in report["changes"])


@pytest.mark.parametrize("kind", ["aliases", "local-timestamp-millis", "unknown-logical", "mixed-array"])
def test_unsupported_profiles_are_not_completed_success(avro_history, repo_root, kind):
    data = avro_history["data"]
    if kind == "aliases":
        data["fields"][-1]["aliases"] = ["old_probe"]
    elif kind == "mixed-array":
        data["fields"][-1] = {"name": "probe", "type": {"type": "array", "items": ["int", "string"]}}
    else:
        data["fields"][-1] = {"name": "probe", "type": {"type": "long", "logicalType": kind if kind != "unknown-logical" else "made-up"}}
    result, report = changes(avro_history, repo_root, data)
    assert result.returncode == 1 and report["status"] == "unsupported"
    assert report["avro_compatibility"][0]["backward"]["status"] == "unsupported"
    for module in ["suggest_version", "analyze_impact", "check_version_bump"]:
        refused = run(repo_root, avro_history["outside"], ["--repo-path", str(avro_history["root"]),
            "--breaking-changes-file", "changes.json"], "dpm.validators." + module)
        assert refused.returncode == 1 and "[upstream]" in refused.stderr


@pytest.mark.parametrize("command,output_flag", [("validate", "--json-output"), ("governance", "--output"), ("validate-conformance", "--output"), ("graph", "--output")])
def test_single_snapshot_checks_refuse_unknown_logical_type(avro_history, repo_root, command, output_flag):
    data = avro_history["data"]
    # Canonical fields are also used by graph, and must use the same Avro input.
    canonical = avro_history["root"] / "canonical/order/v1/schema.avsc"
    document = json.loads(canonical.read_text())
    document["fields"][0]["type"] = {"type": "long", "logicalType": "unknown"}
    canonical.write_text(json.dumps(document))
    git = avro_history["git"]
    git("add", "canonical")
    git("commit", "-m", "unsupported canonical")
    args = [command, "--repo-path", str(avro_history["root"]), "--base-path", "contracts",
        "--registry-path", "canonical", "--ref", "HEAD", output_flag, "out.json"]
    args += ["--format", "json"] if command == "graph" else ["--all"]
    result = run(repo_root, avro_history["outside"], args)
    assert result.returncode == 1, result.stdout + result.stderr
    assert json.loads((avro_history["outside"] / "out.json").read_text())["status"] == "unsupported"


@pytest.mark.parametrize("variant,expected_rule,status", [
    ("nullable_first", "conformance_nullable_attribute", "failed"),
    ("nullable_last", "conformance_nullable_attribute", "failed"),
    ("plain_long", "conformance_type_mismatch", "failed"),
    ("timestamp-micros", "conformance_type_mismatch", "failed"),
    ("made-up", "unsupported", "unsupported"),
])
def test_conformance_retains_nullability_and_logical_identity(avro_history, repo_root, variant, expected_rule, status):
    data = avro_history["data"]
    name = "placed_at" if variant in ("plain_long", "timestamp-micros", "made-up") else "order_id"
    field = next(field for field in data["fields"] if field["name"] == name)
    field["type"] = ["null", "string"] if variant == "nullable_first" else ["string", "null"] if variant == "nullable_last" else "long" if variant == "plain_long" else {"type": "long", "logicalType": variant}
    field.pop("default", None)
    avro_history["schema"].write_text(json.dumps(data))
    result = run(repo_root, avro_history["outside"], ["validate-conformance", str(avro_history["folder"] / "manifest.yaml"),
        "--repo-path", str(avro_history["root"]), "--registry-path", "canonical", "--output", "out.json"])
    assert result.returncode == 1, result.stdout + result.stderr
    report = json.loads((avro_history["outside"] / "out.json").read_text())
    assert report["status"] == status
    assert any(f["rule"] == expected_rule for r in report["reports"] for f in r["findings"])


def test_direct_native_inline_uses_the_same_pair_check_and_legacy_inline_is_unsupported(tmp_path, repo_root):
    import yaml

    old = {"metadata": {"name": "sample"}, "schema": {"type": "record", "name": "Inline", "fields": []}}
    new = {"metadata": {"name": "sample"}, "schema": {"type": "record", "name": "Inline", "fields": [{"name": "x", "type": "int", "default": 42}]}}
    for filename, data in [("old.yaml", old), ("new.yaml", new)]:
        (tmp_path / filename).write_text(yaml.safe_dump(data))
    args = ["--old", "old.yaml", "--new", "new.yaml", "--output", "out.json"]
    result = run(repo_root, tmp_path, args, "dpm.validators.detect_breaking_changes")
    # Native pairs succeed; the legacy required-field classification remains
    # separate and can still fail its DPM policy check.
    assert result.returncode == 1, result.stdout + result.stderr
    assert json.loads((tmp_path / "out.json").read_text())["avro_compatibility"][0]["status"] == "compatible"
    new["schema"].pop("type")
    new["schema"].pop("name")
    (tmp_path / "new.yaml").write_text(yaml.safe_dump(new))
    result = run(repo_root, tmp_path, args, "dpm.validators.detect_breaking_changes")
    assert result.returncode == 1
    assert json.loads((tmp_path / "out.json").read_text())["status"] == "unsupported"


@pytest.mark.parametrize("content", ['"string"', '["null","string"]'])
@pytest.mark.parametrize("command", ["breaking-changes", "validate", "governance", "validate-conformance", "graph"])
def test_valid_non_record_schema_status_is_unsupported_across_commands(avro_history, repo_root, content, command):
    root, git = avro_history["root"], avro_history["git"]
    path = root / "canonical/order/v1/schema.avsc" if command == "graph" else avro_history["schema"]
    path.write_text(content)
    git("add", "contracts", "canonical")
    git("commit", "-m", "non record")
    args = [command, "--repo-path", str(root), "--base-path", "contracts", "--registry-path", "canonical"]
    if command == "breaking-changes":
        args += ["--base-ref", avro_history["base"], "--head-ref", "HEAD", "--output", "out.json"]
    elif command == "graph":
        args += ["--ref", "HEAD", "--format", "json", "--output", "out.json"]
    else:
        args += ["--all", "--ref", "HEAD", "--json-output" if command == "validate" else "--output", "out.json"]
    result = run(repo_root, avro_history["outside"], args)
    assert result.returncode == 1, result.stdout + result.stderr
    assert json.loads((avro_history["outside"] / "out.json").read_text())["status"] == "unsupported"


@pytest.mark.parametrize("command,module,extra,output_flag", [
    ("validate", "dpm.cli", [], "--json-output"),
    ("governance", "dpm.cli", [], "--output"),
    ("validate-conformance", "dpm.cli", ["--registry-path", "."], "--output"),
    (None, "dpm.validators.validate_manifest", [], "--json-output"),
    (None, "dpm.validators.validate_governance", [], "--output"),
    (None, "dpm.validators.validate_conformance", ["--registry-path", "."], "--output"),
])
def test_missing_selection_replaces_stale_success(tmp_path, repo_root, command, module, extra, output_flag):
    output = tmp_path / "out.json"
    output.write_text('{"status":"passed"}')
    result = run(repo_root, tmp_path, ([command] if command else []) + [*extra, output_flag, "out.json"], module)
    assert result.returncode == 1
    assert "[selection]" in result.stderr and "Traceback" not in result.stderr
    assert json.loads(output.read_text())["status"] == "cannot_validate"


def test_direct_declared_non_avro_format_is_refused(avro_history, repo_root):
    import yaml

    manifest = avro_history["folder"] / "manifest.yaml"
    data = yaml.safe_load(manifest.read_text())
    data["schema"]["format"] = "iceberg"
    manifest.write_text(yaml.safe_dump(data))
    output = avro_history["outside"] / "out.json"
    output.write_text('{"status":"passed"}')
    result = run(repo_root, avro_history["outside"], ["--repo-path", str(avro_history["root"]),
        "--old", "contracts/deep/orders/manifest.yaml", "--new", "contracts/deep/orders/manifest.yaml",
        "--output", "out.json"], "dpm.validators.detect_breaking_changes")
    assert result.returncode == 1
    assert json.loads(output.read_text())["status"] == "unsupported"


def test_direct_native_inline_metadata_change_is_not_lost(tmp_path, repo_root):
    import yaml

    for filename, description in [("old.yaml", "old"), ("new.yaml", "new")]:
        manifest = {"metadata": {"name": "sample", "description": description},
            "schema": {"type": "record", "name": "Inline", "fields": []}}
        (tmp_path / filename).write_text(yaml.safe_dump(manifest))
    result = run(repo_root, tmp_path, ["--old", "old.yaml", "--new", "new.yaml", "--output", "out.json"], "dpm.validators.detect_breaking_changes")
    assert result.returncode == 0, result.stdout + result.stderr
    report = json.loads((tmp_path / "out.json").read_text())
    assert report["total_changes"] == 1 and report["changes"][0]["change_type"] == "patch"
    assert report["avro_compatibility"][0]["status"] == "compatible"
