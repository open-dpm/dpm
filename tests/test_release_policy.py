"""Release decisions use real Git snapshots, declared meaning and exact pins."""

import copy
import json
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

from dpm import semantics, versioning
from dpm.comparison import Catalog, ChangeSet, Contract, Version
from dpm.dependencies import ReleaseId
from dpm.lib.inputs import InputError, UnsupportedInput
from dpm.release import ReleaseDecision
from dpm.release_history import HISTORY_PREFIX, release_descriptor, release_ref
from dpm.sources import GitSource


def load(path):
    return yaml.safe_load(path.read_text())


def dump(path, value):
    path.write_text(yaml.safe_dump(value, sort_keys=False))


@pytest.fixture
def release_history(git_repo, repo_root):
    root, git = git_repo
    shutil.copytree(repo_root / "demo/contracts/orders/v1", root / "demo/contracts/orders/v1")
    (root / "demo/consumers.yml").write_text((repo_root / "demo/consumers.yml").read_text())
    shutil.copytree(repo_root / "examples/canonical", root / "models")
    shutil.copyfile(repo_root / "demo/dpm-policy.yaml", root / "dpm-policy.yaml")
    consumers = root / "demo/consumers.yml"
    data = load(consumers)
    data["consumers"][1]["version"] = "1.0.0"
    dump(consumers, data)

    def checkpoint(message="change"):
        git("add", "-A")
        git("commit", "-m", message)
        return git("rev-parse", "HEAD")

    base = checkpoint("supported v1")
    return root, git, base, checkpoint


def decision(history, *, full=True, head="HEAD", registries=True):
    root, _, base, _ = history
    publish_base(history)
    comparison = ChangeSet(root, base, head, "demo/contracts", "models")
    return ReleaseDecision(
        comparison,
        full=full,
        published_repo=root if registries else None,
        consumer_registry="demo/consumers.yml" if registries else None,
    ).evaluate()


def candidate(history, version="1.0.1"):
    root = history[0]
    folder = root / "demo/contracts/orders/v1"
    path = folder / "manifest.yaml"
    data = load(path)
    data["manifest_version"] = version
    dump(path, data)
    return folder


def publish(history, path, ref="HEAD"):
    """Model an already accepted publication in this disposable test repository."""
    root, git, _, _ = history
    contract = Contract.load(GitSource(root, ref), Path(path))
    descriptor = release_descriptor(contract, canonical_root="models")
    identity = ReleaseId.parse(descriptor["release"], "fixture")
    git("-c", "tag.gpgsign=false", "tag", "-a", release_ref(identity).removeprefix("refs/tags/"),
        "-m", json.dumps(descriptor), descriptor["source_commit"])


def publish_base(history):
    """Fixture-only bootstrap: tests explicitly choose which base was published.

    Production never infers published history from an MR base. Accumulated
    changes and previously absent branches are covered in test_published_workflow.
    """
    root, git, base, _ = history
    if git("for-each-ref", "--format=%(refname)", HISTORY_PREFIX):
        return
    catalog = Catalog(GitSource(root, base), "demo/contracts", "models", allow_missing_roots=True)
    for contract in catalog.contracts.values():
        publish(history, contract.path, base)


def codes(report):
    return {finding["code"] for finding in report["findings"]} | {
        finding["code"]
        for item in report["contracts"] + report["checks"]
        for finding in item["findings"]
    }


def cli_result(history, command="check-release", module="dpm.cli"):
    root, _, base, _ = history
    publish_base(history)
    output = root / "release-result.json"
    output.write_text('{"status":"passed"}')
    args = [command] if module == "dpm.cli" else []
    args += [
        "--repo-path",
        str(root),
        "--base-ref",
        base,
        "--head-ref",
        "HEAD",
        "--base-path",
        "demo/contracts",
        "--registry-path",
        "models",
        "--published-repo",
        str(root),
        "--consumer-registry",
        "demo/consumers.yml",
        "--output",
        str(output),
    ]
    result = subprocess.run([sys.executable, "-m", module, *args], capture_output=True, text=True)
    assert "Traceback" not in result.stdout + result.stderr
    return result.returncode, json.loads(output.read_text())


def add_v2(history, repo_root, *, migrate=False):
    root = history[0]
    shutil.copytree(repo_root / "demo/contracts/orders/v2", root / "demo/contracts/orders/v2")
    if migrate:
        shutil.copyfile(repo_root / "demo/consumers.yml", root / "demo/consumers.yml")


def test_separate_major_retains_exact_v1_and_reports_both_pins(release_history, repo_root):
    add_v2(release_history, repo_root)
    head = release_history[3]("propose v2 before any consumer migration")
    # Neither local files nor the invoking directory is an input to the decision.
    shutil.rmtree(release_history[0] / "demo")
    shutil.rmtree(release_history[0] / "models")
    result = decision(release_history)
    assert result["status"] == "passed", result
    assert result["release_allowed"]
    item = result["contracts"][0]
    assert item["lifecycle"] == "new_major"
    assert item["semantics"]["state"] == "preserved"
    assert item["compatibility"]["status"] == "not_applicable"
    assert {pin["version"] for pin in item["consumers"]["registered"]} == {"1.0.0"}
    assert result["consumer_migrations"] == []
    assert any(r["product"] == "orders/orders" and r["version"] == "1.0.0"
               for r in result["published_history"]["releases"])
    assert result["registries"]["head_consumers"]["revision"] == head


