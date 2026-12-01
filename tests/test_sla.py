"""SLA value ordering is exact and does not infer calendar equivalence."""

import copy
from fractions import Fraction

import pytest
import yaml

from dpm.lib.inputs import InputError
from dpm.sla import compare, duration, duration_order, parse, percent


@pytest.mark.parametrize("old,new,order", [
    ("PT60M", "PT1H", 0), ("P1D", "PT24H", 0), ("P12M", "P1Y", 0),
    ("PT0.0000000000000000000000000001S", "PT0.0000000000000000000000000002S", -1),
    ("P7Y", "P1D", 1), ("P5Y", "P7Y", -1), ("P1Y1D", "P1Y2D", -1),
    ("P1M", "P30D", None), ("P1M", "P28D", None), ("P1M", "P31D", None),
    ("P1M", "P32D", -1), ("P1Y", "P365D", None), ("P400Y", "P146097D", None),
])
def test_duration_ordering(old, new, order):
    before, after = duration(old, "old"), duration(new, "new")
    assert duration_order(before, after) == order
    assert duration_order(after, before) == (-order if order is not None else None)


@pytest.mark.parametrize("value", [
    None, True, 60, "", "P", "PT", "P0D", "PT0S", "-P1D", "P-1D", "P1DT",
    "P1W", "P1.5Y", "PT1e2S", "PTNaNS", "PTInfinityS", "1d", "P1H", " P1D", "P1D ",
    "P" + "1" * 129 + "Y",
])
def test_invalid_durations_are_not_coerced(value):
    with pytest.raises(InputError, match="sla_profile"):
        duration(value, "SLA")


@pytest.mark.parametrize("value", [None, True, 99.9, "99.9", "NaN%", "Infinity%", "100.1%", "-1%", "1e2%", ".5%", "0." + "1" * 128 + "%"])
def test_invalid_availability_targets_are_not_coerced(value):
    with pytest.raises(InputError, match="sla_profile"):
        percent(value, "SLA")


def test_percent_keeps_exact_precision_and_range_boundaries():
    assert percent("99.900%", "SLA") == percent("99.9%", "SLA")
    assert percent("99.90000000000000000000000000001%", "SLA") > percent("99.9%", "SLA")
    assert percent("0%", "SLA") == 0 and percent("100%", "SLA") == 100
    assert duration("PT0.1S", "SLA").seconds == Fraction(1, 10)


@pytest.mark.parametrize("text", [
    "freshness: {max_age: PT1H, max_age: P1D}",
    "freshness: {max_age: PT1H}\nfreshness: {max_age: P1D}",
    "freshness: nope", "retention: {prod: []}", "availability: {target: true}",
    "availability: {target: 99.9}", "freshness: {max_age: null}",
    "extra: .nan", "extra: .inf", "extra: &a [*a]", "extra: &a {key: *a}",
    "1: value", "defaults: &a {x: 1}\nextra: {<<: *a}", "extra: !!set {a: null}",
    "extra: &a {x: 1}\nother: *a",
    pytest.param("extra: " + "[" * 600 + "0" + "]" * 600, id="depth-before-shape-check"),
])
def test_ambiguous_or_malformed_structured_sla_is_refused(text):
    with pytest.raises(InputError, match="sla_profile"):
        parse(text, "SLA")


def test_structured_document_keeps_unknown_numeric_precision():
    from decimal import Decimal

    doc = parse("quality: {limit: 0.1234567890123456789012345678901}", "SLA")
    assert doc.data["quality"]["limit"] == Decimal("0.1234567890123456789012345678901")


def test_opaque_and_absent_documents_do_not_invent_promises():
    assert parse(None, "SLA").format == "absent"
    doc = parse("# SLA\nAvailability: 99.9%", "SLA", yaml_format=False)
    assert doc.format == "opaque" and not doc.promises


BASE = {
    "availability": {"target": "99.9%"},
    "freshness": {"max_age": "PT5M", "timestamp_field": "placed_at"},
    "retention": {"prod": {"duration": "P7Y", "reason": "History for consumers"}},
    "escalation": {"level_1": {"team": "orders", "email": "orders@example.test"}},
    "quality": {"limit": 0.5},
}


def document(value):
    return parse(yaml.safe_dump(value, sort_keys=False), "SLA")


def edit(path, value):
    data = copy.deepcopy(BASE)
    current = data
    parts = path.split(".")
    for key in parts[:-1]:
        current = current.setdefault(key, {})
    current[parts[-1]] = value
    return data


