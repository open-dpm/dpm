"""Candidate bounded server adapter. Business decisions remain in DPM's ReleaseDecision."""
from __future__ import annotations

import hashlib
import json
import os
import re
import resource
import selectors
import signal
import stat
import subprocess
import sys
import tempfile
import time
from pathlib import Path

MAX_INPUT = 16384
MAX_REFS = 64
MAX_OUTPUT = 65536
WALL_SECONDS = 30
ZERO = "0" * 40


class Refusal(Exception):
    pass


def digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def parse_updates(raw: bytes) -> list[tuple[str, str, str]]:
    if not raw or len(raw) > MAX_INPUT or not raw.endswith(b"\n"):
        raise Refusal("invalid_input")
    lines = raw.splitlines(keepends=True)
    if len(lines) > MAX_REFS:
        raise Refusal("too_many_refs")
    result = []
    seen = set()
    for line in lines:
        match = re.fullmatch(rb"([0-9a-f]{40}) ([0-9a-f]{40}) (refs/[!-~]+)\n", line)
        if not match:
            raise Refusal("invalid_update")
        old, new, ref = (part.decode("ascii") for part in match.groups())
        parts = ref.split("/")
        if (any(not p or p.startswith(".") or p.endswith(".lock") for p in parts)
                or ref.endswith(("/", ".")) or ".." in ref or "@{" in ref
                or any(ch in ref for ch in "~^:?*[\\") or ref in seen):
            raise Refusal("invalid_or_duplicate_ref")
        seen.add(ref)
        result.append((old, new, ref))
    return result


def read_input(stream, seconds: float = WALL_SECONDS) -> bytes:
    """A sender which never closes stdin must also reach the wall deadline."""
    deadline = time.monotonic() + seconds
    raw = bytearray()
    with selectors.DefaultSelector() as events:
        events.register(stream, selectors.EVENT_READ)
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0 or not events.select(remaining):
                raise Refusal("input_timeout")
            block = os.read(stream.fileno(), min(4096, MAX_INPUT + 1 - len(raw)))
            if not block:
                return bytes(raw)
            raw.extend(block)
            if len(raw) > MAX_INPUT:
                raise Refusal("input_too_large")


def trusted(path: Path, owner: int = 0) -> None:
    """Every traversed component must be root owned and not group/world writable."""
    path = path.absolute()
    for entry in [*reversed(path.parents), path]:
        info = entry.lstat()
        if stat.S_ISLNK(info.st_mode) or info.st_uid != owner or info.st_mode & 0o022:
            raise Refusal("untrusted_installation")


def verify_installation(config_path: Path) -> dict:
    trusted(config_path)
    config = json.loads(config_path.read_text())
    runtime = Path(config["runtime"])
    trusted(runtime)
    manifest_path = runtime / "installed-manifest.json"
    trusted(manifest_path)
    if digest(manifest_path) != config["installed_manifest_sha256"]:
        raise Refusal("runtime_manifest_mismatch")
    manifest = json.loads(manifest_path.read_text())
    for name, expected in manifest.items():
        rel = Path(name)
        if rel.is_absolute() or ".." in rel.parts:
            raise Refusal("runtime_manifest_path")
        item = runtime / rel
        trusted(item)
        if digest(item) != expected:
            raise Refusal("runtime_file_mismatch")
    for name in ["python_binary", "git_binary"]:
        target = Path(config[name])
        # OS executable symlinks are resolved and the actual file is checked.
        trusted(target.resolve())
        if digest(target) != config[name + "_sha256"]:
            raise Refusal("system_binary_changed")
    if sys.platform != "linux" or sys.version_info[:3] != (3, 12, 3):
        raise Refusal("unexpected_python_platform")
    if os.getuid() != config["git_uid"] or os.getgid() != config["git_gid"]:
        raise Refusal("unexpected_service_user")
    return config


def clean_environment(config: dict, incoming: dict) -> dict:
    return {"PATH": str(Path(config["runtime"]) / "bin"), "LC_ALL": "C",
            "HOME": "/nonexistent", "TMPDIR": config["temp_root"],
            "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_SYSTEM": "/dev/null",
            "GIT_CONFIG_GLOBAL": "/dev/null", "GIT_NO_REPLACE_OBJECTS": "1",
            "GIT_CONFIG_COUNT": "1", "GIT_CONFIG_KEY_0": "core.hooksPath",
            "GIT_CONFIG_VALUE_0": "/dev/null",
            **{name: incoming[name] for name in ["GIT_OBJECT_DIRECTORY",
                                               "GIT_ALTERNATE_OBJECT_DIRECTORIES",
                                               "GL_ID", "GL_PROTOCOL"]
               if incoming.get(name)}}