@pytest.mark.parametrize(
    "change,version,minimum,expected",
    [
        ("metadata", "1.0.1", "patch", "passed"),
        ("sla", "1.0.1", "patch", "passed"),
        ("optional", "1.0.1", "minor", "failed"),
        ("optional", "1.1.0", "minor", "passed"),
        ("required", "1.1.0", "major", "failed"),
        ("default", "1.1.0", "major", "failed"),
        ("remove", "1.9.0", "major", "failed"),
        ("scale", "1.1.0", "major", "failed"),
        ("time", "1.1.0", "major", "failed"),
        ("grain", "1.1.0", "major", "failed"),
        ("no_bump", "1.0.0", "patch", "failed"),
        ("version_only", "1.0.1", "patch", "failed"),
        ("formatting", "1.0.1", "patch", "passed"),
    ],
)
def test_changed_contents_determine_minimum_not_the_upstream_label(
    release_history, change, version, minimum, expected
):
    folder = candidate(release_history, version)
    path = folder / "manifest.yaml"
    if change in ("metadata", "no_bump"):
        data = load(path)
        data["metadata"]["description"] += " Clarified."
        dump(path, data)
    elif change == "formatting":
        path.write_text(path.read_text() + "\n# Clarified documentation\n")
    elif change == "sla":
        path = folder / "sla.yml"
        path.write_text(path.read_text() + "\n# Service agreement clarification\n")
    elif change in ("optional", "required", "default", "remove"):
        path = folder / "schema.avsc"
        data = json.loads(path.read_text())
        if change == "optional":
            data["fields"].append({"name": "note", "type": ["null", "string"], "default": None})
        elif change == "required":
            data["fields"].append({"name": "note", "type": "string"})
        elif change == "default":
            next(f for f in data["fields"] if f["name"] == "total_amount")["default"] = "\u0000"
        else:
            data["fields"] = [f for f in data["fields"] if f["name"] != "total_amount"]
        path.write_text(json.dumps(data))
    elif change in ("scale", "time", "grain"):
        path = folder / "semantics.yml"
        data = load(path)
        if change == "scale":
            data["measurements"]["total_amount"]["scale"] = "0.01"
        else:
            data["interpretation"]["time_basis" if change == "time" else "grain"] = (
                "none" if change == "time" else "one row per customer"
            )
        dump(path, data)
    release_history[3]()
    result = decision(release_history)
    assert result["status"] == expected, result
    assert result["contracts"][0]["minimum_bump"] == minimum
    assert result["release_allowed"] == (expected == "passed")
    if change == "default":
        assert result["contracts"][0]["compatibility"]["status"] == "compatible"
        assert "requires_new_major" in codes(result)
    if change == "version_only":
        assert "version_only" in codes(result)


@pytest.mark.parametrize(
    "mutation",
    [
        "no_predecessor",
        "wrong_predecessor",
        "removed_v1",
        "retired_v1",
        "scale",
        "policy_removed",
        "policy_replaced",
        "version_only",
        "new_major_retired",
    ],
)
def test_new_major_cannot_bypass_support_or_canonical_requirements(
    release_history, repo_root, mutation
):
    root = release_history[0]
    add_v2(release_history, repo_root)
    folder = root / "demo/contracts/orders/v2"
    if mutation == "version_only":
        shutil.copytree(root / "demo/contracts/orders/v1", folder, dirs_exist_ok=True)
        path = folder / "manifest.yaml"
        data = load(path)
        data["manifest_version"] = "2.0.0"
        data["predecessor"] = {"product": "orders/orders", "version": "1.0.0"}
        dump(path, data)
    elif mutation == "new_major_retired":
        path = folder / "manifest.yaml"
        data = load(path)
        data["status"] = "retired"
        dump(path, data)
    elif mutation in ("no_predecessor", "wrong_predecessor", "policy_removed", "policy_replaced"):
        path = folder / "manifest.yaml"
        data = load(path)
        if mutation == "no_predecessor":
            del data["predecessor"]
        elif mutation == "wrong_predecessor":
            data["predecessor"]["version"] = "1.9.0"
        elif mutation == "policy_removed":
            del data["metadata"]["conforms_to"]
        else:
            data["metadata"]["conforms_to"] = [{"entity": "customer@1"}]
        dump(path, data)
    elif mutation == "removed_v1":
        shutil.rmtree(root / "demo/contracts/orders/v1")
    elif mutation == "retired_v1":
        path = root / "demo/contracts/orders/v1/manifest.yaml"
        data = load(path)
        data["status"] = "retired"
        dump(path, data)
    else:
        path = folder / "semantics.yml"
        data = load(path)
        data["measurements"]["amount"]["scale"] = "0.01"
        dump(path, data)
    release_history[3]()
    result = decision(release_history)
    assert result["status"] != "passed", result
    assert not result["release_allowed"]


def test_registry_only_transition_keeps_provider_version_and_digest(release_history, repo_root):
    add_v2(release_history, repo_root, migrate=False)
    base = release_history[3]("v2 available before transition")
    publish_base(release_history)
    publish(release_history, "demo/contracts/orders/v2/manifest.yaml", base)
    path = release_history[0] / "demo/consumers.yml"
    data = load(path)
    data["consumers"][1]["version"] = "2.0.0"
    dump(path, data)
    release_history[3]("consumer transition only")
    history = (release_history[0], release_history[1], base, release_history[3])
    result = decision(history)
    assert result["status"] == "passed", result
    assert result["contracts"] == [] and result["operation"] == "consumer_transition"
    assert not result["release_allowed"] and result["transition_allowed"]
    assert {r["version"] for r in result["published_history"]["releases"]
            if r["kind"] == "data_product"} == {"1.0.0", "2.0.0"}



def test_noop_is_not_release_permission(release_history):
    result = decision(release_history, head=release_history[2])
    assert result["status"] == "passed", result
    assert result["operation"] == "no_release_changes"
    assert not result["release_allowed"] and not result["transition_allowed"]


