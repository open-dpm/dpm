"""Candidate single-project deployment. Plan is read-only; install requires explicit command."""
from __future__ import annotations

import argparse
import hashlib
import io
import json
import os
import pwd
import shlex
import stat
import subprocess
import sys
import tarfile
import tomllib
from pathlib import Path, PurePosixPath

STORAGE = Path("/var/opt/gitlab/git-data/repositories")
GITALY = Path("/opt/gitlab/embedded/bin/gitaly")
GITALY_CONFIG = Path("/var/opt/gitlab/gitaly/config.toml")
HOOK = "pre-receive.d/50-dpm-gate"
MAX_ARCHIVE = 64 * 1024**2


def sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def refuse(message: str) -> None:
    raise ValueError(message)


def safe_name(name: str) -> bool:
    p = PurePosixPath(name)
    return bool(name) and not p.is_absolute() and ".." not in p.parts and str(p) == name


def archive_contents(path: Path, expected: str) -> dict[str, bytes]:
    """Verify the independent archive digest and all entries BEFORE extraction/import."""
    with path.open("rb") as stream:
        raw = stream.read(MAX_ARCHIVE + 1)
    if len(raw) > MAX_ARCHIVE or hashlib.sha256(raw).hexdigest() != expected:
        refuse("archive_digest_or_size")
    contents = {}
    total = 0
    with tarfile.open(fileobj=io.BytesIO(raw), mode="r:") as archive:
        for item in archive:
            if (not item.isfile() or not safe_name(item.name)
                    or not item.name.startswith("dpm-offline-inputs/")
                    or item.name in contents or item.mode != 0o644):
                refuse("unsafe_or_duplicate_archive_entry")
            total += item.size
            if total > MAX_ARCHIVE or len(contents) >= 512:
                refuse("archive_contents_limit")
            stream = archive.extractfile(item)
            if stream is None:
                refuse("unreadable_archive_entry")
            contents[item.name] = stream.read(item.size + 1)
    prefix = "dpm-offline-inputs/"
    manifest = json.loads(contents[prefix + "manifest.json"])
    if set(contents) != {prefix + name for name in [*manifest, "manifest.json"]}:
        refuse("archive_manifest_membership")
    for name, expected_hash in manifest.items():
        if not safe_name(name) or hashlib.sha256(contents[prefix + name]).hexdigest() != expected_hash:
            refuse("archive_file_digest")
    return {name[len(prefix):]: value for name, value in contents.items()}


def trusted(path: Path) -> None:
    for item in [*reversed(path.absolute().parents), path.absolute()]:
        value = item.lstat()
        if stat.S_ISLNK(value.st_mode) or value.st_uid != 0 or value.st_mode & 0o022:
            refuse("untrusted_path: " + str(item))


def hook_snapshot(repository: Path) -> dict:
    directory = repository / "custom_hooks"
    try:
        root = directory.lstat()
    except FileNotFoundError:
        return {}
    if not stat.S_ISDIR(root.st_mode):
        refuse("existing_hook_root_not_directory")
    result = {".": {"type": "directory", "uid": root.st_uid, "gid": root.st_gid,
                    "mode": stat.S_IMODE(root.st_mode), "sha256": None}}
    for item in sorted(directory.rglob("*")):
        info = item.lstat()
        if not (stat.S_ISREG(info.st_mode) or stat.S_ISDIR(info.st_mode)):
            refuse("unsupported_existing_hook_entry")
        result[str(item.relative_to(directory))] = {
            "type": "file" if item.is_file() else "directory",
            "uid": info.st_uid, "gid": info.st_gid,
            "mode": stat.S_IMODE(info.st_mode),
            "sha256": sha(item) if item.is_file() else None,
        }
    return result


def expected_hooks(snapshot: dict) -> bool:
    return (set(snapshot) == {".", "pre-receive.d", HOOK}
            and snapshot["."]["type"] == snapshot["pre-receive.d"]["type"] == "directory"
            and snapshot[HOOK]["type"] == "file")


def hook_archive(payload: bytes | None) -> bytes:
    output = io.BytesIO()
    with tarfile.open(fileobj=output, mode="w", format=tarfile.USTAR_FORMAT) as archive:
        if payload is not None:
            for name in ["custom_hooks", "custom_hooks/pre-receive.d"]:
                info = tarfile.TarInfo(name)
                info.type = tarfile.DIRTYPE
                info.mode = 0o755
                archive.addfile(info)
            info = tarfile.TarInfo("custom_hooks/" + HOOK)
            info.mode = 0o755
            info.size = len(payload)
            archive.addfile(info, io.BytesIO(payload))
    return output.getvalue()