def validate_context(config: dict, incoming: dict) -> None:
    if (incoming.get("GL_REPOSITORY") != f'project-{config["project_id"]}'
            or incoming.get("GL_PROJECT_PATH") != config["project_path"]):
        raise Refusal("project_binding_mismatch")
    if Path.cwd().resolve() != Path(config["repository"]).resolve():
        raise Refusal("repository_binding_mismatch")
    quarantine = incoming.get("GIT_OBJECT_DIRECTORY", "")
    if not quarantine or len(quarantine) > 4096:
        raise Refusal("quarantine_required")
    path = Path(quarantine)
    if not path.is_absolute() or not path.is_dir():
        raise Refusal("invalid_quarantine")
    permanent = (Path(config["repository"]) / "objects").resolve()
    resolved = path.resolve()
    layout = config.get("quarantine_layout", "native")
    native = (layout == "native" and not path.is_symlink()
              and resolved.is_relative_to(permanent) and resolved != permanent
              and resolved.name.startswith("tmp_objdir-incoming-"))
    gitaly = (layout == "gitaly18" and not path.is_symlink()
              and resolved.parent == (Path(config["storage_root"]) / "+gitaly/tmp").resolve()
              and re.fullmatch(r"quarantine-[0-9a-f]{16}-[0-9]{1,20}", resolved.name) is not None)
    if layout not in {"native", "gitaly18"} or not (native or gitaly):
        raise Refusal("quarantine_not_target_incoming")
    alternate = incoming.get("GIT_ALTERNATE_OBJECT_DIRECTORIES", "")
    # Only the observed native singleton layout is permitted. Gitaly staging or
    # C-quoted/multiple paths require actual evidence and an explicit reviewed rule.
    alternate_path = Path(alternate)
    if (not alternate or len(alternate) > 4096 or not alternate_path.is_absolute()
            or not alternate_path.is_dir() or alternate_path.resolve() != permanent):
        raise Refusal("unexpected_alternate_objects")


def limits() -> None:
    resource.setrlimit(resource.RLIMIT_CPU, (20, 20))
    resource.setrlimit(resource.RLIMIT_AS, (512 * 1024**2, 512 * 1024**2))
    resource.setrlimit(resource.RLIMIT_FSIZE, (32 * 1024**2, 32 * 1024**2))
    resource.setrlimit(resource.RLIMIT_NOFILE, (64, 64))
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))


def bounded_process(command: list[str], *, raw: bytes, env: dict, cwd: Path,
                    seconds: float, apply_limits=limits) -> tuple[int, bytes, bytes]:
    """Bound both pipe output and elapsed time; terminate descendants on every exit."""
    process = subprocess.Popen(command, cwd=cwd, env=env, stdin=subprocess.PIPE,
                               stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                               start_new_session=True, preexec_fn=apply_limits)
    deadline = time.monotonic() + seconds
    output = {"stdout": bytearray(), "stderr": bytearray()}
    try:
        with selectors.DefaultSelector() as events:
            events.register(process.stdin, selectors.EVENT_WRITE, "stdin")
            events.register(process.stdout, selectors.EVENT_READ, "stdout")
            events.register(process.stderr, selectors.EVENT_READ, "stderr")
            offset = 0
            while events.get_map():
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise Refusal("worker_timeout")
                for key, _ in events.select(remaining):
                    if key.data == "stdin":
                        if offset < len(raw):
                            try:
                                offset += os.write(key.fd, raw[offset:offset + 4096])
                            except BrokenPipeError:
                                offset = len(raw)
                        if offset == len(raw):
                            events.unregister(key.fileobj)
                            key.fileobj.close()
                    else:
                        data = os.read(key.fd, 4096)
                        if not data:
                            events.unregister(key.fileobj)
                            key.fileobj.close()
                        else:
                            output[key.data].extend(data)
                            if sum(len(v) for v in output.values()) > MAX_OUTPUT:
                                raise Refusal("worker_output_limit")
            code = process.wait(timeout=max(0.001, deadline - time.monotonic()))
            return code, bytes(output["stdout"]), bytes(output["stderr"])
    finally:
        # Also removes a descendant holding pipes open after its parent exits.
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        except PermissionError:
            # macOS reports EPERM for the group of an exiting process. The gate
            # itself runs on Linux, where this would be a real refusal.
            if sys.platform == "linux":
                raise
            process.kill()
        process.wait()
        for stream in [process.stdin, process.stdout, process.stderr]:
            if stream and not stream.closed:
                stream.close()


