"""Real Git orchestration with synthetic credentials; no network or live ACL claim."""

import ast
import importlib.util
import os
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from dpm.lib.inputs import InputError
from dpm.publication_journal import read_checkpoint
from dpm.publication_transport import push_atomic
from test_publication_plan import client  # noqa: F401 -- shared real-Git fixture

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="POSIX GitLab adapter")



def load(path, name):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.mark.parametrize("fault", ["lost-ack", "before-push", "target-advance", "checkpoint-rewind", "stale-before-push"])
def test_ci_publication_refetches_before_classifying_push_result(client, repo_root, tmp_path, monkeypatch, fault):  # noqa: F811 -- imported pytest fixture
    root, git, policy, base, candidate = client
    source = candidate()
    git("update-ref", policy.target_ref, source, base)
    server = tmp_path / "ci-server.git"
    git("clone", "--bare", str(root), str(server))
    anchor = read_checkpoint(server, policy).oid
    if fault == "stale-before-push":
        git("checkout", "-B", "queued-job-overtaken", source)
        git("commit", "--allow-empty", "-m", "newer main before queued job starts")
        later = git("rev-parse", "HEAD")
        git("-C", str(server), "fetch", "--no-tags", str(root), later)
        git("-C", str(server), "update-ref", policy.target_ref, later)
    initial_refs = git("-C", str(server), "show-ref")
    agent = load(repo_root / "dev/gitlab-local/ci-agent.py", "test_ci_agent")
    config = {"runtime": str(tmp_path / "runtime"), "project_id": 3,
              "origin": str(server), "publication_policy": policy.binding()}
    monkeypatch.setattr(agent, "installation", lambda *args: config)
    # Isolate the orchestration environment and import path from the pytest host.
    # Root ownership and Ubuntu installation are verified separately on stand.
    monkeypatch.setattr(os, "environ", dict(os.environ))
    monkeypatch.setattr(sys, "path", list(sys.path))
    for key, value in {"CI_PROJECT_ID": "3", "CI_COMMIT_SHA": source, "CI_PIPELINE_SOURCE": "push",
                       "CI_COMMIT_BRANCH": "main", "CI_COMMIT_REF_PROTECTED": "true",
                       "DPM_PUBLISH_TOKEN": "synthetic-test-token"}.items():
        monkeypatch.setenv(key, value)
    calls = {"push": 0, "fetch": 0}
    fetch = agent.fetch

    def counted_fetch(*args):
        calls["fetch"] += 1
        return fetch(*args)

    def simulated_push(repo, remote, plan):
        calls["push"] += 1
        if fault == "before-push":
            raise InputError("synthetic", "git", "failure before write")
        push_atomic(repo, remote, plan)
        if fault == "target-advance":
            git("checkout", "-B", "later", source)
            git("commit", "--allow-empty", "-m", "out of order target")
            later = git("rev-parse", "HEAD")
            git("-C", str(server), "fetch", "--no-tags", str(root), later)
            git("-C", str(server), "update-ref", policy.target_ref, later)
        elif fault == "checkpoint-rewind":
            git("-C", str(server), "update-ref", policy.checkpoint_ref, anchor)
        raise InputError("synthetic", "git", "lost acknowledgment")

    monkeypatch.setattr(agent, "fetch", counted_fetch)
    monkeypatch.setattr("dpm.publication_transport.push_atomic", simulated_push)
    args = SimpleNamespace(mode="publish", config=Path("unused"), config_sha256="a" * 64)
    if fault == "lost-ack":
        result = agent.run(args)
        assert result["status"] == "passed"
        assert result["source_commit"] == source
        assert read_checkpoint(server, policy).source_commit == source
    elif fault == "before-push":
        with pytest.raises(ValueError, match="remains pending"):
            agent.run(args)
        assert read_checkpoint(server, policy).oid == anchor
        assert not git("-C", str(server), "for-each-ref", "--format=%(refname)", "refs/tags/dpm/releases/")
    elif fault == "stale-before-push":
        with pytest.raises(InputError, match="no longer current main"):
            agent.run(args)
        assert calls == {"push": 0, "fetch": 1}
        assert git("-C", str(server), "show-ref") == initial_refs
        return
    else:
        with pytest.raises(InputError, match="no longer current main|inventory disagrees"):
            agent.run(args)
    assert calls == {"push": 1, "fetch": 2}


