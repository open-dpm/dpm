"""Published SLA promises participate in the common release decision."""

import json
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

from dpm.comparison import ChangeSet, Contract
from dpm.dependencies import ReleaseId
from dpm.release import ReleaseDecision
from dpm.release_history import release_descriptor, release_ref
from dpm.sources import GitSource


def load(path):
    return yaml.safe_load(path.read_text())


def dump(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(yaml.safe_dump(data, sort_keys=False))


@pytest.fixture
def sla_history(git_repo, repo_root, request):
    root, git = git_repo
    shutil.copytree(repo_root / "demo/contracts/orders/v1", root / "contracts/orders/v1")
    shutil.copytree(repo_root / "examples/canonical/order/v1", root / "models/order/v1")
    consumers = load(repo_root / "demo/consumers.yml")
    consumers["consumers"] = consumers["consumers"][:1]
    options = getattr(request, "param", {})
    if options.get("empty_consumers"):
        consumers["consumers"] = []
    dump(root / "consumers.yml", consumers)

    def commit(message="change"):
        git("add", "-A")
        git("commit", "-m", message)
        return git("rev-parse", "HEAD")

    def publish(ref="HEAD", path="contracts/orders/v1/manifest.yaml"):
        descriptor = release_descriptor(Contract.load(GitSource(root, ref), Path(path)), canonical_root="models")
        identity = ReleaseId.parse(descriptor["release"], "fixture")
        git("-c", "tag.gpgsign=false", "tag", "-a", release_ref(identity).removeprefix("refs/tags/"),
            "-m", json.dumps(descriptor), descriptor["source_commit"])

    def change(updates, version="1.0.1", major=1):
        folder = root / f"contracts/orders/v{major}"
        data = load(folder / "sla.yml")
        for path, value in updates.items():
            container = data
            parts = path.split(".")
            for name in parts[:-1]:
                container = container.setdefault(name, {})
            container[parts[-1]] = value
        dump(folder / "sla.yml", data)
        manifest = load(folder / "manifest.yaml")
        manifest["manifest_version"] = version
        dump(folder / "manifest.yaml", manifest)

    def check(base, full=True):
        return ReleaseDecision(ChangeSet(root, base, "HEAD", "contracts", "models"),
            published_repo=root, consumer_registry="consumers.yml", full=full).evaluate()

    if options.get("initial"):
        change(options["initial"], version="1.0.0")
    if options.get("opaque"):
        folder = root / "contracts/orders/v1"
        manifest = load(folder / "manifest.yaml")
        manifest["sla"]["file"] = "agreement.md"
        dump(folder / "manifest.yaml", manifest)
        (folder / "agreement.md").write_text("# Service agreement\n\nAvailability: 99.9%\n")
    base = commit("SLA baseline")
    if options.get("publish_initial", True):
        publish()
    return root, git, base, commit, publish, change, check


@pytest.mark.parametrize("updates", [
    {"freshness.max_age": "P1D"},
    {"availability.target": "10%"},
    {"retention.prod.duration": "P1D"},
])
def test_weaker_sla_cannot_be_released_as_patch(sla_history, updates):
    _, _, base, commit, _, change, check = sla_history
    change(updates)
    commit("weaker promise proposed as PATCH")
    report = check(base)
    assert not report["release_allowed"], report
    item = report["contracts"][0]
    assert item["minimum_bump"] == "major"
    assert item["sla"]["minimum_bump"] == "major"
    assert item["suggested_version"] == "2.0.0"


@pytest.mark.parametrize("updates", [
    {"freshness.max_age": "PT4M"}, {"availability.target": "99.99%"},
    {"retention.prod.duration": "P8Y"},
])
def test_stronger_sla_requires_author_confirmed_minor(sla_history, updates):
    root, _, base, commit, _, change, check = sla_history
    change(updates)
    commit()
    report = check(base)
    assert not report["release_allowed"]
    assert report["contracts"][0]["minimum_bump"] == "minor"
    assert report["contracts"][0]["suggested_version"] == "1.1.0"
    assert load(root / "contracts/orders/v1/manifest.yaml")["manifest_version"] == "1.0.1"
    change(updates, version="1.1.0")
    commit("author confirms MINOR")
    assert check(base)["release_allowed"]


@pytest.mark.parametrize("kind", ["comment", "equivalent", "description", "rename"])
def test_editorial_sla_and_relative_filename_changes_are_patch(sla_history, kind):
    root, _, base, commit, _, change, check = sla_history
    change({})
    folder = root / "contracts/orders/v1"
    path = folder / "sla.yml"
    if kind == "comment":
        path.write_text(path.read_text() + "\n# Clarified documentation\n")
    elif kind == "equivalent":
        change({"freshness.max_age": "PT300S", "availability.target": "99.900%",
                "retention.prod.duration": "P84M"})
    elif kind == "description":
        change({"retention.prod.reason": "History retained for consumers"})
    else:
        path.rename(folder / "service-commitments.yaml")
        data = load(folder / "manifest.yaml")
        data["sla"]["file"] = "service-commitments.yaml"
        dump(folder / "manifest.yaml", data)
    commit()
    report = check(base)
    assert report["release_allowed"], report
    assert report["contracts"][0]["minimum_bump"] == "patch"
    assert report["contracts"][0]["sla"]["status"] == "passed"


def add_major(root):
    folder = root / "contracts/orders/v2"
    shutil.copytree(root / "contracts/orders/v1", folder)
    data = load(folder / "manifest.yaml")
    data["manifest_version"] = "2.0.0"
    data["predecessor"] = {"product": "orders/orders", "version": "1.0.0"}
    dump(folder / "manifest.yaml", data)
    return folder


@pytest.mark.parametrize("updates", [
    {"freshness.max_age": "P1D"}, {"availability.target": "90%"},
    {"retention.prod.duration": "P1D"},
])
def test_separate_major_can_weaken_known_sla_and_preserves_old_contract(sla_history, updates):
    root, _, base, commit, _, change, check = sla_history
    add_major(root)
    change(updates, version="2.0.0", major=2)
    commit()
    report = check(base)
    assert report["release_allowed"], report
    item = report["contracts"][0]
    assert item["lifecycle"] == "new_major" and item["sla"]["minimum_bump"] == "major"
    assert {r["release"]["version"] for r in report["candidate_releases"]} == {"2.0.0"}
    assert load(root / "contracts/orders/v1/manifest.yaml")["manifest_version"] == "1.0.0"
    assert load(root / "consumers.yml")["consumers"][0]["version"] == "1.0.0"
    assert not report["consumer_migrations"]


@pytest.mark.parametrize("new_major", [False, True])
@pytest.mark.parametrize("updates", [
    {"freshness.timestamp_field": "different_time"}, {"quality.max_dlq_rate_percent": 10},
    {"retention.prod.duration": "P2556D"}, {"version": "2.0.0"},
])
def test_unknown_and_unordered_changes_are_not_approved_even_in_new_major(sla_history, updates, new_major):
    root, _, base, commit, _, change, check = sla_history
    if new_major:
        add_major(root)
    change(updates, version="2.0.0" if new_major else "1.0.1", major=2 if new_major else 1)
    commit()
    report = check(base)
    assert report["status"] == "cannot_validate" and not report["release_allowed"], report
    assert report["contracts"][0]["sla"]["status"] == "cannot_validate"
    assert report["contracts"][0]["suggested_version"] is None


def test_stronger_promise_cannot_hide_another_weaker_promise(sla_history):
    _, _, base, commit, _, change, check = sla_history
    change({"freshness.max_age": "PT1M", "availability.target": "90%"}, version="1.1.0")
    commit()
    report = check(base)
    assert not report["release_allowed"] and report["contracts"][0]["minimum_bump"] == "major"
    assert {c["state"] for c in report["contracts"][0]["sla"]["changes"]} == {"strengthened", "weakened"}


def test_accumulated_sla_changes_use_publication_not_mr_base(sla_history):
    root, _, published, commit, _, change, check = sla_history
    change({"freshness.max_age": "P1D"}, version="1.0.0")
    base = commit("earlier unpublished worsening")
    change({}, version="1.0.1")
    commit("current MR only proposes a PATCH number")
    report = check(base)
    assert not report["release_allowed"] and report["contracts"][0]["minimum_bump"] == "major"
    assert report["comparison"]["base_commit"] == base
    assert published in report["contracts"][0]["sla"]["old_source"]
    assert load(root / "contracts/orders/v1/manifest.yaml")["manifest_version"] == "1.0.1"


@pytest.mark.parametrize("direct", [False, True])
@pytest.mark.parametrize("command", ["check-release", "check-version", "suggest-version", "analyze-impact"])
def test_all_git_commands_recompute_sla_requirements(sla_history, command, direct):
    root, _, base, commit, _, change, _ = sla_history
    change({"freshness.max_age": "P1D"})
    commit()
    output = root / "report.json"
    output.write_text('{"status":"passed"}')
    modules = {"check-release": "check_release", "check-version": "check_version_bump",
               "suggest-version": "suggest_version", "analyze-impact": "analyze_impact"}
    module = "dpm.validators." + modules[command] if direct else "dpm.cli"
    prefix = [] if direct else [command]
    result = subprocess.run([sys.executable, "-m", module, *prefix, "--repo-path", str(root),
        "--base-ref", base, "--head-ref", "HEAD", "--base-path", "contracts", "--registry-path", "models",
        "--published-repo", str(root), "--consumer-registry", "consumers.yml", "--output", str(output)],
        capture_output=True, text=True)
    assert result.returncode == 1 and "Traceback" not in result.stdout + result.stderr
    report = json.loads(output.read_text())
    assert report["status"] == "failed" and not report["release_allowed"]
    assert report["contracts"][0]["sla"]["minimum_bump"] == "major"
    if command == "suggest-version":
        assert report["suggestions"][0]["sla"]["minimum_bump"] == "major"
    if command == "analyze-impact":
        assert report["assessments"][0]["sla"]["minimum_bump"] == "major"
        assert report["assessments"][0]["notification_required"]


@pytest.mark.parametrize("full", [False, True])
@pytest.mark.parametrize("sla_history", [{"publish_initial": False, "empty_consumers": True}], indirect=True)
def test_invalid_first_release_is_rejected_in_narrow_and_full_checks(sla_history, full):
    _, _, base, commit, _, change, check = sla_history
    change({"availability.target": None}, version="1.0.0")
    commit()
    report = check(base, full=full)
    assert report["status"] == "cannot_validate" and not report["release_allowed"]
    assert report["contracts"][0]["sla"]["status"] == "cannot_validate"


@pytest.mark.parametrize("sla_history", [{"initial": {"availability.target": None}}], indirect=True)
def test_pinned_sla_uses_its_own_source_even_when_current_is_valid(sla_history):
    _, git, _, commit, publish, change, check = sla_history
    change({"availability.target": "99.9%"})
    baseline = commit("valid current version beside legacy invalid pin")
    publish()
    git("commit", "--allow-empty", "-m", "recheck")
    report = check(baseline)
    assert report["status"] == "cannot_validate" and not report["contracts"]
    current = next(c for c in report["checks"] if "branch_id" in c and c["branch_id"]["kind"] == "data_product")
    pinned = next(c for c in report["checks"] if c.get("consumer") == "reporting")
    assert current["status"] == "passed" and pinned["status"] == "cannot_validate"
    assert any(f["check"] == "sla_profile" for f in pinned["findings"])


def test_canonical_without_sla_remains_not_applicable(sla_history):
    root, _, base, commit, _, _, check = sla_history
    path = root / "models/order/v1/manifest.yaml"
    data = load(path)
    data["manifest_version"] = "1.0.1"
    data["metadata"]["description"] += " Clarified."
    dump(path, data)
    commit()
    report = check(base)
    assert report["release_allowed"], report
    assert report["contracts"][0]["sla"]["status"] == "not_applicable"


def test_removing_required_sla_still_fails_in_new_major(sla_history):
    root, _, base, commit, _, _, check = sla_history
    folder = add_major(root)
    data = load(folder / "manifest.yaml")
    del data["sla"]
    dump(folder / "manifest.yaml", data)
    commit()
    report = check(base)
    assert not report["release_allowed"] and report["status"] == "failed"
    assert report["contracts"][0]["sla"]["minimum_bump"] == "major"
    assert any(f["check"] == "structure" for c in report["checks"] for f in c["findings"])


def test_sla_major_exception_does_not_allow_removing_the_supported_predecessor(sla_history):
    root, _, base, commit, _, change, check = sla_history
    add_major(root)
    change({"freshness.max_age": "P1D"}, version="2.0.0", major=2)
    shutil.rmtree(root / "contracts/orders/v1")
    commit()
    report = check(base)
    assert report["status"] == "failed" and not report["release_allowed"]
    assert any(f["code"] == "branch_removed" for c in report["contracts"] for f in c["findings"])


def test_sla_filename_change_cannot_hide_an_unsupported_condition(sla_history):
    root, _, base, commit, _, change, check = sla_history
    change({"freshness.timestamp_field": "different_time"})
    folder = root / "contracts/orders/v1"
    (folder / "sla.yml").rename(folder / "new-agreement.yaml")
    data = load(folder / "manifest.yaml")
    data["sla"]["file"] = "new-agreement.yaml"
    dump(folder / "manifest.yaml", data)
    commit()
    report = check(base)
    assert report["status"] == "cannot_validate" and not report["release_allowed"]


def test_invalid_current_sla_is_checked_when_nothing_needs_publication(sla_history):
    _, git, _, commit, publish, change, check = sla_history
    change({"availability.target": None})
    base = commit("legacy invalid current snapshot")
    publish()
    git("commit", "--allow-empty", "-m", "recheck")
    report = check(base)
    assert report["status"] == "cannot_validate" and not report["contracts"]
    current = next(c for c in report["checks"] if "branch_id" in c and c["branch_id"]["kind"] == "data_product")
    pinned = next(c for c in report["checks"] if c.get("consumer") == "reporting")
    assert current["status"] == "cannot_validate" and pinned["status"] == "passed"


@pytest.mark.parametrize("changed", [False, True])
@pytest.mark.parametrize("sla_history", [{"opaque": True}], indirect=True)
def test_opaque_sla_is_preserved_but_not_automatically_classified(sla_history, changed):
    root, _, base, commit, _, _, check = sla_history
    folder = root / "contracts/orders/v1"
    data = load(folder / "manifest.yaml")
    data["manifest_version"] = "1.0.1"
    data["metadata"]["description"] += " Clarified."
    dump(folder / "manifest.yaml", data)
    if changed:
        path = folder / "agreement.md"
        path.write_text(path.read_text().replace("99.9%", "10%"))
    commit()
    report = check(base)
    assert report["release_allowed"] == (not changed), report
    assert report["status"] == ("cannot_validate" if changed else "passed")


@pytest.mark.parametrize("value", [
    pytest.param("2020-02-31", id="invalid-date"),
    pytest.param("9" * 5000, id="integer-limit"),
    pytest.param("[" * 600 + "0" + "]" * 600, id="nesting-limit"),
])
def test_malformed_yaml_scalar_or_depth_is_a_typed_cli_refusal(sla_history, value):
    root, _, base, commit, _, change, _ = sla_history
    change({})
    path = root / "contracts/orders/v1/sla.yml"
    path.write_text(path.read_text() + "\ncustom: " + value + "\n")
    commit()
    output = root / "report.json"
    output.write_text('{"status":"passed"}')
    result = subprocess.run([sys.executable, "-m", "dpm.cli", "check-release", "--repo-path", str(root),
        "--base-ref", base, "--head-ref", "HEAD", "--base-path", "contracts", "--registry-path", "models",
        "--published-repo", str(root), "--consumer-registry", "consumers.yml", "--output", str(output)],
        capture_output=True, text=True)
    assert result.returncode == 1
    assert "Traceback" not in result.stdout + result.stderr
    assert json.loads(output.read_text())["status"] == "cannot_validate"


@pytest.mark.parametrize("full", [False, True])
@pytest.mark.parametrize("new_major", [False, True])
def test_removed_required_sla_has_no_version_recommendation(sla_history, full, new_major):
    root, _, base, commit, _, change, check = sla_history
    folder = add_major(root) if new_major else root / "contracts/orders/v1"
    if not new_major:
        change({})
    data = load(folder / "manifest.yaml")
    del data["sla"]
    dump(folder / "manifest.yaml", data)
    commit()
    report = check(base, full=full)
    assert report["status"] != "passed" and not report["release_allowed"]
    assert report["contracts"][0]["suggested_version"] is None


@pytest.mark.parametrize("direct", [False, True])
@pytest.mark.parametrize("scenario", ["removed_same_major", "removed_new_major", "unknown_sla"])
def test_suggestion_refusal_does_not_recommend_a_bump(sla_history, direct, scenario):
    root, _, base, commit, _, change, _ = sla_history
    folder = add_major(root) if scenario == "removed_new_major" else root / "contracts/orders/v1"
    if scenario != "removed_new_major":
        change({"freshness.timestamp_field": "different_time"} if scenario == "unknown_sla" else {})
    if scenario.startswith("removed"):
        data = load(folder / "manifest.yaml")
        del data["sla"]
        dump(folder / "manifest.yaml", data)
    commit()
    output = root / "suggestion.json"
    module = "dpm.validators.suggest_version" if direct else "dpm.cli"
    prefix = [] if direct else ["suggest-version"]
    result = subprocess.run([sys.executable, "-m", module, *prefix, "--repo-path", str(root),
        "--base-ref", base, "--head-ref", "HEAD", "--base-path", "contracts", "--registry-path", "models",
        "--published-repo", str(root), "--consumer-registry", "consumers.yml", "--output", str(output)],
        capture_output=True, text=True)
    assert result.returncode == 1
    report = json.loads(output.read_text())
    item = report["suggestions"][0]
    assert item["suggested_version"] is None and item["bump_type"] is None
    assert not item["requires_separate_major"] and report["bump_required"] == 0
    assert report["suggestions_unavailable"] == 1
    assert "None (" not in result.stdout


@pytest.mark.parametrize("direct", [False, True])
def test_unclassified_sla_impact_does_not_claim_patch(sla_history, direct):
    root, _, base, commit, _, change, _ = sla_history
    change({"freshness.timestamp_field": "different_time"})
    commit()
    output = root / "impact.json"
    module = "dpm.validators.analyze_impact" if direct else "dpm.cli"
    prefix = [] if direct else ["analyze-impact"]
    result = subprocess.run([sys.executable, "-m", module, *prefix, "--repo-path", str(root),
        "--base-ref", base, "--head-ref", "HEAD", "--base-path", "contracts", "--registry-path", "models",
        "--published-repo", str(root), "--consumer-registry", "consumers.yml", "--output", str(output)],
        capture_output=True, text=True)
    assert result.returncode == 1
    report = json.loads(output.read_text())
    item = report["assessments"][0]
    assert item["minimum_bump"] is None and item["change_type"] == "unclassified"
    assert item["risk_level"] == "unknown" and item["notification_required"]
