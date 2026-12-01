"""Tests for ci/lib/common.py -- parse_version, bump_version, get_file_at_ref."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

from dpm.lib.inputs import InputError

# ---------------------------------------------------------------------------
# Path setup so ``from dpm.lib.common import ...`` resolves to ci/lib/common.py
# ---------------------------------------------------------------------------
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from dpm.lib.common import bump_version, get_file_at_ref, parse_version


# =========================================================================
# parse_version
# =========================================================================
class TestParseVersion:
    """Tests for the parse_version helper."""

    def test_standard_version(self) -> None:
        assert parse_version("1.2.3") == (1, 2, 3)

    def test_zero_version(self) -> None:
        assert parse_version("0.0.0") == (0, 0, 0)

    def test_large_numbers(self) -> None:
        assert parse_version("100.200.300") == (100, 200, 300)

    def test_version_with_prerelease_suffix(self) -> None:
        """Regex is not end-anchored, so pre-release suffixes are ignored."""
        assert parse_version("1.2.3-beta") == (1, 2, 3)

    def test_version_with_build_metadata(self) -> None:
        assert parse_version("4.5.6+build.789") == (4, 5, 6)

    def test_empty_string_returns_zeros(self) -> None:
        assert parse_version("") == (0, 0, 0)

    def test_alphabetic_string_returns_zeros(self) -> None:
        assert parse_version("abc") == (0, 0, 0)

    def test_incomplete_version_two_parts(self) -> None:
        assert parse_version("1.2") == (0, 0, 0)

    def test_incomplete_version_one_part(self) -> None:
        assert parse_version("1") == (0, 0, 0)

    def test_leading_whitespace_returns_zeros(self) -> None:
        """re.match anchors at start; leading space prevents match."""
        assert parse_version(" 1.2.3") == (0, 0, 0)

    def test_trailing_whitespace_still_matches(self) -> None:
        """Regex is not end-anchored; trailing space is ignored."""
        assert parse_version("1.2.3 ") == (1, 2, 3)

    def test_negative_looking_input(self) -> None:
        assert parse_version("-1.2.3") == (0, 0, 0)


# =========================================================================
# bump_version
# =========================================================================
class TestBumpVersion:
    """Tests for the bump_version helper."""

    def test_major_bump(self) -> None:
        assert bump_version("1.2.3", "major") == "2.0.0"

    def test_minor_bump(self) -> None:
        assert bump_version("1.2.3", "minor") == "1.3.0"

    def test_patch_bump(self) -> None:
        assert bump_version("1.2.3", "patch") == "1.2.4"

    def test_unknown_bump_type_returns_original(self) -> None:
        assert bump_version("1.2.3", "unknown") == "1.2.3"

    def test_empty_bump_type_returns_original(self) -> None:
        assert bump_version("1.2.3", "") == "1.2.3"

    def test_zero_version_patch_bump(self) -> None:
        assert bump_version("0.0.0", "patch") == "0.0.1"

    def test_zero_version_minor_bump(self) -> None:
        assert bump_version("0.0.0", "minor") == "0.1.0"

    def test_zero_version_major_bump(self) -> None:
        assert bump_version("0.0.0", "major") == "1.0.0"

    def test_major_resets_minor_and_patch(self) -> None:
        assert bump_version("5.9.8", "major") == "6.0.0"

    def test_minor_resets_patch(self) -> None:
        assert bump_version("5.9.8", "minor") == "5.10.0"


# =========================================================================
# get_file_at_ref
# =========================================================================
class TestGetFileAtRef:
    """Exercise actual Git objects, not subprocess output templates."""

    def test_success_returns_stdout(self, git_repo):
        assert get_file_at_ref("existing.yaml", "main") == "content\n"

    def test_called_process_error_returns_none(self, git_repo):
        # The former failure-to-None contract is deliberately rejected.
        with pytest.raises(InputError, match="git"):
            get_file_at_ref("missing.yaml", "bad-ref")
        assert get_file_at_ref("missing.yaml", "main") is None

    def test_ref_is_commit_sha(self, git_repo):
        _, git = git_repo
        assert get_file_at_ref("existing.yaml", git("rev-parse", "HEAD")) == "content\n"

    def test_empty_file_returns_empty_string(self, git_repo):
        assert get_file_at_ref("empty.yaml", "HEAD") == ""
