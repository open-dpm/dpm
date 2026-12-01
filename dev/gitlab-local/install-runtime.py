"""Build-time, network-free installation of the pinned CI runtime."""
import hashlib
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

root = Path("/opt/dpm-kit")
manifest_raw = (root / "manifest.json").read_bytes()
manifest = json.loads(manifest_raw)
for name, expected in manifest.items():
    relative = Path(name)
    if relative.is_absolute() or ".." in relative.parts or hashlib.sha256((root / relative).read_bytes()).hexdigest() != expected:
        raise SystemExit("Kit manifest mismatch")
runtime_id = hashlib.sha256(manifest_raw).hexdigest()
runtime = Path("/opt/dpm-ci") / runtime_id
if runtime.exists():
    raise SystemExit("CI runtime collision")
runtime.mkdir(parents=True)
packages = json.loads((root / "packages.json").read_text())["packages"]
for package in packages:
    if hashlib.sha256((root / "wheelhouse" / package["wheel"]).read_bytes()).hexdigest() != package["sha256"]:
        raise SystemExit("Wheel hash mismatch")
pip = next(p for p in packages if p["name"].lower() == "pip")
bootstrap = "import sys;sys.path.insert(0,sys.argv.pop(1));from pip._internal.cli.main import main;raise SystemExit(main())"
subprocess.run([sys.executable, "-I", "-S", "-B", "-c", bootstrap,
                str(root / "wheelhouse" / pip["wheel"]), "install", "--no-index", "--no-deps",
                "--no-cache-dir", "--no-compile", "--require-hashes", "--only-binary=:all:",
                "--find-links", str(root / "wheelhouse"), "--target", str(runtime / "site-packages"),
                "-r", str(root / "requirements.lock")], check=True,
               env={"PATH": "/usr/bin:/bin", "PIP_CONFIG_FILE": "/dev/null",
                    "PIP_DISABLE_PIP_VERSION_CHECK": "1", "PIP_ROOT_USER_ACTION": "ignore"})
for name in ("ci-agent.py", "git-askpass.py"):
    shutil.copyfile(root / name, runtime / name)
for path in runtime.rglob("*"):
    os.chmod(path, 0o755 if path.is_dir() or path.name == "git-askpass.py" else 0o644)
installed = {str(path.relative_to(runtime)): hashlib.sha256(path.read_bytes()).hexdigest()
             for path in sorted(runtime.rglob("*")) if path.is_file()}
installed_raw = json.dumps(installed, sort_keys=True).encode()
(runtime / "installed-manifest.json").write_bytes(installed_raw)
(Path("/opt/dpm-ci") / "runtime.json").write_text(json.dumps({
    "runtime": str(runtime), "runtime_id": runtime_id,
    "installed_manifest_sha256": hashlib.sha256(installed_raw).hexdigest(),
}, sort_keys=True) + "\n")
