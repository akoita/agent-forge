"""Compose decision impact and technical evidence into one deterministic report."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, Any

from plugins.software_factory.evidence import EVIDENCE_LABEL, evaluate_checks
from plugins.software_factory.impact import evaluate_impact

if TYPE_CHECKING:
    from collections.abc import Sequence

    from plugins.software_factory.inputs import PilotInputs
    from plugins.software_factory.probes import ProbeRecord
    from plugins.software_factory.sources import SourcedFacts

REPORT_VERSION = "software-factory-report-v0"


def build_report(
    inputs: PilotInputs,
    run_report: object | None,
    sourced: SourcedFacts | None = None,
    probes: Sequence[ProbeRecord] = (),
) -> dict[str, Any]:
    """Return the pilot report for validated inputs and an optional parsed run report.

    Pass ``sourced`` from ``resolve_sources`` when facts are read from the
    repository. The report keeps decision impact, human approvals and
    technical checks in separate sections. It holds no timestamps or local paths.
    Pass ``probes`` from ``resolve_probes``; the report then lists what each
    probed value is bound to.
    """
    if sourced is not None:
        inputs = sourced.inputs
        impact = evaluate_impact(inputs, unavailable=sourced.unavailable, notes=sourced.notes)
    else:
        impact = evaluate_impact(inputs)
    checks = evaluate_checks(inputs, run_report)
    open_decisions = list(impact.open_decision_ids)
    blocking_checks = [check.check_id for check in checks if not check.satisfied]
    impact_dict = impact.to_dict()
    report: dict[str, Any] = {
        "schema_version": REPORT_VERSION,
        "evidence": EVIDENCE_LABEL,
        "summary": {
            "clear": not open_decisions and not blocking_checks,
            "open_decisions": open_decisions,
            "blocking_checks": blocking_checks,
        },
        "decisions": impact_dict["decisions"],
        "approvals": impact_dict["approvals"],
        "checks": [check.to_dict() for check in checks],
    }
    if probes:
        report["probes"] = [probe.to_dict() for probe in probes]
    return report


def render_report(report: dict[str, Any]) -> str:
    """Serialize a report so repeated runs produce identical bytes."""
    return json.dumps(report, indent=2, ensure_ascii=False) + "\n"