def launch_script(runtime: Path, config: Path) -> bytes:
    # Expand only server-supplied quarantine and project identity before env -i.
    values = " ".join(f'{key}="${{{key}-}}"' for key in [
        "GIT_OBJECT_DIRECTORY", "GIT_ALTERNATE_OBJECT_DIRECTORIES",
        "GL_REPOSITORY", "GL_PROJECT_PATH", "GL_ID", "GL_PROTOCOL"])
    command = " ".join(shlex.quote(str(value)) for value in [
        "/usr/bin/python3", "-I", "-S", "-B", runtime / "gate.py", config])
    return ("#!/bin/sh\nexec /usr/bin/env -i " + values + " " + command + "\n").encode()


def preflight(project_id: int, relative: str, project_path: str) -> dict:
    if os.geteuid() != 0 or sys.platform != "linux" or sys.version_info[:3] != (3, 12, 3):
        refuse("root_on_Ubuntu_Python3.12.3_required")
    if project_id <= 0 or project_id in {29, 32}:
        refuse("new_demo_project_id_required")
    if (not safe_name(project_path) or "/" not in project_path
            or project_path in {"kruma/dpm-release-demo", "kruma/dpm-release-checks"}):
        refuse("new_explicit_project_path_required_preserve_legacy")
    if not safe_name(relative) or not relative.startswith("@hashed/") or not relative.endswith(".git"):
        refuse("actual_GitLab_repository_relative_path_required")
    account = pwd.getpwnam("git")
    with GITALY_CONFIG.open("rb") as stream:
        data = tomllib.load(stream)
    storages = {s["name"]: s["path"] for s in data.get("storage", [])}
    if storages.get("default") != str(STORAGE):
        refuse("storage_changed")
    repository = STORAGE / relative
    if repository.is_symlink() or repository.resolve() != repository.absolute():
        refuse("repository_symlink_or_traversal")
    if not (repository / "HEAD").is_file() or not (repository / "objects").is_dir():
        refuse("existing_bare_seeded_repository_required")
    for binary in [Path("/usr/bin/python3"), Path("/usr/bin/git"), GITALY]:
        trusted(binary.resolve())
    rails_code = (f"p=Project.find({project_id}); "
                  "puts JSON.generate({id:p.id, path:p.full_path, "
                  "storage:p.repository_storage, relative:p.disk_path+'.git'})")
    metadata = subprocess.run(
        ["/usr/bin/gitlab-rails", "runner", "-e", "production", rails_code],
        check=True, capture_output=True, text=True, timeout=60,
        env={"PATH": "/opt/gitlab/bin:/usr/bin:/bin", "LC_ALL": "C"},
    )
    records = []
    for line in metadata.stdout.splitlines():
        try:
            value = json.loads(line)
        except ValueError:
            continue
        if isinstance(value, dict) and set(value) == {"id", "path", "storage", "relative"}:
            records.append(value)
    if records != [{"id": project_id, "path": project_path, "storage": "default", "relative": relative}]:
        refuse("GitLab_database_project_binding_mismatch")
    env = {"PATH": "/usr/bin:/bin", "LC_ALL": "C", "GIT_CONFIG_NOSYSTEM": "1",
           "GIT_CONFIG_GLOBAL": "/dev/null", "GIT_CONFIG_SYSTEM": "/dev/null"}
    check = subprocess.run(["/usr/bin/git", "-c", "safe.directory=" + str(repository),
                            "--git-dir=" + str(repository), "rev-parse", "--verify",
                            "refs/heads/main^{commit}"], env=env,
                           capture_output=True, text=True, timeout=5, check=True)
    return {"project_id": project_id, "project_path": project_path,
            "git_uid": account.pw_uid, "git_gid": account.pw_gid,
            "repository_relative_path": relative, "repository": str(repository),
            "seed_main": check.stdout.strip(), "existing_hooks": hook_snapshot(repository)}


def set_hooks(relative: str, payload: bytes) -> None:
    subprocess.run(["/usr/bin/sudo", "-n", "-u", "git", "--", str(GITALY), "hooks", "set",
                    "--storage", "default", "--repository", relative,
                    "--config", str(GITALY_CONFIG)], input=payload, check=True, timeout=30,
                   env={"PATH": "/usr/bin:/bin", "LC_ALL": "C"})


def private_directory(path: Path, *, uid: int = 0, gid: int | None = None, mode: int = 0o750) -> None:
    if gid is None:
        gid = pwd.getpwnam("git").pw_gid
    if path.exists() or path.is_symlink():
        trusted(path)
        info = path.lstat()
        if (not stat.S_ISDIR(info.st_mode) or info.st_uid != uid or info.st_gid != gid
                or stat.S_IMODE(info.st_mode) != mode):
            refuse("existing_parent_permissions_mismatch")
        return
    trusted(path.parent)
    path.mkdir(mode=mode)
    os.chown(path, uid, gid)
    path.chmod(mode)


