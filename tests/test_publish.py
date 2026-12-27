"""The client publication path against a real bare remote, without a GitLab stand."""

import json
import shutil
import subprocess
import sys

import pytest
import yaml

from dpm.lib.inputs import InputError
from dpm.publish import publish
from dpm.release_history import ReleaseHistory


@pytest.fixture
def remote(git_repo, repo_root, tmp_path_factory):
    root, git = git_repo
    bare = tmp_path_factory.mktemp("remote") / "contracts.git"
    git("init", "-q", "--bare", "--initial-branch=main", str(bare))
    git("remote", "add", "origin", str(bare))
    shutil.copytree(repo_root / "examples/canonical/order", root / "models/order")
    (root / "consumers.yml").write_text("version: '1.0'\nconsumers: []\n")

    def push(message):
        git("add", "-A")
        git("commit", "-m", message)
        git("push", "-q", "origin", "HEAD:main")
        return git("rev-parse", "HEAD")

    def refs():
        return subprocess.run(["git", "-C", bare, "for-each-ref"], capture_output=True, text=True, check=True).stdout

    push("empty catalogue")
    return root, bare, push, refs


def add_order(root, repo_root):
    shutil.copytree(repo_root / "demo/contracts/orders/v1", root / "contracts/orders/v1")


def test_first_publication_retry_and_consumer_pin(remote, repo_root):
    root, bare, push, refs = remote
    before = refs()
    assert publish(root, init=True)["action"] == "dry_run" and refs() == before
    assert publish(root, init=True, push=True)["action"] == "initialized"
    assert publish(root)["action"] == "already_published"
    add_order(root, repo_root)
    head = push("orders 1.0.0")
    before = refs()
    dry = publish(root)
    assert dry["action"] == "dry_run" and refs() == before
    done = publish(root, push=True)
    assert done["action"] == "published" and done["releases"] == dry["releases"]
    assert refs().count("refs/tags/dpm/releases/") == 1
    # The model the contract depends on is recorded as its frozen dependency.
    assert {(i.product, i.version) for i in ReleaseHistory(bare).identities()} == {
        ("orders/orders", "1.0.0"), ("canonical/order", "1.0.0")}
    assert ReleaseHistory(bare).evidence()["releases"][0]["source_commit"] == head
    before = refs()
    assert publish(root, push=True)["action"] == "already_published" and refs() == before


def test_refused_change_writes_nothing(remote, repo_root):
    root, _, push, refs = remote
    publish(root, init=True, push=True)
    add_order(root, repo_root)
    push("orders")
    publish(root, push=True)
    path = root / "contracts/orders/v1/schema.avsc"
    schema = json.loads(path.read_text())
    schema["fields"] = [field for field in schema["fields"] if field["name"] != "customer_id"]
    path.write_text(json.dumps(schema))
    push("breaking change that bypassed review")
    before = refs()
    with pytest.raises(InputError, match="release_check_failed"):
        publish(root, push=True)
    assert refs() == before


def test_existing_contracts_are_named_when_history_starts(remote, repo_root):
    root, _, push, _ = remote
    add_order(root, repo_root)
    push("existing contract")
    assert any("orders/orders" in label for label in publish(root, init=True)["unpublished_drafts"])


def test_history_is_started_explicitly_and_only_once(remote):
    root = remote[0]
    with pytest.raises(InputError, match="--init"):
        publish(root, push=True)
    publish(root, init=True, push=True)
    with pytest.raises(InputError, match="already initialized"):
        publish(root, init=True, push=True)


def test_catalogue_cannot_be_redirected_after_history_started(remote):
    root, _, push, _ = remote
    publish(root, init=True, push=True)
    (root / "dpm.yaml").write_text(yaml.safe_dump({"version": "1.0", "contracts": "elsewhere"}))
    push("redirect")
    with pytest.raises(InputError, match="policy mismatch"):
        publish(root, push=True)


@pytest.mark.parametrize("settings", [{"version": "2.0"}, {"version": "1.0", "typo": "x"}, {"version": "1.0", "contracts": "../x"}])
def test_invalid_settings_are_refused(remote, settings):
    root, _, push, _ = remote
    (root / "dpm.yaml").write_text(yaml.safe_dump(settings))
    push("settings")
    with pytest.raises(InputError, match="settings"):
        publish(root, init=True)


def test_failed_remote_does_not_leak_its_credentials(remote):
    url = "file://user:secret-token@/missing/repo.git"
    result = subprocess.run([sys.executable, "-m", "dpm.cli", "publish", "--remote", url, "--output", "out.json"],
                            cwd=remote[0], capture_output=True, text=True)
    assert result.returncode == 1 and "Traceback" not in result.stderr
    assert "secret-token" not in result.stdout + result.stderr + (remote[0] / "out.json").read_text()
