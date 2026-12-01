"""Integration-4 local-only controller; never reconfigure the legacy projects.

Credentials are handled only through the existing controller's private state and
API helpers. Public reports contain installation IDs, hashes and result codes.
"""

from __future__ import annotations

import base64
import hashlib
import io
import json
import os
import re
import secrets
import shlex
import subprocess
import tarfile
import time
import urllib.parse
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).absolute().parents[2]
REPORT = Path(os.environ.get("DPM_STAND_REPORT_DIR", ROOT / ".dpm-stand"))
MARKER = "DPM integration-4 isolated local acceptance; preserve legacy projects"
PROJECT = "kruma/dpm-client-v4"
CHECKS = "kruma/dpm-checks-v4"
SOURCE_GUARD = ('test "${GIT_STRATEGY-}" = none && test "${GIT_SUBMODULE_STRATEGY-}" = none '
                '|| { echo DPM_source_override_refused; exit 1; }')
HOOK = "pre-receive.d/50-dpm-gate"


def write_report(name: str, data: dict) -> None:
    target = REPORT / name
    temporary = target.with_name("." + name + "." + secrets.token_hex(8) + ".tmp")
    try:
        with temporary.open("x") as stream:
            json.dump(data, stream, indent=2, sort_keys=True)
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, target)
    finally:
        temporary.unlink(missing_ok=True)


def start_report(name: str) -> dict:
    result = {"attempt": secrets.token_hex(12), "passed": False, "phase": "running"}
    write_report(name, result)
    return result


def approved_ci_template(kit: Path, artifact: dict) -> str:
    with (kit / "kit.tar").open("rb") as stream:
        raw = stream.read(64 * 1024**2 + 1)
    if len(raw) > 64 * 1024**2 or hashlib.sha256(raw).hexdigest() != artifact["sha256"]:
        raise RuntimeError("Approved kit archive changed")
    with tarfile.open(fileobj=io.BytesIO(raw), mode="r:") as archive:
        manifest_raw = archive.extractfile("dpm-offline-inputs/manifest.json").read()
        template = archive.extractfile("dpm-offline-inputs/ci-template.yml").read()
    if (hashlib.sha256(manifest_raw).hexdigest() != artifact["manifest_sha256"]
            or hashlib.sha256(template).hexdigest() != json.loads(manifest_raw)["ci-template.yml"]
            or (kit / "ci-template.yml").read_bytes() != template):
        raise RuntimeError("Extracted CI template differs from the approved archive/manifest")
    return template.decode()


def require_fixture_allowed(state: dict) -> None:
    if state.get("integration4", {}).get("admission_blocked"):
        raise RuntimeError("Fixture admission permanently blocked; no automatic journal repair")


def require_initial_anchor(state: dict, c, snapshot: dict) -> None:
    require_fixture_allowed(state)
    integration = state["integration4"]
    if (snapshot["main"] != integration["bootstrap_commit"]
            or snapshot["checkpoint"] != integration["bootstrap_checkpoint"]
            or not snapshot["fully_replayed"] or snapshot["refs"]):
        integration["admission_blocked"] = "installed_bootstrap_changed"
        c.save_state(state)
        raise RuntimeError("Installed bootstrap changed; fixture admission blocked without rewriting refs")


def job_guard(kind: str) -> str:
    condition = '-z "${DPM_PUBLISH_TOKEN-}"' if kind == "preview" else '-n "${DPM_PUBLISH_TOKEN-}"'
    return SOURCE_GUARD + f"\ntest {condition} || {{ echo DPM_credential_scope_refused; exit 1; }}"


def runner_scripts(kind: str, *, builds_root: str = "/home/dpm-job/builds", python: str = "/usr/bin/python3") -> dict:
    code = r'''import json,os,pathlib
root=pathlib.Path(os.environ['DPM_EXPECTED_BUILDS_ROOT']).resolve()
project=pathlib.Path(os.environ['CI_PROJECT_DIR']).resolve()
if project==root or not project.is_relative_to(root):
 raise SystemExit('DPM build directory refused')
project.mkdir(parents=True,exist_ok=True)
data={'status':'cannot_validate','stage':'job_incomplete','mode':os.environ['DPM_REPORT_MODE'],'source_commit':os.environ.get('CI_COMMIT_SHA')}
fd=os.open(project/'dpm-report.json',os.O_WRONLY|os.O_CREAT|os.O_TRUNC|os.O_NOFOLLOW,0o600)
with os.fdopen(fd,'w') as f:
 json.dump(data,f,sort_keys=True); f.write('\n')
'''
    compile(code, "<trusted-job-report-initializer>", "exec")
    command = (f"DPM_EXPECTED_BUILDS_ROOT={shlex.quote(builds_root)} DPM_REPORT_MODE={shlex.quote(kind)} "
               f"{shlex.quote(python)} -I -S -B -c {shlex.quote(code)} || exit 1")
    return {"pre_get_sources_script": command + "\n" + SOURCE_GUARD,
            "pre_build_script": command + "\n" + job_guard(kind)}
def transport_launcher(runtime: Path, web_config: Path, git_config: Path,
                       *, python: str = "/usr/bin/python3") -> bytes:
    """Select an explicitly configured quarantine profile by server protocol."""
    values = " ".join(f'{key}="${{{key}-}}"' for key in ["GIT_OBJECT_DIRECTORY",
        "GIT_ALTERNATE_OBJECT_DIRECTORIES", "GL_REPOSITORY", "GL_PROJECT_PATH", "GL_ID", "GL_PROTOCOL"])
    command = " ".join(shlex.quote(str(value)) for value in [python, "-I", "-S", "-B", runtime / "gate.py"])
    script = ("#!/bin/sh\ncase \"${GL_PROTOCOL-}\" in\n"
              f"http|ssh) dpm_config={shlex.quote(str(git_config))} ;;\n"
              f"web) dpm_config={shlex.quote(str(web_config))} ;;\n"
              "*) echo 'GL-HOOK-ERR: DPM refuses: unexpected_protocol'; exit 1 ;;\nesac\n"
              f'exec /usr/bin/env -i {values} {command} "$dpm_config"\n')
    return script.encode()


def expected_transport_launcher(project_id: int, bundle: str, receipt: dict, transports: dict) -> bytes:
    runtime = Path("/opt/dpm-gate") / bundle
    web = Path(f"/etc/dpm-gate/project-{project_id}.json")
    native = web.with_name(web.stem + "-git.json")
    if (receipt["runtime"] != str(runtime) or receipt["config"] != str(web)
            or transports["web_config"] != str(web) or transports["git_config"] != str(native)):
        raise RuntimeError("Transport paths must derive from pinned project/bundle")
    payload = transport_launcher(runtime, web, native)
    if transports["after"][HOOK]["sha256"] != hashlib.sha256(payload).hexdigest():
        raise RuntimeError("Active launcher differs from independently reconstructed configuration")
    return payload


def member_roles(state: dict, c, route: str) -> dict[int, int]:
    roles = {}
    page = 1
    while True:
        _, rows = c.api(state, "GET", route + f"?per_page=100&page={page}")
        for row in rows:
            if row["id"] in roles:
                raise RuntimeError("Ambiguous effective membership")
            roles[row["id"]] = row["access_level"]
        if len(rows) < 100:
            return roles
        page += 1


def audit_group(state: dict, c, group: dict) -> int:
    _, operator = c.api(state, "GET", "/user")
    root_id = operator["id"]
    if not operator.get("is_admin") or group.get("parent_id") is not None or group.get("shared_with_groups"):
        raise RuntimeError("New local fixture requires an isolated administrator-owned namespace")
    roles = member_roles(state, c, f'/groups/{group["id"]}/members/all')
    if roles != {root_id: 50}:
        raise RuntimeError("Inherited group roles would expose the new closed project")
    _, variables = c.api(state, "GET", f'/groups/{group["id"]}/variables?per_page=100')
    if variables:
        raise RuntimeError("Unreviewed inherited group variables; do not alter the legacy group")
    return root_id


def audit_access(state: dict, c, *, include_author: bool = False) -> dict:
    integration = state["integration4"]
    _, group = c.api(state, "GET", "/groups/kruma")
    root_id = audit_group(state, c, group)
    observed = {}
    for key, path in [("project_id", PROJECT), ("checks_id", CHECKS)]:
        project_id = integration[key]
        _, value = c.api(state, "GET", f"/projects/{project_id}")
        if (value["path_with_namespace"] != path or value["description"] != MARKER
                or value["namespace"]["id"] != group["id"] or value.get("shared_with_groups")):
            raise RuntimeError("Effective project identity/shares mismatch")
        expected = {root_id: 50}
        if key == "project_id":
            expected[integration["publisher_id"]] = 40
        if include_author:
            expected[state["author_id"]] = 30 if key == "project_id" else 20
        roles = member_roles(state, c, f"/projects/{project_id}/members/all")
        if roles != expected:
            raise RuntimeError("Unexpected effective project role; do not admit or open merge")
        observed[key] = roles
    return {"namespace_root_only": True, "author_present": include_author, "effective_roles": observed}


def exact_access_rows(rows: list[dict], level: int) -> bool:
    return (len(rows) == 1 and rows[0].get("access_level") == level
            and all(rows[0].get(key) is None for key in ["user_id", "group_id", "deploy_key_id"]))


def verify_protections(state: dict, c, *, checks_ready: bool = True) -> None:
    integration = state["integration4"]
    for key, wanted in [("project_id", {"main": (0, 0), "dpm-published": (40, 0)}),
                        ("checks_id", {"main": (0, 0)})]:
        if key == "checks_id" and not checks_ready:
            continue
        _, rows = c.api(state, "GET", f'/projects/{integration[key]}/protected_branches')
        if set(row["name"] for row in rows) != set(wanted) or len(rows) != len(wanted):
            raise RuntimeError("Unexpected protected branch patterns")
        for row in rows:
            push, merge = wanted[row["name"]]
            if row["allow_force_push"] or not exact_access_rows(row["push_access_levels"], push) or not exact_access_rows(row["merge_access_levels"], merge):
                raise RuntimeError("Protected branch role/exception readback failed")
    _, tags = c.api(state, "GET", f'/projects/{integration["project_id"]}/protected_tags')
    if len(tags) != 2 or set(row["name"] for row in tags) != {"dpm", "dpm/*"} or any(
        not exact_access_rows(row["create_access_levels"], 40) for row in tags
    ):
        raise RuntimeError("Reserved tag protection readback failed")


def project(state: dict, c, path: str, key: str) -> dict:
    integration = state.setdefault("integration4", {})
    route = "/projects/" + urllib.parse.quote(path, safe="")
    status, value = c.api(state, "GET", route, allow_error=True)
    if status == 404:
        if key in integration:
            raise RuntimeError("Pinned managed project disappeared; refuse to recreate over stale state")
        _, group = c.api(state, "GET", "/groups/kruma")
        audit_group(state, c, group)
        _, value = c.api(state, "POST", "/projects", {
            "name": path.split("/")[-1], "path": path.split("/")[-1], "namespace_id": group["id"],
            "description": MARKER, "visibility": "private", "initialize_with_readme": False,
            "shared_runners_enabled": False, "group_runners_enabled": False, "auto_devops_enabled": False,
            "ci_pipeline_variables_minimum_override_role": "no_one_allowed",
        })
        integration[key] = value["id"]
        c.save_state(state)
    elif status != 200 or value.get("description") != MARKER or integration.get(key) != value["id"]:
        raise RuntimeError("New project collision; refusing to adopt or modify an existing project")
    return value


def protect(state: dict, c, project_id: int, ref: str, *, push: int = 0, merge: int = 0) -> None:
    if project_id not in [state["integration4"][key] for key in ["project_id", "checks_id"] if key in state["integration4"]]:
        raise RuntimeError("Only new integration projects may be configured")
    route = f"/projects/{project_id}/protected_branches/" + urllib.parse.quote(ref, safe="")
    status, row = c.api(state, "GET", route, allow_error=True)
    if status == 404:
        c.api(state, "POST", f"/projects/{project_id}/protected_branches", {
            "name": ref, "push_access_level": push, "merge_access_level": merge, "allow_force_push": False})
    elif status != 200:
        raise RuntimeError("Cannot inspect new project protection")
    # CE18.2 update support differs between REST fields. Use the established
    # protected-branch model transaction, then independently read it back via API.
    c.rails(f"p=Project.find({int(project_id)}); raise 'foreign project' unless p.description=={json.dumps(MARKER)}; "
        f"ProtectedBranch.transaction do; b=p.protected_branches.lock.find_by!(name:{json.dumps(ref)}); "
        "raise 'unexpected rows' unless b.push_access_levels.count==1 && b.merge_access_levels.count==1; "
        f"b.push_access_levels.first.update!(access_level:{int(push)}); b.merge_access_levels.first.update!(access_level:{int(merge)}); "
        "b.update!(allow_force_push:false); end; "
        "puts JSON.generate({configured:true})")
    _, row = c.api(state, "GET", route)
    if (row["allow_force_push"] or [r["access_level"] for r in row["push_access_levels"]] != [push]
            or [r["access_level"] for r in row["merge_access_levels"]] != [merge]
            or any(r.get(k) is not None for name in ["push_access_levels", "merge_access_levels"]
                   for r in row[name] for k in ["user_id", "group_id", "deploy_key_id"])):
        raise RuntimeError("New project protection readback failed; routes must stay closed")


