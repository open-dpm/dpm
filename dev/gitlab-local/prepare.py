"""Assemble the native ARM64 offline build context from trusted local sources."""
from __future__ import annotations

import argparse
import email
import hashlib
import io
import json
import os
import shutil
import subprocess
import tarfile
import tempfile
import tomllib
import zipfile
from pathlib import Path

ROOT = Path(__file__).absolute().parents[2]
HERE = Path(__file__).absolute().parent


def sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--build-python", type=Path,
                        default=ROOT / ".dpm-stand/build-env/bin/python")
    parser.add_argument("--output", type=Path, required=True,
                        help="new versioned staging directory; never reuse the accepted legacy kit")
    parser.add_argument("--reuse-wheelhouse", type=Path)
    args = parser.parse_args()
    output = args.output.absolute()
    if output.exists() or output.is_symlink():
        raise SystemExit("Output already exists; accepted/stale build inputs must never be overwritten")
    output.mkdir(parents=True, exist_ok=False)
    python = args.build_python
    if not python.exists():
        subprocess.run([os.sys.executable, "-m", "venv", str(python.parent.parent)], check=True)
        subprocess.run([str(python), "-m", "pip", "install", "-r",
                        str(ROOT / "ci/build-constraints.txt")], check=True)
    wheels = output / "wheelhouse"
    wheels.mkdir(exist_ok=True)
    if args.reuse_wheelhouse is not None:
        for wheel in args.reuse_wheelhouse.glob("*.whl"):
            if not wheel.name.startswith("dpm-"):
                target = wheels / wheel.name
                if target.exists() and sha(target) != sha(wheel):
                    raise SystemExit("Conflicting reused dependency wheel")
                shutil.copyfile(wheel, target)
    if len(list(wheels.glob("*.whl"))) < 8:
        subprocess.run([str(python), "-m", "pip", "download", "--only-binary=:all:",
                        "--platform", "manylinux2014_aarch64", "--platform", "manylinux_2_17_aarch64",
                        "--platform", "manylinux_2_28_aarch64", "--python-version", "3.12",
                        "--implementation", "cp", "--abi", "cp312", "--dest", str(wheels),
                        "-r", str(ROOT / "ci/runtime-constraints.txt"), "pip==25.3"], check=True)
    # No git metadata, .env, local virtualenv or author worktree is part of this copy.
    names = ["pyproject.toml", "README.md", "LICENSE"]
    names += [str(p.relative_to(ROOT)) for pattern in ["NOTICE*", "COPYING*", "AUTHORS*"] for p in ROOT.glob(pattern) if p.is_file()]
    names += [str(p.relative_to(ROOT)) for p in (ROOT / "src/dpm").rglob("*")
              if p.is_file() and "__pycache__" not in p.parts and p.suffix != ".pyc"]
    source_hashes = {name: sha(ROOT / name) for name in sorted(names)}
    with tempfile.TemporaryDirectory(prefix="dpm-local-wheel-") as temp:
        source = Path(temp) / "source"
        for name in names:
            target = source / name
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(ROOT / name, target)
        subprocess.run([str(python), "-I", "-m", "pip", "wheel", "--no-index", "--no-deps",
                        "--no-build-isolation", "--wheel-dir", str(wheels), str(source)], check=True,
                       env={"PATH": "/usr/bin:/bin", "HOME": temp, "LC_ALL": "C",
                            "PIP_CONFIG_FILE": "/dev/null", "SOURCE_DATE_EPOCH": "1700000000"})
    if {name: sha(ROOT / name) for name in names} != source_hashes:
        raise SystemExit("DPM sources changed during build")
    packages = []
    for path in sorted(wheels.glob("*.whl")):
        if "x86_64" in path.name or "macosx" in path.name:
            raise SystemExit("Wrong architecture wheel")
        with zipfile.ZipFile(path) as archive:
            entries = [n for n in archive.namelist() if n.endswith(".dist-info/METADATA")]
            if len(entries) != 1 or archive.testzip():
                raise SystemExit("Corrupt or ambiguous wheel")
            info = email.message_from_bytes(archive.read(entries[0]))
        packages.append({"name": info["Name"], "version": info["Version"],
                         "wheel": path.name, "sha256": sha(path)})
    expected = dict(line.strip().lower().replace("_", "-").split("==") for line in
                    (ROOT / "ci/runtime-constraints.txt").read_text().splitlines()
                    if line.strip() and not line.startswith("#"))
    expected["pip"] = "25.3"
    with (ROOT / "pyproject.toml").open("rb") as stream:
        expected["dpm"] = tomllib.load(stream)["project"]["version"]
    actual = {p["name"].lower().replace("_", "-"): p["version"] for p in packages}
    if actual != expected or len(packages) != len(expected):
        raise SystemExit("Offline wheel versions or package set differ from the release pins")
    # Ask pip to resolve for the deployment target, including reused wheels.
    with tempfile.TemporaryDirectory(prefix="dpm-target-wheels-") as selected:
        subprocess.run([str(python), "-m", "pip", "download", "--no-index", "--no-deps",
                        "--only-binary=:all:", "--find-links", str(wheels),
                        "--platform", "manylinux2014_aarch64", "--platform", "manylinux_2_17_aarch64",
                        "--platform", "manylinux_2_28_aarch64", "--python-version", "3.12",
                        "--implementation", "cp", "--abi", "cp312", "--dest", selected,
                        *[f"{name}=={version}" for name, version in expected.items()]], check=True)
        if {f.name for f in Path(selected).glob("*.whl")} != {p["wheel"] for p in packages}:
            raise SystemExit("Wheel inventory does not match the supported deployment target")
    (output / "requirements.lock").write_text("".join(
        f'{p["name"]}=={p["version"]} --hash=sha256:{p["sha256"]}\n'
        for p in packages if p["name"].lower() != "pip"))
    (output / "packages.json").write_text(json.dumps({"target": "CPython3.12 Linux arm64",
                                                   "packages": packages}, sort_keys=True, indent=2) + "\n")
    (output / "source-files.json").write_text(json.dumps(source_hashes, sort_keys=True, indent=2) + "\n")
    for name in ["gate.py", "deploy.py"]:
        shutil.copyfile(HERE / "runtime" / name, output / name)
    for name in ["install-runtime.py", "ci-check.py", "ci-agent.py", "git-askpass.py"]:
        shutil.copyfile(HERE / name, output / name)
    shutil.copyfile(ROOT / "ci/gitlab/dpm-manifests.yml", output / "ci-template.yml")
    # A small complete archive is also embedded for the server's verified installer.
    paths = [p for p in output.rglob("*") if p.is_file() and p.suffix != ".tar"
             and "__pycache__" not in p.parts and p.name not in {"manifest.json", "artifact.json"}]
    manifest = {str(p.relative_to(output)): sha(p) for p in sorted(paths)}
    raw = (json.dumps(manifest, sort_keys=True, indent=2) + "\n").encode()
    (output / "manifest.json").write_bytes(raw)
    tar_path = output / "kit.tar"
    with tarfile.open(tar_path, "w", format=tarfile.USTAR_FORMAT) as archive:
        for name in sorted([*manifest, "manifest.json"]):
            data = (output / name).read_bytes()
            info = tarfile.TarInfo("dpm-offline-inputs/" + name)
            info.mode = 0o644
            info.size = len(data)
            info.mtime = 1700000000
            archive.addfile(info, io.BytesIO(data))
    artifact = {"archive": "kit.tar", "sha256": sha(tar_path),
                "manifest_sha256": hashlib.sha256(raw).hexdigest(), "packages": len(packages),
                "DPM_wheel_sha256": next(p["sha256"] for p in packages if p["name"].lower() == "dpm")}
    (output / "artifact.json").write_text(json.dumps(artifact, sort_keys=True, indent=2) + "\n")
    print(json.dumps(artifact))


if __name__ == "__main__":
    main()
