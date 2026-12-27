"""Company policy: explicit, taken from both commits, and never a product built-in."""

import pytest
import yaml

from dpm import policy
from dpm.lib.inputs import InputError
from dpm.sources import LocalSource
from test_release_policy import candidate, codes, decision, dump, load, release_history  # noqa: F401

RULE = {"version": "1.0", "id": "acme", "products": {"orders/orders": {"entity": "order@1"}}}


def write_policy(root, value):
    (root / "dpm-policy.yaml").write_text(yaml.safe_dump(value))


def scale_change(folder):
    data = load(folder / "semantics.yml")
    data["measurements"]["total_amount"]["scale"] = "0.01"
    dump(folder / "semantics.yml", data)


def rebase(history):
    """Make the current files the base commit of the next comparison."""
    root, git, _, checkpoint = history
    return root, git, checkpoint("new base"), checkpoint


def test_without_policy_no_company_rule_is_applied(release_history):  # noqa: F811
    (release_history[0] / "dpm-policy.yaml").unlink()
    history = rebase(release_history)
    folder = candidate(history)
    data = load(folder / "manifest.yaml")
    del data["metadata"]["conforms_to"]
    dump(folder / "manifest.yaml", data)
    history[3]()
    result = decision(history)
    assert "policy_required_entity" not in codes(result)
    assert result["policy"]["base"]["state"] == result["policy"]["head"]["state"] == "absent"


@pytest.mark.parametrize("weaken", ["delete", "drop_product"])
def test_a_change_cannot_relax_the_policy_it_is_checked_by(release_history, weaken):  # noqa: F811
    root, *_, checkpoint = release_history
    scale_change(candidate(release_history))
    if weaken == "delete":
        (root / "dpm-policy.yaml").unlink()
    else:
        write_policy(root, {**RULE, "products": {}})
    checkpoint()
    result = decision(release_history)
    assert "canonical_unit_mismatch" in codes(result)
    assert result["policy"]["changed"]
    assert not result["release_allowed"]


def test_stricter_policy_is_checked_before_it_reaches_main(release_history):  # noqa: F811
    write_policy(release_history[0], {**RULE, "products": {"orders/orders": {"entity": "customer@2"}}})
    release_history[3]()
    assert "policy_required_entity" in codes(decision(release_history))


@pytest.mark.parametrize("value, stage", [
    ({**RULE, "version": "2.0"}, "policy_format"),
    ({**RULE, "extra": 1}, "policy_shape"),
    ({**RULE, "id": ""}, "policy_shape"),
    ({**RULE, "products": []}, "policy_shape"),
    ({**RULE, "products": {"orders": {"entity": "order@1"}}}, "policy_shape"),
    ({**RULE, "products": {"a/b": {"entity": "order"}}}, "policy_shape"),
    ({**RULE, "products": {"a/b": {"entity": "order@1", "other": 1}}}, "policy_shape"),
    ({**RULE, "products": {"a/b": {"entity": "order@1", "measurements": {"x": {"unit": "currency"}}}}},
     "semantics_shape"),
])
def test_malformed_policy_is_refused(tmp_path, value, stage):
    write_policy(tmp_path, value)
    with pytest.raises(InputError) as error:
        policy.load(LocalSource(tmp_path))
    assert error.value.stage == stage
