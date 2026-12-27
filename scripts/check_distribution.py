"""Check the build floor, isolated sdist/wheel, and installed CLI outside checkout."""

from __future__ import annotations

import argparse
import hashlib
import importlib.metadata
import json
import os
import shutil
import subprocess
import sys
import tarfile
import tempfile
import tomllib
import venv
import zipfile
from email.parser import BytesParser
from pathlib import Path

from packaging.requirements import Requirement
from packaging.utils import canonicalize_name
from packaging.version import Version

ROOT = Path(__file__).resolve().parents[1]
IMPORT_CHECK = """
import importlib, importlib.util, json, pathlib, pkgutil, sys, dpm
origin = pathlib.Path(dpm.__file__).resolve()
assert origin.is_relative_to(pathlib.Path(sys.prefix).resolve()), origin
modules = [m.name for m in pkgutil.walk_packages(dpm.__path__, 'dpm.')]
for name in modules:
    importlib.import_module(name)
for name in ['pytest', 'pytest_cov', 'pytest_mock', 'ruff', 'mypy', 'build', 'wheel', 'setuptools']:
    assert importlib.util.find_spec(name) is None, name
assert importlib.util.find_spec('dpm.validators.validate_quality_rules') is None
import avro
assert avro.__version__ == '1.12.2', avro.__version__
from dpm.avro import loads, compare
old = loads('{"type":"record","name":"RuntimeProbe","fields":[]}', 'old')
new = loads('{"type":"record","name":"RuntimeProbe","fields":[{"name":"n","type":"int","default":42}]}', 'new')
assert compare(old, new)['status'] == 'compatible'
import io
from avro.io import BinaryEncoder, BinaryDecoder, DatumWriter, DatumReader
stream = io.BytesIO()
DatumWriter(old.native).write({}, BinaryEncoder(stream))
stream.seek(0)
assert DatumReader(old.native, new.native).read(BinaryDecoder(stream)) == {'n': 42}
from dpm.lib.inputs import InputError, UnsupportedInput
try:
    loads('{"type":"record","name":"RuntimeProbe","fields":[{"name":"n","type":"int","default":true}]}')
except InputError as error:
    assert error.status == 'cannot_validate'
else:
    raise AssertionError('invalid default accepted')
try:
    loads('{"type":"record","name":"RuntimeProbe","fields":[{"name":"n","type":{"type":"long","logicalType":"unknown"}}]}')
except UnsupportedInput:
    pass
else:
    raise AssertionError('unknown logical type accepted')
print(json.dumps({'python': sys.version, 'origin': str(origin), 'modules': modules,
                  'avro': avro.__version__, 'native_binary_default': 42,
                  'invalid_default_and_unknown_logical_refused': True}))
"""


def run(command: list[str], cwd: Path, env: dict[str, str]) -> str:
    result = subprocess.run(
        command, cwd=cwd, env=env, text=True, stdout=subprocess.PIPE, stderr=subprocess.STDOUT
    )
    print(result.stdout, end="", flush=True)
    result.check_returncode()
    return result.stdout


def environment(path: Path) -> Path:
    venv.EnvBuilder(with_pip=True).create(path)
    return path / ("Scripts/python.exe" if os.name == "nt" else "bin/python")


def wheel_info(directory: Path, license_expression: str) -> dict:
    wheels = list(directory.glob("*.whl"))
    sdists = list(directory.glob("*.tar.gz"))
    if len(wheels) != 1 or len(sdists) != 1:
        raise RuntimeError(f"Expected one sdist and wheel in {directory}")
    with tarfile.open(sdists[0]) as archive:
        sdist_files = {}
        for member in archive.getmembers():
            if member.isfile():
                relative = Path(member.name).relative_to(Path(member.name).parts[0]).as_posix()
                if relative in sdist_files:
                    raise RuntimeError(f"Duplicate file in sdist: {relative}")
                with archive.extractfile(member) as source:
                    sdist_files[relative] = hashlib.sha256(source.read()).hexdigest()
        pkg_info = [
            m
            for m in archive.getmembers()
            if len(Path(m.name).parts) == 2 and m.name.endswith("/PKG-INFO") and m.isfile()
        ]
        if len(pkg_info) != 1:
            raise RuntimeError("Expected one top-level sdist PKG-INFO")
        sdist_metadata = BytesParser().parsebytes(archive.extractfile(pkg_info[0]).read())
        if sdist_metadata["License-Expression"] != license_expression:
            raise RuntimeError("Missing/incorrect sdist license expression")
    wheel = wheels[0]
    with zipfile.ZipFile(wheel) as archive:
        names = archive.namelist()
        metadata = BytesParser().parsebytes(
            archive.read(next(n for n in names if n.endswith(".dist-info/METADATA")))
        )
        if metadata["License-Expression"] != license_expression or "dpm/py.typed" not in names:
            raise RuntimeError("Missing/incorrect license expression or py.typed")
        payload = {
            n: hashlib.sha256(archive.read(n)).hexdigest() for n in names if n.startswith("dpm/")
        }
        generator = archive.read(next(n for n in names if n.endswith(".dist-info/WHEEL"))).decode()
        entry_points = archive.read(
            next(n for n in names if n.endswith(".dist-info/entry_points.txt"))
        ).decode()
    return {
        "wheel": str(wheel),
        "sha256": hashlib.sha256(wheel.read_bytes()).hexdigest(),
        "payload": payload,
        "license_expression": metadata["License-Expression"],
        "sdist_license_expression": sdist_metadata["License-Expression"],
        "sdist_sha256": hashlib.sha256(sdists[0].read_bytes()).hexdigest(),
        "sdist_files": sdist_files,
        "wheel_metadata": generator,
        "package_metadata": {
            "name": metadata["Name"],
            "version": metadata["Version"],
            "requires_python": metadata["Requires-Python"],
            "requires_dist": sorted(metadata.get_all("Requires-Dist", [])),
            "entry_points": entry_points,
        },
    }


