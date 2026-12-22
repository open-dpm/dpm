"""Disposable Git histories for exercising the public DPM release workflow."""

import hashlib
import json
import os
import shutil
import subprocess
from pathlib import Path

import yaml

from dpm.comparison import ChangeSet
from dpm.dependencies import ConsumerRegistry, ReleaseId
from dpm.lib.inputs import InputError
from dpm.publication_journal import PublicationPolicy
from dpm.publication_plan import bootstrap_object, check_main_update, plan_publication
from dpm.publication_transport import push_atomic
from dpm.release import ReleaseDecision
from dpm.release_history import ReleaseHistory
from dpm.sources import GitSource

DEMO = Path(__file__).resolve().parent
PRODUCT = "orders/orders"


def require(condition, message):
    if not condition:
        raise RuntimeError(message)


def git(repo, *args, data=None):
    result = subprocess.run(["git", "-C", str(repo), *map(str, args)], input=data,
                            capture_output=True, check=False)
    if result.returncode:
        raise RuntimeError(f"git {args[0]}: {result.stderr.decode().strip()}")
    return result.stdout.decode().strip()


def isolate_git():
    # This CLI owns its child environment and only creates synthetic repositories.
    for name in tuple(os.environ):
        if name.startswith("GIT_"):
            del os.environ[name]
    os.environ.update(GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull,
                      GIT_TERMINAL_PROMPT="0", GIT_TEMPLATE_DIR="",
                      GIT_AUTHOR_NAME="Orders demo", GIT_AUTHOR_EMAIL="orders@example.invalid",
                      GIT_COMMITTER_NAME="Orders demo", GIT_COMMITTER_EMAIL="orders@example.invalid")


def json_file(path, value):
    path.write_text(json.dumps(value, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


def yaml_file(path, value):
    path.write_text(yaml.safe_dump(value, sort_keys=False), encoding="utf-8")


def commit(repo, title):
    git(repo, "add", "--all")
    git(repo, "commit", "-qm", title)
    return git(repo, "rev-parse", "HEAD")


def registry(migrated):
    value = yaml.safe_load((DEMO / "consumers.yml").read_text())
    if not migrated:
        for row in value["consumers"]:
            row["version"] = "1.0.0"
    return value


class History:
    def __init__(self, temp, seed, policy):
        self.repo, self.remote, self.policy = temp / "work", temp / "remote.git", policy
        temp.mkdir()
        git(temp, "clone", "-q", "--bare", seed, self.remote)
        git(temp, "clone", "-q", self.remote, self.repo)
        self.refresh()
        git(self.repo, "switch", "-qc", "proposal")

    def refresh(self):
        git(self.repo, "fetch", "-q", "--tags", "origin",
            f"{self.policy.checkpoint_ref}:{self.policy.checkpoint_ref}")

    def schema(self, version):
        contract = ReleaseHistory(self.remote).resolve(ReleaseId(PRODUCT, version)).contract
        return contract.source.json(contract.resources["schema"].path)

    def pins(self):
        history = ReleaseHistory(self.remote)
        records = ConsumerRegistry(GitSource(self.remote, "main"), "consumers.yml", history).records
        return {key: row["version"] for key, row in records.items()}

    def decide(self, title, output=None):
        repo, policy = self.repo, self.policy
        base, head = git(repo, "rev-parse", "main"), commit(repo, title)
        before = git(self.remote, "show-ref")
        changes = ChangeSet(repo, base, head, "contracts", "models")
        report = ReleaseDecision(changes, published_repo=repo,
                                 consumer_registry="consumers.yml", full=True).evaluate()
        if output:
            output.mkdir()
            json_file(output / "dpm.json", report)
            (output / "commit.patch").write_text(git(repo, "format-patch", "-1", "--stdout", head) + "\n")
        try:
            preview = check_main_update(repo, policy, base, head)
        except InputError as error:
            require(error.stage == "release_check_failed" and report["status"] != "passed", str(error))
            require(before == git(self.remote, "show-ref"), "refused change altered published history")
            return head, report
        require(report == preview.report and report["status"] == "passed", "inconsistent decisions")
        git(repo, "push", "-q", "origin", f"{head}:{policy.target_ref}")
        git(repo, "update-ref", policy.target_ref, head, base)
        plan = plan_publication(repo, policy, head)
        require(plan == preview, "publication differs from the checked candidate")
        push_atomic(repo, "origin", plan)
        self.refresh()
        require(plan_publication(self.remote, policy, head) is None, "publication replay failed")
        if output:
            json_file(output / "published.json", ReleaseHistory(self.remote).evidence())
        return head, report


def baseline(temp):
    source = temp / "bootstrap"
    source.mkdir()
    git(source, "init", "-q", "-b", "main")
    shutil.copytree(DEMO.parent / "examples/canonical/order/v1", source / "models/order/v1")
    (source / "contracts").mkdir()
    (source / "contracts/.keep").touch()
    shutil.copyfile(DEMO / "dpm-policy.yaml", source / "dpm-policy.yaml")
    yaml_file(source / "consumers.yml", {"version": "1.0", "consumers": []})
    anchor = commit(source, "Bootstrap orders demo")
    context = hashlib.sha256(b"orders demo local publication context v1").hexdigest()
    policy = PublicationPolicy(context, "contracts", "models", "consumers.yml", anchor)
    item = bootstrap_object(source, policy)
    git(source, "hash-object", "-w", "-t", "tree", "--stdin", data=b"")
    require(git(source, "hash-object", "-w", "-t", item.kind, "--stdin", data=item.data) == item.oid,
            "bootstrap object mismatch")
    git(source, "update-ref", item.ref, item.oid)
    client = History(temp / "seed", source, policy)
    shutil.copytree(DEMO / "contracts/orders/v1", client.repo / "contracts/orders/v1")
    client.decide("Publish orders 1.0.0")
    yaml_file(client.repo / "consumers.yml", registry(False))
    base, _ = client.decide("Register reporting and customer service on 1.0.0")
    return client.remote, policy, base
