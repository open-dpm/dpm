"""Small declarative SLA profile; no service observations or text inference.

Duration ordering uses the four anchors from W3C XSD 1.1 §3.3.6.1:
https://www.w3.org/TR/xmlschema11-2/#duration
Calendar months remain distinct from fixed seconds; ambiguous order is unknown.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from fractions import Fraction
from typing import Any

import yaml

from dpm import versioning
from dpm.lib.inputs import InputError

PROFILE = "dpm-sla-v1"
_DURATION = re.compile(
    r"P(?:([0-9]+)Y)?(?:([0-9]+)M)?(?:([0-9]+)D)?"
    r"(?:T(?:([0-9]+)H)?(?:([0-9]+)M)?(?:([0-9]+(?:\.[0-9]+)?)S)?)?\Z"
)
_PERCENT = re.compile(r"(?:0|[1-9][0-9]*)(?:\.[0-9]+)?%\Z")
_ANCHORS = ((1696, 9), (1697, 2), (1903, 3), (1903, 7))
_MONTH_DAYS = (0, 31, 59, 90, 120, 151, 181, 212, 243, 273, 304, 334)


@dataclass(frozen=True)
class Duration:
    months: int
    seconds: Fraction


def duration(value: object, source: str) -> Duration:
    if not isinstance(value, str) or len(value) > 128:
        raise InputError(source, "sla_profile", "expected a positive duration string PnYnMnDTnHnMnS")
    match = _DURATION.fullmatch(value)
    if match is None or not any(v is not None for v in match.groups()):
        raise InputError(source, "sla_profile", "expected a positive duration string PnYnMnDTnHnMnS")
    years, months, days, hours, minutes, seconds = match.groups()
    if "T" in value and all(v is None for v in (hours, minutes, seconds)):
        raise InputError(source, "sla_profile", "duration T needs at least one time component")
    result = Duration(
        int(years or 0) * 12 + int(months or 0),
        Fraction(int(days or 0) * 86400 + int(hours or 0) * 3600 + int(minutes or 0) * 60)
        + Fraction(seconds or "0"),
    )
    if result.months == 0 and result.seconds == 0:
        raise InputError(source, "sla_profile", "duration must be positive")
    return result


def percent(value: object, source: str) -> Fraction:
    if not isinstance(value, str) or len(value) > 128 or not _PERCENT.fullmatch(value):
        raise InputError(source, "sla_profile", "expected a decimal percentage string, for example 99.9%")
    result = Fraction(value[:-1])
    if result > 100:
        raise InputError(source, "sla_profile", "availability target must be between 0% and 100%")
    return result


def _anchored(value: Duration, year: int, month: int) -> Fraction:
    # All reference dates have day=1, so calendar month addition needs no
    # day clamping. Integer Gregorian arithmetic avoids a datetime year limit.
    year, month = divmod(year * 12 + month - 1 + value.months, 12)
    previous = year - 1
    days = 365 * previous + previous // 4 - previous // 100 + previous // 400
    days += _MONTH_DAYS[month]
    days += int(month >= 2 and year % 4 == 0 and (year % 100 != 0 or year % 400 == 0))
    return Fraction(days * 86400) + value.seconds


def duration_order(old: Duration, new: Duration) -> int | None:
    """Return -1/0/+1 for old<new, old==new, old>new; None if unordered."""
    if old == new:
        return 0
    orders = set()
    for year, month in _ANCHORS:
        before, after = _anchored(old, year, month), _anchored(new, year, month)
        orders.add((before > after) - (before < after))
    return next(iter(orders)) if orders in ({-1}, {1}) else None


@dataclass(frozen=True)
class _Timestamp:
    text: str


class _Loader(yaml.SafeLoader):
    def construct_mapping(self, node, deep=False):
        keys = set()
        for key_node, _ in node.value:
            if key_node.tag == "tag:yaml.org,2002:merge":
                raise ValueError("YAML merge keys are outside the SLA profile")
            key = self.construct_object(key_node, deep=deep)
            if not isinstance(key, str) or key in keys:
                raise ValueError("SLA mapping keys must be unique strings")
            keys.add(key)
        return super().construct_mapping(node, deep=deep)


def _decimal(loader, node):
    value = Decimal(loader.construct_scalar(node).replace("_", ""))
    if not value.is_finite():
        raise ValueError("non-finite SLA numbers are not supported")
    return value


_Loader.add_constructor("tag:yaml.org,2002:float", _decimal)


def _timestamp(loader, node):
    return _Timestamp(loader.construct_scalar(node))


_Loader.add_constructor("tag:yaml.org,2002:timestamp", _timestamp)


def _shape(value: Any, source: str, active: set[int], depth: int = 0) -> None:
    if depth > 32 or id(value) in active:
        raise InputError(source, "sla_profile", "recursive or deeply nested SLA structure")
    if isinstance(value, (dict, list)):
        active.add(id(value))
        for child in value.values() if isinstance(value, dict) else value:
            _shape(child, source, active, depth + 1)
        active.remove(id(value))
    elif value is not None and type(value) not in (str, bool, int, Decimal, _Timestamp):
        raise InputError(source, "sla_profile", "unsupported YAML value in SLA")


def _same(old: Any, new: Any) -> bool:
    if type(old) is not type(new):
        return False
    if isinstance(old, dict):
        return old.keys() == new.keys() and all(_same(v, new[k]) for k, v in old.items())
    if isinstance(old, list):
        return len(old) == len(new) and all(_same(a, b) for a, b in zip(old, new, strict=True))
    return bool(old == new)


@dataclass(frozen=True)
class Document:
    format: str
    source: str
    text: str | None
    data: dict[str, Any]
    promises: dict[str, Duration | Fraction]


def parse(text: str | None, source: str, *, yaml_format: bool = True) -> Document:
    if text is None or not yaml_format:
        return Document("absent" if text is None else "opaque", source, text, {}, {})
    try:
        if any(isinstance(event, yaml.events.AliasEvent) for event in yaml.parse(text, Loader=_Loader)):
            raise ValueError("YAML aliases are outside the SLA profile")
        data = yaml.load(text, Loader=_Loader)
    except (yaml.YAMLError, ValueError, InvalidOperation, OverflowError, RecursionError) as error:
        raise InputError(source, "sla_profile", str(error)) from error
    if not isinstance(data, dict):
        raise InputError(source, "sla_profile", "structured SLA must be a YAML mapping")
    _shape(data, source, set())
    promises: dict[str, Duration | Fraction] = {}
    for path, converter in (("freshness.max_age", duration), ("availability.target", percent),
                            ("retention.prod.duration", duration)):
        container = data
        parts = path.split(".")
        for name in parts[:-1]:
            if name not in container:
                break
            container = container[name]
            if not isinstance(container, dict):
                raise InputError(source, "sla_profile", f"{path}: expected mapping containers")
        else:
            if parts[-1] in container:
                promises[path] = converter(container[parts[-1]], f"{source}#{path}")
    return Document("yaml", source, text, data, promises)


_KNOWN = {("freshness", "max_age"), ("availability", "target"), ("retention", "prod", "duration")}
_EDITORIAL = {("description",), ("retention", "prod", "reason")} | {
    ("escalation", f"level_{level}", field)
    for level in range(1, 4) for field in ("team", "mattermost", "email")
}
_GROUPS = {path[:i] for path in _KNOWN | _EDITORIAL for i in range(1, len(path))}
_OMIT = object()


def _opaque(value: Any, path: tuple[str, ...] = ()) -> Any:
    if path in _KNOWN or path in _EDITORIAL and isinstance(value, str):
        return _OMIT
    if not isinstance(value, dict):
        return value
    result = {}
    for key, child in value.items():
        projected = _opaque(child, (*path, key))
        if projected is not _OMIT:
            result[key] = projected
    return _OMIT if not result and path in _GROUPS else result


def _different(old: Any, new: Any, path: str = "") -> list[str]:
    if isinstance(old, dict) and isinstance(new, dict):
        return [name for key in sorted(old.keys() | new.keys()) for name in _different(
            old.get(key, _OMIT), new.get(key, _OMIT), f"{path}.{key}" if path else key)]
    return [] if _same(old, new) else [path]


def _raw(data: dict[str, Any], path: str) -> Any:
    value: Any = data
    for part in path.split("."):
        if not isinstance(value, dict) or part not in value:
            return None
        value = value[part]
    return value


def compare(old: Document | None, new: Document) -> dict[str, Any]:
    report: dict[str, Any] = {
        "profile": PROFILE, "status": "passed", "minimum_bump": "none",
        "old_source": old.source if old else None, "new_source": new.source,
        "old_format": old.format if old else None, "new_format": new.format,
        "changes": [], "errors": [], "reasons": [],
        "scope": "declared promises only; no runtime measurements",
    }
    if old is None:
        report.update(status="not_applicable", reason="first release has no published SLA baseline")
        return report
    if old.format == new.format == "absent":
        report.update(status="not_applicable", reason="no SLA resource on either side")
        return report
    if new.format == "absent":
        report.update(minimum_bump="major", reasons=["SLA resource removed"])
        report["changes"].append({"path": "sla", "state": "removed", "minimum_bump": "major"})
        return report
    if old.format == "absent" and new.format == "yaml":
        report.update(minimum_bump="minor", reasons=["structured SLA resource added"])
        report["changes"].append({"path": "sla", "state": "added", "minimum_bump": "minor"})
        return report
    if old.format == new.format == "opaque" and old.text == new.text:
        return report
    if old.format != "yaml" or new.format != "yaml":
        report.update(status="cannot_validate", errors=["changed opaque SLA or SLA format has no supported promise comparison"])
        return report
    report["errors"] += [f"{path}: changed SLA condition is outside {PROFILE}" for path in _different(
        _opaque(old.data), _opaque(new.data))]
    for path in sorted(old.promises.keys() | new.promises.keys()):
        before, after = old.promises.get(path), new.promises.get(path)
        if before is None or after is None:
            state, level = ("added", "minor") if before is None else ("removed", "major")
        else:
            if isinstance(before, Duration) and isinstance(after, Duration):
                order = duration_order(before, after)
            else:
                assert isinstance(before, Fraction) and isinstance(after, Fraction)
                order = (before > after) - (before < after)
            if order is None:
                report["errors"].append(f"{path}: duration_unordered; calendar durations have no unambiguous ordering")
                report["changes"].append({"path": path, "state": "duration_unordered", "minimum_bump": None,
                                          "old": _raw(old.data, path), "new": _raw(new.data, path)})
                continue
            if order == 0:
                continue
            stronger = order > 0 if path == "freshness.max_age" else order < 0
            state, level = ("strengthened", "minor") if stronger else ("weakened", "major")
        report["changes"].append({"path": path, "state": state, "minimum_bump": level,
                                  "old": _raw(old.data, path), "new": _raw(new.data, path)})
        report["minimum_bump"] = versioning.maximum(report["minimum_bump"], level)
        report["reasons"].append(f"SLA {path} {state}")
    if report["errors"]:
        report["status"] = "cannot_validate"
    elif report["minimum_bump"] == "none" and old.text != new.text:
        report.update(minimum_bump="patch", reasons=["SLA representation or allowed descriptive metadata changed"])
    return report