@pytest.mark.parametrize(
    "mutation",
    ["remove", "product_changed", "empty", "missing", "range", "duplicate", "absent_release"],
)
def test_consumer_registry_never_becomes_an_empty_success(release_history, mutation):
    folder = candidate(release_history)
    path = folder / "manifest.yaml"
    data = load(path)
    data["metadata"]["description"] += " clarified"
    dump(path, data)
    path = release_history[0] / "demo/consumers.yml"
    data = load(path)
    if mutation == "remove":
        data["consumers"].pop()
    elif mutation == "product_changed":
        # The other product really resolves, so the stable-ID rule is reached.
        target = release_history[0] / "demo/contracts/other/v1"
        shutil.copytree(release_history[0] / "demo/contracts/orders/v1", target)
        manifest = load(target / "manifest.yaml")
        manifest["metadata"]["namespace"] = "other"
        dump(target / "manifest.yaml", manifest)
        schema = json.loads((target / "schema.avsc").read_text())
        schema["namespace"] = "other.orders"
        (target / "schema.avsc").write_text(json.dumps(schema))
        manifest["manifest_version"] = "1.0.0"
        dump(target / "manifest.yaml", manifest)
        release_history[3]("other provider available")
        publish_base(release_history)
        publish(release_history, "demo/contracts/other/v1/manifest.yaml")
        data["consumers"][1]["product"] = "other/orders"
    elif mutation == "empty":
        data["consumers"] = []
    elif mutation == "range":
        data["consumers"][0]["version"] = "^1.0.0"
    elif mutation == "duplicate":
        data["consumers"].append(copy.deepcopy(data["consumers"][0]))
    elif mutation == "absent_release":
        data["consumers"][0]["version"] = "1.2.3"
    if mutation == "missing":
        path.unlink()
    else:
        dump(path, data)
    release_history[3]()
    exit_code, result = cli_result(release_history)
    assert exit_code == 1 and result["status"] == "cannot_validate", result
    assert not result.get("release_allowed", False)
    if mutation in ("remove", "empty", "product_changed"):
        assert "missing_pin" in codes(result)
        if mutation == "product_changed":
            assert any("cannot change product identity" in f["message"] for f in result["findings"])
    else:
        expected = {
            "range": "identity",
            "duplicate": "consumer_registry",
            "absent_release": "release_resolution",
            "missing": "read",
        }[mutation]
        assert result["errors"][0]["stage"] == expected, result


@pytest.mark.parametrize(
    "old,new,level,valid",
    [
        ("1.0.0-alpha.1", "1.0.0", "patch", True),
        ("1.0.0-alpha.2", "1.0.0-alpha.10", "patch", True),
        ("1.0.0-beta", "1.0.0-alpha", "patch", False),
        ("1.0.0", "1.0.0+build.2", "patch", False),
        ("1.0.0+build.1", "1.0.0+build.2", "patch", False),
        ("1.0.0", "1.0.1", "minor", False),
        ("1.0.0", "1.1.0", "minor", True),
        ("1.0.0", "1.1.1", "minor", False),
        ("1.0.0", "2.0.1", "major", False),
        ("1.0.0", "2.0.0", "major", True),
    ],
)
def test_full_semver_precedence_and_required_resets(old, new, level, valid):
    assert (
        versioning.check(Version.parse(old, "test"), Version.parse(new, "test"), level)[0] == valid
    )


@pytest.mark.parametrize("scale", ["0", "-1", "1e2", 1, True, "01", "NaN", "Infinity"])
def test_measurement_scale_does_not_guess_or_coerce(scale):
    with pytest.raises(InputError):
        semantics.measurements(
            {"amount": {"unit": "currency", "scale": scale, "currency_field": "currency"}},
            None,
            "test",
        )


def test_exact_scale_normalisation_without_decimal_context_rounding():
    scale = "1.12345678901234567890123456789012345678900"
    result, errors = semantics.measurements(
        {"amount": {"unit": "currency", "scale": scale, "currency_field": "currency"}}, None, "test"
    )
    assert not errors and result["amount"]["scale"] == scale[:-2]


@pytest.mark.parametrize(
    "mutation",
    [
        "unknown_version",
        "unknown_unit",
        "missing_amount",
        "bad_amount_type",
        "missing_currency",
        "nullable_currency",
        "time",
        "hint",
    ],
)
def test_structured_semantics_profile_and_schema_references(repo_root, mutation):
    data = load(repo_root / "demo/contracts/orders/v1/semantics.yml")
    fields = {
        "total_amount": "double",
        "currency": "string",
        "placed_at": {"type": "long", "logicalType": "timestamp-millis"},
    }
    if mutation == "unknown_version":
        data["version"] = "9.0"
    elif mutation == "unknown_unit":
        data["measurements"]["total_amount"]["unit"] = "metres"
    elif mutation == "missing_amount":
        del fields["total_amount"]
    elif mutation == "bad_amount_type":
        fields["total_amount"] = fields["placed_at"]
    elif mutation == "missing_currency":
        del fields["currency"]
    elif mutation == "nullable_currency":
        fields["currency"] = ["null", "string"]
    elif mutation == "time":
        data["interpretation"]["time_basis"] = "absent"
    else:
        data["ai_hints"]["default_time_field"] = "absent"
    if mutation in ("unknown_version", "unknown_unit"):
        with pytest.raises(UnsupportedInput):
            semantics.parse(yaml.safe_dump(data), fields, "test")
    else:
        assert semantics.parse(yaml.safe_dump(data), fields, "test").errors


@pytest.mark.parametrize("confirmation", ["none", "wrong_base", "wrong_scale", "valid"])
def test_unknown_units_need_exact_base_declaration(release_history, confirmation):
    root, git, _, checkpoint = release_history
    path = root / "demo/contracts/orders/v1/semantics.yml"
    data = load(path)
    data["version"] = "1.0"
    del data["measurements"]
    dump(path, data)
    # Establish an actual old release with unknown units.
    base = checkpoint("legacy unknown units")
    history = root, git, base, checkpoint
    folder = candidate(history)
    data["version"] = "1.1"
    data["measurements"] = {
        "total_amount": {"unit": "currency", "scale": "1", "currency_field": "currency"}
    }
    dump(path, data)
    manifest = folder / "manifest.yaml"
    current = load(manifest)
    if confirmation != "none":
        current["semantic_confirmation"] = {
            "from": {
                "product": "orders/orders",
                "version": "0.9.0" if confirmation == "wrong_base" else "1.0.0",
            },
            "rationale": "Owner confirms the meaning of the previous contract; no data inspected",
            "previous_measurements": copy.deepcopy(data["measurements"]),
        }
        if confirmation == "wrong_scale":
            current["semantic_confirmation"]["previous_measurements"]["total_amount"]["scale"] = (
                "0.01"
            )
        dump(manifest, current)
    checkpoint()
    result = decision(history)
    assert result["status"] == ("passed" if confirmation == "valid" else "cannot_validate"), result
    if confirmation == "valid":
        meaning = result["contracts"][0]["semantics"]
        assert (
            meaning["state"] == "confirmed_by_declaration"
            and not meaning["confirmation_is_observed_data"]
        )
        assert result["contracts"][0]["minimum_bump"] == "patch"


