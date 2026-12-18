from __future__ import annotations

import logging
import re
from pathlib import PurePosixPath

from ruling_diff_core_lib.models_and_constants import (
    EXPECTED_RULING_ROOTS,
    IssueDiff,
    IssueLocation,
    OptionalSarifReport,
    RulingDiffIO,
    RuleDiff,
    SarifReport,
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


_SOURCE_REPOSITORIES = {
    ".cs": "csharpsquid", ".vb": "vbnet", ".java": "java", ".py": "python",
}


def report_identity(path: str, reports: list[SarifReport]) -> tuple[str, str]:
    identities = {rule_id for report in reports for rule_id in report.rule_ids}
    keys = {identity.split(":", 1)[-1] for identity in identities}
    repositories = {identity.split(":", 1)[0] for identity in identities if ":" in identity}
    if len(keys) != 1 or "" in keys or len(repositories) > 1 or "" in repositories:
        raise ValueError(f"Inconsistent or missing SARIF ruleId in {path}")
    if not re.fullmatch(r"[A-Za-z0-9_.-]+", next(iter(keys))):
        raise ValueError(f"Invalid SARIF ruleId in {path}")
    if repositories:
        return repositories.pop(), keys.pop()
    source_repositories = {
        _SOURCE_REPOSITORIES[suffix]
        for report in reports for source in report
        if (suffix := PurePosixPath(source).suffix.lower()) in _SOURCE_REPOSITORIES
    }
    repository = source_repositories.pop() if len(source_repositories) == 1 else "unknown"
    return repository, keys.pop()


def report_project_label(project: str, filename: str, repository: str, rule_key: str) -> str:
    # .NET report names retain the analyzed project and target framework as a label.
    prefix = f"{rule_key}-"
    if repository in {"csharpsquid", "vbnet"}:
        label = filename.removesuffix(".sarif").removeprefix(prefix)
        return f"{project} ({label})"
    return project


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
    old: OptionalSarifReport, new: OptionalSarifReport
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
    key: str, old_map: SarifReport, new_map: SarifReport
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
        build_rule_diff_for_file(
            path,
            base_sha,
            head_sha,
            source_cache,
            io,
        )
        for path in sorted(changed_files)
    ]
    return sorted(
        [rule_diff for rule_diff in diffs if rule_diff is not None],
        key=lambda diff: (diff.project, diff.repo, diff.rule_key),
    )


def build_rule_diff_for_file(
    path: str,
    base_sha: str,
    head_sha: str,
    source_cache: SourceCache,
    io: RulingDiffIO,
) -> RuleDiff | None:
    try:
        project, filename = parse_ruling_path(path, io.ruling_root)
    except ValueError as exc:
        logging.warning("Skipping unrecognized ruling path %s: %s", path, exc)
        return None
    old_report: OptionalSarifReport = io.load_sarif_at_ref(path, base_sha)
    new_report: OptionalSarifReport = io.load_sarif_at_ref(path, head_sha)
    file_diffs: list[IssueDiff] = diff_sarif_reports(old_report, new_report)
    if not file_diffs:
        return None
    reports = [report for report in (old_report, new_report) if report is not None]
    try:
        repository, rule_key = report_identity(path, reports)
    except ValueError as exc:
        logging.warning("Skipping ruling report %s: %s", path, exc)
        return None
    snippets: list[Snippet] = build_snippets_for_rule(
        project,
        file_diffs,
        source_cache,
        io,
    )
    return RuleDiff(
        project=report_project_label(project, filename, repository, rule_key),
        repo=repository,
        rule_key=rule_key,
        file_diffs=file_diffs,
        snippets=snippets,
        is_new_file=old_report is None,
        is_deleted_file=new_report is None,
    )