def write_owned(path: Path, raw: bytes, mode: int = 0o640) -> None:
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, mode)
    with os.fdopen(fd, "wb") as stream:
        stream.write(raw)
        stream.flush()
        os.fsync(stream.fileno())
    os.chown(path, 0, pwd.getpwnam("git").pw_gid)
    path.chmod(mode)


def install(args, contents: dict[str, bytes], plan: dict) -> dict:
    if not args.routes_closed:
        refuse("operator_must_close_push_and_merge_routes_first")
    if args.publication_config is None:
        refuse("explicit_public_publication_config_required")
    trusted(args.publication_config)
    publication = json.loads(args.publication_config.read_text())
    if (set(publication) != {"publisher_user_id", "publication_policy"}
            or type(publication["publisher_user_id"]) is not int or publication["publisher_user_id"] <= 0):
        refuse("invalid_publication_config")
    if plan["existing_hooks"]:
        refuse("existing_hooks_collision_no_overwrite_or_chaining")
    base = Path("/opt/dpm-gate")
    config_root = Path("/etc/dpm-gate")
    temp_parent = Path("/var/opt/dpm-gate")
    runtime = base / args.sha256
    config_path = config_root / f"project-{args.project_id}.json"
    receipt_path = config_root / f"project-{args.project_id}.receipt.json"
    if runtime.exists() or config_path.exists() or receipt_path.exists():
        refuse("installation_collision")
    for path in [base, config_root, temp_parent]:
        private_directory(path)
    temp_root = temp_parent / f"project-{args.project_id}"
    if temp_root.exists():
        refuse("temp_directory_collision")
    private_directory(temp_root, uid=plan["git_uid"], gid=plan["git_gid"], mode=0o700)
    # Any failure leaves routes closed and evidence intact; never auto-enable access.
    runtime.mkdir(mode=0o750)
    os.chown(runtime, 0, plan["git_gid"])
    for name, raw in contents.items():
        target = runtime / name
        target.parent.mkdir(parents=True, exist_ok=True)
        write_owned(target, raw)
    packages = json.loads(contents["packages.json"])["packages"]
    pip_wheel = next(p["wheel"] for p in packages if p["name"].lower() == "pip")
    bootstrap = ("import sys; sys.path.insert(0,sys.argv.pop(1)); "
                 "from pip._internal.cli.main import main; raise SystemExit(main())")
    site = runtime / "site-packages"
    subprocess.run(["/usr/bin/python3", "-I", "-S", "-B", "-c", bootstrap,
                    str(runtime / "wheelhouse" / pip_wheel), "install", "--no-index",
                    "--no-deps", "--no-cache-dir", "--no-compile", "--require-hashes",
                    "--only-binary=:all:", "--target", str(site),
                    "--find-links", str(runtime / "wheelhouse"),
                    "-r", str(runtime / "requirements.lock")], check=True, timeout=60,
                   env={"PATH": "/usr/bin:/bin", "LC_ALL": "C",
                        "PIP_CONFIG_FILE": "/dev/null", "PIP_DISABLE_PIP_VERSION_CHECK": "1",
                        "PIP_ROOT_USER_ACTION": "ignore"})
    (runtime / "bin").mkdir()
    write_owned(runtime / "bin/git", b'#!/bin/sh\nexec /usr/bin/git "$@"\n', 0o750)
    for path in [runtime, *runtime.rglob("*")]:
        if path.is_symlink():
            refuse("unexpected_runtime_symlink")
        os.chown(path, 0, pwd.getpwnam("git").pw_gid)
        path.chmod(0o750 if path.is_dir() or path == runtime / "bin/git" else 0o640)
    manifest = {str(p.relative_to(runtime)): sha(p)
                for p in sorted(runtime.rglob("*")) if p.is_file()}
    write_owned(runtime / "installed-manifest.json", json.dumps(manifest, sort_keys=True).encode())
    config = {"project_id": args.project_id, "project_path": plan["project_path"],
              "repository": plan["repository"], **publication,
              "git_uid": plan["git_uid"], "git_gid": plan["git_gid"],
              "quarantine_layout": args.quarantine_layout,
              "storage_root": str(STORAGE), "runtime": str(runtime),
              "python_binary": "/usr/bin/python3", "git_binary": "/usr/bin/git",
              "python_binary_sha256": sha(Path("/usr/bin/python3")),
              "git_binary_sha256": sha(Path("/usr/bin/git")),
              "site_packages": str(site), "temp_root": str(temp_root),
              "bundle_sha256": args.sha256,
              "installed_manifest_sha256": sha(runtime / "installed-manifest.json")}
    write_owned(config_path, json.dumps(config, sort_keys=True, indent=2).encode())
    smoke = ("import sys,os,pathlib; sys.path.insert(0,sys.argv[1]); "
             "import dpm, avro, yaml, pydantic, pydantic_core; "
             "assert avro.__version__ == '1.12.2'; "
             "sys.path.insert(0,sys.argv[2]); import gate; "
             "c=gate.verify_installation(pathlib.Path(sys.argv[3])); "
             "assert os.access(c['temp_root'],os.W_OK|os.X_OK); "
             "from dpm.publication_journal import PublicationPolicy; "
             "from dpm.publication_plan import plan_publication; "
             "policy=PublicationPolicy(**c['publication_policy']); "
             "assert plan_publication(c['repository'],policy,policy.bootstrap_commit) is None; "
             "print('offline imports, installed bootstrap journal and access passed')")
    subprocess.run(["/usr/bin/sudo", "-n", "-u", "git", "--", "/usr/bin/env", "-i",
                    "/usr/bin/python3", "-I", "-S", "-B", "-c", smoke, str(site), str(runtime), str(config_path)],
                   check=True, timeout=15)
    # Recheck immediately before replacing the whole empty custom-hook set.
    if hook_snapshot(Path(plan["repository"])) != plan["existing_hooks"]:
        refuse("hooks_changed_during_install")
    hook = launch_script(runtime, config_path)
    set_hooks(args.repository, hook_archive(hook))
    snapshot = hook_snapshot(Path(plan["repository"]))
    installed_hook = snapshot.get(HOOK, {})
    if (installed_hook.get("sha256") != hashlib.sha256(hook).hexdigest()
            or installed_hook.get("uid") != plan["git_uid"]
            or not installed_hook.get("mode", 0) & 0o100
            or not expected_hooks(snapshot)):
        refuse("hook_readback_failed_keep_routes_closed")
    receipt = {**plan, "runtime": str(runtime), "config": str(config_path),
               "bundle_sha256": args.sha256, "installed_hooks": snapshot,
               "routes": "operator asserted closed; installer never changes project permissions",
               "readiness": "PENDING actual refusing control and live acceptance"}
    write_owned(receipt_path, json.dumps(receipt, sort_keys=True, indent=2).encode())
    return receipt


