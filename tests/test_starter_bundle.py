"""Follow the documented file list and validate a filled starter outside the checkout."""

import os
import re
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

from dpm.comparison import Contract
from dpm.sources import LocalSource


@pytest.mark.parametrize("guide", ["getting-started.md", "steward-guide.md"])
def test_documented_starter_bundle(tmp_path, repo_root, guide):
    files = re.findall(
        r"^\| `([^`]+-template\.[^`]+)` \| `([^`]+)` \|$",
        (repo_root / "docs" / guide).read_text(), re.MULTILINE,
    )
    values = {
        "namespace": "warehouse", "entity": "inventory", "EntityName": "Inventory",
        "field_id": "id", "field_name": "name", "field_amount": "amount",
        "field_status": "status", "nullable_field": "note",
        "YYYY-MM-DD": "2026-11-29", "timestamp_field": "created_at",
        "Which time to use by default: created_at/event_time/etc": "created_at",
    }
    folder = tmp_path / "manifests/inventory"
    folder.mkdir(parents=True)
    for source, target in files:
        text = (repo_root / "templates" / source).read_text()
        text = re.sub(r"\{([^{}\n]+)\}", lambda m: values.get(m[1], "example"), text)
        (folder / Path(target).name).write_text(text)
    path = folder / "manifest.yaml"
    manifest = yaml.safe_load(path.read_text())
    # The documented choice when retaining the sample personal-data field.
    manifest["metadata"]["pii"] = True
    path.write_text(yaml.safe_dump(manifest, sort_keys=False))
    source = LocalSource(folder)
    # The manifest is an independent oracle for the guide's copy list. Some
    # references (physical_layout) are not read by the current CLI validators.
    for section in manifest.values():
        if isinstance(section, dict) and "file" in section:
            resource = source.resource(Path("manifest.yaml"), section["file"])
            source.text(resource)
            if resource.suffix in (".yml", ".yaml"):
                source.yaml(resource)
    Contract.load(source, Path("manifest.yaml"))
    env = {**os.environ, "PYTHONPATH": str(repo_root / "src")}
    for command in ["validate", "governance"]:
        result = subprocess.run(
            [sys.executable, "-m", "dpm.cli", command, str(path)],
            cwd=tmp_path, env=env, text=True, capture_output=True,
        )
        assert result.returncode == 0, result.stdout + result.stderr
