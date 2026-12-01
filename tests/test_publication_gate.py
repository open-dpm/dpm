"""Reserved transactions never take the ordinary-branch early return."""

import hashlib
import importlib.util
import json
import os
import stat
import sys
import time
from pathlib import Path

import pytest

pytest.importorskip("resource", reason="POSIX native GitLab gate")

SPEC = importlib.util.spec_from_file_location(
    "publication_gate", Path(__file__).resolve().parents[1] / "dev/gitlab-local/runtime/gate.py",
)
gate = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(gate)

CONFIG = {"publisher_user_id": 19, "publication_policy": {
    "target_ref": "refs/heads/main", "checkpoint_ref": "refs/heads/dpm-published",
}}
OLD, NEW, ZERO = "a" * 40, "b" * 40, "0" * 40
SERVICE = {"GL_ID": "user-19", "GL_PROTOCOL": "http"}
AUTHOR = {"GL_ID": "user-7", "GL_PROTOCOL": "http"}
CP = (OLD, NEW, "refs/heads/dpm-published")
TAG = (ZERO, NEW, "refs/tags/dpm/releases/data_product/sales/orders/1.0.0")


@pytest.mark.parametrize("ref", ["refs/heads/feature", "refs/tags/user-tag"])
def test_ordinary_refs_still_allowed(ref):
    assert gate.transaction_kind(CONFIG, [(ZERO, NEW, ref)], AUTHOR) == "ordinary"


def test_main_and_complete_publication_classified():
    assert gate.transaction_kind(CONFIG, [(OLD, NEW, "refs/heads/main")], AUTHOR) == "main"
    assert gate.transaction_kind(CONFIG, [CP, TAG], SERVICE) == "publication"
    assert gate.transaction_kind(CONFIG, [CP], SERVICE) == "publication"


@pytest.mark.parametrize("updates,actor", [
    ([CP], AUTHOR), ([TAG], AUTHOR), ([TAG], SERVICE),
    ([CP, TAG], {}), ([CP, TAG], {"GL_ID": "user-19", "GL_PROTOCOL": "web"}),
    ([CP, TAG], {"GL_ID": "key-19", "GL_PROTOCOL": "ssh"}),
    ([CP, TAG], {"GL_ID": "user-7", "GL_PROTOCOL": "ssh"}),
    ([(OLD, NEW, "refs/heads/main"), CP], AUTHOR),
    ([(OLD, NEW, "refs/heads/main"), TAG], SERVICE),
    ([(OLD, NEW, "refs/heads/main")], SERVICE),
    ([(ZERO, NEW, "refs/heads/main")], AUTHOR),
    ([(OLD, ZERO, "refs/heads/main")], AUTHOR),
    ([(OLD, OLD, "refs/heads/main")], AUTHOR),
    ([(ZERO, NEW, "refs/heads/dpm-published")], SERVICE),
    ([(OLD, ZERO, "refs/heads/dpm-published")], SERVICE),
    ([(OLD, OLD, "refs/heads/dpm-published")], SERVICE),
    ([CP, (ZERO, NEW, "refs/heads/feature")], SERVICE),
    ([(ZERO, NEW, "refs/tags/dpm")], AUTHOR),
    ([(ZERO, NEW, "refs/tags/dpm/releases")], AUTHOR),
    ([(ZERO, NEW, "refs/tags/dpm/anything")], AUTHOR),
])
def test_reserved_and_mixed_updates_fail_closed(updates, actor):
    with pytest.raises(gate.Refusal):
        gate.transaction_kind(CONFIG, updates, actor)


def test_launcher_forwards_only_server_actor_fields(repo_root):
    # The generated launcher, not an author-controlled Git option, supplies actor.
    spec = importlib.util.spec_from_file_location("publication_deploy", repo_root / "dev/gitlab-local/runtime/deploy.py")
    deploy = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(deploy)
    launch = deploy.launch_script(Path("/opt/trusted"), Path("/etc/trusted.json")).decode()
    assert 'GL_ID="${GL_ID-}"' in launch
    assert 'GL_PROTOCOL="${GL_PROTOCOL-}"' in launch
    assert "/usr/bin/env -i" in launch


@pytest.mark.parametrize("protocol", ["http", "ssh"])
@pytest.mark.parametrize("ref", ["refs/heads/feature", "refs/tags/user-tag"])
@pytest.mark.parametrize("old,new", [(ZERO, NEW), (OLD, NEW), (OLD, ZERO)])
def test_service_cannot_create_update_or_delete_ordinary_refs(protocol, ref, old, new):
    with pytest.raises(gate.Refusal, match="publisher_may_only_publish"):
        gate.transaction_kind(CONFIG, [(old, new, ref)], {"GL_ID": "user-19", "GL_PROTOCOL": protocol})


@pytest.mark.parametrize("configured,incoming", [("native", "native"), ("gitaly18", "gitaly18"),
                                                 ("native", "gitaly18"), ("gitaly18", "native")])