def rollback(args, plan: dict) -> dict:
    if not args.routes_closed:
        refuse("operator_must_close_push_and_merge_routes_first")
    path = Path("/etc/dpm-gate") / f"project-{args.project_id}.receipt.json"
    trusted(path)
    receipt = json.loads(path.read_text())
    if (receipt["project_id"] != args.project_id or receipt["repository_relative_path"] != args.repository
            or receipt["bundle_sha256"] != args.sha256 or receipt["existing_hooks"]):
        refuse("rollback_binding_mismatch")
    if (not expected_hooks(receipt["installed_hooks"])
            or hook_snapshot(Path(plan["repository"])) != receipt["installed_hooks"]):
        refuse("rollback_drift_keep_routes_closed")
    set_hooks(args.repository, hook_archive(None))
    remaining = hook_snapshot(Path(plan["repository"]))
    if set(remaining) - {"."}:
        refuse("rollback_readback_failed_keep_routes_closed")
    return {"hook_removed": True, "runtime_and_audit_preserved": True,
            "project_id": args.project_id, "routes_must_remain_closed": True}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=["verify", "plan", "install", "rollback"])
    parser.add_argument("--archive", type=Path, required=True)
    parser.add_argument("--sha256", required=True)
    parser.add_argument("--project-id", type=int)
    parser.add_argument("--repository")
    parser.add_argument("--project-path")
    parser.add_argument("--publication-config", type=Path,
                        help="root-owned public actor/policy JSON; no credentials")
    parser.add_argument("--quarantine-layout", choices=["native", "gitaly18"], default="native")
    parser.add_argument("--routes-closed", action="store_true",
                        help="operator assertion, NOT an automatic GitLab permission proof")
    args = parser.parse_args()
    try:
        contents = archive_contents(args.archive, args.sha256)
        if args.mode == "verify":
            result = {"archive_verified": True, "files": len(contents), "server_changed": False}
        else:
            if args.project_id is None or not args.repository or not args.project_path:
                refuse("actual_new_project_id_and_repository_required")
            plan = preflight(args.project_id, args.repository, args.project_path)
            if args.mode == "plan":
                if plan["existing_hooks"]:
                    refuse("existing_hooks_collision")
                result = {**plan, "server_changed": False,
                          "changes": ["new root-owned runtime/config", "one new per-project hook"],
                          "install_routes_requirement": "closed; do not enable until acceptance"}
            elif args.mode == "install":
                result = install(args, contents, plan)
            else:
                result = rollback(args, plan)
        print(json.dumps(result, sort_keys=True, indent=2))
        return 0
    except Exception as error:
        print(json.dumps({"refused": True, "reason": str(error)[:250],
                          "routes_must_remain_closed": True}), file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
