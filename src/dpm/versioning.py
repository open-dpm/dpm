"""Strict SemVer ordering and DPM's minimum version requirements."""

from __future__ import annotations

from typing import Any

from dpm.comparison import VERSION_RE, Version

LEVELS = {"none": 0, "patch": 1, "minor": 2, "major": 3}


def maximum(*levels: str) -> str:
    return max(levels, key=LEVELS.__getitem__)


def precedence(version: Version) -> tuple[Any, ...]:
    match = VERSION_RE.fullmatch(version.text)
    assert match is not None
    prerelease = match.group(4)
    identifiers = (
        tuple((0, len(part), part) if part.isdigit() else (1, part) for part in prerelease.split("."))
        if prerelease
        else ()
    )
    return version.major, version.minor, version.patch, prerelease is None, identifiers


def suggested(old: Version, minimum: str) -> str:
    if minimum == "major":
        return f"{old.major + 1}.0.0"
    if minimum == "minor":
        return f"{old.major}.{old.minor + 1}.0"
    if minimum == "patch":
        match = VERSION_RE.fullmatch(old.text)
        assert match is not None
        return f"{old.major}.{old.minor}.{old.patch if match.group(4) else old.patch + 1}"
    return old.text


def check(old: Version, new: Version, minimum: str) -> tuple[bool, str]:
    if minimum == "none":
        return True, "no version change required"
    if precedence(new) <= precedence(old):
        return False, "contract contents changed without an increased SemVer version"
    target = Version.parse(suggested(old, minimum), "minimum version")
    if (new.major, new.minor, new.patch) < (target.major, target.minor, target.patch):
        return False, f"requires at least {minimum.upper()} version {target.text}"
    if new.major > old.major and (new.minor != 0 or new.patch != 0):
        return False, "a new major must reset minor and patch to zero"
    if new.major == old.major and new.minor > old.minor and new.patch != 0:
        return False, "a new minor must reset patch to zero"
    return True, f"{minimum.upper()} requirement satisfied: {old.text} -> {new.text}"