def check_installed_cli(cli: Path, source: Path, outside: Path, work: Path, env: dict[str, str]) -> list[str]:
    """Use only installed commands, from a directory unrelated to the checkout."""
    output = outside / "report.json"
    passed: list[str] = []

    def dpm(*arguments: str, code: int = 0) -> dict:
        output.write_text('{"status":"stale"}')
        command = [str(cli), *arguments, *([] if arguments[0] == "init" else ["--output", str(output)])]
        result = subprocess.run(command, cwd=outside, env=env, capture_output=True, text=True)
        if result.returncode != code or "Traceback" in result.stdout + result.stderr:
            raise RuntimeError(f"Expected exit {code} from {command}: {result.stdout}{result.stderr}")
        return json.loads(output.read_text())

    def require(name: str, condition: bool) -> None:
        if not condition:
            raise RuntimeError(f"Installed CLI control failed: {name}: {output.read_text()[:4000]}")
        passed.append(name)

    help_text = run([str(cli), "--help"], outside, env)
    require("help", all(name in help_text for name in ("init", "check", "release-check", "publish", "export", "context", "graph")))
    examples = ["--contracts", "examples", "--models", "examples/canonical"]
    require("examples", dpm("check", *examples)["status"] == "passed")
    require("graph", bool(dpm("graph", *examples, "--format", "json")["products"]))
    exported = outside / "orders.odcs.yaml"
    run([str(cli), "export", "odcs", "examples/orders/orders", "--output", str(exported)], outside, env)
    require("odcs_export", "apiVersion: v3.2.0" in exported.read_text())
    context = run([str(cli), "context", "examples/orders/orders"], outside, env)
    require("context", "skills/daily-revenue/SKILL.md" in context and "Never add `total_amount`" in context)
    manifest = outside / "examples/orders/orders/manifest.yaml"
    original = manifest.read_text()
    manifest.write_text(original.rstrip() + "\nquality_rules: null\n")
    require("removed_field_refused", "quality_rules_removed" in json.dumps(dpm("check", *examples, code=1)))
    manifest.write_text("metadata: [")
    require("malformed_input_refused", dpm("check", *examples, code=1)["status"] == "cannot_validate")
    require("invalid_ref_refused", dpm("check", "--ref", "invalid-ref", code=1)["status"] == "cannot_validate")

    # A real history in a bare remote, with a nonstandard layout and schema filename.
    git = ["git", "-c", "commit.gpgsign=false", "-c", f"core.hooksPath={os.devnull}",
           "-c", "user.name=DPM Test", "-c", "user.email=dpm@example.test"]
    remote, repo = work / "remote.git", work / "client"
    run([*git, "init", "--bare", "--initial-branch=main", str(remote)], work, env)
    run([*git, "clone", str(remote), str(repo)], work, env)
    run([*git, "checkout", "-B", "main"], repo, env)
    at = ["--repo-path", str(repo)]
    dpm("init", *at)
    (repo / "dpm.yaml").write_text("version: '1.0'\ncontracts: deep/definitions\nmodels: models\nconsumers: pins.yml\n")
    (repo / "consumers.yml").rename(repo / "pins.yml")
    shutil.copytree(source / "examples/canonical", repo / "models", dirs_exist_ok=True)

    def commit(message: str) -> str:
        run([*git, "add", "-A"], repo, env)
        run([*git, "commit", "-m", message], repo, env)
        return run([*git, "rev-parse", "HEAD"], repo, env).strip()

    def merge() -> None:
        run([*git, "push", "origin", "HEAD:main"], repo, env)
        run([*git, "fetch", "origin"], repo, env)

    def refuse(message: str) -> dict:
        commit(message)
        report = dpm("release-check", *at, code=1)
        run([*git, "reset", "--hard", "origin/main"], repo, env)
        return report

    commit("layout and models")
    merge()
    dpm("init", "warehouse/stock", "--team", "warehouse", "--email", "stock@example.com", "--agent-skill", *at)
    require("agent_skill", (repo / ".agents/skills/dpm-contracts/SKILL.md").is_file())
    require("packaged_templates", dpm("check", *at)["status"] == "passed")
    shutil.rmtree(repo / "deep")
    v1, v2 = repo / "deep/definitions/orders/v1", repo / "deep/definitions/orders/v2"
    shutil.copytree(source / "demo/contracts/orders/v1", v1)
    (v1 / "schema.avsc").rename(v1 / "contract.json")
    text = (v1 / "manifest.yaml").read_text()
    (v1 / "manifest.yaml").write_text(text.replace("schema.avsc", "contract.json"))
    commit("orders 1.0.0")
    require("missing_history_refused", dpm("release-check", *at, code=1)["status"] == "cannot_validate")
    dpm("publish", *at, "--init", "--push")
    require("first_release", dpm("release-check", *at)["release_allowed"])
    merge()
    require("published", dpm("publish", *at, "--push")["releases"][0]["version"] == "1.0.0")
    pins = (source / "demo/consumers.yml").read_text()
    (repo / "pins.yml").write_text(pins.replace("version: 2.0.0", "version: 1.0.0"))
    commit("consumers read 1.0.0")
    require("consumers_registered", dpm("release-check", *at)["transition_allowed"])
    merge()
    dpm("publish", *at, "--push")
    shutil.copytree(source / "demo/contracts/orders/v2", v2)
    commit("orders 2.0.0")
    require("separate_major", dpm("release-check", *at)["release_allowed"])
    merge()
    dpm("publish", *at, "--push")
    (repo / "pins.yml").write_text(pins)
    commit("customer service moves to 2.0.0")
    migration = dpm("release-check", *at)
    require("consumer_migration", migration["transition_allowed"]
            and migration["consumer_migrations"][0]["id"] == "customer_service")
    merge()
    dpm("publish", *at, "--push")

    def edit(name: str, before: str, after: str, version: str) -> None:
        for path, old, new in [(v2 / name, before, after),
                               (v2 / "manifest.yaml", "manifest_version: 2.0.0", f"manifest_version: {version}")]:
            content = path.read_text()
            if old not in content:
                raise RuntimeError(f"Fixture {path} no longer contains {old}")
            path.write_text(content.replace(old, new))

    edit("sla.yml", '"PT5M"', '"P1D"', "2.0.1")
    require("weaker_sla_refused", refuse("weaker SLA")["contracts"][0]["sla"]["minimum_bump"] == "major")
    edit("semantics.yml", "scale: '1'", "scale: '0.01'", "2.0.1")
    require("unit_change_refused", not refuse("rubles become kopecks")["release_allowed"])
    edit("sla.yml", '"PT5M"', '"PT4M"', "2.1.0")
    head = commit("stronger SLA")
    # Working files must not take part in a decision about commits.
    for name in ("deep", "models"):
        shutil.rmtree(repo / name)
    decision = dpm("release-check", *at)
    require("stronger_sla_without_worktree", decision["release_allowed"]
            and decision["comparison"]["head_commit"] == head
            and decision["contracts"][0]["sla"]["minimum_bump"] == "minor")
    return passed


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, default=ROOT)
    parser.add_argument("--constraints", type=Path, default=ROOT / "ci/build-constraints.txt")
    parser.add_argument("--report", type=Path)
    args = parser.parse_args()
    source, constraints = args.source.resolve(), args.constraints.resolve()
    config = tomllib.loads((source / "pyproject.toml").read_text())
    pins = [
        Requirement(line)
        for line in constraints.read_text().splitlines()
        if line.strip() and not line.startswith("#")
    ]
    versions = {}
    for pin in pins:
        specifiers = list(pin.specifier)
        if (
            len(specifiers) != 1
            or specifiers[0].operator != "=="
            or "*" in specifiers[0].version
            or pin.marker
            or pin.extras
            or pin.url
        ):
            raise ValueError(
                "Build constraints must be simple exact pins without markers/extras/URLs"
            )
        versions[canonicalize_name(pin.name)] = specifiers[0].version
    for name, expected in versions.items():
        if importlib.metadata.version(name) != expected:
            raise RuntimeError(
                f"Install ci/build-constraints.txt in a dedicated venv first: {name}"
            )
    requirements = [Requirement(r) for r in config["build-system"]["requires"]]
    floors = {}
    for requirement in requirements:
        if requirement.marker or requirement.extras or requirement.url:
            raise ValueError("This build-floor check expects unmarked package requirements")
        lower = [Version(s.version) for s in requirement.specifier if s.operator == ">="]
        name = canonicalize_name(requirement.name)
        floors[name] = str(max(lower)) if lower else versions[name]
    env = os.environ.copy()
    for name in ["PYTHONPATH", "PYTHONHOME", "PIP_CONSTRAINT", "PIP_BUILD_CONSTRAINT"]:
        env.pop(name, None)
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    env["PIP_DISABLE_PIP_VERSION_CHECK"] = "1"
    with tempfile.TemporaryDirectory(prefix="dpm-distribution-") as temporary:
        # tempfile may return macOS's /var alias. Canonicalise this trusted,
        # newly-created root before passing paths to the symlink-rejecting CLI.
        work = Path(temporary).resolve()
        env["PIP_CACHE_DIR"] = str(work / "pip-cache")
        for mode in ["floor", "isolated"]:
            target = work / mode
            target.mkdir()
            for name in ["pyproject.toml", "README.md", "LICENSE", "NOTICE", "src", "tests"]:
                item = source / name
                if item.is_dir():
                    shutil.copytree(
                        item,
                        target / name,
                        ignore=shutil.ignore_patterns("__pycache__", "*.pyc", "*.egg-info"),
                    )
                elif item.is_file():
                    shutil.copy2(item, target / name)
        floor_constraints = work / "floor-constraints.txt"
        floor_constraints.write_text(
            "".join(f"{n}=={floors.get(n, v)}\n" for n, v in versions.items())
        )
        floor_python = environment(work / "floor-env")
        run([str(floor_python), "-m", "pip", "install", "-r", str(floor_constraints)], work, env)
        run(
            [
                str(floor_python),
                "-m",
                "build",
                "--no-isolation",
                "--outdir",
                str(work / "floor-dist"),
                str(work / "floor"),
            ],
            work,
            env,
        )
        # build's explicit constraints apply to BOTH isolated backend environments,
        # including the wheel built from the sdist, not just the outer venv.
        run(
            [
                sys.executable,
                "-m",
                "build",
                "--dependency-constraints-txt",
                str(constraints),
                "--outdir",
                str(work / "isolated-dist"),
                str(work / "isolated"),
            ],
            work,
            env,
        )
        floor = wheel_info(work / "floor-dist", config["project"]["license"])
        isolated = wheel_info(work / "isolated-dist", config["project"]["license"])
        if floor["sdist_files"] != isolated["sdist_files"]:
            raise RuntimeError("Build-floor and isolated sdists have different file contents")
        if floor["payload"] != isolated["payload"]:
            raise RuntimeError("Build-floor and isolated wheels have different DPM payloads")
        if floor["package_metadata"] != isolated["package_metadata"]:
            raise RuntimeError("Build-floor and isolated wheels have different package metadata")
        expected_sources = {
            p.relative_to(source / "src").as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()
            for p in (source / "src/dpm").rglob("*")
            if p.is_file() and "__pycache__" not in p.parts and p.name != "CODEOWNERS"
        }
        if not expected_sources or any(
            isolated["payload"].get(n) != digest for n, digest in expected_sources.items()
        ):
            raise RuntimeError("Wheel is missing or has changed DPM source modules")
        if f"setuptools ({versions['setuptools']})" not in isolated["wheel_metadata"]:
            raise RuntimeError("Isolated backend differs from build constraints")
        runtime = environment(work / "runtime")
        run([str(runtime), "-m", "pip", "install", "-c", str(constraints), "pip"], work, env)
        run(
            [str(runtime), "-m", "pip", "uninstall", "-y", "setuptools", "wheel", "build"],
            work,
            env,
        )
        run([str(runtime), "-m", "pip", "install", str(isolated["wheel"])], work, env)
        run([str(runtime), "-m", "pip", "check"], work, env)
        outside = work / "outside-checkout"
        outside.mkdir()
        shutil.copytree(source / "examples", outside / "examples")
        imported = json.loads(run([str(runtime), "-I", "-c", IMPORT_CHECK], outside, env))
        cli = runtime.parent / ("dpm.exe" if os.name == "nt" else "dpm")
        controls = check_installed_cli(cli, source, outside, work, env)
        report = {
            "python": sys.version,
            "build_tools": versions,
            "build_floor": floors,
            "floor": floor,
            "isolated": isolated,
            "runtime": imported,
            "installed_cli_controls": controls,
        }
        if args.report:
            args.report.write_text(json.dumps(report, indent=2) + "\n")
        print("Build floor, isolated sdist/wheel and installed CLI: passed", flush=True)


if __name__ == "__main__":
    main()
