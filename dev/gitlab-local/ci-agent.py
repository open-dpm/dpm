"""Pinned CI entry point: fresh bare preview or exact postmerge publication.

Run with Python -I -S -B from a root-owned runtime. Public installation config
and its expected digest are literals in external pinned CI, never author vars.
No author checkout, import, Git hooks, filters, submodules or scripts execute.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import stat
import subprocess
import sys
import tempfile
from pathlib import Path
from urllib.parse import urlsplit


def trusted(path: Path) -> None:
    for item in [*reversed(path.absolute().parents), path.absolute()]:
        info = item.lstat()
        if stat.S_ISLNK(info.st_mode) or info.st_uid != 0 or info.st_mode & 0o022:
            raise ValueError("untrusted CI installation")


def sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def installation(path: Path, expected: str) -> dict:
    if not re.fullmatch(r"[0-9a-f]{64}", expected):
        raise ValueError("pinned config SHA256 required")
    trusted(path)
    if sha(path) != expected:
        raise ValueError("CI installation config changed")
    config = json.loads(path.read_text())
    runtime = Path(config["runtime"])
    trusted(runtime)
    manifest = runtime / "installed-manifest.json"
    trusted(manifest)
    if sha(manifest) != config["installed_manifest_sha256"]:
        raise ValueError("CI runtime manifest changed")
    files = json.loads(manifest.read_text())
    for name, digest in files.items():
        relative = Path(name)
        if relative.is_absolute() or ".." in relative.parts:
            raise ValueError("invalid runtime manifest path")
        item = runtime / relative
        trusted(item)
        if sha(item) != digest:
            raise ValueError("CI runtime file changed")
    if Path(__file__).absolute() != runtime / "ci-agent.py" or "ci-agent.py" not in files:
        raise ValueError("CI entry point binding mismatch")
    parsed = urlsplit(config["origin"])
    if (parsed.scheme not in {"http", "https"} or not parsed.hostname
            or parsed.username is not None or parsed.password is not None or parsed.query or parsed.fragment
            or parsed.path != "/" + config["project_path"] + ".git"):
        raise ValueError("explicit credential-free origin/project binding required")
    if sys.version_info[:3] != (3, 12, 3) or sys.platform != "linux" or os.getuid() == 0:
        raise ValueError("expected unprivileged Ubuntu Python3.12.3 CI worker")
    return config


def command(repo: Path, *args: str) -> bytes:
    result = subprocess.run(["/usr/bin/git", "--no-replace-objects", "-C", str(repo), *args],
                            capture_output=True, timeout=60)
    if result.returncode:
        raise ValueError("CI Git operation failed; no credentials or raw stderr logged")
    return result.stdout


def fetch(repo: Path, config: dict, head: str, mr_ref: str | None) -> None:
    policy = config["publication_policy"]
    specs = [f'+{ref}:{ref}' for ref in (policy["target_ref"], policy["checkpoint_ref"])]
    specs.append("+refs/tags/dpm/releases/*:refs/tags/dpm/releases/*")
    if mr_ref:
        specs.append(f"+{mr_ref}:refs/dpm/candidate")
    command(repo, "fetch", "--no-tags", "--prune", "--", config["origin"], *specs)
    if mr_ref and command(repo, "rev-parse", "refs/dpm/candidate^{commit}").decode().strip() != head:
        raise ValueError("MR source changed; candidate does not match exact pipeline commit")


def run(args) -> dict:
    config = installation(args.config, args.config_sha256)
    job = {key: os.environ.get(key, "") for key in [
        "CI_PROJECT_ID", "CI_COMMIT_SHA", "CI_PIPELINE_SOURCE", "CI_COMMIT_BRANCH",
        "CI_COMMIT_REF_PROTECTED", "CI_MERGE_REQUEST_IID", "CI_MERGE_REQUEST_EVENT_TYPE",
        "CI_JOB_TOKEN", "DPM_PUBLISH_TOKEN",
    ]}
    head = job["CI_COMMIT_SHA"]
    if job["CI_PROJECT_ID"] != str(config["project_id"]) or not re.fullmatch(r"[0-9a-f]{40}", head):
        raise ValueError("CI project/source binding mismatch")
    if args.mode == "preview":
        iid = job["CI_MERGE_REQUEST_IID"]
        event = job["CI_MERGE_REQUEST_EVENT_TYPE"] or "detached"
        if job["CI_PIPELINE_SOURCE"] != "merge_request_event" or not re.fullmatch(r"[1-9][0-9]{0,9}", iid):
            raise ValueError("preview requires a merge-request pipeline")
        if event not in {"detached", "merged_result"}:
            raise ValueError("unsupported MR pipeline event")
        mr_ref = f"refs/merge-requests/{iid}/" + ("merge" if event == "merged_result" else "head")
        username, token = "gitlab-ci-token", job["CI_JOB_TOKEN"]
    else:
        if (job["CI_PIPELINE_SOURCE"] != "push" or job["CI_COMMIT_BRANCH"] != "main"
                or job["CI_COMMIT_REF_PROTECTED"] != "true"):
            raise ValueError("publisher requires protected main push pipeline")
        mr_ref = None
        username, token = "oauth2", job["DPM_PUBLISH_TOKEN"]
    if not token:
        raise ValueError("required CI transport credential unavailable")
    os.environ.clear()
    os.environ.update({"PATH": "/usr/bin:/bin", "HOME": "/nonexistent", "LC_ALL": "C",
        "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_SYSTEM": "/dev/null", "GIT_CONFIG_GLOBAL": "/dev/null",
        "GIT_CONFIG_COUNT": "3", "GIT_CONFIG_KEY_0": "core.hooksPath", "GIT_CONFIG_VALUE_0": "/dev/null",
        "GIT_CONFIG_KEY_1": "http.followRedirects", "GIT_CONFIG_VALUE_1": "false",
        "GIT_CONFIG_KEY_2": "credential.useHttpPath", "GIT_CONFIG_VALUE_2": "true",
        "GIT_NO_REPLACE_OBJECTS": "1", "GIT_NO_LAZY_FETCH": "1", "GIT_TERMINAL_PROMPT": "0",
        "GIT_ASKPASS": str(Path(config["runtime"]) / "git-askpass.py"),
        "DPM_GIT_USERNAME": username, "DPM_GIT_TOKEN": token, "DPM_GIT_ORIGIN": config["origin"],
        "PYTHONNOUSERSITE": "1", "PYTHONSAFEPATH": "1"})
    sys.path.insert(0, str(Path(config["runtime"]) / "site-packages"))
    from dpm.comparison import ChangeSet
    from dpm.lib.inputs import InputError
    from dpm.publication_journal import PublicationPolicy, read_checkpoint, require_published
    from dpm.publication_plan import current_commit, plan_publication, verify_terminal
    from dpm.publication_transport import push_atomic
    from dpm.release import ReleaseDecision
    from dpm.release_history import ReleaseHistory
    policy = PublicationPolicy(**config["publication_policy"])
    with tempfile.TemporaryDirectory(prefix="dpm-ci-") as directory:
        repo = Path(directory)
        command(repo, "init", "--bare", "--template=", "--initial-branch=main")
        fetch(repo, config, head, mr_ref)
        if args.mode == "preview":
            base = current_commit(repo, policy.target_ref)
            checkpoint = read_checkpoint(repo, policy)
            history = ReleaseHistory(repo)
            require_published(history, checkpoint, source_commit=base)
            verify_terminal(repo, policy, checkpoint, history)
            report = ReleaseDecision(ChangeSet(repo, base, head, policy.contracts_root, policy.registry_root),
                published_history=history, consumer_registry=policy.consumer_registry, full=True).evaluate()
            if current_commit(repo, policy.target_ref) != base:
                raise ValueError("local target changed during preview")
            return report
        plan = plan_publication(repo, policy, head)
        if plan is not None:
            try:
                push_atomic(repo, config["origin"], plan)
            except InputError:
                # A lost ACK is not permission to skip individually existing refs.
                # Fresh whole-batch terminal replay below is the only success path.
                pass
            fetch(repo, config, head, None)
            if plan_publication(repo, policy, head) is not None:
                raise ValueError("publication remains pending; retry the same job without version bump")
        return {"status": "passed", "operation": "publication", "source_commit": head,
                "checkpoint": read_checkpoint(repo, policy).oid}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=["preview", "publish"])
    parser.add_argument("--config", type=Path, required=True)
    parser.add_argument("--config-sha256", required=True)
    args = parser.parse_args()
    try:
        report = run(args)
        raw = (json.dumps(report, indent=2, sort_keys=True) + "\n").encode()
        fd = os.open("dpm-report.json", os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600)
        with os.fdopen(fd, "wb") as output:
            output.write(raw)
        print(json.dumps({"status": report["status"], "mode": args.mode}))
        return 0 if report["status"] == "passed" else 1
    except Exception as error:
        # No arbitrary exceptions, Git stderr, config or environment values.
        print(json.dumps({"status": "cannot_validate", "mode": args.mode,
                          "stage": getattr(error, "stage", "ci_binding_or_transport")}))
        return 1
    finally:
        for name in ("DPM_GIT_TOKEN", "DPM_GIT_USERNAME", "DPM_GIT_ORIGIN", "DPM_PUBLISH_TOKEN", "CI_JOB_TOKEN"):
            os.environ.pop(name, None)


if __name__ == "__main__":
    raise SystemExit(main())