@pytest.mark.parametrize("event", ["detached", "merged_result", "wrong-head", "wrong-merge", "unsupported"])
def test_real_git_preview_binds_the_exact_mr_ref_before_release_check(client, repo_root, tmp_path, monkeypatch, event):  # noqa: F811 -- fixture
    root, git, policy, _, candidate = client
    source = candidate()
    server = tmp_path / "preview.git"
    git("clone", "--bare", str(root), str(server))
    actual_event = "merged_result" if event in {"merged_result", "wrong-merge"} else "detached"
    suffix = "merge" if actual_event == "merged_result" else "head"
    git("-C", str(server), "update-ref", "refs/merge-requests/11/" + suffix, source)
    agent = load(repo_root / "dev/gitlab-local/ci-agent.py", "test_preview_agent")
    config = {"runtime": str(tmp_path / "runtime"), "project_id": 3,
              "origin": str(server), "publication_policy": policy.binding()}
    monkeypatch.setattr(agent, "installation", lambda *args: config)
    monkeypatch.setattr(os, "environ", dict(os.environ))
    monkeypatch.setattr(sys, "path", list(sys.path))
    for key, value in {"CI_PROJECT_ID": "3", "CI_COMMIT_SHA": source,
                       "CI_PIPELINE_SOURCE": "merge_request_event", "CI_MERGE_REQUEST_IID": "11",
                       "CI_MERGE_REQUEST_EVENT_TYPE": "merge_train" if event == "unsupported" else actual_event,
                       "CI_JOB_TOKEN": "synthetic-local-token"}.items():
        monkeypatch.setenv(key, value)
    before = git("-C", str(server), "show-ref")
    args = SimpleNamespace(mode="preview", config=Path("unused"), config_sha256="a" * 64)
    if event.startswith("wrong"):
        monkeypatch.setenv("CI_COMMIT_SHA", policy.bootstrap_commit)

        def unexpected_check(*args, **kwargs):
            raise AssertionError("release check must not run for a mismatched MR ref")

        monkeypatch.setattr("dpm.release.ReleaseDecision", unexpected_check)
        with pytest.raises(ValueError, match="MR source changed"):
            agent.run(args)
    elif event == "unsupported":
        monkeypatch.setattr(agent, "fetch", lambda *args: pytest.fail("unsupported event must not fetch"))
        with pytest.raises(ValueError, match="unsupported MR"):
            agent.run(args)
    else:
        report = agent.run(args)
        assert report["status"] == "passed"
        assert report["comparison"]["head_commit"] == source
    assert git("-C", str(server), "show-ref") == before


@pytest.mark.parametrize("prompt,allowed", [
    ("Username for 'http://gitlab:8929': ", True),
    ("Password for 'http://oauth2@gitlab:8929/kruma/client.git': ", True),
    ("Password for 'http://oauth2@other:8929': ", False),
    ("Password for 'http://oauth2@gitlab:8930': ", False),
    ("Password for 'https://oauth2@gitlab:8929': ", False),
    ("Password for 'http://other-user@gitlab:8929': ", False),
    ("Password for 'http://oauth2@gitlab:8929/other.git': ", False),
    ("Password for 'http://oauth2@gitlab:8929?redirect=other': ", False),
    ("Password for malformed", False),
])
def test_askpass_is_bound_to_configured_origin(repo_root, prompt, allowed):
    env = {"PATH": "/usr/bin:/bin", "DPM_GIT_ORIGIN": "http://gitlab:8929/kruma/client.git",
           "DPM_GIT_USERNAME": "oauth2", "DPM_GIT_TOKEN": "synthetic-test-token"}
    result = subprocess.run([sys.executable, "-I", "-S", str(repo_root / "dev/gitlab-local/git-askpass.py"), prompt],
                            env=env, capture_output=True)
    assert (result.returncode == 0) == allowed
    if not allowed:
        assert result.stdout == b"" and b"synthetic-test-token" not in result.stderr


def test_prepare_refuses_existing_output_before_creating_build_environment(repo_root, tmp_path):
    output = tmp_path / "accepted"
    output.mkdir()
    sentinel = output / "accepted.txt"
    sentinel.write_text("immutable evidence\n")
    missing = tmp_path / "must-not-create/bin/python"
    result = subprocess.run([sys.executable, "-I", "-S", str(repo_root / "dev/gitlab-local/prepare.py"),
        "--output", str(output), "--build-python", str(missing)], capture_output=True)
    assert result.returncode != 0
    assert sentinel.read_text() == "immutable evidence\n"
    assert not missing.parent.parent.exists()
    assert list(output.iterdir()) == [sentinel]