def test_known_units_cannot_be_lost_or_redefined_by_confirmation(release_history):
    folder = candidate(release_history, "1.1.0")
    path = folder / "semantics.yml"
    data = load(path)
    del data["measurements"]
    data["version"] = "1.0"
    dump(path, data)
    release_history[3]()
    result = decision(release_history)
    assert result["status"] != "passed"
    assert any(
        c["state"] == "known_to_unknown" for c in result["contracts"][0]["semantics"]["changes"]
    )


@pytest.mark.parametrize(
    "refs",
    [
        None,
        {},
        {"entity": "order@1"},
        [{"entity": "order@1", "rename": None}],
        [{"entity": "order@1", "rename": []}],
        [{"entity": "order@1", "rename": {"total_amount": "missing"}}],
        [{"entity": "order@1", "rename": {"order_id": "customer_id"}}],
    ],
)
def test_malformed_or_noninjective_conformance_never_passes(release_history, refs):
    folder = candidate(release_history)
    path = folder / "manifest.yaml"
    data = load(path)
    data["metadata"]["conforms_to"] = refs
    dump(path, data)
    release_history[3]()
    exit_code, result = cli_result(release_history)
    assert exit_code == 1 and not result.get("release_allowed", False), result
    if not isinstance(refs, list) or not isinstance(refs[0].get("rename"), dict):
        assert result["status"] == "cannot_validate"
        assert result["errors"][0]["stage"] == "shape"
        assert "conforms_to" in result["errors"][0]["source"]
    else:
        assert result["status"] in ("failed", "cannot_validate")
        assert codes(result) & {"conformance_invalid_rename", "conformance_noninjective_rename"}
        assert any(
            f["status"] == "failed" and f["check"] == "conformance"
            for item in result["checks"]
            for f in item["findings"]
        )


