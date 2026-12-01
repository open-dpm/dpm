"""Test MR approval checks with local Git histories and mocked GitLab responses."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import urllib.error
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from dpm.codeowners import check_mr_approvals as mod


def _response(payload):
    """Build a fake urlopen context manager returning *payload* as JSON."""
    resp = MagicMock()
    resp.read.return_value = json.dumps(payload).encode("utf-8")
    resp.__enter__.return_value = resp
    resp.__exit__.return_value = False
    return resp


def test_api_request_parses_json(mocker):
    mocker.patch("urllib.request.urlopen", return_value=_response({"ok": 1}))
    assert mod._api_request("https://x/api", "tok") == {"ok": 1}


def test_fetch_approver_usernames(mocker):
    payload = {
        "approved_by": [
            {"user": {"username": "alice"}},
            {"user": {"username": "bob"}},
            {"user": None},
        ]
    }
    mocker.patch("urllib.request.urlopen", return_value=_response(payload))
    names = mod.fetch_mr_approver_usernames("https://x/api", "1", "2", "tok")
    assert names == {"alice", "bob"}


def test_fetch_group_members_paginates(mocker):
    page1 = [{"username": f"u{i}"} for i in range(100)]
    page2 = [{"username": f"u{i}"} for i in range(100, 150)]
    urlopen = mocker.patch(
        "urllib.request.urlopen", side_effect=[_response(page1), _response(page2)]
    )
    members = mod.fetch_group_members("https://x/api", "team", "tok", {})
    assert len(members) == 150
    assert urlopen.call_count == 2


def test_fetch_group_members_handles_http_error(mocker):
    err = urllib.error.HTTPError("url", 500, "err", None, None)
    mocker.patch("urllib.request.urlopen", side_effect=err)
    cache: dict[str, set[str]] = {}
    members = mod.fetch_group_members("https://x/api", "team", "tok", cache)
    assert members == set()
    assert cache["team"] == set()


def test_fetch_group_members_uses_cache(mocker):
    urlopen = mocker.patch(
        "urllib.request.urlopen", return_value=_response([{"username": "a"}])
    )
    cache = {"team": {"cached"}}
    members = mod.fetch_group_members("https://x/api", "team", "tok", cache)
    assert members == {"cached"}
    urlopen.assert_not_called()


def test_build_group_member_index_skips_direct_approvers(mocker):
    urlopen = mocker.patch(
        "urllib.request.urlopen", return_value=_response([{"username": "m"}])
    )
    index = mod.build_group_member_index(
        {"alice", "team"}, {"alice"}, "https://x/api", "tok"
    )
    assert "team" in index
    assert urlopen.call_count == 1


@pytest.fixture
def orders_checkout(git_repo):
    root, git = git_repo
    orders = root / "café orders"
    orders.mkdir()
    (orders / "CODEOWNERS").write_text("* @orders-team\n", encoding="utf-8")
    git("add", ".")
    git("commit", "-m", "Set review ownership")
    (orders / "manifest.yaml").write_text("name: orders\n", encoding="utf-8")
    git("add", ".")
    git("commit", "-m", "Add an orders manifest")
    return root, git


@pytest.mark.parametrize(("approver", "expected"), [("orders-team", 0), ("other-team", 1)])
def test_cli_checks_caller_checkout_from_subdirectory(orders_checkout, approver, expected):
    root, _ = orders_checkout
    source_path = Path(mod.__file__).resolve().parents[2]
    result = subprocess.run(
        [sys.executable, "-m", mod.__name__, "--base-ref", "HEAD^", "--approved-users", approver],
        cwd=root / "café orders", capture_output=True, text=True,
        env={**os.environ, "PYTHONPATH": str(source_path)},
    )
    assert result.returncode == expected
    output = result.stdout if expected == 0 else result.stderr
    assert "café orders/CODEOWNERS" in output
    assert "@orders-team" in output


def test_explicit_checkout_selects_both_history_and_scopes(
    orders_checkout, tmp_path_factory, monkeypatch, capsys,
):
    root, git = orders_checkout
    other = tmp_path_factory.mktemp("other")
    git("-C", str(other), "init")
    monkeypatch.chdir(other)
    monkeypatch.setenv("GIT_DIR", str(other / ".git"))
    rc = mod.main(["--repo-root", str(root), "--base-ref", "HEAD^", "--approved-users", ""])
    assert rc == 1
    assert "MISSING approval for café orders/CODEOWNERS" in capsys.readouterr().err


@pytest.mark.parametrize(("base", "message"), [
    ("HEAD", "No changed files"),
    ("HEAD^", "No CODEOWNERS scopes matched changed files"),
])
def test_cli_skips_empty_diff_or_unowned_path(git_repo, base, message, capsys):
    root, git = git_repo
    (root / "existing.yaml").write_text("updated\n", encoding="utf-8")
    git("add", ".")
    git("commit", "-m", "Update an unowned file")
    assert mod.main(["--base-ref", base, "--approved-users", ""]) == 0
    assert message in capsys.readouterr().out


def test_unavailable_checkout_reports_git_error(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    assert mod.main(["--approved-users", ""]) == 1
    assert "Cannot check CODEOWNERS approvals" in capsys.readouterr().err