def supervise(config_path: Path, config: dict, raw: bytes, incoming: dict,
              *, seconds: float = WALL_SECONDS, apply_limits=limits) -> int:
    updates = parse_updates(raw)
    mode = transaction_kind(config, updates, incoming)
    if mode == "ordinary":
        return 0
    validate_context(config, incoming)
    env = clean_environment(config, incoming)
    with tempfile.TemporaryDirectory(prefix="check-", dir=config["temp_root"]) as directory:
        command = [config["python_binary"], "-I", "-S", "-B", str(Path(__file__).absolute()),
                   "--worker", str(config_path), directory]
        code, output, _ = bounded_process(command, raw=raw, env=env, cwd=Path.cwd(),
                                          seconds=seconds, apply_limits=apply_limits)
        if output:
            sys.stdout.buffer.write(output)
            sys.stdout.buffer.flush()
        if code != 0:
            raise Refusal("release_check_failed")
    return 0


def transaction_kind(config: dict, updates: list[tuple[str, str, str]], incoming: dict) -> str:
    policy = config["publication_policy"]
    main = [u for u in updates if u[2] == policy["target_ref"]]
    reserved = [u for u in updates if u[2] == policy["checkpoint_ref"]
                or u[2] == "refs/tags/dpm" or u[2].startswith("refs/tags/dpm/")]
    service = incoming.get("GL_ID") == f'user-{config["publisher_user_id"]}'
    if main:
        if len(updates) != 1 or reserved or service:
            raise Refusal("main_must_be_separate_author_transaction")
        old, new, _ = main[0]
        if ZERO in (old, new) or old == new:
            raise Refusal("main_bootstrap_delete_or_noop")
        return "main"
    if reserved:
        if not service or incoming.get("GL_PROTOCOL") not in {"http", "ssh"}:
            raise Refusal("publication_actor_required")
        if len(reserved) != len(updates):
            raise Refusal("publication_mixed_refs")
        checkpoint = [u for u in updates if u[2] == policy["checkpoint_ref"]]
        if len(checkpoint) != 1 or ZERO in checkpoint[0][:2] or checkpoint[0][0] == checkpoint[0][1]:
            raise Refusal("publication_checkpoint_advance_required")
        return "publication"
    if service:
        raise Refusal("publisher_may_only_publish")
    return "ordinary"


def worker(config_path: Path, directory: Path) -> int:
    config = json.loads(config_path.read_text())
    raw = sys.stdin.buffer.read(MAX_INPUT + 1)
    updates = parse_updates(raw)
    mode = transaction_kind(config, updates, dict(os.environ))
    # The installer chooses this root-owned location. -I -S excludes author/site paths.
    sys.path.insert(0, config["site_packages"])
    from dpm.lib.inputs import InputError
    from dpm.publication_journal import PublicationPolicy
    from dpm.publication_plan import check_main_update, check_publication_updates
    policy = PublicationPolicy(**config["publication_policy"])
    try:
        if mode == "main":
            old, new, _ = updates[0]
            plan = check_main_update(config["repository"], policy, old, new)
        elif mode == "publication":
            plan = check_publication_updates(config["repository"], policy, updates)
        else:
            raise Refusal("unexpected_worker_transaction")
    except InputError as error:
        print("GL-HOOK-ERR: DPM refuses: " + error.stage, flush=True)
        return 1
    receipt = {"status": "passed", "mode": mode, "source_commit": plan.source_commit,
               "project_id": config["project_id"], "bundle": config["bundle_sha256"],
               "installed_manifest": config.get("installed_manifest_sha256"),
               "config_sha256": digest(config_path),
               "quarantine_present": bool(os.environ.get("GIT_OBJECT_DIRECTORY")),
               "checkout_absent": not any(directory.iterdir()),
               "runtime_module": __import__("dpm").__file__,
               "publication_refs": len(plan.objects)}
    print(json.dumps(receipt, sort_keys=True), flush=True)
    return 0


def main() -> int:
    try:
        if len(sys.argv) == 4 and sys.argv[1] == "--worker":
            return worker(Path(sys.argv[2]), Path(sys.argv[3]))
        def interrupted(signum, frame):
            raise Refusal("interrupted")
        signal.signal(signal.SIGTERM, interrupted)
        signal.signal(signal.SIGINT, interrupted)
        if len(sys.argv) != 2:
            raise Refusal("invalid_invocation")
        path = Path(sys.argv[1])
        deadline = time.monotonic() + WALL_SECONDS
        config = verify_installation(path)
        raw = read_input(sys.stdin.buffer, max(0, deadline - time.monotonic()))
        return supervise(path, config, raw, dict(os.environ),
                         seconds=max(0, deadline - time.monotonic()))
    except Refusal as error:
        print("GL-HOOK-ERR: DPM refuses: " + str(error), flush=True)
        return 1
    except Exception:
        print("GL-HOOK-ERR: DPM refuses: internal_check_error", flush=True)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
