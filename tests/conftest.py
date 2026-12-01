"""Pytest configuration and shared fixtures."""

import json
import subprocess
from pathlib import Path

import pytest
import yaml


@pytest.fixture
def repo_root() -> Path:
    """DPM repository root."""
    return Path(__file__).resolve().parent.parent


@pytest.fixture
def git_repo(tmp_path, monkeypatch):
    """Real isolated repository; never use corporate signing or hooks."""
    def git(*args):
        return subprocess.run(
            ["git", "-c", "commit.gpgsign=false", "-c", "core.hooksPath=/dev/null",
             "-c", "user.name=DPM Test", "-c", "user.email=dpm@example.test", *args],
            cwd=tmp_path, text=True, capture_output=True, check=True,
        ).stdout.strip()

    git("init", "--initial-branch=main")
    (tmp_path / "existing.yaml").write_text("content\n", encoding="utf-8")
    (tmp_path / "empty.yaml").write_text("", encoding="utf-8")
    git("add", ".")
    git("commit", "-m", "baseline")
    monkeypatch.chdir(tmp_path)
    return tmp_path, git


@pytest.fixture
def contract_repo(git_repo):
    """Small complete identities/resources, without an examples/ assumption."""
    root, git = git_repo

    def write(directory, name="orders", namespace="sales", version="1.0.0"):
        path = root / directory / "manifest.yaml"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(yaml.safe_dump({"metadata": {"name": name, "namespace": namespace},
                                       "manifest_version": version, "schema": {"file": "data.avsc"}}))
        (path.parent / "data.avsc").write_text(json.dumps({"type": "record", "name": "Record", "fields": [{"name": "id", "type": "string"}]}))
        return path

    def checkpoint(message):
        git("add", "-A")
        git("commit", "-m", message)
        return git("rev-parse", "HEAD")

    return root, git, write, checkpoint
