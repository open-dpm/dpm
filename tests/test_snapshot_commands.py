"""Every existing command consumes the selected immutable files and identities."""

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

from dpm.comparison import Contract
from dpm.dependencies import ReleaseId
from dpm.release_history import release_descriptor, release_ref
from dpm.sources import GitSource


def run(repo_root, cwd, arguments, module="dpm.cli"):
    return subprocess.run([sys.executable, "-m", module, *arguments], cwd=cwd,
                          env=dict(os.environ, PYTHONPATH=str(repo_root / "src")),
                          capture_output=True, text=True)


@pytest.fixture
def history(git_repo, repo_root):
    root, git = git_repo
    folder = root / "definitions/unusual/depth/purchase"
    shutil.copytree(repo_root / "examples/orders/orders", folder)
    shutil.copytree(repo_root / "examples/canonical", root / "models")
    manifest = folder / "manifest.yaml"
    data = yaml.safe_load(manifest.read_text())
    (folder / "objects").mkdir()
    for role, filename in [("schema", "contract.json"), ("semantics", "business.yaml"), ("sla", "service.yaml")]:
        (folder / data[role]["file"]).rename(folder / "objects" / filename)
        data[role]["file"] = f"objects/{filename}"
    manifest.write_text(yaml.safe_dump(data))
    git("add", "definitions", "models")
    git("commit", "-m", "base")
    base = git("rev-parse", "HEAD")
    descriptor = release_descriptor(Contract.load(GitSource(root, base), Path("definitions/unusual/depth/purchase/manifest.yaml")), canonical_root="models")
    git("-c", "tag.gpgsign=false", "tag", "-a", release_ref(ReleaseId.parse(descriptor["release"], "fixture")).removeprefix("refs/tags/"), "-m", json.dumps(descriptor), base)
    data["manifest_version"] = "1.0.1"
    data["metadata"]["owner"]["team"] = "new-owner"
    manifest.write_text(yaml.safe_dump(data))
    git("add", "definitions")
    git("commit", "-m", "head")
    head = git("rev-parse", "HEAD")
    result = run(repo_root, root, ["breaking-changes", "--base-ref", base, "--head-ref", head,
                                 "--base-path", "definitions", "--registry-path", "models",
                                 "--output", "changes.json"])
    assert result.returncode == 0, result.stderr
    outside = root.parent / (root.name + "_outside")
    outside.mkdir()
    return {"root": root, "git": git, "manifest": manifest, "base": base, "head": head,
            "report": root / "changes.json", "outside": outside}


@pytest.mark.parametrize("command,extra,output_flag", [
    ("validate", ["--all"], "--json-output"),
    ("governance", ["--all"], "--output"),
    ("validate-conformance", ["--all"], "--output"),
    ("graph", ["--format", "json"], "--output"),
    ("conformance-impact", ["--entity", "order", "--version", "1"], "--output"),
])
def test_single_snapshot_commands_ignore_missing_worktree(history, repo_root, command, extra, output_flag):
    root, head = history["root"], history["head"]
    shutil.rmtree(root / "definitions")
    shutil.rmtree(root / "models")
    result = run(repo_root, history["outside"], [command, *extra, "--repo-path", str(root),
        "--ref", head, "--base-path", "definitions", "--registry-path", "models", output_flag, "out.json"])
    assert result.returncode == 0, result.stdout + result.stderr
    data = json.loads((history["outside"] / "out.json").read_text())
    assert data["snapshot"]["commit"] == head
    assert "Traceback" not in result.stderr


@pytest.mark.parametrize("module", ["suggest_version", "analyze_impact", "check_version_bump"])
def test_report_consumers_use_bound_catalogue_after_worktree_deleted(history, repo_root, module):
    root = history["root"]
    shutil.rmtree(root / "definitions")
    shutil.rmtree(root / "models")
    args = ["--repo-path", str(root), "--published-repo", str(root), "--breaking-changes-file", str(history["report"])]
    if module != "check_version_bump":
        args += ["--output", "out.json"]
    result = run(repo_root, history["outside"], args, "dpm.validators." + module)
    assert result.returncode == (1 if module == "analyze_impact" else 0), result.stdout + result.stderr
    if module == "check_version_bump":
        assert "orders/orders@1" in result.stdout
    else:
        data = json.loads((history["outside"] / "out.json").read_text())
        assert data["comparison"]["head_commit"] == history["head"]
        assert data["contracts"][0]["branch_id"]["product"] == "orders/orders"
        if module == "analyze_impact":
            assert data["assessments"][0]["manifest_version"] == "1.0.1"


