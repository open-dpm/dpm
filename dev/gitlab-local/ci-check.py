"""Trusted MR preview. The native server gate remains authoritative at merge."""
import json
import os
import re
import subprocess
import sys
from pathlib import Path

repo = Path(sys.argv[1]).resolve()
head = sys.argv[2]
if not re.fullmatch("[0-9a-f]{40}", head):
    raise SystemExit("Invalid source SHA")
env = {"PATH": "/usr/bin:/bin", "HOME": "/nonexistent", "LC_ALL": "C",
       "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": "/dev/null",
       "GIT_CONFIG_SYSTEM": "/dev/null", "GIT_NO_REPLACE_OBJECTS": "1",
       "GIT_CONFIG_COUNT": "1", "GIT_CONFIG_KEY_0": "core.hooksPath",
       "GIT_CONFIG_VALUE_0": "/dev/null"}
os.environ.clear()
os.environ.update(env)
result = subprocess.run(["/usr/bin/git", "-C", str(repo), "fetch", "--no-tags", "origin",
                         "refs/heads/main"], capture_output=True, env=env, timeout=30)
if result.returncode:
    raise SystemExit("Cannot fetch trusted target")
base = subprocess.check_output(["/usr/bin/git", "-C", str(repo), "rev-parse", "FETCH_HEAD^{commit}"],
                               env=env, timeout=5).decode().strip()
sys.path.insert(0, "/opt/dpm-ci/site-packages")
from dpm.comparison import ChangeSet  # noqa: E402 -- import only after isolation
from dpm.release import ReleaseDecision  # noqa: E402

changes = ChangeSet(repo, base, head, "demo/contracts", "models")
if changes.base_source.commit != base or changes.head_source.commit != head:
    raise SystemExit("Commit binding mismatch")
report = ReleaseDecision(changes, release_catalog="demo/releases/catalog.yml",
                         consumer_registry="demo/consumers.yml", full=True).evaluate()
(repo / "dpm-report.json").write_text(json.dumps(report, indent=2) + "\n")
print(json.dumps({"status": report["status"], "base": base, "head": head,
                  "findings": [f["code"] for f in report["findings"]]}))
raise SystemExit(0 if report["status"] == "passed" else 1)
