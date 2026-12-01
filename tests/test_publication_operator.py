"""Controller failure boundaries; private state is represented by synthetic data."""

import ast
import base64
import hashlib
import importlib.util
import io
import json
import subprocess
import sys
import tarfile
from pathlib import Path
from types import SimpleNamespace

import pytest

from test_publication_plan import client  # noqa: F401 -- shared real-Git fixture

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="POSIX GitLab adapter")



@pytest.fixture
def controller(repo_root):
    spec = importlib.util.spec_from_file_location("test_publication_operator", repo_root / "dev/gitlab-local/integration.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.mark.parametrize("wrong_source", [False, True])
def test_wait_retry_uses_only_the_created_job_id(controller, monkeypatch, wrong_source):
    calls = []
    def api(state, method, route):
        calls.append(route)
        assert route == "/projects/3/jobs/9"  # An older successful job must not be selected.
        return 200, {"id": 9, "name": "dpm:publish", "status": "pending" if len(calls) == 1 else "failed",
                     "pipeline": {"sha": "other" if wrong_source else "head", "project_id": 3, "ref": "main"}}
    monkeypatch.setattr(controller.time, "sleep", lambda *args: None)
    state = {"integration4": {"project_id": 3}}
    if wrong_source:
        with pytest.raises(RuntimeError, match="exact selected"):
            controller.wait_main_job(state, SimpleNamespace(api=api), "head", job_id=9)
    else:
        result = controller.wait_main_job(state, SimpleNamespace(api=api), "head", job_id=9)
        assert result["id"] == 9 and result["status"] == "failed"
        assert len(calls) == 2


@pytest.mark.parametrize("fault", ["head", "job", "pipeline"])
def test_preview_rejects_wrong_artifact_or_unsuccessful_positive_job(controller, monkeypatch, tmp_path, fault):
    state = {"integration4": {"project_id": 3, "candidate": {"mr": 1, "source": "head"}}}
    def api(state, method, route):
        if "/merge_requests/" in route:
            return 200, {"head_pipeline": {"id": 5, "sha": "head", "status": "failed" if fault == "pipeline" else "success"}}
        if route.endswith("/jobs"):
            return 200, [{"id": 7, "name": "dpm:check-release", "status": "failed" if fault == "job" else "success"}]
        return 200, {"status": "passed", "comparison": {"head_commit": "other" if fault == "head" else "head"}}
    monkeypatch.setattr(controller, "REPORT", tmp_path)
    with pytest.raises(RuntimeError, match="artifact|Positive preview"):
        controller.preview_evidence(state, SimpleNamespace(api=api), "candidate")
    assert json.loads((tmp_path / "candidate-preview.json").read_text())["passed"] is False


@pytest.mark.parametrize("fault", [None, "origin", "sha", "runtime"])
def test_credential_probe_config_is_bound_to_immutable_external_ci(controller, monkeypatch, tmp_path, fault):
    state = {"integration4": {"project_id": 3, "checks_id": 4, "ci_sha": "a" * 40}}
    runtime = "/opt/dpm-ci/" + "b" * 64
    config = {"origin": "http://gitlab:8929/kruma/dpm-client-v4.git", "project_id": 3,
              "project_path": "kruma/dpm-client-v4", "runtime": runtime}
    if fault == "origin":
        config["origin"] = "https://foreign.invalid/repo.git"
    path = tmp_path / "client.json"
    path.write_text(json.dumps(config))
    (tmp_path / "build.json").write_text(json.dumps({"kit_path": str(tmp_path / "kit"), "artifact": {"manifest_sha256": "b" * 64}}))
    monkeypatch.setattr(controller, "approved_ci_template", lambda *args: ("/opt/dpm-ci/__DPM_RUNTIME_ID__/ci-agent.py --config-sha256 __DPM_CONFIG_SHA256__\n") * 2)
    digest = hashlib.sha256(path.read_bytes()).hexdigest() if fault != "sha" else "c" * 64
    ci_runtime = runtime if fault != "runtime" else "/opt/dpm-ci/" + "d" * 64
    text = (ci_runtime + "/ci-agent.py --config-sha256 " + digest + "\n") * 2
    def api(state, method, route):
        assert route == "/projects/4/repository/files/.gitlab-ci.yml?ref=" + "a" * 40
        return 200, {"content": base64.b64encode(text.encode()).decode()}
    monkeypatch.setattr(controller, "REPORT", tmp_path)
    if fault:
        with pytest.raises(RuntimeError, match="origin/project|immutable configured"):
            controller.bound_client_config(state, SimpleNamespace(api=api))
    else:
        assert controller.bound_client_config(state, SimpleNamespace(api=api)) == config


@pytest.mark.parametrize("readback", ["unchanged", "changed", "unavailable"])
def test_failed_permission_audit_reads_back_server_refs(controller, monkeypatch, tmp_path, readback):
    state = {"integration4": {"project_id": 3}}
    calls = []
    def inventory(*args):
        calls.append("read")
        if len(calls) == 2 and readback == "unavailable":
            raise RuntimeError("readback unavailable")
        return {"refs/heads/main": "other" if len(calls) == 2 and readback == "changed" else "head"}
    def fail(*args):
        raise RuntimeError("audit interrupted")
    monkeypatch.setattr(controller, "audit_access", lambda *args, **kwargs: {})
    monkeypatch.setattr(controller, "verify_gate_binding", fail)
    monkeypatch.setattr(controller, "server_ref_inventory", inventory)
    monkeypatch.setattr(controller, "REPORT", tmp_path)
    expected = {"unchanged": "audit interrupted", "changed": "changed refs", "unavailable": "readback uncertain"}[readback]
    with pytest.raises(RuntimeError, match=expected):
        controller.audit_protected_refs(state, SimpleNamespace(save_state=lambda *args: None))
    assert calls == ["read", "read"]
    assert bool(state["integration4"].get("admission_blocked")) is (readback != "unchanged")


def test_changed_extracted_ci_template_is_refused_before_lint_or_project_writes(controller, monkeypatch, tmp_path):
    template = b"approved CI template\n"
    manifest = json.dumps({"ci-template.yml": hashlib.sha256(template).hexdigest()}).encode()
    output = io.BytesIO()
    with tarfile.open(fileobj=output, mode="w") as archive:
        for name, content in [("ci-template.yml", template), ("manifest.json", manifest)]:
            item = tarfile.TarInfo("dpm-offline-inputs/" + name)
            item.size = len(content)
            archive.addfile(item, io.BytesIO(content))
    (tmp_path / "kit.tar").write_bytes(output.getvalue())
    artifact = {"sha256": hashlib.sha256(output.getvalue()).hexdigest(), "manifest_sha256": hashlib.sha256(manifest).hexdigest()}
    (tmp_path / "ci-template.yml").write_bytes(template)
    assert controller.approved_ci_template(tmp_path, artifact) == template.decode()
    (tmp_path / "ci-template.yml").write_text("malicious no-op CI\n")
    (tmp_path / "build.json").write_text(json.dumps({"kit_path": str(tmp_path), "artifact": artifact}))
    monkeypatch.setattr(controller, "REPORT", tmp_path)
    for name in ["audit_access", "verify_gate_binding"]:
        monkeypatch.setattr(controller, name, lambda *args, **kwargs: {})
    calls = []
    with pytest.raises(RuntimeError, match="Extracted CI template"):
        controller.runner({"integration4": {"installed": True, "project_id": 3}}, SimpleNamespace(api=lambda *args, **kwargs: calls.append(args)))
    assert calls == []


@pytest.mark.parametrize("mode,name", [("business_evidence", "business-previews.json"), ("audit_protected_refs", "ref-audit.json"), ("restart_and_replay", "restart-replay.json")])
def test_failed_repeated_acceptance_replaces_old_pass(controller, monkeypatch, tmp_path, mode, name):
    path = tmp_path / name
    path.write_text(json.dumps({"passed": True, "attempt": "old"}))
    monkeypatch.setattr(controller, "REPORT", tmp_path)
    def fail(*args, **kwargs):
        raise RuntimeError("read failed")
    for key in ["audit_access", "verify_gate_binding", "preview_evidence"]:
        monkeypatch.setattr(controller, key, fail)
    with pytest.raises(RuntimeError, match="read failed"):
        getattr(controller, mode)({"integration4": {"project_id": 3}}, SimpleNamespace())
    value = json.loads(path.read_text())
    assert value["passed"] is False and value["attempt"] != "old"


@pytest.mark.parametrize("fault", ["cleanup", "readback", "extra_ref"])
def test_resumed_fault_close_never_reuses_old_pass_or_wrong_inventory(controller, monkeypatch, tmp_path, fault):
    old_ref = "refs/tags/dpm/releases/data_product/orders/orders/1.0.0"
    new_ref = "refs/tags/dpm/releases/data_product/orders/orders/1.0.1"
    before = {"refs": {old_ref: ["old", "tag"]}}
    after = {"fully_replayed": True, "refs": {**before["refs"], new_ref: ["new", "tag"]}}
    if fault == "extra_ref":
        after["refs"]["refs/tags/dpm/releases/data_product/foreign/product/9.0.0"] = ["extra", "tag"]
    report = {"passed": True, "cleanup_verified": True, "retry_job": {"status": "success"}, "before": before, "after": after}
    path = tmp_path / "fault-recovery.json"
    path.write_text(json.dumps(report))
    closed = False
    opened = []
    def protect(*args, merge=0, **kwargs):
        nonlocal closed
        opened.append(merge)
        if merge == 0:
            closed = True
            if fault == "cleanup":
                raise RuntimeError("cleanup failed")
    def verify(*args, **kwargs):
        if closed and fault == "readback":
            raise RuntimeError("readback failed")
    for name in ["verify_gate_binding", "verify_protections", "verify_ci_binding"]:
        monkeypatch.setattr(controller, name, verify)
    monkeypatch.setattr(controller, "protect", protect)
    monkeypatch.setattr(controller, "inspect_publication", lambda *args: after)
    monkeypatch.setattr(controller, "refused_merge", lambda *args: {})
    monkeypatch.setattr(controller, "REPORT", tmp_path)
    def api(*args, **kwargs):
        return 200, {"head_pipeline": {"id": 3, "sha": "head", "status": "success"}}
    expected = "mismatched retry release inventory" if fault == "extra_ref" else fault + " failed"
    with pytest.raises(RuntimeError, match=expected):
        controller.fault_close({"integration4": {"project_id": 3, "stale_patch": {"mr": 4}}}, SimpleNamespace(api=api))
    saved = json.loads(path.read_text())
    assert saved["passed"] is False and saved["cleanup_verified"] is False
    if fault == "extra_ref":
        assert opened == []


@pytest.mark.parametrize("failure", ["open", "install", "retry"])
def test_fault_acceptance_always_restores_gate_runner_and_merge(controller, monkeypatch, tmp_path, failure):
    state = {"integration4": {"project_id": 3, "publisher_runner": {"id": 7},
                             "atomic_patch": {"mr": 1, "source": "head"},
                             "stale_patch": {"mr": 2, "source": "head"}}}
    events = []

    def api(state, method, route, data=None, **kwargs):
        if method == "GET":
            return 200, {"state": "opened", "head_pipeline": {"status": "success", "sha": "head"}}
        if route.startswith("/runners/"):
            events.append(("paused", data["paused"]))
            return 200, {}
        if route.endswith("/retry"):
            raise RuntimeError("retry failed")
        return 200, {"state": "merged", "merge_commit_sha": "merged"}

    def protect(*args, merge=0, **kwargs):
        events.append(("merge", merge))
        if merge and failure == "open":
            raise RuntimeError("open failed after write")

    def fault(*args, enabled):
        events.append(("fault", enabled))
        if enabled and failure == "install":
            raise RuntimeError("install failed after write")
        return {}

    for name in ["audit_access", "verify_gate_binding", "verify_protections", "verify_ci_binding", "refused_merge"]:
        monkeypatch.setattr(controller, name, lambda *args, **kwargs: {})
    monkeypatch.setattr(controller, "fault_log_evidence", lambda *args: {"passed": True})
    before = {"fully_replayed": True, "main": "base", "checkpoint": "cp", "refs": {}}
    pending = {**before, "main": "merged", "fully_replayed": False}
    snapshots = iter([before, pending, pending])
    monkeypatch.setattr(controller, "inspect_publication", lambda *args: next(snapshots))
    monkeypatch.setattr(controller, "wait_main_job", lambda *args, **kwargs: {"status": "failed", "id": 8})
    monkeypatch.setattr(controller, "controlled_publication_fault", fault)
    monkeypatch.setattr(controller, "protect", protect)
    monkeypatch.setattr(controller, "REPORT", tmp_path)
    with pytest.raises(RuntimeError, match=failure + " failed"):
        controller.fault_cycle(state, SimpleNamespace(api=api, save_state=lambda *args: None))
    assert events[-2:] == [("paused", False), ("merge", 0)]
    if failure != "open":
        assert ("fault", False) in events


@pytest.mark.parametrize("cleanup_failure", [None, "close", "readback"])
def test_fault_acceptance_cannot_report_pass_before_cleanup_readback(controller, monkeypatch, tmp_path, cleanup_failure):
    state = {"integration4": {"project_id": 3, "publisher_runner": {"id": 7},
                             "atomic_patch": {"mr": 1, "source": "head"},
                             "stale_patch": {"mr": 2, "source": "head"}}}
    closed = False

    def api(state, method, route, data=None, **kwargs):
        if method == "GET":
            return 200, {"state": "opened", "head_pipeline": {"status": "success", "sha": "head"}}
        return 200, {"state": "merged", "merge_commit_sha": "merged", "id": 10}

    def protect(*args, merge=0, **kwargs):
        nonlocal closed
        if not merge:
            closed = True
            if cleanup_failure == "close":
                raise RuntimeError("close failed")

    def verify(*args, **kwargs):
        if closed and cleanup_failure == "readback":
            raise RuntimeError("readback failed")

    before = {"fully_replayed": True, "main": "base", "checkpoint": "cp", "refs": {}}
    pending = {**before, "main": "merged", "fully_replayed": False}
    after = {**before, "main": "merged", "published_source": "merged", "checkpoint": "cp2",
             "refs": {"refs/tags/dpm/releases/data_product/orders/orders/1.0.1": ["tag", "tag"]}}
    snapshots = iter([before, pending, pending, after, after])
    jobs = iter([{"id": 8, "status": "pending"}, {"id": 8, "status": "failed"}, {"id": 10, "status": "success"}])
    monkeypatch.setattr(controller, "inspect_publication", lambda *args: next(snapshots))
    monkeypatch.setattr(controller, "wait_main_job", lambda *args, **kwargs: next(jobs))
    for name in ["audit_access", "verify_gate_binding", "verify_protections", "verify_ci_binding"]:
        monkeypatch.setattr(controller, name, verify)
    for name in ["controlled_publication_fault", "refused_merge"]:
        monkeypatch.setattr(controller, name, lambda *args, **kwargs: {})
    monkeypatch.setattr(controller, "fault_log_evidence", lambda *args: {"passed": True})
    monkeypatch.setattr(controller, "protect", protect)
    monkeypatch.setattr(controller, "REPORT", tmp_path)
    c = SimpleNamespace(api=api, save_state=lambda *args: None)
    if cleanup_failure:
        with pytest.raises(RuntimeError, match=cleanup_failure + " failed"):
            controller.fault_cycle(state, c)
    else:
        controller.fault_cycle(state, c)
    report = json.loads((tmp_path / "fault-cycle.json").read_text())
    assert report["passed"] is (cleanup_failure is None)
    assert report.get("cleanup_verified", False) is (cleanup_failure is None)


def test_merge_window_is_closed_when_open_readback_fails(controller, monkeypatch):
    state = {"integration4": {"project_id": 3, "bootstrap_commit": "base", "first": {"mr": 1, "source": "head"}}}
    c = SimpleNamespace(api=lambda *args, **kwargs: (200, {"state": "opened", "head_pipeline": {"status": "success", "sha": "head"}}))
    monkeypatch.setattr(controller, "inspect_publication", lambda *args: {"fully_replayed": True, "main": "base"})
    for name in ["audit_access", "verify_gate_binding", "verify_protections", "verify_ci_binding"]:
        monkeypatch.setattr(controller, name, lambda *args, **kwargs: True)
    calls = []

    def protection(*args, merge=0, **kwargs):
        calls.append(merge)
        if merge == 30:
            raise RuntimeError("applied but readback lost")

    monkeypatch.setattr(controller, "protect", protection)
    with pytest.raises(RuntimeError, match="readback lost"):
        controller.merge_first(state, c)
    assert calls == [30, 0]


def test_disappeared_managed_project_is_not_recreated(controller):
    calls = []

    def api(state, method, *args, **kwargs):
        calls.append(method)
        return 404, None

    with pytest.raises(RuntimeError, match="disappeared"):
        controller.project({"integration4": {"project_id": 3}}, SimpleNamespace(api=api), controller.PROJECT, "project_id")
    assert calls == ["GET"]


def test_inherited_maintainer_is_refused_before_creating_project(controller):
    calls = []

    def api(state, method, route, *args, **kwargs):
        calls.append(method)
        if route.startswith("/projects/"):
            return 404, None
        if route == "/groups/kruma":
            return 200, {"id": 7, "parent_id": None, "shared_with_groups": []}
        if route == "/user":
            return 200, {"id": 1, "is_admin": True}
        return 200, [{"id": 1, "access_level": 50}, {"id": 2, "access_level": 40}]

    with pytest.raises(RuntimeError, match="Inherited group roles"):
        controller.project({}, SimpleNamespace(api=api), controller.PROJECT, "project_id")
    assert "POST" not in calls


def test_missing_active_hook_stops_admission_before_membership_writes(controller, monkeypatch):
    writes = []
    c = SimpleNamespace(api=lambda *args, **kwargs: writes.append(args))
    state = {"integration4": {"project_id": 3, "runner_connected": True, "installed": True}}
    monkeypatch.setattr(controller, "audit_access", lambda *args, **kwargs: True)

    def missing(*args):
        raise RuntimeError("active hook missing")

    monkeypatch.setattr(controller, "verify_gate_binding", missing)
    with pytest.raises(RuntimeError, match="active hook missing"):
        controller.start(state, c)
    assert writes == []


@pytest.mark.parametrize("row", [
    {"access_level": 40, "user_id": 2}, {"access_level": 40, "group_id": 3},
    {"access_level": 40, "deploy_key_id": 4}, {"access_level": 30},
])
def test_role_readback_refuses_user_group_key_exceptions(controller, row):
    assert not controller.exact_access_rows([row], 40)


def test_self_consistent_wrong_launcher_report_is_not_an_expected_launcher(controller):
    import hashlib
    bundle = "a" * 64
    runtime = Path("/opt/dpm-gate") / bundle
    web = Path("/etc/dpm-gate/project-3.json")
    native = Path("/etc/dpm-gate/project-3-git.json")
    receipt = {"runtime": str(runtime), "config": str(web)}
    expected = controller.transport_launcher(runtime, web, native)
    record = {"web_config": str(web), "git_config": str(native),
              "after": {controller.HOOK: {"sha256": hashlib.sha256(expected).hexdigest()}}}
    assert controller.expected_transport_launcher(3, bundle, receipt, record) == expected
    record["after"][controller.HOOK]["sha256"] = hashlib.sha256(b"#!/bin/sh\nexit 0\n").hexdigest()
    with pytest.raises(RuntimeError, match="independently reconstructed"):
        controller.expected_transport_launcher(3, bundle, receipt, record)


def test_failed_open_probe_latches_block_and_cannot_be_normalized_by_another_probe(controller, monkeypatch, tmp_path):
    state = {"integration4": {"project_id": 3, "installed": True, "runner_connected": True,
        "bootstrap_commit": "base", "bootstrap_checkpoint": "anchor", "publisher_token": "synthetic"}}
    before = {"main": "base", "checkpoint": "anchor", "fully_replayed": True, "refs": {}}
    after = {**before, "checkpoint": "unexpected-noop-receipt"}
    snapshots = iter([before, after])
    saved = []
    c = SimpleNamespace(save_state=lambda value: saved.append(value["integration4"].get("admission_blocked")))
    monkeypatch.setattr(controller, "REPORT", tmp_path)
    (tmp_path / "build.json").write_text(json.dumps({"image_id": "unused", "artifact": {"sha256": "a" * 64}}))
    (tmp_path / "client.json").write_text("{}")
    monkeypatch.setattr(controller, "inspect_publication", lambda *args: next(snapshots))
    monkeypatch.setattr(controller, "verify_gate_binding", lambda *args: True)
    monkeypatch.setattr(controller, "verify_protections", lambda *args, **kwargs: True)
    monkeypatch.setattr(controller.subprocess, "run", lambda *args, **kwargs: SimpleNamespace(
        returncode=0, stdout=b'{"refused":false,"codes":[]}'))
    with pytest.raises(RuntimeError, match="Native service refusal not proven"):
        controller.probe(state, c)
    assert saved == ["probe_changed_refs"]
    assert state["integration4"]["bootstrap_checkpoint"] == "anchor"
    # Restoring a refusing hook/current snapshot never clears the durable block.
    monkeypatch.setattr(controller, "inspect_publication", lambda *args: before)
    for action in [controller.probe, controller.configure_transports, controller.start]:
        with pytest.raises(RuntimeError, match="permanently blocked"):
            action(state, c)


def test_foreign_bootstrap_checkpoint_is_refused_without_changing_anchor(controller):
    state = {"integration4": {"bootstrap_commit": "base", "bootstrap_checkpoint": "anchor"}}
    c = SimpleNamespace(save_state=lambda value: None)
    with pytest.raises(RuntimeError, match="bootstrap changed"):
        controller.require_initial_anchor(state, c, {"main": "base", "checkpoint": "other",
                                                   "fully_replayed": True, "refs": {}})
    assert state["integration4"]["admission_blocked"]
    assert state["integration4"]["bootstrap_checkpoint"] == "anchor"


def test_legacy_fingerprint_uses_actual_project_identity_and_detects_change(controller):
    state = {"demo_id": 29, "checks_id": 32}
    read_paths = []
    revision = ["original"]

    def api(state, method, route):
        if route in {"/projects/29", "/projects/32"}:
            name = "dpm-release-demo" if route.endswith("29") else "dpm-release-checks"
            return 200, {"path_with_namespace": "kruma/" + name, "description": "legacy marker", "ci_config_path": "pinned"}
        return 200, []

    def compose(*args):
        read_paths.append(args[-2])
        binding = json.loads(args[-1])
        assert binding["id"] == 29
        return json.dumps({"config_manifest_hooks_digest": revision[0]}).encode()

    c = SimpleNamespace(MARKER="legacy marker", api=api, compose=compose,
                        rails=lambda code: {"id": 29, "path": "kruma/dpm-release-demo", "repository": "/legacy.git"})
    before = controller.fingerprints(state, c)
    revision[0] = "changed"
    after = controller.fingerprints(state, c)
    assert before != after
    assert read_paths == ["/etc/dpm-gate/project-29.json"] * 2


@pytest.mark.parametrize("fault", ["lost-ack", "wrong-existing-anchor"])
def test_bootstrap_transport_retries_exact_anchor_and_refuses_other_state(client, controller, tmp_path, repo_root, fault):  # noqa: F811 -- fixture
    root, git, policy, base, _ = client
    server = tmp_path / "bootstrap.git"
    git("clone", "--bare", str(root), str(server))
    expected = git("-C", str(server), "rev-parse", policy.checkpoint_ref)
    if fault == "lost-ack":
        git("-C", str(server), "update-ref", "-d", policy.checkpoint_ref)
    else:
        git("-C", str(server), "update-ref", policy.checkpoint_ref, base)
    runtime = tmp_path / "runtime"
    site = runtime / "site-packages"
    site.mkdir(parents=True)
    (site / "dpm").symlink_to(repo_root / "src/dpm", target_is_directory=True)
    tree = ast.parse(Path(controller.__file__).read_text())
    script = next(node.value for node in ast.walk(tree) if isinstance(node, ast.Constant)
                  and isinstance(node.value, str) and node.value.startswith("import sys,json,os,tempfile,subprocess,pathlib"))
    # This test isolates bootstrap orchestration with real Git. The subprocess
    # uses the test venv for dependencies, not the Linux installation verifier.
    prefix = '''import sys
sys.path.insert(0,sys.argv[1])
import dpm.sources as sources
from dpm.lib.inputs import InputError
original=sources._git
def git(directory,*args,**kwargs):
 if args[0]=='push' and sys.argv[2]=='forbid':
  raise RuntimeError('unexpected duplicate push')
 result=original(directory,*args,**kwargs)
 if args[0]=='push':
  raise InputError('synthetic','git','lost acknowledgment after successful push')
 return result
sources._git=git
'''
    payload = json.dumps({"config": {"runtime": str(runtime), "origin": str(server), "publication_policy": policy.binding()},
                          "token": "synthetic-unused-local-token"}).encode()
    before = git("-C", str(server), "show-ref")
    result = subprocess.run([sys.executable, "-I", "-c", prefix + script, str(site), "inject"],
                            input=payload, capture_output=True)
    if fault == "lost-ack":
        assert result.returncode == 0, result.stderr.decode()
        assert json.loads(result.stdout)["checkpoint"] == expected
        # A fresh process recognizes the exact remote anchor without pushing.
        again = subprocess.run([sys.executable, "-I", "-c", prefix + script, str(site), "forbid"],
                               input=payload, capture_output=True)
        assert again.returncode == 0, again.stderr.decode()
        assert json.loads(again.stdout)["checkpoint"] == expected
    else:
        assert result.returncode != 0
        assert git("-C", str(server), "show-ref") == before