@pytest.mark.parametrize("module", ["suggest_version", "analyze_impact", "check_version_bump"])
def test_consumers_reject_unbound_and_mismatched_reports(history, repo_root, module):
    args = ["--repo-path", str(history["root"]), "--published-repo", str(history["root"]), "--breaking-changes-file", str(history["report"])]
    result = run(repo_root, history["outside"], [*args, "--head-ref", history["base"]], "dpm.validators." + module)
    assert result.returncode == 1
    assert "snapshot_binding" in result.stderr and "Traceback" not in result.stderr
    history["report"].write_text('{"changes":[]}')
    result = run(repo_root, history["outside"], args, "dpm.validators." + module)
    assert result.returncode == 1 and "unbound" in result.stderr


@pytest.mark.parametrize("event", ["schema_changed", "removed", "moved"])
def test_canonical_events_reach_conformance_and_impact(history, repo_root, event):
    root, git, base = history["root"], history["git"], history["head"]
    canonical = root / "models/order/v1"
    if event == "schema_changed":
        schema = json.loads((canonical / "schema.avsc").read_text())
        schema["fields"].append({"name": "new_mandatory", "type": "string"})
        (canonical / "schema.avsc").write_text(json.dumps(schema))
    elif event == "removed":
        git("rm", "-r", "models/order/v1")
    else:
        git("mv", "models/order/v1", "models/a_relocated_definition")
    git("add", "models")
    git("commit", "-m", event)
    head = git("rev-parse", "HEAD")
    shutil.rmtree(root / "definitions")
    shutil.rmtree(root / "models")
    args = ["--repo-path", str(root), "--base-path", "definitions", "--registry-path", "models"]
    result = run(repo_root, history["outside"], ["validate-conformance", "--all", *args,
        "--base-ref", base, "--head-ref", head, "--output", "conformance.json"])
    assert result.returncode == (0 if event == "moved" else 1), result.stdout + result.stderr
    data = json.loads((history["outside"] / "conformance.json").read_text())
    assert data["comparison"]["head_commit"] == head
    assert data["status"] == ("passed" if event == "moved" else "failed")
    result = run(repo_root, history["outside"], ["conformance-impact", *args, "--entity", "order", "--version", "1",
        "--base-ref", base, "--head-ref", head, "--output", "impact.json"])
    assert result.returncode == 0, result.stdout + result.stderr
    data = json.loads((history["outside"] / "impact.json").read_text())
    assert data["conformers"][0]["appears_in"] == ["base", "head"]
    assert data["conformers"][0]["team"] == "new-owner"
    assert data["canonical_present"]["head"] == (event != "removed")


def test_local_preview_is_explicit_and_does_not_require_git(tmp_path, repo_root):
    folder = tmp_path / "selected"
    shutil.copytree(repo_root / "examples/orders/orders", folder)
    report = tmp_path / "legacy.json"
    report.write_text(json.dumps({"changes": [{"manifest": "orders", "change_type": "patch"}]}))
    result = run(repo_root, tmp_path, ["suggest-version", "--local", "--manifest", str(folder / "manifest.yaml"),
        "--breaking-changes-file", str(report), "--output", "out.json"])
    assert result.returncode == 0, result.stdout + result.stderr
    data = json.loads((tmp_path / "out.json").read_text())
    assert data["mode"] == "local" and "comparison" not in data


def test_explicit_root_cannot_be_escaped_by_single_manifest(history, repo_root):
    result = run(repo_root, history["outside"], ["validate", "models/order/v1/manifest.yaml",
        "--repo-path", str(history["root"]), "--base-path", "definitions", "--ref", history["head"]])
    assert result.returncode == 1
    assert "outside the selected catalogue roots" in result.stderr


