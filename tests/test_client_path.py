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
        return yaml.safe_load(output.read_text()) if extra else result.stdout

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

    # Readers accept this optional field, but the table cannot give old rows its default.
    edit(first / "schema.avsc", lambda data: data["fields"].append(
        {"name": "channel", "type": ["string", "null"], "default": "web"}))
    bump(first, "1.1.0")
    propose("default for older rows")
    report = dpm("release-check", code=1)["contracts"][0]
    assert report["compatibility"]["status"] == "compatible" and report["version_valid"]
    assert [item["code"] for item in report["findings"]] == ["table_cannot_follow"]
    git("reset", "-q", "--hard", "origin/main")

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
    propose("stock 2.0.0 in the table of v1")
    findings = dpm("release-check", code=1)["contracts"][0]["findings"]
    assert {item["code"] for item in findings} == {"table_cannot_follow"}
    edit(second / "physical_layout.yml", lambda data: data["iceberg"].update(table="stock_v2"))
    propose("stock 2.0.0")
    assert dpm("release-check")["release_allowed"]
    merge()
    assert dpm("publish", "--push")["releases"][0]["version"] == "2.0.0"

    register("2.0.0")
    propose("planning moves to 2.0.0")
    report = dpm("release-check")
    assert report["transition_allowed"] and report["consumer_migrations"][0]["id"] == "planning"


def test_agent_instructions_are_released_with_the_contract(client):
    work, dpm, propose, merge, git = client
    dpm("publish", "--init", "--push")
    dpm("init", "warehouse/stock", "--team", "warehouse", "--email", "stock@example.com")
    folder = work / "contracts/warehouse/stock/v1"
    skill = folder / "skills/count-stock/SKILL.md"
    skill.parent.mkdir(parents=True)
    skill.write_text("---\nname: count-stock\ndescription: Count stock items.\nmetadata:\n  dpm-fields: id\n---\nCount `id`.\n")
    edit(folder / "manifest.yaml", lambda data: data.update(skills=[{"file": "skills/count-stock/SKILL.md"}]))
    propose("stock 1.0.0")
    merge()
    dpm("publish", "--push")

    # Any file of the skill is part of the release; no consumer has to be registered.
    (skill.parent / "references").mkdir()
    (skill.parent / "references/rules.md").write_text("Skip damaged items.\n")
    propose("new counting rule, same version")
    report = dpm("release-check", code=1)["contracts"][0]
    assert (report["minimum_bump"], report["suggested_version"]) == ("patch", "1.0.1")
    bump(folder, "1.0.1")
    propose("new counting rule")
    report = dpm("release-check")["contracts"][0]
    assert "no_registered_consumers" in [item["code"] for item in report["findings"]]
    merge()
    assert dpm("publish", "--push")["releases"][0]["version"] == "1.0.1"

    skill.write_text(skill.read_text().replace("dpm-fields: id", "dpm-fields: id quantity"))
    bump(folder, "1.0.2")
    propose("skill uses a missing field")
    assert "field 'quantity' is not in the schema" in str(dpm("release-check", code=1))


def test_odcs_schema_follows_the_same_release_rules(client):
    work, dpm, propose, merge, git = client
    dpm("publish", "--init", "--push")
    dpm("init", "warehouse/stock", "--team", "warehouse", "--email", "stock@example.com")
    propose("stock 1.0.0")
    merge()
    dpm("publish", "--push")
    folder = work / "contracts/warehouse/stock/v1"
    (work / "consumers.yml").write_text(yaml.safe_dump({"version": "1.0", "consumers": [{
        "id": "planning", "product": "warehouse/stock", "version": "1.0.0",
        "team": "planning", "contact": "planning@example.com"}]}))
    propose("planning reads 1.0.0")
    merge()
    dpm("publish", "--push")

    # Replacing Avro by the exported ODCS file keeps the same record.
    dpm("export", "odcs", "contracts/warehouse/stock/v1")
    (work.parent / "report.json").rename(folder / "contract.yaml")
    (folder / "schema.avsc").unlink()
    edit(folder / "manifest.yaml", lambda data: data.update(schema={"file": "contract.yaml", "format": "odcs"}))
    bump(folder, "1.0.1")
    propose("schema as ODCS")
    report = dpm("release-check")["contracts"][0]
    assert report["minimum_bump"] == "patch" and report["compatibility"]["status"] == "compatible"
    merge()
    dpm("publish", "--push")

    def field(**extra):
        return lambda data: data["schema"][0]["properties"].append({"name": "note", "logicalType": "string", **extra})

    edit(folder / "contract.yaml", field(logicalTypeOptions={"maxLength": 100}))
    propose("optional note without a new version")
    report = dpm("release-check", code=1)["contracts"][0]
    assert (report["minimum_bump"], report["suggested_version"]) == ("minor", "1.1.0")
    bump(folder, "1.1.0")
    propose("optional note")
    dpm("release-check")
    merge()
    dpm("publish", "--push")

    edit(folder / "contract.yaml", lambda data: data["schema"][0]["properties"][-1]["logicalTypeOptions"].update(maxLength=500))
    bump(folder, "1.2.0")
    propose("longer notes")
    report = dpm("release-check", code=1)["contracts"][0]
    assert report["minimum_bump"] == "major" and "value limits changed for note" in str(report["findings"])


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
