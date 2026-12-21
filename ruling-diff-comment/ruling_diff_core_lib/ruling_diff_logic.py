from __future__ import annotations

import logging
import re
from pathlib import PurePosixPath

from ruling_diff_core_lib.models_and_constants import (
    EXPECTED_RULING_ROOTS,
    FindingsByFile,
    IssueDiff,
    IssueLocation,
    OptionalSarifReport,
    RulingDiffIO,
    RuleDiff,
    SourceCache,
    Snippet,
)
from ruling_diff_core_lib.snippet_generation import build_snippets_for_rule


def parse_ruling_path(path: str, ruling_root: str | None = None) -> tuple[str, str]:
    ruling_roots = (ruling_root,) if ruling_root is not None else EXPECTED_RULING_ROOTS
    matching_root = next(
        (root for root in ruling_roots if path.startswith(f"{root}/")), None
    )
    if matching_root is None:
        raise ValueError(f"Unexpected ruling path outside expected root: {path}")
    return parse_ruling_relative_path(path[len(matching_root) + 1 :])


def parse_ruling_relative_path(relative_path: str) -> tuple[str, str]:
    parts = PurePosixPath(relative_path).parts
    if len(parts) != 2 or not parts[1].endswith(".sarif"):
        raise ValueError(f"Expected '<project>/<report>.sarif' path, got: {relative_path}")
    return parts[0], parts[1]


def split_rule_id(rule_id: str) -> tuple[str, str]:
    """Return (repository, rule key) from a SARIF result's ruleId.

    Accept ``<repository>:<rule key>`` (for example, ``java:S100``) or an
    unqualified rule key (for example, ``S1125``), which returns an empty
    repository. Each part may contain only ASCII letters, digits, ``_``,
    ``.`` and ``-``; an invalid or empty rule key raises ValueError.
    """
    repository, _, rule_key = rule_id.rpartition(":")
    if not re.fullmatch(r"[A-Za-z0-9_.-]+", rule_key) or not re.fullmatch(r"[A-Za-z0-9_.-]*", repository):
        raise ValueError(f"Invalid SARIF ruleId: {rule_id!r}")
    return repository, rule_key


def strip_project_key(key: str) -> str:
    """
    Extract a source path from a SARIF artifact URI containing a component key.

    Handles different formats:
    - Python: "airflow:airflow/cli/cli_parser.py" -> "airflow/cli/cli_parser.py"
    - Java Maven: "commons-beanutils:commons-beanutils:src/main/..." -> "src/main/..."
    - Java Maven: "org.eclipse.jetty:jetty-project:jetty-http/src/main/..." -> "jetty-http/src/main/..."

    Strategy:
    - If there are 3+ colon-separated parts (Java Maven format), return everything after the 2nd colon
    - Otherwise (Python format), return everything after the 1st colon
    """
    if ":" not in key:
        return key

    parts = key.split(":", 2)  # Split into at most 3 parts

    if len(parts) == 3:
        # Java Maven format: groupId:artifactId:path
        # Return just the path (3rd part)
        return parts[2]
    elif len(parts) == 2:
        # Python format: project:path
        # Return just the path (2nd part)
        return parts[1]
    else:
        # No colon, return as-is
        return key


def diff_sarif_reports(
    old: FindingsByFile | None, new: FindingsByFile | None
) -> list[IssueDiff]:
    old_map = old or {}
    new_map = new or {}
    return [
        issue_diff
        for issue_diff in (
            diff_single_file_key(key, old_map, new_map)
            for key in sorted(set(old_map) | set(new_map))
        )
        if issue_diff is not None
    ]


def diff_single_file_key(
    key: str, old_map: FindingsByFile, new_map: FindingsByFile
) -> IssueDiff | None:
    old_locations = set(old_map.get(key, []))
    new_locations = set(new_map.get(key, []))
    added = sorted(new_locations - old_locations, key=IssueLocation.sort_key)
    removed = sorted(old_locations - new_locations, key=IssueLocation.sort_key)
    if not added and not removed:
        return None
    return IssueDiff(
        file_path=strip_project_key(key),
        added_locations=added,
        removed_locations=removed,
    )


def build_rule_diffs(
    changed_files: list[str],
    base_sha: str,
    head_sha: str,
    io: RulingDiffIO,
) -> list[RuleDiff]:
    source_cache: SourceCache = {}
    diffs = [
        rule_diff
        for path in sorted(changed_files)
        for rule_diff in build_rule_diffs_for_file(path, base_sha, head_sha, source_cache, io)
    ]
    return sorted(diffs, key=lambda diff: (diff.project, diff.repo, diff.rule_key))


def build_rule_diffs_for_file(
    path: str,
    base_sha: str,
    head_sha: str,
    source_cache: SourceCache,
    io: RulingDiffIO,
) -> list[RuleDiff]:
    """Build one rule diff per SARIF ruleId with changed findings in this ruling file."""
    try:
        project, report_filename = parse_ruling_path(path, io.ruling_root)
    except ValueError as exc:
        logging.warning("Skipping unrecognized ruling path %s: %s", path, exc)
        return []
    old_report: OptionalSarifReport = io.load_sarif_at_ref(path, base_sha)
    new_report: OptionalSarifReport = io.load_sarif_at_ref(path, head_sha)
    old_by_rule = old_report.by_rule_id if old_report is not None else {}
    new_by_rule = new_report.by_rule_id if new_report is not None else {}
    rule_diffs = []
    for rule_id in sorted(set(old_by_rule) | set(new_by_rule)):
        file_diffs: list[IssueDiff] = diff_sarif_reports(old_by_rule.get(rule_id), new_by_rule.get(rule_id))
        if not file_diffs:
            continue
        try:
            repository, rule_key = split_rule_id(rule_id)
        except ValueError as exc:
            logging.warning("Skipping results of ruling file %s: %s", path, exc)
            continue
        snippets: list[Snippet] = build_snippets_for_rule(project, file_diffs, source_cache, io)
        rule_diffs.append(RuleDiff(
            project=project,
            repo=repository,
            rule_key=rule_key,
            file_diffs=file_diffs,
            snippets=snippets,
            is_new_file=old_report is None,
            is_deleted_file=new_report is None,
            report_filename=report_filename,
        ))
    return rule_diffs