def test_conformance_reports_proven_removal_when_entire_product_root_disappears(history, repo_root):
    root, git = history["root"], history["git"]
    git("rm", "-r", "definitions")
    git("commit", "-m", "remove product catalogue")
    result = run(repo_root, history["outside"], ["validate-conformance", "--all", "--repo-path", str(root),
        "--base-ref", history["head"], "--head-ref", "HEAD", "--base-path", "definitions",
        "--registry-path", "models", "--output", "removed.json"])
    assert result.returncode == 1, result.stdout + result.stderr
    data = json.loads((history["outside"] / "removed.json").read_text())
    assert data["status"] == "failed"
    assert data["contracts"][0]["status"] == "removed"
    assert any(f["rule"] == "contract_removed" for r in data["reports"] for f in r["findings"])


@pytest.mark.parametrize("component", ["missing", "shortcut"])
def test_local_cli_rejects_hidden_missing_or_linked_parent(tmp_path, repo_root, component):
    folder = tmp_path / "contract"
    shutil.copytree(repo_root / "examples/orders/orders", folder)
    (folder / "shortcut").symlink_to(".", target_is_directory=True)
    result = run(repo_root, tmp_path, ["validate", str(folder / component / ".." / "manifest.yaml"),
        "--json-output", "failure.json"])
    assert result.returncode == 1
    assert "cannot_validate" in result.stderr and "Traceback" not in result.stderr
    assert json.loads((tmp_path / "failure.json").read_text())["status"] == "cannot_validate"


@pytest.mark.parametrize("event", ["added", "removed", "major"])
@pytest.mark.parametrize("module", ["suggest_version", "analyze_impact", "check_version_bump"])
def test_lifecycle_consumers_refuse_to_guess_policy(history, repo_root, event, module):
    root, git = history["root"], history["git"]
    if event == "removed":
        git("rm", "-r", "definitions")
        base = history["head"]
        git("commit", "-m", "removed")
        head = git("rev-parse", "HEAD")
    elif event == "major":
        path = history["manifest"]
        document = yaml.safe_load(path.read_text())
        document["manifest_version"] = "2.0.0"
        path.write_text(yaml.safe_dump(document))
        git("add", "definitions")
        git("commit", "-m", "major")
        base, head = history["head"], git("rev-parse", "HEAD")
    else:
        base, head = git("rev-list", "--max-parents=0", "HEAD"), history["head"]
    result = run(repo_root, history["outside"], ["breaking-changes", "--repo-path", str(root),
        "--base-ref", base, "--head-ref", head, "--base-path", "definitions", "--registry-path", "models",
        "--output", "lifecycle.json"])
    assert result.returncode == (1 if event in ("removed", "major") else 0), result.stdout + result.stderr
    args = ["--repo-path", str(root), "--published-repo", str(root), "--breaking-changes-file", "lifecycle.json"]
    if module != "check_version_bump":
        args += ["--output", "out.json"]
        (history["outside"] / "out.json").write_text('{"status":"passed"}')
    result = run(repo_root, history["outside"], args, "dpm.validators." + module)
    assert result.returncode == 1
    assert "Traceback" not in result.stderr
    # Lifecycle is now evaluated explicitly; the old generic refusal is gone.
    if module != "check_version_bump":
        data = json.loads((history["outside"] / "out.json").read_text())
        assert data["status"] != "passed" and not data["release_allowed"]
        if event == "removed":
            assert any(f["code"] == "branch_removed" for c in data["contracts"] for f in c["findings"])
        if event == "major":
            assert any(f["check"] == "predecessor" for c in data["contracts"] for f in c["findings"])
    else:
        assert "VERSION CHECK:" in result.stdout



@pytest.mark.parametrize("module", ["suggest_version", "analyze_impact", "check_version_bump"])
def test_bound_report_cannot_omit_a_changed_branch(history, repo_root, module):
    root, git = history["root"], history["git"]
    schema = history["manifest"].parent / "objects/contract.json"
    document = json.loads(schema.read_text())
    document["fields"] = [field for field in document["fields"] if field["name"] != "total_amount"]
    schema.write_text(json.dumps(document))
    git("add", "definitions")
    git("commit", "-m", "remove mandatory field without sufficient bump")
    result = run(repo_root, history["outside"], ["breaking-changes", "--repo-path", str(root),
        "--base-ref", history["base"], "--head-ref", "HEAD", "--base-path", "definitions",
        "--registry-path", "models", "--output", "incomplete.json"])
    assert result.returncode == 1, result.stdout + result.stderr
    report = history["outside"] / "incomplete.json"
    data = json.loads(report.read_text())
    data["changes"] = []
    report.write_text(json.dumps(data))
    args = ["--repo-path", str(root), "--published-repo", str(root), "--breaking-changes-file", str(report)]
    if module != "check_version_bump":
        args += ["--output", "out.json"]
    result = run(repo_root, history["outside"], args, "dpm.validators." + module)
    assert result.returncode == 1
    assert "coverage" in result.stderr and "Traceback" not in result.stderr
    if module != "check_version_bump":
        assert json.loads((history["outside"] / "out.json").read_text())["status"] == "cannot_validate"


