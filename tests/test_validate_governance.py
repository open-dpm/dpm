"""Tests for validate_governance.py."""

import json

import pytest
import yaml

from dpm.validators.validate_governance import (
    Finding,
    GovernanceValidator,
    Severity,
    ValidationReport,
)

# ═══════════════════════════════════════════════════════════════════════════
# FIXTURES
# ═══════════════════════════════════════════════════════════════════════════


@pytest.fixture
def validator(tmp_path):
    """Create a GovernanceValidator instance for testing."""
    return GovernanceValidator(manifests_base=tmp_path)


def _write_manifest(tmp_path, manifest_data):
    """Helper to write manifest YAML to file."""
    path = tmp_path / "manifest.yaml"
    with open(path, "w", encoding="utf-8") as f:
        yaml.dump(manifest_data, f)
    return path


def _minimal_valid_manifest():
    """
    Return a dict with all required fields filled in properly.

    This serves as the base for creating valid manifests with minimal fields.
    """
    return {
        "spec_version": "1.0.0",
        "manifest_version": "1.0.0",
        "metadata": {
            "name": "test_manifest",
            "namespace": "test_domain",
            "description": "This is a valid test manifest description",
            "owner": {
                "team": "test-team",
                "email": "team@example.com",
            },
            "pii": False,
            "tags": ["demo"],
            "systems": {"producer": "source-system"},
        },
        "schema": {"file": "schema.avsc"},
        "sla": {"file": "sla.md"},
        "lineage": {
            "upstream": ["source1"],
            "downstream": [
                {
                    "system": "consumer1",
                    "team": "consumer-team",
                    "contact": "consumer@example.com",
                    "objects": ["dashboards/consumer1"],
                }
            ],
        },
        "changelog": [
            {
                "version": "1.0.0",
                "date": "2024-01-01",
                "changes": ["Initial release"],
            },
        ],
    }


def _write_schema_with_pii_field(tmp_path):
    """Overwrite schema.avsc with a field annotated as PII."""
    schema_path = tmp_path / "schema.avsc"
    with open(schema_path, "w") as f:
        json.dump({
            "type": "record",
            "name": "TestRecord",
            "fields": [
                {"name": "id", "type": "string"},
                {"name": "email", "type": "string", "pii": True},
            ],
        }, f)


def _create_supporting_files(tmp_path):
    """Create supporting files (schema, sla) that manifests reference."""
    # Create schema file
    schema_path = tmp_path / "schema.avsc"
    with open(schema_path, "w") as f:
        json.dump({
            "type": "record",
            "name": "TestRecord",
            "fields": [{"name": "id", "type": "string"}],
        }, f)

    # Create SLA file
    sla_path = tmp_path / "sla.md"
    with open(sla_path, "w") as f:
        f.write("# SLA\n\nAvailability: 99.5%\n")


def _set(path, value):
    """A change to the valid manifest; `...` deletes the key."""
    def change(manifest):
        *parents, last = path.split(".")
        for key in parents:
            manifest = manifest[key]
        if value is ...:
            del manifest[last]
        else:
            manifest[last] = value
    return change


def _validate(validator, tmp_path, *changes, pii_schema=False):
    manifest = _minimal_valid_manifest()
    for change in changes:
        change(manifest)
    _create_supporting_files(tmp_path)
    (tmp_path / "runbook.md").write_text("# Runbook\n")
    if pii_schema:
        _write_schema_with_pii_field(tmp_path)
    return validator.validate_manifest(_write_manifest(tmp_path, manifest))


CRITICAL = _set("metadata.tags", ["critical", "no-pii"])
RUNBOOK = _set("runbook", {"file": "runbook.md"})
DOWNSTREAM = _minimal_valid_manifest()["lineage"]["downstream"]


