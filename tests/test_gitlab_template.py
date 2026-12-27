"""The scripts of the client GitLab template, run as a job would run them."""

import json
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

TEMPLATE = yaml.safe_load((Path(__file__).parent.parent / "ci/gitlab/docker.yml").read_text())
READ = "https://gitlab-ci-token:job-secret@gitlab.test/data/contracts.git"
WRITE = "https://dpm:publish-secret@gitlab.test/data/contracts.git"


@pytest.fixture
def project(tmp_path):
    remote, work = tmp_path / "remote.git", tmp_path / "work"
    config = tmp_path / "gitconfig"
    # Git resolves the GitLab addresses, tokens included, to the local repository.
    config.write_text(f'[user]\n\tname = T\n\temail = t@example.test\n[url "{remote}"]\n'
                      f'\tinsteadOf = {READ}\n\tinsteadOf = {WRITE}\n')
    launcher = tmp_path / "bin/dpm"
    launcher.parent.mkdir()
    launcher.write_text(f'#!/bin/sh\nexec "{sys.executable}" -m dpm.cli "$@"\n')
    launcher.chmod(0o755)
    environment = {**os.environ, "GIT_CONFIG_GLOBAL": str(config), "GIT_CONFIG_NOSYSTEM": "1",
                   "PATH": f"{launcher.parent}{os.pathsep}{os.environ['PATH']}"}

    def shell(command, cwd=work, code=0, **variables):
        result = subprocess.run(["sh", "-ec", command], cwd=cwd, env={**environment, **variables},
                                capture_output=True, text=True)
        assert result.returncode == code, result.stdout + result.stderr
        return result.stdout + result.stderr

    def job(name, code=0, **extra):
        """A fresh checkout of the current commit with the variables GitLab sets."""
        definition = TEMPLATE[name]
        script = definition.get("script") or TEMPLATE[definition["extends"]]["script"]
        checkout = tmp_path / "checkout"
        shell(f"rm -rf '{checkout}' && git clone -q --no-local '{remote}' '{checkout}'", cwd=tmp_path)
        commit = shell("git rev-parse HEAD").strip()
        shell(f"git fetch -q '{work}' {commit} && git checkout -q --detach {commit}", cwd=checkout)
        output = shell("\n".join([*TEMPLATE[".dpm"]["before_script"], *script]), cwd=checkout, code=code, **{
            "CI_PROJECT_DIR": str(checkout), "CI_REPOSITORY_URL": READ, "CI_DEFAULT_BRANCH": "main",
            "CI_COMMIT_SHA": commit, "CI_SERVER_PROTOCOL": "https",
            "CI_PROJECT_URL": "https://gitlab.test/data/contracts", "DPM_PUBLISH_TOKEN": "publish-secret",
            **definition.get("variables", {}), **extra})
        assert "secret" not in output
        report = checkout / "dpm-report.json"
        return json.loads(report.read_text()) if report.exists() else output

    shell(f"git init -q --bare --initial-branch=main '{remote}' && git -C '{remote}' config receive.advertisePushOptions true && git clone -q '{remote}' '{work}'", cwd=tmp_path)
    shell("git checkout -q -B main && dpm init && git add -A && git commit -qm layout && git push -q origin main")
    return work, shell, job


def contract(shell, name):
    shell(f"git checkout -q -B {name} origin/main && dpm init shop/{name} --team shop --email shop@example.com"
          f" && git add -A && git commit -qm {name}")


def test_merge_requests_are_checked_and_published(project):
    work, shell, job = project
    contract(shell, "orders")
    assert "publish --init" in str(job("dpm:release-check", code=1))
    shell("git checkout -q main")
    assert "not initialized" in str(job("dpm:publish", code=1))
    assert job("dpm:init")["action"] == "initialized"
    assert job("dpm:publish")["action"] == "already_published"

    shell("git checkout -q orders")
    assert job("dpm:release-check")["release_allowed"]
    contract(shell, "stock")
    shell("git push -q origin orders:main && git checkout -q -B main orders")
    assert job("dpm:publish")["releases"][0]["product"] == "shop/orders"

    # The branch started before orders was merged; its absence there is not a removal.
    shell("git checkout -q stock")
    report = job("dpm:release-check")
    assert report["release_allowed"] and [item["manifest"] for item in report["contracts"]] == ["shop/stock"]


def test_refused_change_fails_the_job_and_keeps_both_reports(project):
    work, shell, job = project
    job("dpm:init")
    contract(shell, "orders")
    path = work / "contracts/shop/orders/v1/manifest.yaml"
    manifest = yaml.safe_load(path.read_text())
    manifest["metadata"]["owner"]["team"] = ""
    path.write_text(yaml.safe_dump(manifest))
    shell("git commit -qam broken")
    assert not job("dpm:release-check", code=1)["release_allowed"]
    assert json.loads((work.parent / "checkout/dpm-check.json").read_text())["status"] == "failed"


def test_conflicting_branch_is_not_checked_as_if_it_were_merged(project):
    work, shell, job = project
    job("dpm:init")
    for branch in ("one", "two"):
        shell(f"git checkout -q -B {branch} origin/main && echo '# {branch}' >> dpm.yaml && git commit -qam {branch}")
    shell("git push -q origin one:main")
    assert "conflict" in str(job("dpm:release-check", code=1)).lower()


def test_missing_token_is_explained(project):
    _, _, job = project
    assert "DPM_PUBLISH_TOKEN" in job("dpm:publish", code=1, DPM_PUBLISH_TOKEN="")


def test_image_tag_is_the_package_version():
    project = (Path(__file__).parent.parent / "pyproject.toml").read_text()
    version = re.search(r'^version = "(.*)"$', project, re.M)[1]
    assert TEMPLATE["variables"]["DPM_IMAGE"].endswith(f":{version}")
