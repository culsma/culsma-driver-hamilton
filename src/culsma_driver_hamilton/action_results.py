"""Driver-wide preparation results and report contracts, independent of instruments."""
from copy import deepcopy
from dataclasses import dataclass
import json
from typing import Protocol
from .models import MethodArtifact


class PreparationReportSource(Protocol):
    def report_values(self) -> dict: ...
    def report_artifacts(self) -> tuple[MethodArtifact, ...]: ...


@dataclass(frozen=True)
class HamiltonModuleReport:
    name: str
    artifact: MethodArtifact

    def value(self):
        return json.loads(self.artifact.content)


class ModuleReportCollection:
    """Shared implementation for a compilation's independent module reports."""
    reports: tuple[HamiltonModuleReport, ...]

    def report_values(self):
        values = {}
        for report in self.reports:
            if report.name in values:
                raise ValueError(f'Duplicate module report: {report.name}')
            values[report.name] = report.value()
        return values

    def report_artifacts(self):
        return tuple(report.artifact for report in self.reports)


class PreparedActionResult:
    """Every prepared instrument action supplies its own report and artifacts."""
    report: dict
    artifacts: tuple[MethodArtifact, ...]

    def report_values(self):
        return deepcopy(self.report)

    def report_artifacts(self):
        return self.artifacts


class PreparedOperation(PreparationReportSource, Protocol):
    intent: object
    artifacts: tuple[MethodArtifact, ...]
    report: dict
    configuration_revision: str
    mode: str
    tip_count: int
