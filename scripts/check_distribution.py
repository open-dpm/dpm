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
            if p.is_file() and (p.suffix == ".py" or p.name == "py.typed")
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
        manifest = outside / "examples/orders/orders/manifest.yaml"
        commands = [
            ["--help"],
            ["validate", str(manifest)],
            ["governance", str(manifest)],
            [
                "validate-conformance",
                str(manifest),
                "--registry-path",
                str(outside / "examples/canonical"),
            ],
            ["graph", "--base-path", str(outside / "examples"), "--registry-path", str(outside / "examples/canonical"), "--format", "json"],
        ]
        for command in commands:
            output = run([str(cli), *command], outside, env)
            if command[0] == "--help" and "validate-rules" in output:
                raise RuntimeError("Removed command is still advertised")
        manifest.write_text(manifest.read_text().rstrip() + "\nquality_rules: null\n")
        rejected_commands = [
            (["validate-rules"], 2),
            (["validate", str(manifest)], 1),
            (["governance", str(manifest)], 1),
        ]
        for command, expected_code in rejected_commands:
            result = subprocess.run(
                [str(cli), *command], cwd=outside, env=env, capture_output=True, text=True
            )
            diagnostic = result.stdout + result.stderr
            if result.returncode != expected_code or "Traceback" in diagnostic:
                raise RuntimeError(f"Expected rejection of {command}: {diagnostic}")
            if command[0] != "validate-rules" and "quality_rules_removed" not in diagnostic:
                raise RuntimeError(f"Missing migration diagnostic: {diagnostic}")
        # Check installed input failures outside the checkout as well as success.
        bad_manifest = outside / "broken.yaml"
        bad_manifest.write_text("metadata: [", encoding="utf-8")
        upstream = outside / "failed-check.json"
        upstream.write_text('{"status":"cannot_validate","changes":[]}', encoding="utf-8")
        failed_output = outside / "failure.json"
        input_commands = [
            [str(cli), "validate", str(bad_manifest), "--json-output", str(failed_output)],
            [str(cli), "validate-conformance", str(bad_manifest), "--registry-path", str(outside / "examples/canonical"), "--output", str(failed_output)],
            [str(cli), "breaking-changes", "--base-ref", "invalid-ref", "--output", str(failed_output)],
        ]
        input_commands.extend([
            str(runtime), "-I", "-m", f"dpm.validators.{module}",
            "--breaking-changes-file", str(upstream),
        ] for module in ["suggest_version", "analyze_impact", "check_version_bump"])
        for command in input_commands:
            failed_output.write_text('{"status":"passed"}', encoding="utf-8")
            result = subprocess.run(command, cwd=outside, env=env, capture_output=True, text=True)
            diagnostic = result.stdout + result.stderr
            if result.returncode != 1 or "cannot_validate" not in diagnostic or "Traceback" in diagnostic:
                raise RuntimeError(f"Expected input refusal for {command}: {diagnostic}")
            if "--breaking-changes-file" in command and not all(
                value in diagnostic for value in ("[upstream]", str(upstream), "report status")
            ):
                raise RuntimeError(f"Expected upstream refusal, not a later Git failure: {diagnostic}")
            if str(failed_output) in command and json.loads(failed_output.read_text())["status"] != "cannot_validate":
                raise RuntimeError("Input failure left a stale successful report")
        git_fixture = work / "git-fixture"
        catalogue = "definitions/arbitrary/depth"
        original_product = git_fixture / catalogue / "orders"
        shutil.copytree(source / "examples/orders/orders", original_product)
        shutil.copytree(source / "examples/canonical", git_fixture / "models")
        original_manifest = original_product / "manifest.yaml"
        (original_product / "schema.avsc").rename(original_product / "contract.json")
        original_manifest.write_text(original_manifest.read_text().replace("./schema.avsc", "contract.json"))
        git_command = [
            "git", "-c", "commit.gpgsign=false", "-c", f"core.hooksPath={os.devnull}",
            "-c", "user.name=DPM Test", "-c", "user.email=dpm@example.test",
        ]
        run([*git_command, "init", "--initial-branch=main"], git_fixture, env)
        run([*git_command, "add", "definitions", "models"], git_fixture, env)
        run([*git_command, "commit", "-m", "baseline contract"], git_fixture, env)
        base = run([*git_command, "rev-parse", "HEAD"], git_fixture, env).strip()
        def publish_fixture(repository: Path, manifest: str, commit: str) -> None:
            # Test setup only: an installed reader prepares a descriptor for an
            # explicitly chosen, previously accepted fixture commit.
            code = (
                "import json,sys; from pathlib import Path; "
                "from dpm.comparison import Contract; from dpm.sources import GitSource; "
                "from dpm.release_history import release_descriptor; "
                "print(json.dumps(release_descriptor(Contract.load(GitSource(sys.argv[1],sys.argv[3]),"
                "Path(sys.argv[2])),canonical_root='models')))"
            )
            descriptor = json.loads(run([str(runtime), "-I", "-c", code,
                                         str(repository), manifest, commit], outside, env))
            identity = descriptor["release"]
            name = f"dpm/releases/{identity['kind']}/{identity['product']}/{identity['version']}"
            run([*git_command, "-c", "tag.gpgsign=false", "tag", "-a", name,
                 "-m", json.dumps(descriptor), commit], repository, env)

        publish_fixture(git_fixture, f"{catalogue}/orders/manifest.yaml", base)
        git_output = git_fixture / "changes.json"
        roots = ["--base-path", "definitions", "--registry-path", "models"]
        compare = [str(cli), "breaking-changes", "--base-ref", base, *roots, "--output", str(git_output)]
        run([*compare, "--head-ref", base], git_fixture, env)
        unchanged = json.loads(git_output.read_text())
        if unchanged["status"] != "passed" or unchanged["changes"] != []:
            raise RuntimeError("Installed CLI rejected a valid unchanged contract")
        new_product = git_fixture / catalogue / "new_orders"
        shutil.copytree(original_product, new_product)
        new_manifest = new_product / "manifest.yaml"
        new_manifest.write_text(new_manifest.read_text().replace('  name: "orders"\n', '  name: "new_orders"\n', 1))
        run([*git_command, "add", "definitions"], git_fixture, env)
        run([*git_command, "commit", "-m", "new contract"], git_fixture, env)
        git_output.unlink()
        new_diagnostic = run(compare, git_fixture, env)
        new_result = json.loads(git_output.read_text())
        if ("New manifest" not in new_diagnostic or new_result["status"] != "passed"
                or not any(c["status"] == "added" for c in new_result["contracts"])
                or not all(c["change_type"] == "non_breaking" for c in new_result["changes"])):
            raise RuntimeError("Installed CLI rejected a valid new contract")
        paired_base = run([*git_command, "rev-parse", "HEAD"], git_fixture, env).strip()
        original_manifest.write_text(original_manifest.read_text().replace('manifest_version: "1.0.0"', 'manifest_version: "1.0.1"').replace('team: "orders-platform"', 'team: "snapshot-owner"'))
        run([*git_command, "add", "definitions"], git_fixture, env)
        run([*git_command, "commit", "-m", "paired metadata change"], git_fixture, env)
        paired_head = run([*git_command, "rev-parse", "HEAD"], git_fixture, env).strip()
        # All later reads must come from the pinned commits, from an unrelated cwd.
        shutil.rmtree(git_fixture / "definitions")
        shutil.rmtree(git_fixture / "models")
        run([str(cli), "breaking-changes", "--repo-path", str(git_fixture), *roots,
             "--base-ref", paired_base, "--head-ref", paired_head, "--output", str(git_output)], outside, env)
        bound = json.loads(git_output.read_text())
        if bound["comparison"]["head_commit"] != paired_head or bound["contracts"][0]["branch_id"]["product"] != "orders/orders":
            raise RuntimeError("Installed report lost snapshot binding or qualified identity")
        snapshot_commands = [
            ["validate", "--all", "--json-output"],
            ["governance", "--all", "--output"],
            ["validate-conformance", "--all", "--output"],
            ["graph", "--format", "json", "--output"],
            ["conformance-impact", "--entity", "order", "--version", "1", "--output"],
        ]
        installed_output = outside / "snapshot.json"
        for command in snapshot_commands:
            run([str(cli), *command, str(installed_output), "--repo-path", str(git_fixture),
                 "--ref", paired_head, *roots], outside, env)
            if json.loads(installed_output.read_text())["snapshot"]["commit"] != paired_head:
                raise RuntimeError(f"Installed {command[0]} did not bind the selected commit")
        for module in ["suggest_version", "analyze_impact", "check_version_bump"]:
            command = [str(runtime), "-I", "-m", f"dpm.validators.{module}", "--repo-path", str(git_fixture),
                       "--breaking-changes-file", str(git_output), "--published-repo", str(git_fixture)]
            if module != "check_version_bump":
                command += ["--output", str(installed_output)]
            if module == "analyze_impact":
                result = subprocess.run(command, cwd=outside, env=env, capture_output=True, text=True)
                data = json.loads(installed_output.read_text())
                if result.returncode != 1 or data["status"] != "cannot_validate" or data["assessments"][0]["risk_level"] != "unknown":
                    raise RuntimeError("Missing registrations were reported as safe")
                diagnostic = result.stdout
            else:
                diagnostic = run(command, outside, env)
            if module != "check_version_bump":
                if json.loads(installed_output.read_text())["comparison"] != bound["comparison"]:
                    raise RuntimeError("Installed report consumer changed the bound selection")
            elif "orders/orders@1" not in diagnostic:
                raise RuntimeError("Installed version check lost qualified branch identity")
        # New release-policy surface in the installed wheel, with actual history.
        release_fixture = work / "release-fixture"
        shutil.copytree(source / "demo/contracts/orders/v1", release_fixture / "demo/contracts/orders/v1")
        shutil.copyfile(source / "demo/consumers.yml", release_fixture / "demo/consumers.yml")
        shutil.copytree(source / "examples/canonical", release_fixture / "models")
        pins = release_fixture / "demo/consumers.yml"
        pins.write_text(pins.read_text().replace("version: 2.0.0", "version: 1.0.0"))
        run([*git_command, "init", "--initial-branch=main"], release_fixture, env)
        run([*git_command, "add", "."], release_fixture, env)
        run([*git_command, "commit", "-m", "supported v1"], release_fixture, env)
        release_base = run([*git_command, "rev-parse", "HEAD"], release_fixture, env).strip()
        publish_fixture(release_fixture, "demo/contracts/orders/v1/manifest.yaml", release_base)
        shutil.copytree(source / "demo/contracts/orders/v2", release_fixture / "demo/contracts/orders/v2")
        run([*git_command, "add", "."], release_fixture, env)
        run([*git_command, "commit", "-m", "propose v2 before consumer migration"], release_fixture, env)
        release_head = run([*git_command, "rev-parse", "HEAD"], release_fixture, env).strip()
        options = ["--repo-path", str(release_fixture), "--base-ref", release_base,
                   "--head-ref", release_head, "--base-path", "demo/contracts", "--registry-path", "models",
                   "--published-repo", str(release_fixture), "--consumer-registry", "demo/consumers.yml",
                   "--output", str(installed_output)]
        for name in ["check-version", "analyze-impact", "check-release"]:
            run([str(cli), name, *options], outside, env)
            data = json.loads(installed_output.read_text())
            if data["status"] != "passed" or data["comparison"]["head_commit"] != release_head:
                raise RuntimeError(f"Installed {name} lost the release decision")
        if not data["release_allowed"] or data["consumer_migrations"]:
            raise RuntimeError("Separate major candidate was not isolated from publication")
        publish_fixture(release_fixture, "demo/contracts/orders/v2/manifest.yaml", release_head)
        shutil.copyfile(source / "demo/consumers.yml", pins)
        run([*git_command, "add", "."], release_fixture, env)
        run([*git_command, "commit", "-m", "consumer migrates to published v2"], release_fixture, env)
        transition_head = run([*git_command, "rev-parse", "HEAD"], release_fixture, env).strip()
        transition_options = options.copy()
        transition_options[transition_options.index(release_base)] = release_head
        transition_options[transition_options.index("--head-ref") + 1] = transition_head
        run([str(cli), "check-release", *transition_options], outside, env)
        transition = json.loads(installed_output.read_text())
        if not transition["transition_allowed"] or transition["release_allowed"] or transition["consumer_migrations"][0]["id"] != "customer_service":
            raise RuntimeError("Exact published consumer transition failed")
        # SLA must affect the installed decision even when the schema is intact.
        sla_path = release_fixture / "demo/contracts/orders/v2/sla.yml"
        manifest_path = release_fixture / "demo/contracts/orders/v2/manifest.yaml"
        saved_sla, saved_manifest = sla_path.read_text(), manifest_path.read_text()
        sla_path.write_text(saved_sla.replace('"PT5M"', '"P1D"'))
        manifest_path.write_text(saved_manifest.replace("manifest_version: 2.0.0", "manifest_version: 2.0.1"))
        run([*git_command, "add", "."], release_fixture, env)
        run([*git_command, "commit", "-m", "weaker SLA proposed as PATCH"], release_fixture, env)
        sla_head = run([*git_command, "rev-parse", "HEAD"], release_fixture, env).strip()
        sla_options = options.copy()
        sla_options[sla_options.index("--base-ref") + 1] = transition_head
        sla_options[sla_options.index("--head-ref") + 1] = sla_head
        for name in ["check-version", "suggest-version", "analyze-impact", "check-release"]:
            installed_output.write_text('{"status":"passed"}')
            result = subprocess.run([str(cli), name, *sla_options], cwd=outside, env=env, capture_output=True, text=True)
            data = json.loads(installed_output.read_text())
            if result.returncode != 1 or data["release_allowed"] or data["contracts"][0]["sla"]["minimum_bump"] != "major":
                raise RuntimeError(f"Installed {name} missed the weaker SLA")
        sla_path.write_text(saved_sla.replace('"PT5M"', '"PT4M"'))
        manifest_path.write_text(saved_manifest.replace("manifest_version: 2.0.0", "manifest_version: 2.1.0"))
        run([*git_command, "add", "."], release_fixture, env)
        run([*git_command, "commit", "-m", "stronger SLA confirmed as MINOR"], release_fixture, env)
        sla_options[sla_options.index("--head-ref") + 1] = run([*git_command, "rev-parse", "HEAD"], release_fixture, env).strip()
        run([str(cli), "check-release", *sla_options], outside, env)
        data = json.loads(installed_output.read_text())
        if not data["release_allowed"] or data["contracts"][0]["sla"]["minimum_bump"] != "minor":
            raise RuntimeError("Installed check-release refused the stronger SLA MINOR")
        sla_path.write_text(saved_sla)
        manifest_path.write_text(saved_manifest)
        # Keep the schema and version, change meaning; all Git consumers must refuse.
        meaning = release_fixture / "demo/contracts/orders/v2/semantics.yml"
        meaning.write_text(meaning.read_text().replace("scale: '1'", "scale: '0.01'"))
        run([*git_command, "add", "."], release_fixture, env)
        run([*git_command, "commit", "-m", "bad units at same numeric type"], release_fixture, env)
        negative_head = run([*git_command, "rev-parse", "HEAD"], release_fixture, env).strip()
        options[options.index(release_head)] = negative_head
        options[options.index(release_base)] = release_head
        for name in ["check-version", "analyze-impact", "check-release"]:
            installed_output.write_text('{"status":"passed"}')
            result = subprocess.run([str(cli), name, *options], cwd=outside, env=env, capture_output=True, text=True)
            data = json.loads(installed_output.read_text())
            if result.returncode != 1 or data["status"] == "passed" or data["release_allowed"]:
                raise RuntimeError(f"Installed {name} allowed an unsafe semantic change")
        # Positive frozen commits still work without any worktree contract files.
        options[options.index(release_head)] = release_base
        options[options.index(negative_head)] = release_head
        shutil.rmtree(release_fixture / "demo")
        shutil.rmtree(release_fixture / "models")
        run([str(cli), "check-release", *options], outside, env)
        if json.loads(installed_output.read_text())["status"] != "passed":
            raise RuntimeError("Installed release check read the missing worktree")
        report = {
            "python": sys.version,
            "build_tools": versions,
            "build_floor": floors,
            "floor": floor,
            "isolated": isolated,
            "runtime": imported,
            "cli_smokes": [c[0] for c in commands],
            "removed_command_and_legacy_manifest_rejected": True,
            "input_failures_rejected": len(input_commands),
            "git_positive_controls": ["unchanged", "new"],
            "release_policy_controls": {"separate_major": True, "exact_consumer_migration": True,
                "sla_weakening_refused": True, "sla_strengthening_minor": True,
                "unit_change_refused_by_all_three_commands": True, "missing_registry_risk_unknown": True,
                "positive_after_worktree_deleted": True},
            "snapshot_controls": {"producer": 1, "single_commit_commands": 5, "bound_consumers": 3,
                                  "worktree_deleted": True, "outside_checkout": True,
                                  "arbitrary_layout_and_schema_filename": True},
        }
        if args.report:
            args.report.write_text(json.dumps(report, indent=2) + "\n")
        print("Build floor, isolated sdist/wheel and installed CLI: passed", flush=True)


if __name__ == "__main__":
    main()
