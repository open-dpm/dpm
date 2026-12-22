"""Units other than currency follow the same declared-meaning rules."""

import pytest

from dpm import semantics
from dpm.lib.inputs import InputError, UnsupportedInput

FIELDS = {"weight": "double", "currency": "string", "label": "string"}
MANIFEST = {"metadata": {"namespace": "wh", "name": "stock"}, "manifest_version": "1.0.0"}


def document(declaration, fields=FIELDS):
    text = "version: '1.1'\nmeasurements:\n  weight: " + str(declaration)
    return semantics.parse(text, fields, "semantics.yml")


@pytest.mark.parametrize("unit,scale", [("mass", "0.001"), ("count", "12"), ("ratio", "0.01"), ("duration", "60")])
def test_supported_units_need_only_a_scale(unit, scale):
    parsed = document({"unit": unit, "scale": scale})
    assert parsed.measurements == {"weight": {"unit": unit, "scale": scale}} and not parsed.errors


@pytest.mark.parametrize("before,after", [
    ({"unit": "mass", "scale": "1"}, {"unit": "mass", "scale": "0.001"}),
    ({"unit": "ratio", "scale": "1"}, {"unit": "ratio", "scale": "0.01"}),
    ({"unit": "count", "scale": "1"}, {"unit": "mass", "scale": "1"}),
])
def test_changed_unit_or_scale_needs_a_new_major(before, after):
    result = semantics.compare(document(before), document(after), MANIFEST, MANIFEST, FIELDS, set(FIELDS), {})
    assert result["minimum_bump"] == "major" and result["breaking"]


def test_equivalent_scale_is_not_a_change():
    result = semantics.compare(document({"unit": "mass", "scale": "1"}), document({"unit": "mass", "scale": "1.0"}),
                               MANIFEST, MANIFEST, FIELDS, set(FIELDS), {})
    assert result["changes"] == [] and result["status"] == "passed"


@pytest.mark.parametrize("declaration,error", [
    ({"unit": "furlong", "scale": "1"}, UnsupportedInput), ({"scale": "1"}, UnsupportedInput),
    ({"unit": "mass"}, InputError), ({"unit": "mass", "scale": "0"}, InputError),
    ({"unit": "mass", "scale": "1", "currency_field": "currency"}, InputError),
    ({"unit": "currency", "scale": "1"}, InputError),
])
def test_incomplete_or_unknown_units_are_refused(declaration, error):
    with pytest.raises(error):
        document(declaration)


def test_unit_must_refer_to_a_number():
    text = "version: '1.1'\nmeasurements:\n  label: {unit: mass, scale: '1'}"
    assert semantics.parse(text, FIELDS, "semantics.yml").errors
