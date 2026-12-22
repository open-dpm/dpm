"""A new client repository, from the first command to a migrated consumer.

Uses only public commands and a bare remote. Nothing here comes from the demo.
"""

import json
import os
import subprocess
import sys

import pytest
import yaml

from dpm.lib.inputs import InputError
from dpm.publish import publish


@pytest.fixture
def client(tmp_path):
    remote, work = tmp_path / "remote.git", tmp_path / "work"
    environment = {**os.environ, "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"}

    def git(*arguments, cwd=work):
        return subprocess.run(["git", "-c", "user.name=T", "-c", "user.email=t@example.test", *arguments],
                              cwd=cwd, env=environment, capture_output=True, text=True, check=True).stdout.strip()

    def dpm(*arguments, code=0):
        output = tmp_path / "report.json"
        output.unlink(missing_ok=True)
        extra = [] if arguments[0] == "init" else ["--output", str(output)]
        result = subprocess.run([sys.executable, "-m", "dpm.cli", *arguments, *extra], cwd=work,
                                env=environment, capture_output=True, text=True)
        assert result.returncode == code, result.stdout + result.stderr
        assert "Traceback" not in result.stderr
        return json.loads(output.read_text()) if extra else result.stdout

    git("init", "-q", "--bare", "--initial-branch=main", str(remote), cwd=tmp_path)
    git("clone", "-q", str(remote), str(work), cwd=tmp_path)
    git("checkout", "-q", "-B", "main")
    dpm("init")

    def propose(message):
        git("checkout", "-q", "-B", "change")
        git("add", "-A")
        git("commit", "-q", "-m", message)

    def merge():
        git("push", "-q", "origin", "HEAD:main")
        git("fetch", "-q", "origin")

    propose("layout")
    merge()
    return work, dpm, propose, merge, git


def edit(path, change):
    data = yaml.safe_load(path.read_text())
    change(data)
    path.write_text(json.dumps(data) if path.suffix == ".avsc" else yaml.safe_dump(data, sort_keys=False))


def bump(folder, version):
    edit(folder / "manifest.yaml", lambda data: data.update(manifest_version=version))


def test_from_init_to_consumer_migration(client):
    work, dpm, propose, merge, git = client
    first = work / "contracts/warehouse/stock/v1"

    # Without a started history the answer is a refusal, not "first release".
    dpm("init", "warehouse/stock", "--team", "warehouse", "--email", "stock@example.com")
    assert dpm("check")["status"] == "passed"
    propose("stock 1.0.0")
    refused = dpm("release-check", code=1)
    assert "publish --init" in refused["errors"][0]["message"]
    dpm("publish", "--init", "--push")

    report = dpm("release-check")
    assert report["release_allowed"] and report["contracts"][0]["lifecycle"] == "first_release"
    merge()
    assert dpm("publish", "--push")["releases"] == [
        {"product": "warehouse/stock", "version": "1.0.0", "kind": "data_product"}]

    def register(version):
        (work / "consumers.yml").write_text(yaml.safe_dump({"version": "1.0", "consumers": [{
            "id": "planning", "product": "warehouse/stock", "version": version,
            "team": "planning", "contact": "planning@example.com"}]}))

    register("1.0.0")
    propose("planning reads 1.0.0")
    assert dpm("release-check")["operation"] == "consumer_transition"
    merge()
    dpm("publish", "--push")

    # An incompatible change inside v1 is refused and names the reader it breaks.
    edit(first / "schema.avsc", lambda data: data["fields"][0].update(name="stock_id"))
    bump(first, "1.1.0")
    propose("rename id in place")
    report = dpm("release-check", code=1)
    assert not report["release_allowed"] and report["contracts"][0]["minimum_bump"] == "major"
    assert [pin["id"] for pin in report["contracts"][0]["consumers"]["branch_registered"]] == ["planning"]
    git("reset", "-q", "--hard", "origin/main")

    # The same change as a separate major is accepted next to v1.
    second = first.parent / "v2"
    second.mkdir()
    for path in first.iterdir():
        (second / path.name).write_text(path.read_text())
    edit(second / "schema.avsc", lambda data: data["fields"][0].update(name="stock_id"))
    edit(second / "manifest.yaml", lambda data: data.update(
        manifest_version="2.0.0", predecessor={"product": "warehouse/stock", "version": "1.0.0"}))
    propose("stock 2.0.0")
    assert dpm("release-check")["release_allowed"]
    merge()
    assert dpm("publish", "--push")["releases"][0]["version"] == "2.0.0"

    register("2.0.0")
    propose("planning moves to 2.0.0")
    report = dpm("release-check")
    assert report["transition_allowed"] and report["consumer_migrations"][0]["id"] == "planning"


def test_change_cannot_move_contracts_out_of_the_check(client):
    work, dpm, propose, merge, _ = client
    dpm("publish", "--init", "--push")
    dpm("init", "warehouse/stock", "--team", "warehouse", "--email", "stock@example.com")
    propose("stock")
    merge()
    (work / "dpm.yaml").write_text("version: '1.0'\ncontracts: elsewhere\n")
    propose("hide contracts")
    assert dpm("release-check", code=1)["errors"][0]["stage"] == "layout_changed"


def test_lost_release_tag_is_not_an_empty_history(client):
    work, dpm, propose, merge, git = client
    dpm("publish", "--init", "--push")
    dpm("init", "warehouse/stock", "--team", "warehouse", "--email", "stock@example.com")
    propose("stock")
    merge()
    dpm("publish", "--push")
    git("push", "-q", "origin", "--delete", "refs/tags/dpm/releases/data_product/warehouse/stock/1.0.0")
    bump(work / "contracts/warehouse/stock/v1", "1.0.1")
    propose("after the tag was deleted")
    assert dpm("release-check", code=1)["errors"][0]["stage"] == "history_changed"
    with pytest.raises(InputError):
        publish(work, push=True)


def test_init_keeps_existing_files_and_refuses_bad_names(client):
    work, dpm, *_ = client
    assert "nothing to create" in dpm("init")
    dpm("init", "warehouse/stock", "--model", "item", "--team", "warehouse", "--email", "stock@example.com")
    assert dpm("check")["summary"]["manifests"] == 2
    before = {path: path.read_bytes() for path in work.rglob("*") if path.is_file() and ".git" not in path.parts}
    dpm("init", "warehouse/stock", "--team", "other", "--email", "o@example.com", code=1)
    dpm("init", "warehouse", "--team", "other", "--email", "o@example.com", code=1)
    dpm("init", "Warehouse/../x", "--team", "other", "--email", "o@example.com", code=1)
    dpm("init", "warehouse/new", code=1)
    assert before == {path: path.read_bytes() for path in work.rglob("*") if path.is_file() and ".git" not in path.parts}