@pytest.mark.parametrize("strategy,submodules", [("fetch", "none"), ("clone", "none"), ("none", "recursive"), ("none", "none")])
def test_root_runner_guard_stops_overrides_before_sources(repo_root, tmp_path, strategy, submodules):
    controller = load(repo_root / "dev/gitlab-local/integration.py", "test_integration_controller")
    marker = tmp_path / "would-fetch-sources"
    script = controller.SOURCE_GUARD + '\nprintf prepared > "$1"\n'
    result = subprocess.run(["/bin/sh", "-c", script, "guard", str(marker)],
        env={"PATH": "/usr/bin:/bin", "GIT_STRATEGY": strategy, "GIT_SUBMODULE_STRATEGY": submodules}, capture_output=True)
    assert marker.exists() == (strategy == submodules == "none")
    assert (result.returncode == 0) == marker.exists()


@pytest.mark.parametrize("protocol,profile", [("http", "git.json"), ("ssh", "git.json"),
                                              ("web", "web.json"), ("unknown", None), ("ssh; echo injected", None)])
def test_launcher_selects_only_explicit_protocol_profile(repo_root, tmp_path, protocol, profile):
    controller = load(repo_root / "dev/gitlab-local/integration.py", "test_transport_controller")
    runtime = tmp_path / "runtime"
    runtime.mkdir()
    (runtime / "gate.py").write_text("import sys\nfrom pathlib import Path\nprint(Path(sys.argv[1]).name)\n")
    script = controller.transport_launcher(runtime, tmp_path / "web.json", tmp_path / "git.json", python=sys.executable)
    launcher = tmp_path / "hook"
    launcher.write_bytes(script)
    result = subprocess.run(["/bin/sh", str(launcher)], env={"GL_PROTOCOL": protocol}, capture_output=True)
    if profile is None:
        assert result.returncode != 0
        assert b"unexpected_protocol" in result.stdout
    else:
        assert result.returncode == 0
        assert result.stdout.decode().strip() == profile


def test_embedded_operator_scripts_compile_before_any_remote_action(repo_root):
    tree = ast.parse((repo_root / "dev/gitlab-local/integration.py").read_text())
    count = 0
    for node in ast.walk(tree):
        if isinstance(node, ast.Constant) and isinstance(node.value, str) and node.value.startswith("import ") and "\n" in node.value:
            compile(node.value, "<trusted-operator>", "exec")
            count += 1
    assert count >= 3


@pytest.mark.parametrize("kind,present,allowed", [("preview", False, True), ("preview", True, False),
                                                ("publisher", True, True), ("publisher", False, False)])
def test_root_job_guard_proves_credential_scope_without_printing_token(repo_root, kind, present, allowed):
    controller = load(repo_root / "dev/gitlab-local/integration.py", "test_job_guard")
    env = {"GIT_STRATEGY": "none", "GIT_SUBMODULE_STRATEGY": "none"}
    if present:
        env["DPM_PUBLISH_TOKEN"] = "synthetic-must-not-be-logged"
    result = subprocess.run(["/bin/sh", "-c", controller.job_guard(kind)], env=env, capture_output=True)
    assert (result.returncode == 0) == allowed
    assert b"synthetic-must-not-be-logged" not in result.stdout + result.stderr


@pytest.mark.parametrize("fault", ["source-override", "missing-token", "symlink"])
def test_runner_starts_with_current_failure_report_instead_of_old_green(repo_root, tmp_path, fault):
    controller = load(repo_root / "dev/gitlab-local/integration.py", "test_report_initializer")
    root = tmp_path / "builds"
    work = root / "project"
    work.mkdir(parents=True)
    report = work / "dpm-report.json"
    import json
    sentinel = tmp_path / "sentinel"
    sentinel.write_text("must survive\n")
    if fault == "symlink":
        report.symlink_to(sentinel)
    else:
        report.write_text('{"status":"passed","source_commit":"old"}')
    env = {"PATH": "/usr/bin:/bin", "CI_PROJECT_DIR": str(work), "CI_COMMIT_SHA": "b" * 40,
           "GIT_STRATEGY": "fetch" if fault == "source-override" else "none", "GIT_SUBMODULE_STRATEGY": "none"}
    script = controller.runner_scripts("publisher", builds_root=str(root), python=sys.executable)["pre_build_script"]
    result = subprocess.run(["/bin/sh", "-c", script], env=env, capture_output=True)
    assert result.returncode != 0
    if fault != "symlink":
        assert json.loads(report.read_text()) == {"status": "cannot_validate", "stage": "job_incomplete",
                                               "mode": "publisher", "source_commit": "b" * 40}
    assert sentinel.read_text() == "must survive\n"