@pytest.mark.parametrize("kind", ["data_product", "canonical_entity"])
@pytest.mark.parametrize("value", [None, {}, [], {"file": "removed.yml"}])
def test_removed_manifest_field_is_an_error(validator, tmp_path, kind, value):
    report = _validate(validator, tmp_path, _set("kind", kind), _set("quality_rules", value))
    assert not report.passed
    removed = [f for f in report.findings if f.rule == "quality_rules_removed"]
    assert [(f.severity, f.path) for f in removed] == [(Severity.ERROR, "quality_rules")]
    assert "remove the quality_rules section" in removed[0].message


@pytest.mark.parametrize("rule,severity,text,changes", [
    ("version_spec", Severity.ERROR, "spec_version", [_set("spec_version", ...)]),
    ("version_manifest", Severity.ERROR, "manifest_version", [_set("manifest_version", ...)]),
    ("version_semver", Severity.WARNING, "SemVer", [_set("manifest_version", "1.2")]),
    *[("metadata_required", Severity.ERROR, name, [_set(f"metadata.{name}", ...)])
      for name in ("name", "namespace", "description", "owner")],
    ("metadata_description", Severity.WARNING, "too short", [_set("metadata.description", "Short desc")]),
    ("metadata_tags", Severity.WARNING, "tags", [_set("metadata.tags", ...)]),
    ("metadata_tags", Severity.WARNING, "tags", [_set("metadata.tags", [])]),
    *[("owner_required", Severity.ERROR, name, [_set(f"metadata.owner.{name}", ...)]) for name in ("team", "email")],
    *[("owner_required", Severity.ERROR, "team", [_set("metadata.owner.team", value)]) for value in ("", "  ")],
    ("metadata_required", Severity.ERROR, "description", [_set("metadata.description", " ")]),
    ("owner_mattermost", Severity.WARNING, "Mattermost", []),
    ("owner_oncall", Severity.WARNING, "on_call", [CRITICAL, RUNBOOK]),
    ("pii_flag", Severity.ERROR, "PII status", [_set("metadata.pii", ...)]),
    ("pii_flag", Severity.ERROR, "boolean", [_set("metadata.pii", "yes")]),
    ("pii_unmarked_fields", Severity.WARNING, "no schema field", [_set("metadata.pii", True)]),
    ("schema_reference", Severity.ERROR, "schema", [_set("schema", ...)]),
    ("schema_exists", Severity.ERROR, "not found", [_set("schema.file", "missing.avsc")]),
    ("sla_reference", Severity.INFO, "SLA", [_set("sla", ...)]),
    ("lineage_missing", Severity.WARNING, "lineage", [_set("lineage", ...)]),
    ("lineage_upstream", Severity.WARNING, "upstream", [_set("lineage.upstream", ...)]),
    ("lineage_downstream", Severity.INFO, "downstream", [_set("lineage.downstream", ...)]),
    ("changelog_missing", Severity.WARNING, "changelog", [_set("changelog", ...)]),
    ("changelog_missing", Severity.WARNING, "changelog", [_set("changelog", [])]),
    ("changelog_version_mismatch", Severity.WARNING, "2.0.0", [_set("manifest_version", "2.0.0")]),
    ("critical_runbook", Severity.ERROR, "runbook", [CRITICAL]),
    ("critical_runbook", Severity.ERROR, "runbook", [_set("metadata.tags", ["tier-1", "no-pii"])]),
    ("critical_consumers", Severity.WARNING, "", [CRITICAL, RUNBOOK, _set("lineage.downstream", [])]),
])
def test_rule_reports_its_own_severity(validator, tmp_path, rule, severity, text, changes):
    report = _validate(validator, tmp_path, *changes)
    found = [f for f in report.findings if f.rule == rule]
    assert [f.severity for f in found] == [severity]
    assert text.lower() in f"{found[0].message} {found[0].path}".lower()
    assert report.passed == (severity != Severity.ERROR)


