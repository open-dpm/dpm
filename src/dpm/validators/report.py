"""Shared validation report primitives.

These types are reused by the governance validator and the conformance
validator so that both speak the same finding vocabulary (rule code,
severity, message, path, suggestion).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum

from dpm.lib.inputs import InputError


class Severity(str, Enum):
    """Severity levels for findings."""

    ERROR = "error"
    WARNING = "warning"
    INFO = "info"


@dataclass
class Finding:
    """A single validation finding."""

    rule: str
    severity: Severity
    message: str
    path: str = ""
    suggestion: str = ""


@dataclass
class ValidationReport:
    """Validation report for a single manifest."""

    manifest_path: str
    findings: list[Finding] = field(default_factory=list)
    passed: bool = True

    def add_finding(self, finding: Finding) -> None:
        """Add a finding to the report and flip ``passed`` on errors."""
        self.findings.append(finding)
        if finding.severity == Severity.ERROR:
            self.passed = False

    def add_input_error(self, error: InputError) -> None:
        self.add_finding(Finding(rule=error.status, severity=Severity.ERROR,
                                 message=str(error), path=error.source))

    @property
    def status(self) -> str:
        if any(f.rule == "cannot_validate" for f in self.findings):
            return "cannot_validate"
        if any(f.rule == "unsupported" for f in self.findings):
            return "unsupported"
        return "passed" if self.passed else "failed"

    @property
    def error_count(self) -> int:
        """Count of error findings."""
        return sum(1 for f in self.findings if f.severity == Severity.ERROR)

    @property
    def warning_count(self) -> int:
        """Count of warning findings."""
        return sum(1 for f in self.findings if f.severity == Severity.WARNING)

    @property
    def info_count(self) -> int:
        """Count of info findings."""
        return sum(1 for f in self.findings if f.severity == Severity.INFO)