@pytest.mark.parametrize("path,value,level,state", [
    ("freshness.max_age", "PT4M", "minor", "strengthened"),
    ("freshness.max_age", "PT6M", "major", "weakened"),
    ("availability.target", "99.95%", "minor", "strengthened"),
    ("availability.target", "99.5%", "major", "weakened"),
    ("retention.prod.duration", "P8Y", "minor", "strengthened"),
    ("retention.prod.duration", "P5Y", "major", "weakened"),
    ("retention.prod.duration", "P1D", "major", "weakened"),
])
def test_promise_direction_is_explicit(path, value, level, state):
    result = compare(document(BASE), document(edit(path, value)))
    assert result["status"] == "passed" and result["minimum_bump"] == level
    assert result["changes"][0]["state"] == state


@pytest.mark.parametrize("path", ["freshness.max_age", "availability.target", "retention.prod.duration"])
def test_added_and_removed_promises_have_opposite_requirements(path):
    without = copy.deepcopy(BASE)
    container = without
    parts = path.split(".")
    for key in parts[:-1]:
        container = container[key]
    del container[parts[-1]]
    assert compare(document(without), document(BASE))["minimum_bump"] == "minor"
    assert compare(document(BASE), document(without))["minimum_bump"] == "major"


@pytest.mark.parametrize("path,value", [
    ("description", "Clarified"), ("retention.prod.reason", "Clarified history"),
    ("escalation.level_1.email", "new@example.test"),
])
def test_only_explicit_editorial_fields_are_patch(path, value):
    result = compare(document(BASE), document(edit(path, value)))
    assert result["status"] == "passed" and result["minimum_bump"] == "patch"


@pytest.mark.parametrize("path,value", [
    ("freshness.timestamp_field", "different_time"), ("availability.schedule", {"weekdays": "09:00-17:00"}),
    ("availability.maintenance_windows", [{"description": "Changed condition"}]),
    ("quality.limit", 0.4), ("response_time.critical", "PT1H"),
    ("retention.pii_deletion.deadline_after_request", "90d"),
    ("retention.prod.description", "Not an editorial path"), ("description", {"max_age": "P1D"}),
    ("version", "1.0.0"), ("custom.empty", {}),
])
def test_unknown_context_changes_cannot_be_hidden_as_editorial(path, value):
    result = compare(document(BASE), document(edit(path, value)))
    assert result["status"] == "cannot_validate" and result["errors"]


def test_mixed_changes_do_not_compensate_for_weaker_guarantees():
    changed = edit("freshness.max_age", "PT1M")
    changed["availability"]["target"] = "90%"
    result = compare(document(BASE), document(changed))
    assert result["minimum_bump"] == "major"
    assert {c["state"] for c in result["changes"]} == {"strengthened", "weakened"}


def test_comment_order_and_normalised_values_preserve_promises():
    old = document(BASE)
    changed = edit("freshness.max_age", "PT300S")
    changed["retention"]["prod"]["duration"] = "P84M"
    changed["availability"]["target"] = "99.900%"
    new = parse("# Clarified\n" + yaml.safe_dump(changed, sort_keys=True), "SLA")
    result = compare(old, new)
    assert result["status"] == "passed" and not result["changes"] and result["minimum_bump"] == "patch"


def test_unknown_values_compare_types_and_full_precision_and_sequence_order():
    for old_text, new_text in [
        ("custom: true", "custom: 1"),
        ("custom: 0.1234567890123456789012345678901", "custom: 0.1234567890123456789012345678902"),
        ("custom: [a, b]", "custom: [b, a]"),
        ("custom: 2020-01-01T00:00:00Z", "custom: 2019-12-31T19:00:00-05:00"),
    ]:
        assert compare(parse(old_text, "old"), parse(new_text, "new"))["status"] == "cannot_validate"


def test_unordered_calendar_comparison_is_not_reported_as_a_major():
    result = compare(document(BASE), document(edit("retention.prod.duration", "P2556D")))
    assert result["status"] == "cannot_validate" and result["minimum_bump"] == "none"
    assert result["changes"][0]["state"] == "duration_unordered"


def test_whole_resource_transitions_and_opaque_text_are_explicit():
    absent, structured = parse(None, "absent"), document(BASE)
    opaque = parse("# SLA\nAvailability: 99.9%", "SLA.md", yaml_format=False)
    assert compare(absent, structured)["minimum_bump"] == "minor"
    assert compare(structured, absent)["minimum_bump"] == "major"
    assert compare(absent, absent)["status"] == "not_applicable"
    assert compare(None, opaque)["status"] == "not_applicable"
    assert compare(opaque, opaque)["minimum_bump"] == "none"
    assert compare(opaque, parse(opaque.text + "\nChanged", "SLA.md", yaml_format=False))["status"] == "cannot_validate"
    assert compare(opaque, structured)["status"] == "cannot_validate"


def test_non_whitelisted_retention_reason_change_remains_unclassified():
    old = document(edit("retention.raw.reason", "Original reason"))
    new = document(edit("retention.raw.reason", "Changed reason"))
    assert compare(old, new)["status"] == "cannot_validate"