@pytest.mark.parametrize("rule,changes", [
    ("version_semver", [_set("manifest_version", "2.3.4")]),
    ("metadata_description", [_set("metadata.description", "A" * 20)]),
    ("owner_oncall", [CRITICAL, _set("metadata.owner.on_call", "https://example.com/oncall")]),
    ("owner_oncall", []),
    ("pii", []),
    ("schema", []),
    ("sla", []),
    ("lineage", []),
    ("changelog", []),
    ("critical_runbook", [CRITICAL, RUNBOOK]),
    ("critical_consumers", [CRITICAL, RUNBOOK]),
    ("critical_runbook", []),
])
def test_rule_is_silent_when_satisfied(validator, tmp_path, rule, changes):
    report = _validate(validator, tmp_path, *changes)
    assert not [f for f in report.findings if f.rule.startswith(rule)]


@pytest.mark.parametrize("pii,expected", [(True, []), (False, [("pii_conflict", Severity.ERROR)])])
def test_pii_flag_is_compared_with_marked_fields(validator, tmp_path, pii, expected):
    report = _validate(validator, tmp_path, _set("metadata.pii", pii), pii_schema=True)
    assert [(f.rule, f.severity) for f in report.findings if f.rule.startswith("pii")] == expected
    assert report.passed == pii


def test_missing_sla_file_is_not_a_pass(validator, tmp_path):
    report = _validate(validator, tmp_path, _set("sla.file", "missing.md"))
    assert not report.passed and report.status == "cannot_validate"
    assert [f.severity for f in report.findings if f.rule == "sla_exists"] == [Severity.WARNING]


@pytest.mark.parametrize("downstream,rule,severity,path", [
    (["team"], "lineage_downstream_entry", Severity.ERROR, "lineage.downstream[0]"),
    *[([{key: value for key, value in DOWNSTREAM[0].items() if key != name}],
       "lineage_downstream_required", Severity.WARNING, f"lineage.downstream[0].{name}")
      for name in ("system", "team", "contact")],
    ([{key: value for key, value in DOWNSTREAM[0].items() if key != "objects"}],
     "lineage_downstream_objects", Severity.WARNING, "lineage.downstream[0].objects"),
])
def test_downstream_entries_are_checked(validator, tmp_path, downstream, rule, severity, path):
    report = _validate(validator, tmp_path, _set("lineage.downstream", downstream))
    assert [(f.severity, f.path) for f in report.findings if f.rule == rule] == [(severity, path)]


def test_downstream_must_be_a_list(validator, tmp_path):
    report = _validate(validator, tmp_path, _set("lineage.downstream", "team"))
    assert report.status == "cannot_validate" and "expected a list" in report.findings[-1].message


def test_report_counts_and_status():
    report = ValidationReport(manifest_path="manifest.yaml")
    assert report.passed and report.findings == []
    for severity in (Severity.WARNING, Severity.WARNING, Severity.INFO, Severity.INFO, Severity.INFO):
        report.add_finding(Finding(rule="r", severity=severity, message="m"))
    assert report.passed
    report.add_finding(Finding(rule="r", severity=Severity.ERROR, message="m"))
    assert not report.passed
    assert (report.error_count, report.warning_count, report.info_count) == (1, 2, 3)


@pytest.mark.parametrize("content", ["metadata:\n  - item1\n item2\n", None])
def test_unreadable_manifest_cannot_be_validated(validator, tmp_path, content):
    path = tmp_path / "manifest.yaml"
    if content is not None:
        path.write_text(content)
    report = validator.validate_manifest(path)
    assert not report.passed
    assert [f.severity for f in report.findings if f.rule == "cannot_validate"] == [Severity.ERROR]


def test_all_errors_are_reported_together(validator, tmp_path):
    path = _write_manifest(tmp_path, {"manifest_version": "1.0.0", "metadata": {"owner": {}}})
    report = validator.validate_manifest(path)
    assert not report.passed and report.error_count >= 5