@pytest.mark.parametrize("event", ["moved", "removed", "unrelated_removal"])
def test_conformance_single_manifest_matches_old_path_and_limits_removals(history, repo_root, event):
    root, git = history["root"], history["git"]
    old_path = history["manifest"].relative_to(root)
    if event == "moved":
        git("mv", str(old_path.parent), "definitions/relocated")
    elif event == "removed":
        git("rm", "-r", str(old_path.parent))
    else:
        git("rm", "-r", "models/address")
    git("commit", "-m", event)
    result = run(repo_root, history["outside"], ["validate-conformance", str(old_path),
        "--repo-path", str(root), "--base-path", "definitions", "--registry-path", "models",
        "--base-ref", history["head"], "--head-ref", "HEAD", "--output", "selected.json"])
    assert result.returncode == (1 if event == "removed" else 0), result.stdout + result.stderr
    data = json.loads((history["outside"] / "selected.json").read_text())
    assert data["status"] == ("failed" if event == "removed" else "passed")
    assert all(c["branch_id"]["product"] == "orders/orders" for c in data["contracts"])
    if event == "moved":
        assert data["reports"][0]["manifest"] == "definitions/relocated/manifest.yaml"


def test_direct_files_honour_repo_path_from_another_cwd(tmp_path, repo_root):
    selected = tmp_path / "selected"
    outside = tmp_path / "outside"
    selected.mkdir()
    outside.mkdir()
    before = {"type": "record", "name": "Order", "fields": [{"name": "id", "type": "string"}]}
    for folder in [selected, outside]:
        (folder / "old.avsc").write_text(json.dumps(before))
        (folder / "new.avsc").write_text(json.dumps(before))
    (selected / "new.avsc").write_text('{"type":"record","name":"Order","fields":[]}')
    result = run(repo_root, outside, ["--old", "old.avsc", "--new", "new.avsc",
        "--repo-path", str(selected), "--output", "out.json"], "dpm.validators.detect_breaking_changes")
    assert result.returncode == 1, result.stdout + result.stderr
    data = json.loads((outside / "out.json").read_text())
    assert data["status"] == "failed" and data["changes"][0]["field"] == "id"


@pytest.mark.parametrize("selectors", [
    ["--old", "old.avsc"], ["--old", "old.avsc", "--base-ref", "HEAD"],
    ["--old", "old.avsc", "--new", "new.avsc", "--base-ref", "HEAD"],
    ["--old", "old.avsc", "--new", "new.avsc", "--head-ref", "HEAD"],
    ["--old", "old.avsc", "--new", "new.avsc", "--ref", "HEAD"],
    ["--old", "old.avsc", "--new", "new.avsc", "--base-path", "contracts"],
])
def test_direct_files_reject_incomplete_pair_and_mixed_selection(tmp_path, repo_root, selectors):
    result = run(repo_root, tmp_path, [*selectors, "--output", "out.json"], "dpm.validators.detect_breaking_changes")
    assert result.returncode == 1
    assert "[selection]" in result.stderr and "Traceback" not in result.stderr
    assert json.loads((tmp_path / "out.json").read_text())["status"] == "cannot_validate"


@pytest.mark.parametrize("command,output_flag", [("validate", "--json-output"), ("governance", "--output"), ("validate-conformance", "--output")])
def test_empty_catalogue_replaces_stale_success(tmp_path, repo_root, command, output_flag):
    (tmp_path / "contracts").mkdir()
    (tmp_path / "models").mkdir()
    output = tmp_path / "out.json"
    output.write_text('{"status":"passed"}')
    result = run(repo_root, tmp_path, [command, "--all", "--base-path", "contracts",
        "--registry-path", "models", output_flag, str(output)])
    assert result.returncode == 1
    assert "[discover]" in result.stderr and "Traceback" not in result.stderr
    assert json.loads(output.read_text())["status"] == "cannot_validate"