def init(state: dict, c) -> None:
    require_fixture_allowed(state)
    if any(state.get("integration4", {}).get(key) for key in ["runner_connected", "author_added", "first"]):
        raise RuntimeError("Bootstrap setup cannot be rerun after CI/admission; use read-only status")
    build_result = json.loads((REPORT / "build.json").read_text())
    if not build_result["legacy_unchanged"] or fingerprints(state, c) != json.loads((REPORT / "legacy-before.json").read_text()):
        raise RuntimeError("Legacy fingerprint changed; inspect before creating anything")
    target = project(state, c, PROJECT, "project_id")
    checks = project(state, c, CHECKS, "checks_id")
    integration = state["integration4"]
    if not integration.get("bootstrap_commit"):
        if not target.get("empty_repo", True):
            raise RuntimeError("Unexpected nonempty integration project")
        files = {"contracts/.keep": "", "consumers.yml": 'version: "1.0"\nconsumers: []\n',
                 "README.md": "# DPM isolated integration demo\nOne working directory per major; releases are Git metadata.\n"}
        canonical = ROOT / "examples/canonical/order/v1"
        files.update({"models/order/v1/" + str(p.relative_to(canonical)): p.read_text()
                      for p in canonical.rglob("*") if p.is_file()})
        _, commit = c.api(state, "POST", f'/projects/{target["id"]}/repository/commits', {
            "branch": "main", "commit_message": "Explicit known-empty DPM baseline [skip ci]",
            "actions": [{"action": "create", "file_path": name, "content": text} for name, text in files.items()],
        })
        integration["bootstrap_commit"] = commit["id"]
        c.save_state(state)
    protect(state, c, target["id"], "main")
    if not integration.get("publisher_id"):
        username = "dpm-publisher-v4"
        _, existing = c.api(state, "GET", "/users?username=" + username)
        if existing:
            raise RuntimeError("Publisher identity collision; no automatic adoption")
        integration["publisher_password"] = secrets.token_urlsafe(36)
        c.save_state(state)
        _, user = c.api(state, "POST", "/users", {"username": username, "name": "DPM dedicated publisher v4",
            "email": username + "@local.invalid", "password": integration["publisher_password"], "skip_confirmation": True})
        integration["publisher_id"] = user["id"]
        c.save_state(state)
    publisher = integration["publisher_id"]
    status, member = c.api(state, "GET", f'/projects/{target["id"]}/members/{publisher}', allow_error=True)
    if status == 404:
        c.api(state, "POST", f'/projects/{target["id"]}/members', {"user_id": publisher, "access_level": 40})
    elif status != 200 or member["access_level"] != 40:
        raise RuntimeError("Unexpected publisher membership")
    if not integration.get("publisher_token"):
        _, token = c.api(state, "POST", f"/users/{publisher}/personal_access_tokens", {
            "name": "dpm-v4-publish-only", "scopes": ["read_repository", "write_repository"],
            "expires_at": (date.today() + timedelta(days=14)).isoformat()})
        integration["publisher_token"] = token["token"]
        c.save_state(state)
    public_context = {"project_id": target["id"], "project_path": PROJECT, "publisher_user_id": publisher,
        "bundle_sha256": build_result["artifact"]["sha256"], "wheel_sha256": build_result["artifact"]["DPM_wheel_sha256"]}
    context = hashlib.sha256(json.dumps(public_context, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    policy = {"context_digest": context, "contracts_root": "contracts", "registry_root": "models",
        "consumer_registry": "consumers.yml", "bootstrap_commit": integration["bootstrap_commit"],
        "target_ref": "refs/heads/main", "checkpoint_ref": "refs/heads/dpm-published"}
    config = {**build_result["runtime"], "project_id": target["id"], "project_path": PROJECT,
              "origin": "http://gitlab:8929/" + PROJECT + ".git", "publication_policy": policy}
    (REPORT / "client.json").write_text(json.dumps(config, sort_keys=True, indent=2) + "\n")
    (REPORT / "publication.json").write_text(json.dumps({"publisher_user_id": publisher, "publication_policy": policy},
                                                      sort_keys=True, indent=2) + "\n")
    (REPORT / "context.json").write_text(json.dumps(public_context, sort_keys=True, indent=2) + "\n")
    # The only credential-bearing payload goes directly to a disposable process's
    # stdin, never a command argument, image layer, report or user-visible output.
    if not integration.get("bootstrap_checkpoint"):
        script = r'''import sys,json,os,tempfile,subprocess,pathlib
p=json.load(sys.stdin); c=p['config']; runtime=pathlib.Path(c['runtime'])
sys.path.insert(0,str(runtime/'site-packages'))
from dpm.sources import GitSource,_git
from dpm.release_history import ReleaseHistory
from dpm.publication_journal import PublicationPolicy,read_checkpoint
from dpm.publication_plan import bootstrap_object
from dpm.lib.inputs import InputError
from dpm.dependencies import ConsumerRegistry
from dpm.comparison import Catalog
os.environ.clear(); os.environ.update({'PATH':'/usr/bin:/bin','HOME':'/nonexistent','LC_ALL':'C','GIT_CONFIG_NOSYSTEM':'1','GIT_CONFIG_GLOBAL':'/dev/null','GIT_CONFIG_SYSTEM':'/dev/null','GIT_CONFIG_COUNT':'2','GIT_CONFIG_KEY_0':'http.followRedirects','GIT_CONFIG_VALUE_0':'false','GIT_CONFIG_KEY_1':'credential.useHttpPath','GIT_CONFIG_VALUE_1':'true','GIT_TERMINAL_PROMPT':'0','GIT_ASKPASS':str(runtime/'git-askpass.py'),'DPM_GIT_USERNAME':'oauth2','DPM_GIT_TOKEN':p['token'],'DPM_GIT_ORIGIN':c['origin']})
with tempfile.TemporaryDirectory(prefix='dpm-install-anchor-') as d:
 r=pathlib.Path(d); _git(r,'init','--bare','--template=','--initial-branch=main')
 _git(r,'fetch','--no-tags',c['origin'],'+refs/heads/main:refs/heads/main','+refs/tags/dpm/releases/*:refs/tags/dpm/releases/*')
 assert not _git(r,'ls-remote','--refs',c['origin'],'refs/tags/dpm','refs/tags/dpm/*').strip()
 policy=PublicationPolicy(**c['publication_policy']); s=GitSource(r,'refs/heads/main')
 assert s.commit==policy.bootstrap_commit
 h=ReleaseHistory(r); assert h.identities()==()
 assert not ConsumerRegistry(s,policy.consumer_registry,h).records
 assert all(b.kind=='canonical_entity' for b in Catalog(s,policy.contracts_root,policy.registry_root).contracts)
 item=bootstrap_object(r,policy)
 _git(r,'hash-object','-w','-t','tree','--stdin',input_data=b'')
 assert _git(r,'hash-object','-w','-t','commit','--stdin',input_data=item.data).decode().strip()==item.oid
 advertised=_git(r,'ls-remote','--refs',c['origin'],item.ref).splitlines()
 if advertised:
  assert advertised==[(item.oid+'\t'+item.ref).encode()]
 else:
  try:
   _git(r,'push','--atomic',c['origin'],item.oid+':'+item.ref)
  except InputError:
   pass
 _git(r,'fetch','--no-tags',c['origin'],'+'+item.ref+':'+item.ref)
 assert read_checkpoint(r,policy).oid==item.oid
 print(json.dumps({'checkpoint':item.oid,'source_commit':s.commit}))
'''
        compile(script, "<trusted-bootstrap>", "exec")
        payload = json.dumps({"config": config, "token": state["root_token"]}).encode()
        process = subprocess.run(["docker", "run", "--rm", "--interactive", "--network=dpm-local_default",
            "--entrypoint=/usr/bin/timeout", build_result["image_id"], "--kill-after=2", "75", "/usr/bin/python3", "-I", "-S", "-B", "-c", script],
            input=payload, capture_output=True, timeout=90)
        if process.returncode:
            raise RuntimeError("Explicit bootstrap transport failed; new main remains closed")
        response = json.loads(process.stdout)
        integration["bootstrap_checkpoint"] = response["checkpoint"]
        c.save_state(state)
    protect(state, c, target["id"], "dpm-published", push=40)
    for name in ["dpm", "dpm/*"]:
        route = f'/projects/{target["id"]}/protected_tags/' + urllib.parse.quote(name, safe="")
        status, _ = c.api(state, "GET", route, allow_error=True)
        if status == 404:
            c.api(state, "POST", f'/projects/{target["id"]}/protected_tags', {"name": name, "create_access_level": 40})
        elif status != 200:
            raise RuntimeError("Cannot inspect reserved tag protection")
    _, tags = c.api(state, "GET", f'/projects/{target["id"]}/protected_tags')
    if len(tags) != 2 or {row["name"] for row in tags} != {"dpm", "dpm/*"} or any(
        not exact_access_rows(row["create_access_levels"], 40) for row in tags
    ):
        raise RuntimeError("Reserved tag roles/exceptions did not match the closed bootstrap")
    audit_access(state, c)
    result = {"status": "prepared_closed", "project_id": target["id"], "checks_id": checks["id"],
        "project_path": PROJECT, "bootstrap_commit": integration["bootstrap_commit"],
        "checkpoint": integration["bootstrap_checkpoint"], "publisher_id": publisher,
        "author_added": False, "main_push_level": 0, "main_merge_level": 0,
        "legacy_unchanged": fingerprints(state, c) == json.loads((REPORT / "legacy-before.json").read_text())}
    (REPORT / "init.json").write_text(json.dumps(result, sort_keys=True, indent=2) + "\n")
    print(json.dumps(result))


def sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def fingerprints(state: dict, c) -> dict:
    result = {}
    for project_id in [state["demo_id"], state["checks_id"]]:
        _, project = c.api(state, "GET", f"/projects/{project_id}")
        if (project.get("description") != c.MARKER or project["path_with_namespace"] not in
                {"kruma/dpm-release-demo", "kruma/dpm-release-checks"}):
            raise RuntimeError("Legacy fingerprint state points outside the original managed projects")
        refs = {}
        for kind in ["branches", "tags"]:
            page = 1
            rows = []
            while True:
                _, part = c.api(state, "GET", f"/projects/{project_id}/repository/{kind}?per_page=100&page={page}")
                rows.extend({"name": item["name"], "commit": item["commit"]["id"]} for item in part)
                if len(part) < 100:
                    break
                page += 1
            refs[kind] = sorted(rows, key=lambda row: row["name"])
        _, protections = c.api(state, "GET", f"/projects/{project_id}/protected_branches")
        result[str(project_id)] = {"project_path": project["path_with_namespace"],
            "ci_config_path": project.get("ci_config_path"), "refs": refs,
            "protections": [{key: item[key] for key in ["name", "push_access_levels", "merge_access_levels", "allow_force_push"]}
                            for item in protections]}
    legacy_id = int(state["demo_id"])
    metadata = c.rails(f"p=Project.find({legacy_id}); "
        "puts JSON.generate({id:p.id,path:p.full_path,repository:'/var/opt/gitlab/git-data/repositories/'+p.disk_path+'.git'})")
    if metadata["id"] != legacy_id or metadata["path"] != "kruma/dpm-release-demo":
        raise RuntimeError("Legacy database project binding mismatch")
    result["installed"] = json.loads(c.compose("exec", "-T", "gitlab", "/usr/bin/python3", "-I", "-S", "-c",
        "import sys,json,pathlib,hashlib; p=pathlib.Path(sys.argv[1]); expected=json.loads(sys.argv[2]); "
        "c=json.loads(p.read_text()); assert c['project_id']==expected['id']; "
        "assert pathlib.Path(c['repository']).resolve()==pathlib.Path(expected['repository']).resolve(); "
        "r=pathlib.Path(c['repository'])/'custom_hooks'; "
        "files=[p,pathlib.Path(c['runtime'])/'installed-manifest.json',*[q for q in r.rglob('*') if q.is_file()]]; "
        "print(json.dumps({str(q):hashlib.sha256(q.read_bytes()).hexdigest() for q in files},sort_keys=True))",
        f"/etc/dpm-gate/project-{legacy_id}.json", json.dumps(metadata)))
    return result


def build(state: dict, c) -> None:
    require_fixture_allowed(state)
    if state.get("integration4", {}).get("project_id"):
        raise RuntimeError("Existing integration context is pinned; do not overwrite its build selection")
    kit = REPORT / ("kit-" + secrets.token_hex(6))
    REPORT.mkdir(parents=True, exist_ok=True)
    if not (REPORT / "legacy-before.json").exists():
        (REPORT / "legacy-before.json").write_text(json.dumps(fingerprints(state, c), indent=2, sort_keys=True) + "\n")
    command = ["python3", str(ROOT / "dev/gitlab-local/prepare.py"), "--output", str(kit)]
    if build_python := os.environ.get("DPM_KIT_BUILD_PYTHON"):
        command.extend(["--build-python", build_python])
    if wheelhouse := os.environ.get("DPM_KIT_WHEELHOUSE"):
        command.extend(["--reuse-wheelhouse", wheelhouse])
    built = subprocess.run(command, capture_output=True, timeout=90)
    if built.returncode:
        raise RuntimeError("New offline kit build failed; no stand configuration changed")
    artifact = json.loads((kit / "artifact.json").read_text())
    image = "dpm-local-integration4-runner:" + artifact["manifest_sha256"]
    base = subprocess.check_output(["docker", "image", "inspect", "--format={{.Id}}", "dpm-local-runner:18.2.2"], timeout=30).decode().strip()
    built = subprocess.run(["docker", "build", "--network=none", "--pull=false", "--tag", image,
        "--file", str(ROOT / "dev/gitlab-local/Dockerfile.runner-integration"), str(kit)],
        capture_output=True, timeout=180)
    if built.returncode:
        # Build input is a secret-free, source-whitelisted kit; retain diagnostics
        # locally while showing only the stage and failure status to the user.
        (REPORT / "runner-build.log").write_bytes(built.stdout + built.stderr)
        raise RuntimeError("New offline runner image build failed; legacy runner untouched")
    if subprocess.check_output(["docker", "image", "inspect", "--format={{.Id}}", "dpm-local-runner:18.2.2"], timeout=30).decode().strip() != base:
        raise RuntimeError("Local base image changed during build")
    observed = json.loads(subprocess.check_output(["docker", "run", "--rm", "--network=none", "--entrypoint=/usr/bin/python3",
        image, "-I", "-S", "-c", "from pathlib import Path; print(Path('/opt/dpm-ci/runtime.json').read_text())"], timeout=30))
    if observed["runtime_id"] != artifact["manifest_sha256"]:
        raise RuntimeError("New runner runtime binding mismatch")
    result = {"status": "passed", "kind": "offline_image_build_only", "legacy_unchanged": fingerprints(state, c) == json.loads((REPORT / "legacy-before.json").read_text()),
              "base_image_id": base, "image": image, "image_id": subprocess.check_output([
                  "docker", "image", "inspect", "--format={{.Id}}", image], timeout=30).decode().strip(),
              "artifact": artifact, "runtime": observed, "kit_path": str(kit)}
    (REPORT / "build.json").write_text(json.dumps(result, indent=2, sort_keys=True) + "\n")
    print(json.dumps({"status": result["status"], "offline": True, "legacy_unchanged": result["legacy_unchanged"],
                      "runtime_id": observed["runtime_id"], "stand_settings_changed": False}))


def install(state: dict, c) -> None:
    require_fixture_allowed(state)
    integration = state["integration4"]
    project_id = integration["project_id"]
    result = json.loads((REPORT / "build.json").read_text())
    kit = Path(result["kit_path"])
    artifact = result["artifact"]
    if sha(kit / "kit.tar") != artifact["sha256"]:
        raise RuntimeError("New kit changed after approval")
    protect(state, c, project_id, "main")
    meta = c.rails(f"p=Project.find({project_id}); raise 'foreign project' unless p.full_path=={json.dumps(PROJECT)}; "
                   "puts JSON.generate({id:p.id,relative:p.disk_path+'.git',path:p.full_path})")
    remote_archive = "/var/tmp/dpm-i4-" + artifact["sha256"] + ".tar"
    remote_deploy = "/var/tmp/dpm-i4-" + artifact["sha256"] + "-deploy.py"
    remote_policy = f"/etc/dpm-gate/integration4-{project_id}.publication.json"
    for source, remote in [(kit / "kit.tar", remote_archive), (kit / "deploy.py", remote_deploy)]:
        # New versioned paths only; copying an already identical immutable input
        # is harmless on resume, but a different existing file is never replaced.
        check = json.loads(c.compose("exec", "-T", "gitlab", "/usr/bin/python3", "-I", "-S", "-c",
            "import sys,pathlib,json,hashlib; p=pathlib.Path(sys.argv[1]); "
            "print(json.dumps({'exists':p.exists(),'sha':hashlib.sha256(p.read_bytes()).hexdigest() if p.exists() else None}))",
            remote))
        if check["exists"]:
            if check["sha"] != sha(source):
                raise RuntimeError("Versioned server staging collision")
        else:
            c.compose("cp", str(source), "gitlab:" + remote)
    public = (REPORT / "publication.json").read_bytes()
    c.compose("exec", "-T", "gitlab", "/usr/bin/python3", "-I", "-S", "-c",
        "import sys,pathlib,os; p=pathlib.Path(sys.argv[1]); raw=sys.stdin.buffer.read(); "
        "assert not p.is_symlink(); "
        "assert not p.exists() or p.read_bytes()==raw; "
        "fd=os.open(p,os.O_WRONLY|os.O_CREAT|os.O_EXCL,0o644) if not p.exists() else None; "
        "os.write(fd,raw) if fd is not None else None; os.close(fd) if fd is not None else None", remote_policy, raw=public)
    if not integration.get("installed"):
        receipt = resume_installation(state, c, meta, artifact)
        if receipt is None:
            raw = c.compose("exec", "-T", "gitlab", "/usr/bin/python3", "-I", "-S", "-B", remote_deploy,
                "install", "--archive", remote_archive, "--sha256", artifact["sha256"],
                "--project-id", str(project_id), "--project-path", PROJECT, "--repository", meta["relative"],
                "--publication-config", remote_policy, "--quarantine-layout", "gitaly18", "--routes-closed",
                timeout=180, public_output=True)
            # pip/import output precedes the final JSON receipt.
            text = raw.decode()
            start = text.rfind("\n{") + 1
            receipt = json.loads(text[start:])
        (REPORT / "install.json").write_text(json.dumps(receipt, sort_keys=True, indent=2) + "\n")
        integration["installed"] = True
        c.save_state(state)
    if (REPORT / "transports.json").exists():
        verify_gate_binding(state, c)
    elif resume_installation(state, c, meta, artifact) is None:
        raise RuntimeError("Installed flag has no matching completed native installation")
    print(json.dumps({"installed": True, "project_id": project_id, "main_routes": "closed",
                      "legacy_unchanged": fingerprints(state, c) == json.loads((REPORT / "legacy-before.json").read_text())}))


def resume_installation(state: dict, c, meta: dict, artifact: dict) -> dict | None:
    """Adopt only a completed exact root receipt after a lost install response."""
    expected = {"id": state["integration4"]["project_id"], "path": PROJECT, "relative": meta["relative"],
                "bundle": artifact["sha256"], "publication": json.loads((REPORT / "publication.json").read_text())}
    script = r'''import sys,json,pathlib,os,stat,hashlib
p=json.load(sys.stdin); receipt_path=pathlib.Path('/etc/dpm-gate')/('project-'+str(p['id'])+'.receipt.json')
if not receipt_path.exists():
 print(json.dumps({'exists':False})); raise SystemExit(0)
assert not receipt_path.is_symlink() and receipt_path.stat().st_uid==0 and not receipt_path.stat().st_mode & 0o022
r=json.loads(receipt_path.read_text()); assert r['project_id']==p['id'] and r['project_path']==p['path']
assert r['bundle_sha256']==p['bundle'] and r['repository_relative_path']==p['relative']
assert r['runtime']=='/opt/dpm-gate/'+p['bundle']
assert r['repository']==str(pathlib.Path('/var/opt/gitlab/git-data/repositories')/p['relative'])
runtime=pathlib.Path(r['runtime']); sys.path.insert(0,str(runtime)); import deploy
deploy.trusted(receipt_path); deploy.trusted(runtime)
cfg_path=pathlib.Path(r['config']); deploy.trusted(cfg_path); cfg=json.loads(cfg_path.read_text())
assert cfg['project_id']==p['id'] and cfg['project_path']==p['path'] and cfg['repository']==r['repository']
assert cfg['bundle_sha256']==p['bundle'] and cfg['runtime']==r['runtime']
assert cfg['site_packages']==str(runtime/'site-packages') and cfg['quarantine_layout']=='gitaly18'
assert cfg['python_binary']=='/usr/bin/python3' and cfg['git_binary']=='/usr/bin/git'
assert cfg['publication_policy']==p['publication']['publication_policy'] and cfg['publisher_user_id']==p['publication']['publisher_user_id']
manifest=runtime/'installed-manifest.json'; deploy.trusted(manifest); assert deploy.sha(manifest)==cfg['installed_manifest_sha256']
for name,digest in json.loads(manifest.read_text()).items():
 q=runtime/name; deploy.trusted(q); assert deploy.sha(q)==digest
assert deploy.hook_snapshot(pathlib.Path(r['repository']))==r['installed_hooks']
assert r['installed_hooks'][deploy.HOOK]['sha256']==hashlib.sha256(deploy.launch_script(runtime,cfg_path)).hexdigest()
print(json.dumps({'exists':True,'receipt':r}))
'''
    compile(script, "<trusted-install-resume>", "exec")
    response = json.loads(c.compose("exec", "-T", "gitlab", "/usr/bin/python3", "-I", "-S", "-B", "-c", script,
                                   raw=json.dumps(expected).encode(), timeout=30))
    if not response["exists"]:
        return None
    # This also verifies OS/runtime identity, exact bootstrap and current history
    # from the actual git service account, before accepting resumed installation.
    actual = inspect_publication(state, c)
    if not actual["fully_replayed"] or actual["main"] != expected["publication"]["publication_policy"]["bootstrap_commit"] or actual["refs"]:
        raise RuntimeError("Completed installer receipt does not match the closed bootstrap")
    return response["receipt"]


def runner(state: dict, c) -> None:
    require_fixture_allowed(state)
    integration = state["integration4"]
    if not integration.get("installed"):
        raise RuntimeError("Install and verify the new closed gate before connecting CI")
    if integration.get("author_added") or integration.get("first"):
        raise RuntimeError("Do not reconfigure runners after author admission")
    audit_access(state, c)
    verify_gate_binding(state, c)
    project_id = integration["project_id"]
    build_result = json.loads((REPORT / "build.json").read_text())
    kit = Path(build_result["kit_path"])
    template = approved_ci_template(kit, build_result["artifact"])
    rendered = template.replace("__DPM_RUNTIME_ID__", build_result["runtime"]["runtime_id"])
    rendered = rendered.replace("__DPM_CONFIG_SHA256__", sha(REPORT / "client.json"))
    rendered = rendered.replace("__DPM_PREVIEW_RUNNER_TAG__", "dpm-i4-preview")
    rendered = rendered.replace("__DPM_PUBLISH_RUNNER_TAG__", "dpm-i4-publisher")
    if "__DPM_" in rendered:
        raise RuntimeError("Unrendered CI installation literal")
    _, lint = c.api(state, "POST", f"/projects/{project_id}/ci/lint", {
        "content": rendered, "include_jobs": True, "dry_run": False})
    if not lint.get("valid"):
        (REPORT / "ci-lint.json").write_text(json.dumps({"valid": False, "errors": lint.get("errors", [])}, indent=2) + "\n")
        raise RuntimeError("Rendered literal CI rejected by the actual local GitLab linter")
    (REPORT / "ci-lint.json").write_text(json.dumps({"valid": True, "warnings": lint.get("warnings", [])}, indent=2) + "\n")
    if not integration.get("ci_sha"):
        _, commit = c.api(state, "POST", f'/projects/{integration["checks_id"]}/repository/commits', {
            "branch": "main", "commit_message": "Frozen trusted DPM integration CI [skip ci]",
            "actions": [{"action": "create", "file_path": ".gitlab-ci.yml", "content": rendered}],
        })
        integration["ci_sha"] = commit["id"]
        c.save_state(state)
    _, file = c.api(state, "GET", f'/projects/{integration["checks_id"]}/repository/files/'
        + urllib.parse.quote(".gitlab-ci.yml", safe="") + "?ref=" + integration["ci_sha"])
    import base64
    if base64.b64decode(file["content"]) != rendered.encode():
        raise RuntimeError("Pinned external CI bytes differ from the reviewed template")
    protect(state, c, integration["checks_id"], "main")
    config_path = f'.gitlab-ci.yml@{CHECKS}:{integration["ci_sha"]}'
    c.api(state, "PUT", f"/projects/{project_id}", {"ci_config_path": config_path,
        "only_allow_merge_if_pipeline_succeeds": True, "allow_merge_on_skipped_pipeline": False,
        "merge_method": "merge", "ci_pipeline_variables_minimum_override_role": "no_one_allowed",
        "shared_runners_enabled": False, "group_runners_enabled": False})
    route = f"/projects/{project_id}/variables/DPM_PUBLISH_TOKEN"
    status, _ = c.api(state, "GET", route, allow_error=True)
    value = {"key": "DPM_PUBLISH_TOKEN", "value": integration["publisher_token"],
             "protected": True, "masked": True, "raw": True}
    if status == 404:
        c.api(state, "POST", f"/projects/{project_id}/variables", value)
    elif status == 200:
        c.api(state, "PUT", route, value)
    else:
        raise RuntimeError("Cannot inspect protected publisher variable")
    services = {}
    volumes = {"i4-ci-config": {}}
    for kind in ["preview", "publisher"]:
        key = kind + "_runner"
        if key not in integration:
            _, registered = c.api(state, "POST", "/user/runners", {"runner_type": "project_type",
                "project_id": project_id, "description": "dpm-i4-" + kind,
                "tag_list": ["dpm-i4-" + kind], "run_untagged": False, "locked": True,
                "access_level": "ref_protected" if kind == "publisher" else "not_protected"})
            integration[key] = {"id": registered["id"], "token": registered["token"]}
            c.save_state(state)
        config_volume = "dpm-local_i4-" + kind + "-config"
        subprocess.run(["docker", "volume", "create", config_volume], capture_output=True, check=True, timeout=30)
        token = integration[key]["token"]
        config = ('concurrent = 1\ncheck_interval = 3\n[[runners]]\nname = "dpm-i4-' + kind + '"\n'
            'url = "http://gitlab:8929"\nclone_url = "http://gitlab:8929"\n'
            f'token = {json.dumps(token)}\nexecutor = "shell"\nshell = "bash"\n'
            f'pre_get_sources_script = {json.dumps(runner_scripts(kind)["pre_get_sources_script"])}\n'
            f'pre_build_script = {json.dumps(runner_scripts(kind)["pre_build_script"])}\n'
            'builds_dir = "/home/dpm-job/builds"\ncache_dir = "/home/dpm-job/cache"\noutput_limit = 4096\n')
        writer = "import sys,pathlib,os; p=pathlib.Path('/etc/gitlab-runner/config.toml'); raw=sys.stdin.buffer.read(); assert not p.is_symlink(); fd=os.open(p,os.O_WRONLY|os.O_CREAT|os.O_TRUNC|os.O_NOFOLLOW,0o600); os.write(fd,raw); os.close(fd); p.chmod(0o600)"
        process = subprocess.run(["docker", "run", "--rm", "--interactive", "--network=none",
            "--mount", f"type=volume,src={config_volume},dst=/etc/gitlab-runner", "--entrypoint=/usr/bin/timeout",
            build_result["image_id"], "--kill-after=2", "20", "/usr/bin/python3", "-I", "-S", "-c", writer], input=config.encode(), capture_output=True, timeout=30)
        if process.returncode:
            raise RuntimeError("New private runner configuration failed")
        volumes["i4-" + kind + "-config"] = {}
        volumes["i4-" + kind + "-home"] = {}
        services["runner-i4-" + kind] = {"image": build_result["image_id"], "platform": "linux/arm64",
            "restart": "no", "mem_limit": "768m", "cpus": 1,
            "volumes": [f"i4-{kind}-config:/etc/gitlab-runner", f"i4-{kind}-home:/home/dpm-job",
                        "i4-ci-config:/etc/dpm-ci:ro"], "logging": {"options": {"max-size": "10m", "max-file": "2"}}}
    subprocess.run(["docker", "volume", "create", "dpm-local_i4-ci-config"], capture_output=True, check=True, timeout=30)
    writer = "import sys,pathlib,os; p=pathlib.Path('/etc/dpm-ci/client.json'); raw=sys.stdin.buffer.read(); assert not p.is_symlink(); assert not p.exists() or p.read_bytes()==raw; fd=os.open(p,os.O_WRONLY|os.O_CREAT|os.O_EXCL,0o444) if not p.exists() else None; os.write(fd,raw) if fd is not None else None; os.close(fd) if fd is not None else None"
    process = subprocess.run(["docker", "run", "--rm", "--interactive", "--network=none",
        "--mount", "type=volume,src=dpm-local_i4-ci-config,dst=/etc/dpm-ci", "--entrypoint=/usr/bin/timeout",
        build_result["image_id"], "--kill-after=2", "20", "/usr/bin/python3", "-I", "-S", "-c", writer], input=(REPORT / "client.json").read_bytes(),
        capture_output=True, timeout=30)
    if process.returncode:
        raise RuntimeError("New public CI config collision")
    compose_path = REPORT / "runner.compose.json"
    compose_path.write_text(json.dumps({"services": services, "volumes": volumes}, indent=2) + "\n")
    c.compose("--file", str(compose_path), "up", "-d", "--no-build", "--no-deps", *services)
    _, observed = c.api(state, "GET", f"/projects/{project_id}")
    if (observed["ci_config_path"] != config_path or observed["ci_pipeline_variables_minimum_override_role"] != "no_one_allowed"
            or observed.get("shared_runners_enabled") is not False or observed.get("group_runners_enabled") is not False):
        raise RuntimeError("Effective project CI binding readback failed")
    for kind in ["preview", "publisher"]:
        _, observed = c.api(state, "GET", f'/runners/{integration[kind + "_runner"]["id"]}')
        expected = "ref_protected" if kind == "publisher" else "not_protected"
        if observed["access_level"] != expected or not observed["locked"] or observed["run_untagged"]:
            raise RuntimeError("New project runner isolation readback failed")
    (REPORT / "rendered-ci.yml").write_text(rendered)
    integration["runner_connected"] = True
    c.save_state(state)
    print(json.dumps({"CI_full_sha": integration["ci_sha"], "literal_template_verified": True,
        "preview_runner": integration["preview_runner"]["id"], "protected_publisher_runner": integration["publisher_runner"]["id"],
        "main_routes": "closed", "author_added": False, "legacy_unchanged": fingerprints(state, c) == json.loads((REPORT / "legacy-before.json").read_text())}))


def case(state: dict, c, key: str, actions: list[dict], title: str) -> None:
    require_fixture_allowed(state)
    integration = state["integration4"]
    project_id = integration["project_id"]
    if key not in integration:
        branch = "i4-" + key + "-" + secrets.token_hex(4)
        _, source = c.api(state, "POST", f"/projects/{project_id}/repository/commits", {
            "branch": branch, "start_branch": "main", "commit_message": title, "actions": actions,
        }, author=True)
        integration[key] = {"branch": branch, "source": source["id"]}
        c.save_state(state)
    value = integration[key]
    if "mr" not in value:
        _, mr = c.api(state, "POST", f"/projects/{project_id}/merge_requests", {
            "source_branch": value["branch"], "target_branch": "main", "title": title,
        }, author=True)
        value["mr"] = mr["iid"]
        c.save_state(state)


def start(state: dict, c) -> None:
    integration = state["integration4"]
    require_fixture_allowed(state)
    if integration.get("first", {}).get("merge_commit"):
        progress(state, c)
        return
    if not integration.get("runner_connected"):
        raise RuntimeError("Complete closed install/CI binding before adding an ordinary author")
    audit_access(state, c, include_author=bool(integration.get("author_added")))
    bound = verify_gate_binding(state, c)
    require_initial_anchor(state, c, bound["publication"])
    verify_protections(state, c)
    verify_ci_binding(state, c)
    proof = json.loads((REPORT / "pre-admission-probe.json").read_text())
    if (not proof.get("passed") or proof.get("project_id") != integration["project_id"]
            or proof.get("main") != integration["bootstrap_commit"]
            or proof.get("checkpoint") != bound["publication"]["checkpoint"]
            or proof.get("bundle_sha256") != json.loads((REPORT / "build.json").read_text())["artifact"]["sha256"]
            or integration.get("pre_admission_probe", {}).get("attempt") != proof.get("attempt")):
        raise RuntimeError("No fresh bound native refusal control; do not add author")
    for key, level in [("project_id", 30), ("checks_id", 20)]:
        route = f'/projects/{integration[key]}/members/{state["author_id"]}'
        status, value = c.api(state, "GET", route, allow_error=True)
        if status == 404:
            c.api(state, "POST", f'/projects/{integration[key]}/members', {"user_id": state["author_id"], "access_level": level})
        elif status != 200 or value["access_level"] != level:
            raise RuntimeError("Unexpected new-project author role")
    audit_access(state, c, include_author=True)
    integration["author_added"] = True
    c.save_state(state)
    folder = ROOT / "demo/contracts/orders/v1"
    actions = [{"action": "create", "file_path": "contracts/orders/v1/" + str(p.relative_to(folder)),
                "content": p.read_text()} for p in folder.rglob("*") if p.is_file()]
    actions.append({"action": "create", "file_path": ".gitlab-ci.yml", "content": (REPORT / "rendered-ci.yml").read_text()})
    case(state, c, "first", actions, "DPM first release without archive copies")
    progress(state, c)


def verify_gate_binding(state: dict, c) -> dict:
    """Require the active native launcher/config, not merely an installed flag."""
    integration = state["integration4"]
    receipt = json.loads((REPORT / "install.json").read_text())
    build_result = json.loads((REPORT / "build.json").read_text())
    transports = json.loads((REPORT / "transports.json").read_text())
    meta = c.rails(f"p=Project.find({int(integration['project_id'])}); "
        f"raise 'foreign project' unless p.full_path=={json.dumps(PROJECT)} && p.description=={json.dumps(MARKER)}; "
        "puts JSON.generate({id:p.id,relative:p.disk_path+'.git'})")
    if (receipt["project_id"] != meta["id"] or receipt["repository_relative_path"] != meta["relative"]
            or receipt["bundle_sha256"] != build_result["artifact"]["sha256"]):
        raise RuntimeError("Native receipt does not match current database/project/build")
    payload = expected_transport_launcher(integration["project_id"], build_result["artifact"]["sha256"], receipt, transports)
    script = r'''import sys,json,pathlib,stat,hashlib,base64
p=json.load(sys.stdin); receipt=p['receipt']; config_path=pathlib.Path(receipt['config'])
def trusted(path):
 for q in [*reversed(path.absolute().parents),path.absolute()]:
  i=q.lstat(); assert not stat.S_ISLNK(i.st_mode) and i.st_uid==0 and not i.st_mode & 0o022
trusted(config_path); cfg=json.loads(config_path.read_text()); runtime=pathlib.Path(cfg['runtime']); trusted(runtime)
helper=runtime/'deploy.py'; trusted(helper); assert hashlib.sha256(helper.read_bytes()).hexdigest()==p['deploy_sha256']
sys.path.insert(0,str(runtime)); import deploy
assert cfg['project_id']==receipt['project_id'] and cfg['project_path']==p['project_path']
assert cfg['repository']==receipt['repository'] and cfg['runtime']==receipt['runtime'] and cfg['bundle_sha256']==receipt['bundle_sha256']
assert cfg['repository']==str(pathlib.Path('/var/opt/gitlab/git-data/repositories')/receipt['repository_relative_path'])
assert cfg['site_packages']==str(runtime/'site-packages') and cfg['python_binary']=='/usr/bin/python3' and cfg['git_binary']=='/usr/bin/git'
assert cfg['publication_policy']==p['publication']['publication_policy'] and cfg['publisher_user_id']==p['publication']['publisher_user_id']
manifest=runtime/'installed-manifest.json'; trusted(manifest); assert deploy.sha(manifest)==cfg['installed_manifest_sha256']
for name,digest in json.loads(manifest.read_text()).items():
 relative=pathlib.Path(name); assert not relative.is_absolute() and '..' not in relative.parts
 q=runtime/relative; trusted(q); assert deploy.sha(q)==digest
assert deploy.hook_snapshot(pathlib.Path(cfg['repository']))==p['transports']['after']
hook=pathlib.Path(cfg['repository'])/'custom_hooks'/deploy.HOOK
assert hook.read_bytes()==base64.b64decode(p['launcher'])
audit=pathlib.Path('/etc/dpm-gate')/('project-'+str(cfg['project_id'])+'.transports.json'); trusted(audit)
assert json.loads(audit.read_text())==p['transports']
for key in ['web_config','git_config']:
 q=pathlib.Path(p['transports'][key]); trusted(q); assert deploy.sha(q)==p['transports'][key+'_sha256']
web=json.loads(pathlib.Path(p['transports']['web_config']).read_text()); native=json.loads(pathlib.Path(p['transports']['git_config']).read_text())
assert web==cfg and web['quarantine_layout']=='gitaly18' and native['quarantine_layout']=='native'
native['quarantine_layout']='gitaly18'; assert native==web
print(json.dumps({'gate_bound':True,'active_hook_sha256':p['transports']['after'][deploy.HOOK]['sha256']}))
'''
    compile(script, "<trusted-active-gate-readback>", "exec")
    import base64
    expected = {"receipt": receipt, "transports": transports, "project_path": PROJECT,
                "launcher": base64.b64encode(payload).decode(),
                "publication": json.loads((REPORT / "publication.json").read_text()),
                "deploy_sha256": sha(Path(build_result["kit_path"]) / "deploy.py")}
    result = json.loads(c.compose("exec", "-T", "gitlab", "/usr/bin/python3", "-I", "-S", "-B", "-c", script,
                                  raw=json.dumps(expected).encode(), timeout=60))
    result["publication"] = inspect_publication(state, c)  # Service UID, OS/binary hashes and journal proof.
    return result


def verify_ci_binding(state: dict, c) -> None:
    integration = state["integration4"]
    project_id = integration["project_id"]
    _, project = c.api(state, "GET", f"/projects/{project_id}")
    if (project.get("ci_config_path") != f'.gitlab-ci.yml@{CHECKS}:{integration["ci_sha"]}'
            or project.get("ci_pipeline_variables_minimum_override_role") != "no_one_allowed"
            or project.get("shared_runners_enabled") is not False or project.get("group_runners_enabled") is not False
            or not project.get("only_allow_merge_if_pipeline_succeeds") or project.get("allow_merge_on_skipped_pipeline")):
        raise RuntimeError("Effective CI merge policy changed")
    _, variables = c.api(state, "GET", f"/projects/{project_id}/variables")
    if len(variables) != 1:
        raise RuntimeError("Unreviewed project variables")
    value = variables[0]
    if (value.get("key") != "DPM_PUBLISH_TOKEN" or value.get("value") != integration["publisher_token"]
            or not value.get("protected") or not value.get("masked") or value.get("environment_scope") != "*"):
        raise RuntimeError("Publisher credential scope changed")
    _, assigned = c.api(state, "GET", f"/projects/{project_id}/runners")
    if {row["id"] for row in assigned} != {integration[key]["id"] for key in ["preview_runner", "publisher_runner"]}:
        raise RuntimeError("Unexpected project runner association")
    for kind in ["preview", "publisher"]:
        _, row = c.api(state, "GET", f'/runners/{integration[kind + "_runner"]["id"]}')
        if (row.get("access_level") != ("ref_protected" if kind == "publisher" else "not_protected")
                or not row.get("locked") or row.get("run_untagged") or row.get("paused")
                or row.get("tag_list") != ["dpm-i4-" + kind]):
            raise RuntimeError("Effective runner isolation changed")


def inspect_publication(state: dict, c) -> dict:
    project_id = state["integration4"]["project_id"]
    code = ("import sys,json,pathlib; p=pathlib.Path(sys.argv[1]); c=json.loads(p.read_text()); "
        "sys.path.insert(0,c['runtime']); import gate; c=gate.verify_installation(p); "
        "sys.path.insert(0,c['site_packages']); "
        "from dpm.publication_journal import PublicationPolicy,read_checkpoint; "
        "from dpm.publication_plan import current_commit,plan_publication; "
        "from dpm.release_history import ReleaseHistory; "
        "policy=PublicationPolicy(**c['publication_policy']); repo=pathlib.Path(c['repository']); "
        "head=current_commit(repo,policy.target_ref); cp=read_checkpoint(repo,policy); h=ReleaseHistory(repo); "
        "print(json.dumps({'main':head,'checkpoint':cp.oid,'published_source':cp.source_commit,"
        "'inventory_digest':h.digest,'refs':h.ref_inventory(),'fully_replayed':"
        "(plan_publication(repo,policy,head) is None) if head==cp.source_commit else False},sort_keys=True))")
    return json.loads(c.compose("exec", "-T", "gitlab", "/usr/bin/sudo", "-n", "-u", "git", "--",
        "/usr/bin/env", "-i", "PATH=/usr/bin:/bin", "GIT_CONFIG_NOSYSTEM=1", "GIT_CONFIG_GLOBAL=/dev/null",
        "GIT_CONFIG_SYSTEM=/dev/null", "/usr/bin/python3", "-I", "-S", "-B", "-c", code,
        f"/etc/dpm-gate/project-{project_id}.json", timeout=60))


def probe(state: dict, c) -> None:
    integration = state["integration4"]
    require_fixture_allowed(state)
    if not integration.get("installed") or integration.get("first") or integration.get("author_added"):
        raise RuntimeError("Pre-admission probe requires installed closed gate before author admission")
    before = inspect_publication(state, c)
    require_initial_anchor(state, c, before)
    verify_gate_binding(state, c)
    verify_protections(state, c, checks_ready=bool(integration.get("runner_connected")))
    build_result = json.loads((REPORT / "build.json").read_text())
    script = r'''import sys,json,os,tempfile,pathlib,re
p=json.load(sys.stdin); c=p['config']; runtime=pathlib.Path(c['runtime']); sys.path.insert(0,str(runtime/'site-packages'))
from dpm.sources import GitSource,_git
from dpm.lib.inputs import InputError
from dpm.release_history import ReleaseHistory
from dpm.publication_journal import PublicationPolicy,read_checkpoint,prepare_checkpoint
from dpm.publication_plan import PublicationPlan
from dpm.publication_transport import push_atomic
os.environ.clear(); os.environ.update({'PATH':'/usr/bin:/bin','HOME':'/nonexistent','LC_ALL':'C','GIT_CONFIG_NOSYSTEM':'1','GIT_CONFIG_GLOBAL':'/dev/null','GIT_CONFIG_SYSTEM':'/dev/null','GIT_CONFIG_COUNT':'3','GIT_CONFIG_KEY_0':'http.followRedirects','GIT_CONFIG_VALUE_0':'false','GIT_CONFIG_KEY_1':'credential.useHttpPath','GIT_CONFIG_VALUE_1':'true','GIT_CONFIG_KEY_2':'core.hooksPath','GIT_CONFIG_VALUE_2':'/dev/null','GIT_TERMINAL_PROMPT':'0','GIT_ASKPASS':str(runtime/'git-askpass.py'),'DPM_GIT_USERNAME':'oauth2','DPM_GIT_TOKEN':p['token'],'DPM_GIT_ORIGIN':c['origin']})
with tempfile.TemporaryDirectory(prefix='dpm-refusal-probe-') as d:
 r=pathlib.Path(d); _git(r,'init','--bare','--template=','--initial-branch=main')
 policy=PublicationPolicy(**c['publication_policy'])
 _git(r,'fetch','--no-tags',c['origin'],'+refs/heads/main:refs/heads/main','+refs/heads/dpm-published:refs/heads/dpm-published','+refs/tags/dpm/releases/*:refs/tags/dpm/releases/*')
 s=GitSource(r,'refs/heads/main'); cp=read_checkpoint(r,policy); h=ReleaseHistory(r)
 assert cp.source_commit==s.commit==policy.bootstrap_commit and not h.identities()
 item=prepare_checkpoint(s,policy,previous=cp.oid,before_digest=h.digest,after_digest=h.digest,releases={})
 try:
  push_atomic(r,c['origin'],PublicationPlan(s.commit,cp.oid,(item,),{}))
  result={'refused':False,'codes':[]}
 except InputError as e:
  result={'refused':True,'codes':sorted(set(re.findall(r'DPM refuses: ([a-z_]+)',e.cause)))}
 print(json.dumps(result))
'''
    compile(script, "<trusted-refusal-probe>", "exec")
    process = subprocess.run(["docker", "run", "--rm", "--interactive", "--network=dpm-local_default",
        "--entrypoint=/usr/bin/timeout", build_result["image_id"], "--kill-after=2", "75", "/usr/bin/python3", "-I", "-S", "-B", "-c", script],
        input=json.dumps({"config": json.loads((REPORT / "client.json").read_text()),
                          "token": integration["publisher_token"]}).encode(), capture_output=True, timeout=90)
    if process.returncode:
        raise RuntimeError("Controlled HTTP probe could not complete; main remains closed")
    response = json.loads(process.stdout)
    after = inspect_publication(state, c)
    if after != before:
        integration["admission_blocked"] = "probe_changed_refs"
        c.save_state(state)
    result = {"passed": response["refused"] and "publication" in response["codes"] and before == after,
              "attempt": secrets.token_hex(12), "project_id": integration["project_id"],
              "bundle_sha256": build_result["artifact"]["sha256"], "main": before["main"], "checkpoint": before["checkpoint"],
              "service_http": response, "refs_unchanged": before == after, "main_routes": "closed"}
    (REPORT / "pre-admission-probe.json").write_text(json.dumps(result, indent=2, sort_keys=True) + "\n")
    print(json.dumps(result))
    if not result["passed"]:
        raise RuntimeError("Native service refusal not proven; do not admit author or open merge")
    integration["pre_admission_probe"] = {key: result[key] for key in ["attempt", "project_id", "bundle_sha256", "main", "checkpoint"]}
    c.save_state(state)


def configure_transports(state: dict, c) -> None:
    integration = state["integration4"]
    require_fixture_allowed(state)
    if not integration.get("installed") or integration.get("runner_connected") or integration.get("first"):
        raise RuntimeError("Transport setup is limited to the closed pre-admission bootstrap")
    before = inspect_publication(state, c)
    require_initial_anchor(state, c, before)
    project_id = integration["project_id"]
    protect(state, c, project_id, "main")
    receipt = json.loads((REPORT / "install.json").read_text())
    web_path = Path(receipt["config"])
    git_path = web_path.with_name(web_path.stem + "-git.json")
    payload = transport_launcher(Path(receipt["runtime"]), web_path, git_path)
    # Only configuration and the per-project launcher change. The hashed kernel,
    # checker wheel, approved bootstrap and all refs remain the same.
    script = r'''import sys,json,pathlib,os,base64,hashlib
p=json.load(sys.stdin); old=p['receipt']; config=pathlib.Path(old['config']); c=json.loads(config.read_text())
assert os.geteuid()==0 and c['project_id']==p['project_id'] and c['project_path']==p['project_path']
assert c['quarantine_layout']=='gitaly18'
sys.path.insert(0,c['runtime']); import deploy
deploy.trusted(config); runtime=pathlib.Path(c['runtime']); deploy.trusted(runtime)
manifest=runtime/'installed-manifest.json'; assert deploy.sha(manifest)==c['installed_manifest_sha256']
for name,expected in json.loads(manifest.read_text()).items():
 q=runtime/name; deploy.trusted(q); assert deploy.sha(q)==expected
repo=pathlib.Path(c['repository']); current=deploy.hook_snapshot(repo)
audit=pathlib.Path(p['audit_path'])
if audit.exists():
 previous=json.loads(audit.read_text()); assert current==previous['after']
else:
 assert current==old['installed_hooks']
git_config=dict(c); git_config['quarantine_layout']='native'; raw=(json.dumps(git_config,sort_keys=True,indent=2)+'\n').encode()
target=pathlib.Path(p['git_config']); assert not target.is_symlink()
if target.exists():
 deploy.trusted(target); assert target.read_bytes()==raw
else:
 deploy.write_owned(target,raw)
payload=base64.b64decode(p['payload']); deploy.set_hooks(old['repository_relative_path'],deploy.hook_archive(payload))
after=deploy.hook_snapshot(repo); assert deploy.expected_hooks(after)
assert after[deploy.HOOK]['sha256']==hashlib.sha256(payload).hexdigest()
result={'before':old['installed_hooks'],'after':after,'web_config':str(config),'web_config_sha256':deploy.sha(config),'git_config':str(target),'git_config_sha256':deploy.sha(target),'protocols':{'http':'native','ssh':'native','web':'gitaly18'},'root_approved_pre_admission_only':True}
if audit.exists():
 assert json.loads(audit.read_text())==result
else:
 deploy.write_owned(audit,(json.dumps(result,sort_keys=True,indent=2)+'\n').encode())
print(json.dumps(result))
'''
    import base64
    compile(script, "<trusted-transport-setup>", "exec")
    raw = c.compose("exec", "-T", "gitlab", "/usr/bin/python3", "-I", "-S", "-B", "-c", script,
        raw=json.dumps({"receipt": receipt, "project_id": project_id, "project_path": PROJECT,
            "git_config": str(git_path), "audit_path": f"/etc/dpm-gate/project-{project_id}.transports.json",
            "payload": base64.b64encode(payload).decode()}).encode(), timeout=60)
    result = json.loads(raw)
    if inspect_publication(state, c) != before:
        integration["admission_blocked"] = "transport_setup_changed_refs"
        c.save_state(state)
        raise RuntimeError("Transport setup unexpectedly changed refs")
    (REPORT / "transports.json").write_text(json.dumps(result, sort_keys=True, indent=2) + "\n")
    print(json.dumps({"transport_profiles_configured": result["protocols"], "refs_unchanged": True,
                      "main_routes": "closed", "source_runtime_unchanged": True}))


def progress(state: dict, c) -> None:
    integration = state["integration4"]
    project_id = integration["project_id"]
    rows = {}
    for key, value in integration.items():
        if not isinstance(value, dict) or "mr" not in value:
            continue
        _, mr = c.api(state, "GET", f'/projects/{project_id}/merge_requests/{value["mr"]}', author=True)
        pipe = mr.get("head_pipeline")
        rows[key] = {"mr": value["mr"], "state": mr["state"], "pipeline":
            None if pipe is None else {k: pipe[k] for k in ["id", "sha", "status"]},
            "merge_error": mr.get("merge_error"), "source": value["source"]}
    _, pipelines = c.api(state, "GET", f"/projects/{project_id}/pipelines?ref=main&per_page=5")
    publication = inspect_publication(state, c)
    result = {"cases": rows, "main_pipelines": [{k: p[k] for k in ["id", "sha", "status", "source"]} for p in pipelines],
              "publication": publication}
    (REPORT / "progress.json").write_text(json.dumps(result, indent=2, sort_keys=True) + "\n")
    print(json.dumps(result))


def merge_case(state: dict, c, key: str) -> None:
    require_fixture_allowed(state)
    integration = state["integration4"]
    project_id = integration["project_id"]
    value = integration[key]
    _, mr = c.api(state, "GET", f'/projects/{project_id}/merge_requests/{value["mr"]}', author=True)
    pipe = mr.get("head_pipeline")
    if mr["state"] != "opened" or not pipe or pipe["status"] != "success" or pipe["sha"] != value["source"]:
        raise RuntimeError("Exact first-release MR pipeline must pass before opening merge")
    before = inspect_publication(state, c)
    if not before["fully_replayed"] or (key == "first" and before["main"] != integration["bootstrap_commit"]):
        raise RuntimeError("Merge requires the fully verified current publication")
    audit_access(state, c, include_author=True)
    verify_gate_binding(state, c)
    verify_protections(state, c)
    verify_ci_binding(state, c)
    try:
        protect(state, c, project_id, "main", merge=30)
        status, response = c.api(state, "PUT", f'/projects/{project_id}/merge_requests/{value["mr"]}/merge',
            {"sha": value["source"]}, author=True, allow_error=True)
        value["merge_http"] = status
        if status != 200 or response.get("state") != "merged":
            c.save_state(state)
            raise RuntimeError("First merge did not complete")
        value["merge_commit"] = response["merge_commit_sha"]
        c.save_state(state)
        # Keep the actor's protected-ref permission until its automatic main
        # job finishes. Native pending already blocks the next main update.
        deadline = time.monotonic() + 180
        while True:
            publication = inspect_publication(state, c)
            if publication["main"] != value["merge_commit"]:
                raise RuntimeError("Target changed during first-release acceptance")
            if publication["fully_replayed"] and publication["published_source"] == value["merge_commit"]:
                break
            if time.monotonic() >= deadline:
                raise RuntimeError("Publication still pending; inspect/retry same main job")
            time.sleep(2)
    finally:
        protect(state, c, project_id, "main")
    progress(state, c)


def merge_first(state: dict, c) -> None:
    merge_case(state, c, "first")


def consumer_case(state: dict, c) -> None:
    content = ('version: "1.0"\nconsumers:\n  - id: i4_reporting\n'
        '    product: orders/orders\n    version: "1.0.0"\n    kind: data_product\n'
        '    team: demo_analytics\n    contact: demo@local.invalid\n    criticality: critical\n')
    case(state, c, "consumer_pin", [{"action": "update", "file_path": "consumers.yml", "content": content}],
         "DPM consumer pins the already published 1.0.0")
    progress(state, c)


def repository_text(state: dict, c, path: str) -> str:
    project_id = state["integration4"]["project_id"]
    _, value = c.api(state, "GET", f"/projects/{project_id}/repository/files/" + urllib.parse.quote(path, safe="") + "?ref=main")
    return base64.b64decode(value["content"], validate=True).decode()


def bound_client_config(state: dict, c) -> dict:
    """Bind credential-bearing probes to the configured immutable CI bytes."""
    integration = state["integration4"]
    path = REPORT / "client.json"
    config = json.loads(path.read_text())
    if (config.get("origin") != "http://gitlab:8929/" + PROJECT + ".git"
            or config.get("project_id") != integration["project_id"] or config.get("project_path") != PROJECT):
        raise RuntimeError("Probe origin/project must name the selected isolated local fixture")
    route = f'/projects/{integration["checks_id"]}/repository/files/.gitlab-ci.yml?ref={integration["ci_sha"]}'
    _, value = c.api(state, "GET", route)
    ci = base64.b64decode(value["content"], validate=True).decode()
    build_result = json.loads((REPORT / "build.json").read_text())
    expected = approved_ci_template(Path(build_result["kit_path"]), build_result["artifact"])
    expected = expected.replace("__DPM_RUNTIME_ID__", build_result["artifact"]["manifest_sha256"])
    expected = expected.replace("__DPM_CONFIG_SHA256__", sha(path))
    expected = expected.replace("__DPM_PREVIEW_RUNNER_TAG__", "dpm-i4-preview").replace("__DPM_PUBLISH_RUNNER_TAG__", "dpm-i4-publisher")
    hashes = re.findall(r"--config-sha256 ([0-9a-f]{64})(?:\s|$)", ci)
    runtimes = re.findall(r"(/opt/dpm-ci/[0-9a-f]{64})/ci-agent.py", ci)
    if ci != expected or hashes != [sha(path)] * 2 or runtimes != [config.get("runtime")] * 2:
        raise RuntimeError("Probe config/runtime differs from the immutable configured external CI")
    return config


def server_ref_inventory(state: dict, c) -> dict[str, str]:
    receipt = json.loads((REPORT / "install.json").read_text())
    if receipt["project_id"] != state["integration4"]["project_id"]:
        raise RuntimeError("Ref readback project mismatch")
    raw = c.compose("exec", "-T", "gitlab", "/usr/bin/sudo", "-n", "-u", "git", "--", "/usr/bin/env", "-i",
        "PATH=/usr/bin:/bin", "GIT_CONFIG_NOSYSTEM=1", "GIT_CONFIG_GLOBAL=/dev/null", "GIT_CONFIG_SYSTEM=/dev/null",
        "/usr/bin/git", "--no-replace-objects", "-C", receipt["repository"], "for-each-ref", "--format=%(refname) %(objectname)", "refs/heads/", "refs/tags/")
    return dict(line.split(" ", 1) for line in raw.decode().splitlines())


def fault_cases(state: dict, c) -> None:
    require_fixture_allowed(state)
    before = inspect_publication(state, c)
    if not before["fully_replayed"]:
        raise RuntimeError("Fault fixtures require fully published main")
    manifest_path = "contracts/orders/v1/manifest.yaml"
    manifest = repository_text(state, c, manifest_path)
    lines = manifest.splitlines(keepends=True)
    indexes = [i for i, line in enumerate(lines) if line.startswith("manifest_version:")]
    if len(indexes) != 1 or lines[indexes[0]].split(":", 1)[1].strip().strip('"\'') != "1.0.0":
        raise RuntimeError("Fault fixture requires the original 1.0.0 working contract")
    lines[indexes[0]] = 'manifest_version: "1.0.1"\n'
    for key, resource in [("atomic_patch", "sla.yml"), ("stale_patch", "semantics.yml")]:
        path = "contracts/orders/v1/" + resource
        content = repository_text(state, c, path)
        case(state, c, key, [
            {"action": "update", "file_path": manifest_path, "content": "".join(lines)},
            {"action": "update", "file_path": path, "content": content + "\n# Integration-4 editorial PATCH acceptance.\n"},
        ], "DPM " + key + " 1.0.1 without archive copies")
    progress(state, c)


FAULT_HOOK = b'''#!/bin/sh
if [ "$1" = refs/heads/dpm-published ]; then
 echo 'GL-HOOK-ERR: DPM controlled atomic checkpoint refusal' >&2
 exit 1
fi
exit 0
'''


def controlled_publication_fault(state: dict, c, *, enabled: bool) -> dict:
    """Supported Gitaly hook API only, preserving the exact pinned main gate."""
    integration = state["integration4"]
    receipt = json.loads((REPORT / "install.json").read_text())
    transports = json.loads((REPORT / "transports.json").read_text())
    build_result = json.loads((REPORT / "build.json").read_text())
    launcher = expected_transport_launcher(integration["project_id"], build_result["artifact"]["sha256"], receipt, transports)
    script = r'''import sys,json,pathlib,base64,io,tarfile,hashlib
p=json.load(sys.stdin); receipt=p['receipt']; sys.path.insert(0,receipt['runtime']); import deploy
config=pathlib.Path(receipt['config']); deploy.trusted(config); cfg=json.loads(config.read_text())
assert cfg['project_id']==p['project_id'] and cfg['project_path']==p['project_path'] and cfg['repository']==receipt['repository']
repo=pathlib.Path(cfg['repository']); current=deploy.hook_snapshot(repo); normal=p['normal']
launcher=base64.b64decode(p['launcher']); fault=base64.b64decode(p['fault'])
expected=dict(normal); expected['update']={'type':'file','uid':normal[deploy.HOOK]['uid'],'gid':normal[deploy.HOOK]['gid'],'mode':0o755,'sha256':hashlib.sha256(fault).hexdigest()}
assert current in [normal,expected]
assert (repo/'custom_hooks'/deploy.HOOK).read_bytes()==launcher
output=io.BytesIO()
with tarfile.open(fileobj=output,mode='w',format=tarfile.USTAR_FORMAT) as archive:
 for name in ['custom_hooks','custom_hooks/pre-receive.d']:
  item=tarfile.TarInfo(name); item.type=tarfile.DIRTYPE; item.mode=0o755; archive.addfile(item)
 files={deploy.HOOK:launcher}
 if p['enabled']:files['update']=fault
 for name,raw in files.items():
  item=tarfile.TarInfo('custom_hooks/'+name); item.mode=0o755; item.size=len(raw); archive.addfile(item,io.BytesIO(raw))
deploy.set_hooks(receipt['repository_relative_path'],output.getvalue())
after=deploy.hook_snapshot(repo); assert after==(expected if p['enabled'] else normal)
print(json.dumps({'fault_enabled':p['enabled'],'pinned_gate_preserved':True,'snapshot':after}))
'''
    return json.loads(c.compose("exec", "-T", "gitlab", "/usr/bin/timeout", "--kill-after=2", "25",
        "/usr/bin/python3", "-I", "-S", "-B", "-c", script, timeout=35,
        raw=json.dumps({"receipt": receipt, "project_id": integration["project_id"], "project_path": PROJECT,
            "normal": transports["after"], "launcher": base64.b64encode(launcher).decode(),
            "fault": base64.b64encode(FAULT_HOOK).decode(), "enabled": enabled}).encode()))


def wait_main_job(state: dict, c, source: str, *, terminal: bool = True, job_id: int | None = None) -> dict:
    project_id = state["integration4"]["project_id"]
    deadline = time.monotonic() + 150
    while True:
        if job_id is not None:
            _, job = c.api(state, "GET", f"/projects/{project_id}/jobs/{int(job_id)}")
            if (job["id"] != job_id or job["name"] != "dpm:publish" or job["pipeline"]["sha"] != source
                    or job["pipeline"]["project_id"] != project_id or job["pipeline"]["ref"] != "main"):
                raise RuntimeError("Retried job does not bind the exact selected project/source/main")
            if not terminal or job["status"] in {"success", "failed", "canceled", "skipped"}:
                return {key: job[key] for key in ["id", "status", "pipeline"]}
            if time.monotonic() >= deadline:
                raise RuntimeError("Exact retried publication job did not complete")
            time.sleep(2)
            continue
        _, pipelines = c.api(state, "GET", f"/projects/{project_id}/pipelines?ref=main&sha={source}")
        for pipeline in pipelines:
            _, jobs = c.api(state, "GET", f'/projects/{project_id}/pipelines/{pipeline["id"]}/jobs')
            for job in jobs:
                if job["name"] == "dpm:publish" and (not terminal or job["status"] in {"success", "failed", "canceled", "skipped"}):
                    return {key: job[key] for key in ["id", "status", "pipeline"]}
        if time.monotonic() >= deadline:
            raise RuntimeError("Automatic main publication job did not reach the expected phase")
        time.sleep(2)


def refused_merge(state: dict, c, key: str, code: str) -> dict:
    project_id = state["integration4"]["project_id"]
    value = state["integration4"][key]
    status, response = c.api(state, "PUT", f'/projects/{project_id}/merge_requests/{value["mr"]}/merge',
        {"sha": value["source"]}, author=True, allow_error=True)
    _, mr = c.api(state, "GET", f'/projects/{project_id}/merge_requests/{value["mr"]}')
    text = json.dumps(response) + str(mr.get("merge_error"))
    if mr["state"] != "opened" or code not in text:
        raise RuntimeError("Expected specific native merge refusal was not observed: " + code)
    return {"http": status, "mr": value["mr"], "native_code": code, "state": mr["state"]}


def fault_log_evidence(state: dict, c, source: str, since: str) -> dict:
    script = r'''import json,pathlib,sys
p=pathlib.Path('/var/log/gitlab/gitaly/current'); count=0
with p.open('rb') as f:
 f.seek(max(0,p.stat().st_size-8*1024*1024)); raw=f.read().decode(errors='replace')
for line in raw.splitlines():
 try:r=json.loads(line)
 except ValueError:continue
 if r.get('time','')>=sys.argv[1] and 'DPM controlled atomic checkpoint refusal' in line:count+=1
print(json.dumps({'controlled_update_refusal_observed':count>0}))
'''
    result = json.loads(c.compose("exec", "-T", "gitlab", "/usr/bin/python3", "-I", "-S", "-B", "-c", script, since))
    receipts = [row["receipt"] for row in c.hook_receipts(since)
                if row["receipt"].get("project_id") == state["integration4"]["project_id"]
                and row["receipt"].get("source_commit") == source and row["receipt"].get("mode") == "publication"]
    result["native_publication_pre_receive"] = receipts
    result["passed"] = result["controlled_update_refusal_observed"] and any(row.get("publication_refs") == 2 and row.get("status") == "passed" for row in receipts)
    return result


def fault_cycle(state: dict, c) -> None:
    require_fixture_allowed(state)
    integration = state["integration4"]
    project_id = integration["project_id"]
    if integration.get("fault_cycle_started"):
        raise RuntimeError("Fault cycle already attempted; inspect saved phase, never replay mutations blindly")
    audit_access(state, c, include_author=True)
    verify_gate_binding(state, c)
    verify_protections(state, c)
    verify_ci_binding(state, c)
    before = inspect_publication(state, c)
    if not before["fully_replayed"]:
        raise RuntimeError("Fault cycle requires fully published main")
    for key in ["atomic_patch", "stale_patch"]:
        _, mr = c.api(state, "GET", f'/projects/{project_id}/merge_requests/{integration[key]["mr"]}')
        pipe = mr.get("head_pipeline")
        if mr["state"] != "opened" or not pipe or pipe["status"] != "success" or pipe["sha"] != integration[key]["source"]:
            raise RuntimeError("Both exact PATCH MR previews must pass first")
    report = {"before": before, "phase": "starting", "passed": False}
    integration["fault_cycle_started"] = True
    c.save_state(state)
    runner_id = integration["publisher_runner"]["id"]
    fault_attempted = False
    def save(phase):
        report["phase"] = phase
        (REPORT / "fault-cycle.json").write_text(json.dumps(report, indent=2, sort_keys=True) + "\n")
    save("starting")
    try:
        c.api(state, "PUT", f"/runners/{runner_id}", {"paused": True})
        protect(state, c, project_id, "main", merge=30)
        value = integration["atomic_patch"]
        status, response = c.api(state, "PUT", f'/projects/{project_id}/merge_requests/{value["mr"]}/merge',
            {"sha": value["source"]}, author=True, allow_error=True)
        if status != 200 or response.get("state") != "merged":
            raise RuntimeError("Controlled PATCH merge did not complete")
        value["merge_commit"] = response["merge_commit_sha"]
        c.save_state(state)
        report["queued_job"] = wait_main_job(state, c, value["merge_commit"], terminal=False)
        pending = inspect_publication(state, c)
        if pending["checkpoint"] != before["checkpoint"] or pending["refs"] != before["refs"] or pending["fully_replayed"]:
            raise RuntimeError("Queued job changed publication before execution")
        report["pending_refusal"] = refused_merge(state, c, "stale_patch", "publication_pending")
        save("pending_merge_refused")
        fault_attempted = True
        report["fault_install"] = controlled_publication_fault(state, c, enabled=True)
        since = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%S")
        c.api(state, "PUT", f"/runners/{runner_id}", {"paused": False})
        failed = wait_main_job(state, c, value["merge_commit"])
        report["failed_job"] = failed
        after_failure = inspect_publication(state, c)
        if failed["status"] != "failed" or after_failure != pending:
            raise RuntimeError("Controlled failure did not preserve the complete publication state")
        report["failure_cause"] = fault_log_evidence(state, c, value["merge_commit"], since)
        if not report["failure_cause"]["passed"]:
            save("failure_cause_unconfirmed")
            raise RuntimeError("Failure cause not proven by controlled update refusal and native publication receipt")
        report["failure_refs_unchanged"] = True
        save("failed_without_partial_refs")
        report["fault_restore"] = controlled_publication_fault(state, c, enabled=False)
        fault_attempted = False
        verify_gate_binding(state, c)
        _, retried = c.api(state, "POST", f'/projects/{project_id}/jobs/{failed["id"]}/retry')
        report["retry_job_id"] = retried["id"]
        completed = wait_main_job(state, c, value["merge_commit"], job_id=retried["id"])
        after = inspect_publication(state, c)
        if completed["status"] != "success" or not after["fully_replayed"] or after["published_source"] != value["merge_commit"]:
            raise RuntimeError("Retry did not publish the same exact merge commit")
        expected_ref = "refs/tags/dpm/releases/data_product/orders/orders/1.0.1"
        if set(after["refs"]) != set(before["refs"]) | {expected_ref} or any(after["refs"][ref] != oid for ref, oid in before["refs"].items()):
            raise RuntimeError("Retry did not append exactly 1.0.1 while retaining all published releases")
        report["retry_job"] = completed
        report["after"] = after
        report["stale_refusal"] = refused_merge(state, c, "stale_patch", "release_check_failed")
        if inspect_publication(state, c) != after:
            raise RuntimeError("Stale refusal changed published state")
        save("retry_and_stale_verified_cleanup_pending")
    finally:
        try:
            if fault_attempted:
                controlled_publication_fault(state, c, enabled=False)
        finally:
            try:
                c.api(state, "PUT", f"/runners/{runner_id}", {"paused": False})
            finally:
                protect(state, c, project_id, "main")
    verify_gate_binding(state, c)
    verify_protections(state, c)
    verify_ci_binding(state, c)
    report["cleanup_verified"] = True
    report["passed"] = True
    save("passed")
    print(json.dumps({"passed": report["passed"], "phase": report["phase"], "main_routes": "closed"}))


def fault_diagnostics(state: dict, c) -> None:
    verify_gate_binding(state, c)
    verify_protections(state, c)
    verify_ci_binding(state, c)
    source = state["integration4"]["atomic_patch"]["merge_commit"]
    job = wait_main_job(state, c, source)
    project_id = state["integration4"]["project_id"]
    _, trace = c.api(state, "GET", f'/projects/{project_id}/jobs/{job["id"]}/trace')
    _, details = c.api(state, "GET", f'/projects/{project_id}/jobs/{job["id"]}')
    if not isinstance(trace, str):
        raise RuntimeError("Unexpected job trace format")
    markers = [value for value in ["DPM_source_override_refused", "DPM_credential_scope_refused", '"stage": "InputError"',
        '"stage": "ValueError"', '"stage": "job_incomplete"', "DPM build directory refused", "Permission denied", "controlled atomic checkpoint refusal"] if value in trace]
    summaries = []
    for match in re.finditer(r"\{", trace):
        try:
            value, _ = json.JSONDecoder().raw_decode(trace[match.start():])
        except ValueError:
            continue
        if isinstance(value, dict) and value.get("status") in {"passed", "cannot_validate", "failed"}:
            summaries.append({k: value[k] for k in ["status", "mode", "stage"] if k in value})
    result = {"job": job, "trace_markers": markers, "logs": fault_log_evidence(state, c, source, "2026-11-30T00:00:00"),
              "publication": inspect_publication(state, c), "cleanup_verified": True,
              "helper_summaries": summaries, "failure_reason": details.get("failure_reason")}
    (REPORT / "fault-diagnostics.json").write_text(json.dumps(result, indent=2, sort_keys=True) + "\n")
    print(json.dumps(result))


def instrumented_atomic_probe(state: dict, c, source: str) -> dict:
    """Run the unchanged installed CI agent; inspect only its transport result."""
    build_result = json.loads((REPORT / "build.json").read_text())
    config_path = REPORT / "client.json"
    config = bound_client_config(state, c)
    script = r'''import sys,json,pathlib,os,importlib.util,re,types
p=json.load(sys.stdin); cfg=p['config']; runtime=pathlib.Path(cfg['runtime']); sys.path.insert(0,str(runtime/'site-packages'))
spec=importlib.util.spec_from_file_location('installed_ci_agent',runtime/'ci-agent.py'); agent=importlib.util.module_from_spec(spec); spec.loader.exec_module(agent)
import dpm.publication_transport as transport
from dpm.lib.inputs import InputError
original=transport.push_atomic; result={'push_calls':0,'native_receipts':[],'controlled_update_refusal_observed':False}
def observed_push(*args):
 result['push_calls']+=1
 try:return original(*args)
 except InputError as error:
  result['controlled_update_refusal_observed']='DPM controlled atomic checkpoint refusal' in error.cause
  for m in re.finditer(r'\{',error.cause):
   try:r,end=json.JSONDecoder().raw_decode(error.cause[m.start():])
   except ValueError:continue
   if isinstance(r,dict) and r.get('mode')=='publication' and r.get('project_id')==cfg['project_id']:
    result['native_receipts'].append({k:r[k] for k in ['status','mode','project_id','source_commit','publication_refs']})
  raise
transport.push_atomic=observed_push
os.environ.update({'CI_PROJECT_ID':str(cfg['project_id']),'CI_COMMIT_SHA':p['source'],'CI_PIPELINE_SOURCE':'push','CI_COMMIT_BRANCH':'main','CI_COMMIT_REF_PROTECTED':'true','DPM_PUBLISH_TOKEN':p['token']})
args=types.SimpleNamespace(mode='publish',config=pathlib.Path('/etc/dpm-ci/client.json'),config_sha256=p['config_sha256'])
try:
 agent.run(args); result['agent_pending_refusal']=False
except ValueError as error:
 result['agent_pending_refusal']=str(error)=='publication remains pending; retry the same job without version bump'
except Exception as error:
 result['unexpected_stage']=getattr(error,'stage',type(error).__name__)
print(json.dumps(result))
'''
    compile(script, "<trusted-instrumented-installed-agent>", "exec")
    process = subprocess.run(["docker", "run", "--rm", "--interactive", "--user=1000:1000", "--network=dpm-local_default",
        "--mount", "type=volume,src=dpm-local_i4-ci-config,dst=/etc/dpm-ci,readonly", "--entrypoint=/usr/bin/timeout",
        build_result["image_id"], "--kill-after=2", "80", "/usr/bin/python3", "-I", "-S", "-B", "-c", script],
        input=json.dumps({"config": config, "config_sha256": sha(config_path),
                          "source": source, "token": state["integration4"]["publisher_token"]}).encode(),
        capture_output=True, timeout=95)
    if process.returncode:
        raise RuntimeError("Instrumented installed agent could not complete")
    return json.loads(process.stdout)


def fault_recovery(state: dict, c) -> None:
    require_fixture_allowed(state)
    integration = state["integration4"]
    project_id = integration["project_id"]
    verify_gate_binding(state, c)
    verify_protections(state, c)
    verify_ci_binding(state, c)
    report = json.loads((REPORT / "fault-cycle.json").read_text())
    before = report["before"]
    value = integration["atomic_patch"]
    source = value["merge_commit"]
    pending = inspect_publication(state, c)
    if pending["main"] != source or pending["checkpoint"] != before["checkpoint"] or pending["refs"] != before["refs"] or pending["fully_replayed"]:
        raise RuntimeError("Recovery requires the exact still-pending failed publication, without ref repair")
    report["passed"] = False
    def save(phase):
        report["phase"] = phase
        (REPORT / "fault-recovery.json").write_text(json.dumps(report, indent=2, sort_keys=True) + "\n")
    save("instrumented_failure_pending")
    try:
        controlled_publication_fault(state, c, enabled=True)
        probe = instrumented_atomic_probe(state, c, source)
        report["instrumented_installed_agent"] = probe
        unchanged = inspect_publication(state, c) == pending
        report["failure_refs_unchanged"] = unchanged
        save("instrumented_failure_observed")
        if (probe.get("push_calls") != 1 or not probe.get("controlled_update_refusal_observed")
                or not probe.get("agent_pending_refusal") or not unchanged
                or not any(r["status"] == "passed" and r["source_commit"] == source and r["publication_refs"] == 2 for r in probe.get("native_receipts", []))):
            raise RuntimeError("Installed atomic failure did not provide the exact expected proof")
    finally:
        controlled_publication_fault(state, c, enabled=False)
    verify_gate_binding(state, c)
    try:
        protect(state, c, project_id, "main", merge=30)
        failed = wait_main_job(state, c, source)
        if failed["status"] != "failed":
            raise RuntimeError("Expected the original failed CI job")
        _, retried = c.api(state, "POST", f'/projects/{project_id}/jobs/{failed["id"]}/retry', author=True)
        report["retry_job_id"] = retried["id"]
        completed = wait_main_job(state, c, source, job_id=retried["id"])
        after = inspect_publication(state, c)
        report["retry_job"] = completed
        report["after"] = after
        if completed["status"] != "success" or not after["fully_replayed"] or after["published_source"] != source:
            raise RuntimeError("Same-job retry did not complete the exact pending release")
        expected_ref = "refs/tags/dpm/releases/data_product/orders/orders/1.0.1"
        if set(after["refs"]) != set(before["refs"]) | {expected_ref} or any(after["refs"][ref] != oid for ref, oid in before["refs"].items()):
            raise RuntimeError("Retry release inventory mismatch")
        save("retry_completed")
        report["stale_refusal"] = refused_merge(state, c, "stale_patch", "release_check_failed")
    finally:
        protect(state, c, project_id, "main")
    verify_gate_binding(state, c)
    verify_protections(state, c)
    verify_ci_binding(state, c)
    if inspect_publication(state, c) != after:
        raise RuntimeError("Stale refusal unexpectedly changed refs")
    report["cleanup_verified"] = True
    report["passed"] = True
    save("passed")
    print(json.dumps({"passed": True, "atomic_rollback": True, "same_version_retry": True, "stale_green_refused": True, "cleanup_verified": True}))


def fault_close(state: dict, c) -> None:
    """Finish evidence after successful retry; never repeat its publication."""
    report = json.loads((REPORT / "fault-recovery.json").read_text())
    report.update(passed=False, cleanup_verified=False, phase="closing")
    (REPORT / "fault-recovery.json").write_text(json.dumps(report, indent=2, sort_keys=True) + "\n")
    project_id = state["integration4"]["project_id"]
    verify_gate_binding(state, c)
    verify_protections(state, c)
    verify_ci_binding(state, c)
    after = inspect_publication(state, c)
    if report["retry_job"]["status"] != "success" or after != report["after"] or not after["fully_replayed"]:
        raise RuntimeError("Cannot close evidence without the exact successful CI retry and unchanged publication")
    expected_ref = "refs/tags/dpm/releases/data_product/orders/orders/1.0.1"
    old_refs = report["before"]["refs"]
    if (set(after["refs"]) != set(old_refs) | {expected_ref}
            or any(after["refs"][ref] != oid for ref, oid in old_refs.items())):
        raise RuntimeError("Cannot close evidence over a mismatched retry release inventory")
    _, mr = c.api(state, "GET", f'/projects/{project_id}/merge_requests/{state["integration4"]["stale_patch"]["mr"]}')
    if not mr.get("head_pipeline") or mr["head_pipeline"]["status"] != "success":
        raise RuntimeError("Stale-green control requires the original successful preview")
    report["stale_green_pipeline"] = {k: mr["head_pipeline"][k] for k in ["id", "sha", "status"]}
    try:
        protect(state, c, project_id, "main", merge=30)
        report["stale_refusal"] = refused_merge(state, c, "stale_patch", "release_check_failed")
    finally:
        protect(state, c, project_id, "main")
    verify_gate_binding(state, c)
    verify_protections(state, c)
    verify_ci_binding(state, c)
    if inspect_publication(state, c) != after:
        raise RuntimeError("Stale refusal changed publication refs")
    report.update(passed=True, phase="passed", cleanup_verified=True)
    (REPORT / "fault-recovery.json").write_text(json.dumps(report, indent=2, sort_keys=True) + "\n")
    print(json.dumps({"atomic_rollback": True, "same_version_retry": True, "stale_green_refused": True, "cleanup_verified": True}))


def replace_version(manifest: str, old: str, new: str) -> str:
    lines = manifest.splitlines(keepends=True)
    indexes = [i for i, line in enumerate(lines) if line.startswith("manifest_version:")]
    if len(indexes) != 1 or lines[indexes[0]].split(":", 1)[1].strip().strip('"\'') != old:
        raise RuntimeError("Acceptance fixture working version changed")
    lines[indexes[0]] = "manifest_version: " + json.dumps(new) + "\n"
    return "".join(lines)


def business_cases(state: dict, c) -> None:
    before = inspect_publication(state, c)
    if not before["fully_replayed"]:
        raise RuntimeError("Business fixtures require fully published main")
    root = "contracts/orders/v1/"
    manifest = repository_text(state, c, root + "manifest.yaml")
    minor = replace_version(manifest, "1.0.1", "1.1.0")
    sla = repository_text(state, c, root + "sla.yml")
    if sla.count('max_age: "PT5M"') != 1:
        raise RuntimeError("Acceptance fixture freshness baseline changed")
    actions = [{"action": "update", "file_path": root + "manifest.yaml", "content": minor},
        {"action": "update", "file_path": root + "sla.yml", "content": sla.replace('max_age: "PT5M"', 'max_age: "PT4M"')}]
    case(state, c, "minor", actions, "DPM stronger SLA author confirms MINOR 1.1.0")
    case(state, c, "weaken", [actions[0], {"action": "update", "file_path": root + "sla.yml",
        "content": sla.replace('max_age: "PT5M"', 'max_age: "PT6M"')}], "DPM must reject weaker SLA inside v1")
    semantics = repository_text(state, c, root + "semantics.yml")
    case(state, c, "resource_only", [{"action": "update", "file_path": root + "semantics.yml",
        "content": semantics + "\n# Changed resource without a version confirmation.\n"}], "DPM checks resource-only changes")
    consumers = repository_text(state, c, "consumers.yml")
    if consumers.count('version: "1.0.0"') != 1:
        raise RuntimeError("Expected one real consumer pin")
    case(state, c, "early_pin", [*actions, {"action": "update", "file_path": "consumers.yml",
        "content": consumers.replace('version: "1.0.0"', 'version: "1.1.0"')}], "DPM must reject pin to an unpublished candidate")
    case(state, c, "author_ci", [{"action": "update", "file_path": ".gitlab-ci.yml",
        "content": "stages: [fake]\nauthor-fake-green:\n  stage: fake\n  script: [echo fake]\n"}], "DPM ignores author-controlled CI replacement")
    progress(state, c)


def preview_evidence(state: dict, c, key: str) -> dict:
    attempt = start_report(key + "-preview.json")
    integration = state["integration4"]
    project_id = integration["project_id"]
    value = integration[key]
    _, mr = c.api(state, "GET", f'/projects/{project_id}/merge_requests/{value["mr"]}')
    pipeline = mr.get("head_pipeline")
    if not pipeline or pipeline["sha"] != value["source"] or pipeline["status"] not in {"success", "failed"}:
        raise RuntimeError("Exact MR preview has not completed: " + key)
    _, jobs = c.api(state, "GET", f'/projects/{project_id}/pipelines/{pipeline["id"]}/jobs')
    if len(jobs) != 1 or jobs[0]["name"] != "dpm:check-release":
        raise RuntimeError("Unexpected MR CI graph; expected pinned release checker only")
    job = jobs[0]
    _, report = c.api(state, "GET", f'/projects/{project_id}/jobs/{job["id"]}/artifacts/dpm-report.json')
    report_source = report.get("comparison", {}).get("head_commit", report.get("source_commit"))
    if report_source != value["source"]:
        raise RuntimeError("MR report artifact is not bound to the exact preview source")
    if report.get("status") == "passed" and (job["status"] != "success" or pipeline["status"] != "success"):
        raise RuntimeError("Positive preview requires a successful exact job and pipeline")
    codes = set()
    def collect(value):
        if isinstance(value, dict):
            if isinstance(value.get("code"), str):
                codes.add(value["code"])
            for item in value.values():
                collect(item)
        elif isinstance(value, list):
            for item in value:
                collect(item)
    collect(report)
    failure_stage = None
    if report.get("stage") == "job_incomplete":
        _, trace = c.api(state, "GET", f'/projects/{project_id}/jobs/{job["id"]}/trace')
        if isinstance(trace, str) and '"stage": "release_resolution"' in trace:
            failure_stage = "release_resolution"
    result = {"mr": value["mr"], "pipeline_id": pipeline["id"], "job_id": job["id"], "job_status": job["status"],
        "status": report["status"], "codes": sorted(codes), "source": value["source"], "failure_stage": failure_stage,
        "candidate_versions": [item["release"]["version"] for item in report.get("candidate_releases", [])],
        "contracts": [{k: item[k] for k in ["lifecycle", "minimum_bump", "status"] if k in item} for item in report.get("contracts", [])]}
    result.update(attempt=attempt["attempt"], phase="evidence_saved", evidence_verified=True)
    write_report(key + "-preview.json", result)
    return result


def business_evidence(state: dict, c) -> None:
    attempt = start_report("business-previews.json")
    results = {key: preview_evidence(state, c, key) for key in ["minor", "weaken", "resource_only", "early_pin", "author_ci"]}
    if results["minor"]["status"] != "passed" or results["minor"]["candidate_versions"] != ["1.1.0"]:
        raise RuntimeError("MINOR preview did not approve exactly 1.1.0")
    if results["author_ci"]["status"] != "passed" or results["author_ci"]["candidate_versions"]:
        raise RuntimeError("Author CI replacement did not run the trusted no-release check")
    for key in ["weaken", "resource_only", "early_pin"]:
        if results[key]["status"] == "passed" or results[key]["job_status"] != "failed":
            raise RuntimeError("Expected a full release refusal: " + key)
    if "immutable_release" not in results["resource_only"]["codes"]:
        raise RuntimeError("Resource-only refusal reason was not exact-version reuse")
    if "requires_new_major" not in results["weaken"]["codes"] or results["early_pin"]["failure_stage"] != "release_resolution":
        raise RuntimeError("SLA weakening or unpublished-pin refusal cause was not specifically established")
    result = {**attempt, "passed": True, "phase": "passed", "cases": results}
    write_report("business-previews.json", result)
    print(json.dumps(result))


def major_case(state: dict, c) -> None:
    publication = inspect_publication(state, c)
    if not publication["fully_replayed"] or "refs/tags/dpm/releases/data_product/orders/orders/1.1.0" not in publication["refs"]:
        raise RuntimeError("Separate major test requires published 1.1.0")
    old = "contracts/orders/v1/"
    new = "contracts/orders/v2/"
    actions = []
    for name in ["manifest.yaml", "schema.avsc", "semantics.yml", "sla.yml"]:
        text = repository_text(state, c, old + name)
        if name == "manifest.yaml":
            text = replace_version(text, "1.1.0", "2.0.0") + '\npredecessor:\n  product: orders/orders\n  version: "1.1.0"\n'
        if name == "sla.yml":
            if text.count('max_age: "PT4M"') != 1:
                raise RuntimeError("Unexpected v1 SLA before separate-major test")
            text = text.replace('max_age: "PT4M"', 'max_age: "PT6M"')
        actions.append({"action": "create", "file_path": new + name, "content": text})
    case(state, c, "major", actions, "DPM v2 permits breaking SLA while preserving supported v1 and pins")
    progress(state, c)


def audit_protected_refs(state: dict, c) -> None:
    """Check the configured permissions and confirm the published refs stay stable."""
    attempt = start_report("ref-audit.json")
    require_fixture_allowed(state)
    audit_access(state, c, include_author=True)
    before = server_ref_inventory(state, c)
    try:
        verify_gate_binding(state, c)
        verify_protections(state, c)
        verify_ci_binding(state, c)
    finally:
        try:
            unchanged = server_ref_inventory(state, c) == before
        except Exception:
            state["integration4"]["admission_blocked"] = "ref_readback_uncertain"
            c.save_state(state)
            raise RuntimeError("Ref readback uncertain; fixture blocked") from None
        if not unchanged:
            state["integration4"]["admission_blocked"] = "ref_audit_changed_refs"
            c.save_state(state)
            raise RuntimeError("Audit observed changed refs; fixture blocked")
    write_report("ref-audit.json", {"attempt": attempt["attempt"], "passed": True})


def restart_and_replay(state: dict, c) -> None:
    report = start_report("restart-replay.json")
    require_fixture_allowed(state)
    integration = state["integration4"]
    project_id = integration["project_id"]
    verify_gate_binding(state, c)
    verify_protections(state, c)
    verify_ci_binding(state, c)
    before = inspect_publication(state, c)
    if not before["fully_replayed"]:
        raise RuntimeError("Restart acceptance requires fully published main")
    _, jobs = c.api(state, "GET", f"/projects/{project_id}/jobs?scope[]=running&scope[]=pending")
    if jobs:
        raise RuntimeError("Both new runners must be idle before restart")
    report.update(phase="restarting", before=before)
    def save(phase):
        report["phase"] = phase
        write_report("restart-replay.json", report)
    save("restarting")
    services = ["runner-i4-preview", "runner-i4-publisher"]
    compose_path = str(REPORT / "runner.compose.json")
    try:
        c.compose("--file", compose_path, "stop", "-t", "15", *services, timeout=45)
    finally:
        c.compose("--file", compose_path, "start", *services, timeout=45)
    verify_ci_binding(state, c)
    if inspect_publication(state, c) != before:
        raise RuntimeError("Runner restart changed publication state")
    report["runner_restart_refs_unchanged"] = True
    save("restarted")
    try:
        protect(state, c, project_id, "main", merge=30)
        latest = wait_main_job(state, c, before["main"])
        if latest["status"] != "success":
            raise RuntimeError("Latest main job must already be successful")
        _, retried = c.api(state, "POST", f'/projects/{project_id}/jobs/{latest["id"]}/retry', author=True)
        report["idempotent_retry_job_id"] = retried["id"]
        replay = wait_main_job(state, c, before["main"], job_id=retried["id"])
        if replay["status"] != "success" or inspect_publication(state, c) != before:
            raise RuntimeError("Completed job replay was not an exact no-op")
        report["idempotent_job"] = replay
        save("idempotent_replay_verified")
        old_source = integration["first"]["merge_commit"]
        if old_source == before["main"]:
            raise RuntimeError("Stale job control needs an older main commit")
        old = wait_main_job(state, c, old_source)
        _, retried = c.api(state, "POST", f'/projects/{project_id}/jobs/{old["id"]}/retry', author=True)
        report["stale_retry_job_id"] = retried["id"]
        stale = wait_main_job(state, c, old_source, job_id=retried["id"])
        _, trace = c.api(state, "GET", f'/projects/{project_id}/jobs/{stale["id"]}/trace')
        native_stage = isinstance(trace, str) and '"stage": "stale_publication"' in trace
        report["stale_job"] = stale
        report["stale_publication_stage"] = native_stage
        save("stale_job_observed_cleanup_pending")
        if stale["status"] != "failed" or not native_stage or inspect_publication(state, c) != before:
            raise RuntimeError("Old main job was not specifically refused as stale without writes")
    finally:
        protect(state, c, project_id, "main")
    verify_gate_binding(state, c)
    verify_protections(state, c)
    verify_ci_binding(state, c)
    if inspect_publication(state, c) != before:
        raise RuntimeError("Replay acceptance cleanup changed publication state")
    report["runner_readiness"] = []
    for kind in ["preview", "publisher"]:
        runner_id = integration[kind + "_runner"]["id"]
        _, runner = c.api(state, "GET", f"/runners/{runner_id}")
        if runner.get("status") != "online":
            raise RuntimeError("Restarted pinned runner is not online")
        report["runner_readiness"].append({"id": runner_id, "kind": kind, "status": runner["status"]})
    case(state, c, "restart_preview", [{"action": "create", "file_path": "README-restart-proof.txt",
         "content": "Fresh trusted preview after restarting the isolated integration runners.\n"}],
         "DPM fresh preview after runner restart")
    deadline = time.monotonic() + 150
    while True:
        _, mr = c.api(state, "GET", f'/projects/{project_id}/merge_requests/{integration["restart_preview"]["mr"]}')
        pipe = mr.get("head_pipeline")
        if pipe and pipe["status"] in {"success", "failed", "canceled", "skipped"}:
            break
        if time.monotonic() >= deadline:
            raise RuntimeError("Preview runner did not complete its fresh post-restart check")
        time.sleep(2)
    preview = preview_evidence(state, c, "restart_preview")
    _, preview_job = c.api(state, "GET", f'/projects/{project_id}/jobs/{preview["job_id"]}')
    if (preview["status"] != "passed" or preview["job_status"] != "success" or preview["candidate_versions"]
            or preview_job.get("runner", {}).get("id") != integration["preview_runner"]["id"]):
        raise RuntimeError("Fresh preview did not execute on the selected restarted preview runner")
    report["fresh_preview"] = preview
    report["fresh_preview_runner_id"] = preview_job["runner"]["id"]
    verify_protections(state, c)
    verify_ci_binding(state, c)
    if inspect_publication(state, c) != before:
        raise RuntimeError("Post-restart preview changed publication refs")
    report.update(passed=True, cleanup_verified=True, legacy_services_restarted=False)
    save("passed")
    print(json.dumps({"passed": True, "new_runners_restarted": True, "idempotent_replay": True, "stale_job_refused": True,
                      "refs_unchanged": True, "main_routes": "closed"}))


def final_checks(state: dict, c) -> None:
    """Read-only final stand proof; reports never substitute for active readback."""
    target = REPORT / "stand-final.json"
    target.write_text(json.dumps({"passed": False, "phase": "checking"}) + "\n")
    require_fixture_allowed(state)
    access = audit_access(state, c, include_author=True)
    bound = verify_gate_binding(state, c)
    verify_protections(state, c)
    verify_ci_binding(state, c)
    publication = bound["publication"]
    integration = state["integration4"]
    if not publication["fully_replayed"] or publication["main"] != integration["major"]["merge_commit"]:
        raise RuntimeError("Final stand must be the exact fully published separate-major merge")
    receipt = json.loads((REPORT / "install.json").read_text())
    code = r'''import sys,json,subprocess
repo,old,new=sys.argv[1:]
def git(*args):return subprocess.check_output(['/usr/bin/git','--no-replace-objects','-C',repo,*args]).decode().strip()
v1=git('rev-parse','--verify',old+':contracts/orders/v1')==git('rev-parse','--verify',new+':contracts/orders/v1')
pins=git('rev-parse','--verify',old+':consumers.yml')==git('rev-parse','--verify',new+':consumers.yml')
folders=git('ls-tree','-d','--name-only',new+':contracts/orders').splitlines()
roots=git('ls-tree','-d','--name-only',new).splitlines()
print(json.dumps({'v1_tree_unchanged':v1,'consumer_registry_unchanged':pins,'working_major_directories':folders,'archive_release_directory_absent':'releases' not in roots}))
'''
    business = json.loads(c.compose("exec", "-T", "gitlab", "/usr/bin/sudo", "-n", "-u", "git", "--", "/usr/bin/env", "-i",
        "PATH=/usr/bin:/bin", "GIT_CONFIG_NOSYSTEM=1", "GIT_CONFIG_GLOBAL=/dev/null", "GIT_CONFIG_SYSTEM=/dev/null",
        "/usr/bin/python3", "-I", "-S", "-B", "-c", code, receipt["repository"], integration["minor"]["merge_commit"], publication["main"]))
    previous_refs = json.loads((REPORT / "minor-e2e.json").read_text())["publication"]["refs"]
    if (not business["v1_tree_unchanged"] or not business["consumer_registry_unchanged"]
            or business["working_major_directories"] != ["v1", "v2"] or not business["archive_release_directory_absent"]
            or any(publication["refs"].get(ref) != value for ref, value in previous_refs.items())
            or set(publication["refs"]) != set(previous_refs) | {"refs/tags/dpm/releases/data_product/orders/orders/2.0.0"}):
        raise RuntimeError("Separate major did not preserve supported v1/pins/releases exactly")
    legacy = fingerprints(state, c) == json.loads((REPORT / "legacy-before.json").read_text())
    if not legacy:
        raise RuntimeError("Legacy fingerprint changed")
    result = {"passed": True, "phase": "passed", "publication": publication, "access": access, "business": business,
              "legacy_fingerprint_unchanged": legacy, "main_routes": "closed", "active_gate_verified": True,
              "pinned_ci_and_runner_policy_verified": True}
    target.write_text(json.dumps(result, indent=2, sort_keys=True) + "\n")
    print(json.dumps(result))


def update_runner_guards(state: dict, c) -> None:
    """Bounded idle maintenance of only the two new runners; no image/ref change."""
    require_fixture_allowed(state)
    integration = state["integration4"]
    audit_access(state, c, include_author=True)
    verify_gate_binding(state, c)
    verify_protections(state, c)
    verify_ci_binding(state, c)
    before = inspect_publication(state, c)
    _, jobs = c.api(state, "GET", f'/projects/{integration["project_id"]}/jobs?scope[]=running&scope[]=pending')
    if jobs:
        raise RuntimeError("Guard maintenance requires both new runners idle")
    paused = []
    results = []
    try:
        for kind in ["preview", "publisher"]:
            runner_id = integration[kind + "_runner"]["id"]
            paused.append(runner_id)
            c.api(state, "PUT", f"/runners/{runner_id}", {"paused": True})
        _, jobs = c.api(state, "GET", f'/projects/{integration["project_id"]}/jobs?scope[]=running')
        if jobs:
            raise RuntimeError("A job started before the maintenance pause; retry after idle")
        for kind in ["preview", "publisher"]:
            script = r'''import sys,json,pathlib,tomllib,os,hashlib
p=json.load(sys.stdin); path=pathlib.Path('/etc/gitlab-runner/config.toml'); assert not path.is_symlink() and path.stat().st_uid==0
text=path.read_text(); parsed=tomllib.loads(text); assert len(parsed['runners'])==1
r=parsed['runners'][0]; assert r['token']==p['token'] and r['executor']=='shell' and r['url']=='http://gitlab:8929'
lines=text.splitlines(keepends=True)
for key,value in p['scripts'].items():
 found=[i for i,line in enumerate(lines) if line.startswith(key+' = ')]
 assert len(found)==1; lines[found[0]]=key+' = '+json.dumps(value)+'\n'
raw=''.join(lines).encode(); assert tomllib.loads(raw.decode())['runners'][0]['token']==p['token']
temporary=path.with_name('config.toml.dpm-new'); fd=os.open(temporary,os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW,0o600)
with os.fdopen(fd,'wb') as f:
 f.write(raw); f.flush(); os.fsync(f.fileno())
os.replace(temporary,path); assert path.stat().st_mode & 0o777==0o600
observed=tomllib.loads(path.read_text())['runners'][0]
assert all(observed[k]==v for k,v in p['scripts'].items())
print(json.dumps({'config_sha256':hashlib.sha256(raw).hexdigest(),'scripts_verified':True}))
'''
            compile(script, "<trusted-idle-runner-maintenance>", "exec")
            raw = c.compose("--file", str(REPORT / "runner.compose.json"), "exec", "-T", "runner-i4-" + kind,
                "/usr/bin/timeout", "--kill-after=2", "20", "/usr/bin/python3", "-I", "-S", "-B", "-c", script,
                raw=json.dumps({"scripts": runner_scripts(kind), "token": integration[kind + "_runner"]["token"]}).encode(), timeout=30)
            results.append({"kind": kind, **json.loads(raw)})
    finally:
        for runner_id in paused:
            c.api(state, "PUT", f"/runners/{runner_id}", {"paused": False})
    if inspect_publication(state, c) != before:
        raise RuntimeError("Unexpected ref change during idle runner maintenance")
    (REPORT / "runner-guards.json").write_text(json.dumps({"runners": results, "refs_unchanged": True}, indent=2) + "\n")
    print(json.dumps({"new_runner_guards_updated": True, "refs_unchanged": True, "legacy_runner_touched": False}))


def run(mode: str, state: dict, c) -> None:
    if mode == "integration-build":
        build(state, c)
    elif mode == "integration-init":
        init(state, c)
    elif mode == "integration-install":
        install(state, c)
    elif mode == "integration-runner":
        runner(state, c)
    elif mode == "integration-start":
        start(state, c)
    elif mode == "integration-progress":
        progress(state, c)
    elif mode == "integration-merge-first":
        merge_first(state, c)
    elif mode == "integration-probe":
        probe(state, c)
    elif mode == "integration-transports":
        configure_transports(state, c)
    elif mode == "integration-access":
        result = audit_access(state, c, include_author=bool(state["integration4"].get("author_added")))
        (REPORT / "access.json").write_text(json.dumps(result, sort_keys=True, indent=2) + "\n")
        print(json.dumps(result))
    elif mode == "integration-consumer":
        consumer_case(state, c)
    elif mode == "integration-merge-consumer":
        merge_case(state, c, "consumer_pin")
    elif mode == "integration-runner-guards":
        update_runner_guards(state, c)
    elif mode == "integration-fault-cases":
        fault_cases(state, c)
    elif mode == "integration-fault-cycle":
        fault_cycle(state, c)
    elif mode == "integration-fault-diagnostics":
        fault_diagnostics(state, c)
    elif mode == "integration-fault-recovery":
        fault_recovery(state, c)
    elif mode == "integration-fault-close":
        fault_close(state, c)
    elif mode == "integration-business-cases":
        business_cases(state, c)
    elif mode == "integration-business-evidence":
        business_evidence(state, c)
    elif mode == "integration-merge-minor":
        business_evidence(state, c)
        merge_case(state, c, "minor")
    elif mode == "integration-major":
        major_case(state, c)
    elif mode == "integration-merge-major":
        proof = preview_evidence(state, c, "major")
        if proof["status"] != "passed" or proof["candidate_versions"] != ["2.0.0"]:
            raise RuntimeError("Separate major preview did not approve exactly 2.0.0")
        merge_case(state, c, "major")
    elif mode == "integration-ref-audit":
        audit_protected_refs(state, c)
    elif mode == "integration-restart-replay":
        restart_and_replay(state, c)
    elif mode == "integration-final":
        final_checks(state, c)
    elif mode == "integration-status":
        before = REPORT / "legacy-before.json"
        print(json.dumps({"legacy_unchanged": before.exists() and fingerprints(state, c) == json.loads(before.read_text()),
                          "new_project_created": bool(state.get("integration4", {}).get("project_id"))}))
    else:
        raise ValueError("Unsupported integration action")