def test_only_the_configured_quarantine_layout_is_accepted(tmp_path, monkeypatch, configured, incoming):
    repo = tmp_path / "repo.git"
    permanent = repo / "objects"
    permanent.mkdir(parents=True)
    storage = tmp_path / "storage"
    native = permanent / "tmp_objdir-incoming-123"
    gitaly = storage / "+gitaly/tmp/quarantine-0123456789abcdef-123"
    native.mkdir()
    gitaly.mkdir(parents=True)
    monkeypatch.chdir(repo)
    config = {"project_id": 3, "project_path": "kruma/new", "repository": str(repo),
              "storage_root": str(storage), "quarantine_layout": configured}
    env = {"GL_REPOSITORY": "project-3", "GL_PROJECT_PATH": "kruma/new",
           "GIT_OBJECT_DIRECTORY": str(native if incoming == "native" else gitaly),
           "GIT_ALTERNATE_OBJECT_DIRECTORIES": str(permanent)}
    if configured == incoming:
        gate.validate_context(config, env)
    else:
        with pytest.raises(gate.Refusal, match="quarantine_not_target_incoming"):
            gate.validate_context(config, env)
    env["GIT_ALTERNATE_OBJECT_DIRECTORIES"] = str(storage)
    with pytest.raises(gate.Refusal):
        gate.validate_context(config, env)


@pytest.mark.parametrize("raw", [b"", b"x", b"x" * 16385,
    f"{OLD} {NEW} refs/heads/a".encode(),
    f"{OLD} {NEW} refs/heads/../a\n".encode(),
    (f"{OLD} {NEW} refs/heads/a\n" * 2).encode(),
    "".join(f"{OLD} {NEW} refs/heads/a{i}\n" for i in range(65)).encode(),
])
def test_malformed_or_unbounded_transactions_are_refused(raw):
    with pytest.raises(gate.Refusal):
        gate.parse_updates(raw)


def test_stdin_sender_that_never_closes_hits_deadline():
    read, write = os.pipe()
    try:
        with os.fdopen(read, "rb") as stream:
            start = time.monotonic()
            with pytest.raises(gate.Refusal, match="input_timeout"):
                gate.read_input(stream, seconds=0.05)
            assert time.monotonic() - start < 2
    finally:
        os.close(write)


@pytest.mark.parametrize("code,reason", [
    ("import os; os.write(1,b'x'*40000); os.write(2,b'x'*40000)", "worker_output_limit"),
    ("import time; time.sleep(10)", "worker_timeout"),
    ("import os,time; pid=os.fork(); time.sleep(10) if pid==0 else None", "worker_timeout"),
])
def test_worker_output_and_descendants_are_bounded(tmp_path, code, reason):
    with pytest.raises(gate.Refusal, match=reason):
        gate.bounded_process([sys.executable, "-I", "-S", "-c", code], raw=b"", env={"PATH": "/usr/bin:/bin"},
                             cwd=tmp_path, seconds=0.2, apply_limits=lambda: None)


def test_clean_environment_drops_author_controls_and_retains_only_server_context():
    incoming = {"GL_ID": "user-19", "GL_PROTOCOL": "http", "GIT_OBJECT_DIRECTORY": "/incoming",
                "GIT_ALTERNATE_OBJECT_DIRECTORIES": "/objects", "GIT_CONFIG_PARAMETERS": "evil",
                "GIT_DIR": "/wrong", "PYTHONPATH": "/author", "LD_PRELOAD": "/author.so",
                "DPM_PUBLISH_TOKEN": "must-not-propagate"}
    clean = gate.clean_environment({"runtime": "/opt/trusted", "temp_root": "/tmp/trusted"}, incoming)
    assert clean["GL_ID"] == "user-19"
    assert clean["GL_PROTOCOL"] == "http"
    assert clean["GIT_OBJECT_DIRECTORY"] == "/incoming"
    assert all(key not in clean for key in ["GIT_CONFIG_PARAMETERS", "GIT_DIR", "PYTHONPATH", "LD_PRELOAD", "DPM_PUBLISH_TOKEN"])


@pytest.mark.parametrize("fault", ["symlink", "writable", "owner"])
def test_trusted_installation_checks_ancestor_metadata(monkeypatch, fault):
    def metadata(path):
        mode, uid = stat.S_IFDIR | 0o755, 0
        if str(path) == "/opt/trusted":
            if fault == "symlink":
                mode = stat.S_IFLNK | 0o777
            elif fault == "writable":
                mode |= 0o020
            else:
                uid = 1000
        return os.stat_result((mode, 0, 0, 1, uid, 0, 0, 0, 0, 0))
    monkeypatch.setattr(Path, "lstat", metadata)
    with pytest.raises(gate.Refusal, match="untrusted_installation"):
        gate.trusted(Path("/opt/trusted/site-packages/module.py"))


@pytest.mark.parametrize("fault", ["file", "manifest"])
def test_installed_bytes_are_verified_before_worker_execution(tmp_path, monkeypatch, fault):
    # Ownership is covered separately above; these fixtures isolate hash checks
    # before platform/account-dependent checks that need the real Linux install.
    runtime = tmp_path / "runtime"
    runtime.mkdir()
    module = runtime / "module.py"
    module.write_text("trusted bytes\n")
    manifest = runtime / "installed-manifest.json"
    manifest.write_text(json.dumps({"module.py": hashlib.sha256(module.read_bytes()).hexdigest()}))
    config = tmp_path / "config.json"
    config.write_text(json.dumps({"runtime": str(runtime), "installed_manifest_sha256": hashlib.sha256(manifest.read_bytes()).hexdigest()}))
    monkeypatch.setattr(gate, "trusted", lambda path: None)
    if fault == "file":
        module.write_text("changed bytes\n")
        reason = "runtime_file_mismatch"
    else:
        manifest.write_text("{}")
        reason = "runtime_manifest_mismatch"
    with pytest.raises(gate.Refusal, match=reason):
        gate.verify_installation(config)