def test_cli_installed_paths_recompute_after_forged_classification(
    release_history, repo_root, tmp_path
):
    folder = candidate(release_history, "1.9.0")
    path = folder / "semantics.yml"
    data = load(path)
    data["measurements"]["total_amount"]["scale"] = "0.01"
    dump(path, data)
    release_history[3]()
    root, _, base, _ = release_history
    publish_base(release_history)
    args = [
        "--repo-path",
        str(root),
        "--base-ref",
        base,
        "--head-ref",
        "HEAD",
        "--base-path",
        "demo/contracts",
        "--registry-path",
        "models",
    ]
    upstream = tmp_path / "upstream.json"
    result = subprocess.run(
        [sys.executable, "-m", "dpm.cli", "breaking-changes", *args, "--output", str(upstream)],
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stderr
    data = json.loads(upstream.read_text())
    for change in data["changes"]:
        change["change_type"] = "patch"
    upstream.write_text(json.dumps(data))
    for command in ["check-version", "suggest-version", "analyze-impact", "check-release"]:
        out = tmp_path / f"{command}.json"
        result = subprocess.run(
            [
                sys.executable,
                "-m",
                "dpm.cli",
                command,
                *args,
                "--breaking-changes-file",
                str(upstream),
                "--published-repo",
                str(root),
                "--consumer-registry",
                "demo/consumers.yml",
                "--output",
                str(out),
            ],
            capture_output=True,
            text=True,
        )
        assert result.returncode == 1, result.stdout + result.stderr
        report = json.loads(out.read_text())
        assert report["status"] != "passed" and not report["release_allowed"]
        assert "requires_new_major" in codes(report)


@pytest.mark.parametrize("confirmation", [False, True])
def test_adding_canonical_mapping_does_not_hide_old_unknown_units(release_history, confirmation):
    root, git, _, checkpoint = release_history
    folder = root / "demo/contracts/orders/v1"
    path = folder / "manifest.yaml"
    original = load(path)
    legacy = copy.deepcopy(original)
    del legacy["metadata"]["conforms_to"]
    dump(path, legacy)
    meaning = load(folder / "semantics.yml")
    old_meaning = copy.deepcopy(meaning)
    old_meaning["version"] = "1.0"
    del old_meaning["measurements"]
    dump(folder / "semantics.yml", old_meaning)
    base = checkpoint("unknown units before canonical declaration")
    history = root, git, base, checkpoint
    current = copy.deepcopy(original)
    current["manifest_version"] = "1.1.0"
    if confirmation:
        current["semantic_confirmation"] = {
            "from": {"product": "orders/orders", "version": "1.0.0"},
            "rationale": "Owner confirms base meaning",
            "previous_measurements": meaning["measurements"],
        }
    dump(path, current)
    dump(folder / "semantics.yml", meaning)
    checkpoint("add declaration and known unit")
    exit_code, result = cli_result(history)
    assert exit_code == (0 if confirmation else 1), result
    semantic = result["contracts"][0]["semantics"]
    assert semantic["changes"][0]["state"] == "unknown_to_known"
    assert semantic["state"] == ("confirmed_by_declaration" if confirmation else "unverified")
    assert result["release_allowed"] == confirmation


@pytest.mark.parametrize(
    "measurement_name,time_name,expected",
    [
        ("total_amount", "placed_at", "passed"),
        ("amount", "placed_at", "cannot_validate"),
        ("total_amount", "created_at", "cannot_validate"),
    ],
)
def test_crossmajor_confirmation_uses_base_names_and_types(
    release_history, repo_root, measurement_name, time_name, expected
):
    root, git, _, checkpoint = release_history
    old = root / "demo/contracts/orders/v1/semantics.yml"
    data = load(old)
    data["version"] = "1.0"
    del data["measurements"]
    del data["interpretation"]["time_basis"]
    dump(old, data)
    base = checkpoint("old unknown meaning")
    history = root, git, base, checkpoint
    add_v2(history, repo_root)
    folder = root / "demo/contracts/orders/v2"
    manifest = load(folder / "manifest.yaml")
    manifest["metadata"]["conforms_to"][0]["rename"].pop("created_at")
    manifest["semantic_confirmation"] = {
        "from": {"product": "orders/orders", "version": "1.0.0"},
        "rationale": "Owner describes the base release, with base field names",
        "previous_measurements": {
            measurement_name: {"unit": "currency", "scale": "1", "currency_field": "currency"}
        },
        "previous_interpretation": {"time_basis": time_name},
    }
    dump(folder / "manifest.yaml", manifest)
    schema = json.loads((folder / "schema.avsc").read_text())
    next(f for f in schema["fields"] if f["name"] == "placed_at")["name"] = "created_at"
    (folder / "schema.avsc").write_text(json.dumps(schema))
    data = load(folder / "semantics.yml")
    data["interpretation"]["time_basis"] = "created_at"
    data["ai_hints"]["default_time_field"] = "created_at"
    dump(folder / "semantics.yml", data)
    checkpoint("crossmajor physical rename and base confirmation")
    # The retained legacy v1 is unmeasured; isolate the shared version/meaning
    # decision from the demo's additional full-release unit requirement.
    exit_code, result = cli_result(history, "check-version")
    assert result["status"] == expected, result
    assert exit_code == (0 if expected == "passed" else 1)
    if expected == "passed":
        assert result["contracts"][0]["semantics"]["state"] == "confirmed_by_declaration"
    else:
        assert result["contracts"][0]["semantics"]["status"] == "cannot_validate"
    assert not result["release_allowed"]


def test_unmapped_crossmajor_rename_cannot_be_declared_a_new_measurement(
    release_history, repo_root
):
    root, git, _, checkpoint = release_history
    path = root / "demo/contracts/orders/v1/semantics.yml"
    meaning = load(path)
    meaning["version"] = "1.0"
    del meaning["measurements"]
    dump(path, meaning)
    base = checkpoint("unmeasured old amount")
    history = root, git, base, checkpoint
    add_v2(history, repo_root)
    folder = root / "demo/contracts/orders/v2"
    manifest = load(folder / "manifest.yaml")
    del manifest["metadata"]["conforms_to"]
    dump(folder / "manifest.yaml", manifest)
    checkpoint("rename without common canonical identity")
    exit_code, result = cli_result(history, "check-version")
    assert exit_code == 1 and result["status"] == "cannot_validate"
    semantic = result["contracts"][0]["semantics"]
    assert semantic["status"] == "cannot_validate" and any(
        "correspondence is unknown" in e for e in semantic["errors"]
    )


def test_archives_cannot_authorize_release(release_history):
    with pytest.raises(InputError, match="use --published-repo"):
        ReleaseDecision(ChangeSet(release_history[0], release_history[2], "HEAD", "demo/contracts", "models"),
                        release_catalog="demo/releases/catalog.yml", full=True)


@pytest.mark.parametrize("direct", [False, True])
@pytest.mark.parametrize("command,local", [
    ("check-release", False), ("check-version", False),
    ("suggest-version", False), ("analyze-impact", False),
    ("suggest-version", True), ("analyze-impact", True),
])
def test_removed_catalog_option_is_rejected_before_mode_or_report(
    tmp_path, repo_root, command, local, direct
):
    modules = {"check-release": "check_release", "check-version": "check_version_bump",
               "suggest-version": "suggest_version", "analyze-impact": "analyze_impact"}
    module = "dpm.validators." + modules[command] if direct else "dpm.cli"
    prefix = [] if direct else [command]
    report = tmp_path / "unbound.json"
    report.write_text('{"changes":[]}')
    output = tmp_path / "result.json"
    output.write_text('{"status":"passed"}')
    options = ["--local", "--manifest", str(repo_root / "examples/orders/orders/manifest.yaml")] if local else []
    result = subprocess.run([sys.executable, "-m", module, *prefix, *options,
        "--release-catalog", "old.yml", "--breaking-changes-file", str(report),
        "--output", str(output)], capture_output=True, text=True)
    assert result.returncode == 1 and "Traceback" not in result.stdout + result.stderr
    data = json.loads(output.read_text())
    assert data["status"] == "cannot_validate"
    assert data["errors"][0]["stage"] == "release_catalog_removed"


def test_missing_base_registry_does_not_prove_added_consumers(release_history):
    root, git, _, checkpoint = release_history
    path = root / "demo/consumers.yml"
    content = path.read_text()
    path.unlink()
    base = checkpoint("old registrations unknown")
    path.write_text(content)
    checkpoint("register consumers")
    exit_code, result = cli_result((root, git, base, checkpoint))
    assert exit_code == 1 and result["status"] == "cannot_validate"
    assert result["consumer_migrations"] == [] and not result["transition_allowed"]
    assert any("base consumer registry is unknown" in f["message"] for f in result["findings"])


@pytest.mark.parametrize("module", ["dpm.cli", "dpm.validators.suggest_version"])
def test_git_suggestion_needs_no_upstream_and_replaces_stale_json(release_history, module):
    folder = candidate(release_history)
    path = folder / "manifest.yaml"
    data = load(path)
    data["metadata"]["description"] += " clarified"
    dump(path, data)
    release_history[3]()
    exit_code, result = cli_result(release_history, "suggest-version", module)
    assert exit_code == 0 and result["status"] == "passed", result
    assert result["suggestions"][0]["suggested_version"] == "1.0.1"
    assert not result["release_allowed"]


@pytest.mark.parametrize("event", ["removed", "unsupported"])
def test_impact_keeps_known_pins_after_schema_or_lifecycle_failure(release_history, event):
    root = release_history[0]
    if event == "removed":
        shutil.rmtree(root / "demo/contracts/orders/v1")
    else:
        path = root / "demo/contracts/orders/v1/semantics.yml"
        data = load(path)
        data["version"] = "99.0"
        dump(path, data)
    release_history[3]()
    exit_code, result = cli_result(release_history, "analyze-impact")
    assert exit_code == 1 and result["status"] != "passed"
    assessment = result["assessments"][0]
    assert {c["id"] for c in assessment["affected_consumers"]} == {"reporting", "customer_service"}
    assert {c["id"] for c in assessment["base_consumers"]} == {"reporting", "customer_service"}
    assert assessment["notification_required"]
    if event == "removed":
        assert assessment["change_type"] == "breaking"


def test_supported_branch_cannot_retire_with_an_otherwise_valid_patch(release_history):
    folder = candidate(release_history)
    path = folder / "manifest.yaml"
    data = load(path)
    data["status"] = "retired"
    dump(path, data)
    release_history[3]()
    exit_code, result = cli_result(release_history)
    assert exit_code == 1 and "retirement_not_supported" in codes(result)
    assert not result["release_allowed"]


@pytest.mark.parametrize(
    "command", ["check-version", "suggest-version", "analyze-impact", "check-release"]
)
def test_new_commands_replace_success_on_unsupported_semantics(release_history, command):
    path = release_history[0] / "demo/contracts/orders/v1/semantics.yml"
    data = load(path)
    data["version"] = "99.0"
    dump(path, data)
    release_history[3]()
    exit_code, result = cli_result(release_history, command)
    assert exit_code == 1 and result["status"] == "unsupported", result
    assert not result.get("release_allowed", False)


@pytest.mark.parametrize("operation", ["noop", "migration"])
def test_full_cli_explicitly_distinguishes_recheck_and_transition(
    release_history, repo_root, operation
):
    history = release_history
    if operation == "migration":
        add_v2(history, repo_root, migrate=False)
        base = history[3]("v2 already available")
        publish_base(history)
        publish(history, "demo/contracts/orders/v2/manifest.yaml", base)
        shutil.copyfile(repo_root / "demo/consumers.yml", history[0] / "demo/consumers.yml")
        history[3]("only consumer pin changes")
        history = history[0], history[1], base, history[3]
    exit_code, result = cli_result(history)
    assert exit_code == 0 and result["status"] == "passed", result
    assert result["contracts"] == [] and not result["release_allowed"]
    assert result["transition_allowed"] == (operation == "migration")
    assert result["operation"] == (
        "consumer_transition" if operation == "migration" else "no_release_changes"
    )


def test_canonical_change_reports_registered_product_consumers(release_history):
    path = release_history[0] / "models/order/v1/manifest.yaml"
    data = load(path)
    data["manifest_version"] = "1.0.1"
    data["metadata"]["description"] += " clarified"
    dump(path, data)
    release_history[3]()
    exit_code, result = cli_result(release_history, "analyze-impact")
    assert exit_code == 0 and result["status"] == "passed", result
    assessment = result["assessments"][0]
    assert (
        assessment["manifest"] == "orders/orders"
        and assessment["change_type"] == "canonical_dependency_changed"
    )
    assert {c["id"] for c in assessment["affected_consumers"]} == {"reporting", "customer_service"}
    assert assessment["notification_required"]


def test_missing_published_source_is_unknown(release_history):
    with pytest.raises(InputError, match="provide --published-repo"):
        decision(release_history, registries=False)


def first_product_history(
    git_repo, repo_root, *, registered=False, canonical_changed=False, base_registry=True, head_registry=True
):
    root, git = git_repo
    shutil.copytree(repo_root / "examples/canonical", root / "models")
    shutil.copyfile(repo_root / "demo/dpm-policy.yaml", root / "dpm-policy.yaml")
    (root / "demo").mkdir()
    if base_registry:
        dump(root / "demo/consumers.yml", {"version": "1.0", "consumers": []})
    git("add", "-A")
    git("commit", "-m", "explicit empty registrations before first release")
    base = git("rev-parse", "HEAD")
    shutil.copytree(repo_root / "demo/contracts/orders/v1", root / "demo/contracts/orders/v1")
    if canonical_changed:
        model = root / "models/order/v1"
        canonical = load(model / "manifest.yaml")
        canonical["manifest_version"] = "1.0.1"
        canonical["metadata"]["description"] += " Clarified."
        dump(model / "manifest.yaml", canonical)
    pins = {"version": "1.0", "consumers": []}
    if registered:
        pins = load(repo_root / "demo/consumers.yml")
        pins["consumers"][1]["version"] = "1.0.0"
    if head_registry:
        dump(root / "demo/consumers.yml", pins)
    elif (root / "demo/consumers.yml").exists():
        (root / "demo/consumers.yml").unlink()
    def checkpoint(message="change"):
        git("add", "-A")
        git("commit", "-m", message)
        return git("rev-parse", "HEAD")
    checkpoint("first product release")
    return root, git, base, checkpoint


@pytest.mark.parametrize("registered", [False, True])
@pytest.mark.parametrize("canonical_changed", [False, True])
@pytest.mark.parametrize("command", ["check-release", "analyze-impact"])
def test_first_product_release_with_explicit_base_inventories(
    git_repo, repo_root, registered, canonical_changed, command
):
    history = first_product_history(
        git_repo, repo_root, registered=registered, canonical_changed=canonical_changed
    )
    exit_code, result = cli_result(history, command)
    if registered:
        assert exit_code == 1 and result["status"] == "cannot_validate", result
        assert result["errors"][0]["stage"] == "release_resolution"
        return  # A first candidate cannot be pinned before actual publication.
    assert exit_code == 0 and result["status"] == "passed", result
    assert result["release_allowed"] == (command == "check-release")
    item = next(i for i in result["contracts"] if i["kind"] == "data_product")
    assert item["lifecycle"] == "first_release"
    assert item["compatibility"]["status"] == "not_applicable"
    assert item["consumers"]["context_sufficient"]
    assert item["consumers"]["unregistered_consumers"] == "unknown"
    if not registered:
        assert item["consumers"]["registered"] == []
        assert item["consumers"]["risk"] == "unknown"
        assert not result["consumer_migrations"]
        if command == "analyze-impact":
            assert not result["assessments"][0]["notification_required"]


@pytest.mark.parametrize("which", ["base", "head"])
def test_first_release_still_needs_known_consumer_history(git_repo, repo_root, which):
    history = first_product_history(
        git_repo, repo_root, base_registry=which != "base", head_registry=which != "head"
    )
    exit_code, result = cli_result(history)
    assert exit_code == 1 and result["status"] != "passed", result
    assert not result.get("release_allowed", False)


@pytest.mark.parametrize("violation", ["owner", "unit"])
def test_empty_first_release_preserves_governance_and_corporate_checks(
    git_repo, repo_root, violation
):
    history = first_product_history(git_repo, repo_root)
    for folder in ["demo/contracts/orders/v1"]:
        path = history[0] / folder / ("manifest.yaml" if violation == "owner" else "semantics.yml")
        data = load(path)
        if violation == "owner":
            data["metadata"]["owner"] = {}
        else:
            data["measurements"]["total_amount"]["scale"] = "0.01"
        dump(path, data)
    history[3]("invalid first contract")
    exit_code, result = cli_result(history)
    assert exit_code == 1 and not result["release_allowed"], result
    assert "consumers_unknown" not in codes(result)
    assert ("canonical_unit_mismatch" if violation == "unit" else "owner_required") in codes(result)


def test_empty_registry_does_not_exempt_an_existing_product(release_history):
    history = release_history
    dump(history[0] / "demo/consumers.yml", {"version": "1.0", "consumers": []})
    base = history[3]("explicitly empty registry for existing product")
    history = history[0], history[1], base, history[3]
    folder = candidate(history)
    data = load(folder / "manifest.yaml")
    data["metadata"]["description"] += " Clarified."
    dump(folder / "manifest.yaml", data)
    history[3]()
    exit_code, result = cli_result(history)
    assert exit_code == 1 and "consumers_unknown" in codes(result)
    assert not result["release_allowed"]


def test_new_major_can_precede_its_first_consumer_migration(release_history, repo_root):
    add_v2(release_history, repo_root, migrate=False)
    release_history[3]()
    exit_code, result = cli_result(release_history)
    assert exit_code == 0 and result["release_allowed"], result
    consumers = result["contracts"][0]["consumers"]
    assert {pin["version"] for pin in consumers["registered"]} == {"1.0.0"}
    assert consumers["branch_registered"] == [] and consumers["context_sufficient"]
    exit_code, result = cli_result(release_history, "analyze-impact")
    assert exit_code == 0, result
    assert result["assessments"][0]["affected_consumers"] == []
    assert not result["assessments"][0]["notification_required"]


def test_moved_provider_keeps_identity_without_a_release(release_history):
    root = release_history[0]
    folder = root / "demo/contracts/orders/v1"
    moved = root / "demo/contracts/relocated"
    folder.rename(moved)
    release_history[3]()
    exit_code, result = cli_result(release_history)
    assert exit_code == 0 and result["status"] == "passed", result
    assert not result["release_allowed"] and result["contracts"] == []
    assert result["organizational_moves"]


def change_canonical(root, name, major=1, change="patch"):
    folder = root / f"models/{name}/v{major}"
    data = load(folder / "manifest.yaml")
    data["manifest_version"] = f"{major}.{'1.0' if change == 'minor' else '0.1'}"
    data["metadata"]["description"] += " Clarified."
    dump(folder / "manifest.yaml", data)
    if change != "patch":
        path = folder / "schema.avsc"
        schema = json.loads(path.read_text())
        if change == "minor":
            schema["fields"].append({"name": "extra_note", "type": ["null", "string"], "default": None})
        else:
            schema["fields"].pop()
        path.write_text(json.dumps(schema))


@pytest.mark.parametrize("unrelated", ["entity", "major"])
def test_canonical_impact_uses_only_exact_dependencies(release_history, unrelated):
    root, git, base, checkpoint = release_history
    if unrelated == "major":
        second = root / "models/order/v2"
        shutil.copytree(root / "models/order/v1", second)
        data = load(second / "manifest.yaml")
        data["manifest_version"] = "2.0.0"
        dump(second / "manifest.yaml", data)
        base = checkpoint("two supported canonical majors")
    change_canonical(root, "order")
    change_canonical(root, "customer" if unrelated == "entity" else "order",
                     1 if unrelated == "entity" else 2, "remove")
    checkpoint()
    exit_code, result = cli_result((root, git, base, checkpoint), "analyze-impact")
    assert exit_code == 1, result  # The unrelated breaking change must still fail.
    assessment = result["assessments"][0]
    assert assessment["canonical_entities"] == ["order@1"]
    assert assessment["canonical_minimum_bump"] == "patch"
    assert assessment["risk_level"] == "normal"
    assert assessment["canonical_changes"] == [{"entity": "order@1", "minimum_bump": "patch"}]


def test_impact_combines_only_actual_dependencies(release_history):
    root, git, _, checkpoint = release_history
    folder = root / "demo/contracts/orders/v1"
    data = load(folder / "manifest.yaml")
    data["metadata"]["conforms_to"].append({"entity": "customer@1"})
    dump(folder / "manifest.yaml", data)
    path = folder / "schema.avsc"
    schema = json.loads(path.read_text())
    names = {f["name"] for f in schema["fields"]}
    customer = json.loads((root / "models/customer/v1/schema.avsc").read_text())
    schema["fields"].extend(f for f in customer["fields"] if f["name"] not in names)
    path.write_text(json.dumps(schema))
    base = checkpoint("two declared dependencies")
    change_canonical(root, "order")
    change_canonical(root, "customer", change="minor")
    change_canonical(root, "payment", change="remove")
    checkpoint()
    exit_code, result = cli_result((root, git, base, checkpoint), "analyze-impact")
    assert exit_code == 1, result
    item = result["assessments"][0]
    assert item["canonical_entities"] == ["customer@1", "order@1"]
    assert item["canonical_minimum_bump"] == "minor"
    assert item["risk_level"] == "normal"


def test_canonical_namespace_change_keeps_the_removal_impact(release_history):
    path = release_history[0] / "models/order/v1/manifest.yaml"
    data = load(path)
    data["metadata"]["namespace"] = "other"
    dump(path, data)
    release_history[3]("canonical identity changed, reference name stayed the same")
    exit_code, result = cli_result(release_history, "analyze-impact")
    assert exit_code == 1 and "branch_removed" in codes(result)
    item = result["assessments"][0]
    assert item["canonical_entities"] == ["order@1"]
    assert item["canonical_minimum_bump"] == "major"
    assert item["risk_level"] == "high"


def test_branch_impact_and_simultaneous_canonical_change(release_history, repo_root):
    history = release_history
    add_v2(history, repo_root, migrate=True)
    base = history[3]("both supported majors and exact consumer pins")
    history = history[0], history[1], base, history[3]
    folder = candidate(history)
    data = load(folder / "manifest.yaml")
    data["metadata"]["description"] += " Clarified."
    dump(folder / "manifest.yaml", data)
    history[3]("v1 patch")
    exit_code, result = cli_result(history, "analyze-impact")
    assert exit_code == 0, result
    first = result["assessments"][0]
    assert first["branch_id"]["major"] == 1
    assert {c["id"] for c in first["affected_consumers"]} == {"reporting"}
    assert {c["id"] for c in first["base_consumers"]} == {"reporting"}
    # Keep the all-major migration overview available in the underlying result.
    assert {c["id"] for c in result["contracts"][0]["consumers"]["registered"]} == {
        "reporting", "customer_service"
    }
    change_canonical(history[0], "order", change="minor")
    history[3]("canonical minor as well")
    exit_code, result = cli_result(history, "analyze-impact")
    assert exit_code == 0, result
    by_major = {a["branch_id"]["major"]: a for a in result["assessments"]}
    assert by_major[1]["minimum_bump"] == "patch"
    assert by_major[1]["canonical_minimum_bump"] == "minor"
    assert by_major[1]["canonical_entities"] == ["order@1"]
    assert {c["id"] for c in by_major[1]["affected_consumers"]} == {"reporting"}
    assert {c["id"] for c in by_major[2]["affected_consumers"]} == {"customer_service"}


def test_new_canonical_major_keeps_old_definition_and_exact_snapshot(release_history):
    root = release_history[0]
    old = root / "models/order/v1"
    current = root / "models/order/v2"
    shutil.copytree(old, current)
    data = load(current / "manifest.yaml")
    data["manifest_version"] = "2.0.0"
    data["predecessor"] = {
        "product": "canonical/order",
        "version": "1.0.0",
        "kind": "canonical_entity",
    }
    data["metadata"]["description"] += " Extended definition."
    dump(current / "manifest.yaml", data)
    release_history[3]()
    exit_code, result = cli_result(release_history)
    assert exit_code == 0 and result["release_allowed"], result
    assert result["contracts"][0]["kind"] == "canonical_entity"
    assert result["contracts"][0]["lifecycle"] == "new_major"

@pytest.mark.parametrize("section,key", [("ai_hints", "default_time_field"), ("interpretation", "time_basis")])
@pytest.mark.parametrize("reference", [None, "total_amount", "placed_at", "none"])
def test_declared_time_fields_use_native_timestamps(repo_root, section, key, reference):
    folder = repo_root / "demo/contracts/orders/v1"
    document = load(folder / "semantics.yml")
    document[section][key] = reference
    fields = {field["name"]: field["type"] for field in json.loads((folder / "schema.avsc").read_text())["fields"]}
    if reference is None:
        with pytest.raises(InputError, match=key):
            semantics.parse(yaml.safe_dump(document), fields, "test")
    else:
        errors = semantics.parse(yaml.safe_dump(document), fields, "test").errors
        assert bool(errors) == (reference == "total_amount")

@pytest.mark.parametrize("section,key,minimum", [
    ("ai_hints", "default_time_field", "patch"),
    ("interpretation", "time_basis", "major"),
])
def test_hint_and_contract_time_axis_have_distinct_release_rules(release_history, section, key, minimum):
    root, git, _, checkpoint = release_history
    folder = root / "demo/contracts/orders/v1"
    schema_path = folder / "schema.avsc"
    schema = json.loads(schema_path.read_text())
    schema["fields"].append({
        "name": "paid_at", "type": ["null", {"type": "long", "logicalType": "timestamp-millis"}],
        "default": None,
    })
    schema_path.write_text(json.dumps(schema))
    history = root, git, checkpoint("Both timestamp fields available in published 1.0.0"), checkpoint

    candidate(history, "1.0.1")
    meaning = load(folder / "semantics.yml")
    assert meaning[section][key] == "placed_at"
    meaning[section][key] = "paid_at"
    dump(folder / "semantics.yml", meaning)
    checkpoint("Switch the selected time field")

    result = decision(history)
    assert result["contracts"][0]["minimum_bump"] == minimum
    assert result["release_allowed"] is (minimum == "patch")
    assert ("requires_new_major" in codes(result)) is (minimum == "major")
