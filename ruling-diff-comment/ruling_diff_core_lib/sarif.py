"""Parse per-project, per-rule SARIF reports independently of Git/GitHub I/O."""
from __future__ import annotations

import json
import logging

from ruling_diff_core_lib.models_and_constants import IssueLocation, SarifReport


def parse_sarif_report(content: str, path: str, ref: str) -> SarifReport:
    """Extract primary locations, messages and result rule IDs."""
    context = f"SARIF ruling file {path} at {ref}"
    try:
        data = json.loads(content)
    except json.JSONDecodeError as exc:
        raise ValueError(f"Malformed JSON in {path} at {ref}: {exc}") from exc
    report = require_object(data, context)
    runs = require_list(report.get("runs"), f"{context}: runs")
    normalized = SarifReport()
    skipped = 0
    for run in runs:
        results = require_list(require_object(run, context).get("results", []), f"{context}: results")
        for result in results:
            result = require_object(result, context)
            findings = parse_sarif_result(result, context)
            if "ruleId" not in result:
                skipped += 1
                continue
            rule_findings = normalized.by_rule_id.setdefault(require_rule_id(result, context), {})
            for filename, region in findings:
                normalized.setdefault(filename, []).append(region)
                rule_findings.setdefault(filename, []).append(region)
    if skipped:
        logging.warning("%s: skipped %d results without ruleId", context, skipped)
    return normalized


def parse_sarif_result(result: dict, context: str) -> list[tuple[str, IssueLocation]]:
    message = parse_sarif_message(result, context)
    locations = require_list(result.get("locations"), f"{context}: locations")
    if not locations:
        raise ValueError(f"{context}: result must have a source location")
    return [parse_sarif_location(location, context, message) for location in locations]


def parse_sarif_message(result: dict, context: str) -> str:
    message_data = require_object(result.get("message", {}), f"{context}: message")
    message = message_data.get("text", "")
    if not isinstance(message, str):
        raise ValueError(f"{context}: message text must be a string")
    return message


def require_rule_id(result: dict, context: str) -> str:
    rule_id = result.get("ruleId")
    if not isinstance(rule_id, str) or not rule_id.strip() or rule_id != rule_id.strip():
        raise ValueError(f"{context}: ruleId must be a non-empty string without surrounding whitespace")
    return rule_id


def require_object(value: object, context: str) -> dict:
    if not isinstance(value, dict):
        raise ValueError(f"{context}: expected an object")
    return value


def require_list(value: object, context: str) -> list:
    if not isinstance(value, list):
        raise ValueError(f"{context}: expected an array")
    return value


def parse_sarif_location(
    location: object, context: str, message: str = ""
) -> tuple[str, IssueLocation]:
    physical = require_object(
        require_object(location, context).get("physicalLocation"), f"{context}: physicalLocation"
    )
    artifact = require_object(physical.get("artifactLocation"), f"{context}: artifactLocation")
    filename = artifact.get("uri")
    if not isinstance(filename, str) or not filename:
        raise ValueError(f"{context}: artifactLocation.uri must be a non-empty filename")
    region = require_object(physical.get("region", {}), f"{context}: region")
    coordinates: dict[str, int] = {}
    for name in ("startLine", "startColumn", "endLine", "endColumn"):
        # Match LITS IssueLocation: a missing endLine denotes a single-line range.
        default = coordinates.get("startLine", 0) if name == "endLine" else 0
        value = region.get(name, default)
        if name in region and (type(value) is not int or value < 1):
            raise ValueError(f"{context}: {name} must be a positive integer")
        coordinates[name] = value
    return filename, IssueLocation(
        start_line=coordinates["startLine"],
        start_column=coordinates["startColumn"],
        end_line=coordinates["endLine"],
        end_column=coordinates["endColumn"],
        message=message,
    )

