from __future__ import annotations

from html import escape
from pathlib import PurePosixPath

from ruling_diff_core_lib.models_and_constants import (
    COMMENT_MARKER,
    COMMENT_SOFT_LIMIT,
    RuleDiff,
    Snippet,
)


def format_comment(rule_diffs: list[RuleDiff], *, review: str | None = None) -> str:
    if not rule_diffs:
        return "\n".join(
            [
                COMMENT_MARKER,
                "## Ruling Diff Summary",
                "",
                "No issue deltas detected."
            ]
        )
    comment = format_comment_header(rule_diffs)
    if review:
        if len(comment) + len(review) + 2 > COMMENT_SOFT_LIMIT:
            review = "AI review omitted because it exceeds the comment size limit."
        comment += review + "\n\n"
    return append_rule_sections_with_soft_limit(comment, rule_diffs)


def format_comment_header(rule_diffs: list[RuleDiff]) -> str:
    added = sum(len(diff.added_locations) for rule in rule_diffs for diff in rule.file_diffs)
    removed = sum(
        len(diff.removed_locations) for rule in rule_diffs for diff in rule.file_diffs
    )
    return "\n".join(
        [
            COMMENT_MARKER,
            "## Ruling Diff Summary",
            "",
            f"Detected changes in {len(rule_diffs)} rule sections: {removed} issues removed, {added} issues added.",
            "",
        ]
    )


def append_rule_sections_with_soft_limit(comment: str, rule_diffs: list[RuleDiff]) -> str:
    sections = [format_rule_section(rule_diff) for rule_diff in rule_diffs]
    accepted_sections: list[str] = []
    truncated_count = 0
    for index, section in enumerate(sections):
        candidate = comment + "\n\n".join(accepted_sections + [section])
        if len(candidate) > COMMENT_SOFT_LIMIT:
            truncated_count = len(sections) - index
            break
        accepted_sections.append(section)
    if accepted_sections:
        comment += "\n\n".join(accepted_sections)
    if truncated_count:
        comment = append_truncation_notice(comment, truncated_count, bool(accepted_sections))
    return comment


def append_truncation_notice(comment: str, count: int, has_sections: bool) -> str:
    separator = "\n\n" if has_sections else ""
    return (
        comment
        + separator
        + f"... and {count} more rules with changes (diff too large to display fully)"
    )


def format_rule_section(rule_diff: RuleDiff) -> str:
    lines = ["<details>", f"<summary>{format_rule_summary(rule_diff)}</summary>", ""]
    if not rule_diff.snippets:
        lines.append("No source snippets available for this rule.")
    else:
        for snippet in rule_diff.snippets:
            lines.append(format_snippet_block(snippet))
            lines.append("")
    lines.append("</details>")
    return "\n".join(lines)


def format_rule_summary(rule_diff: RuleDiff) -> str:
    removed = sum(len(diff.removed_locations) for diff in rule_diff.file_diffs)
    added = sum(len(diff.added_locations) for diff in rule_diff.file_diffs)
    repository = f" (<code>{escape(rule_diff.repo)}</code>)" if rule_diff.repo else ""
    summary_parts = [
        f"<b>{escape(rule_diff.rule_key)}</b>{repository} on <b>{escape(rule_diff.project)}</b>",
        f"{removed} issues removed, {added} issues added",
    ]
    if rule_diff.report_filename:
        summary_parts.append(f"<code>{escape(rule_diff.report_filename)}</code>")
    if rule_diff.is_new_file:
        summary_parts.append("new ruling file")
    if rule_diff.is_deleted_file:
        summary_parts.append("deleted ruling file")
    return " - ".join(summary_parts)


_FENCE_BY_EXT = {
    ".py": "python",
    ".java": "java",
    ".cs": "csharp",
    ".vb": "vbnet",
    ".js": "javascript",
    ".ts": "typescript",
    ".cpp": "cpp",
    ".c": "c",
    ".h": "cpp",
    ".go": "go",
    ".rb": "ruby",
    ".php": "php",
    ".kt": "kotlin",
    ".scala": "scala",
}


def _fence_language(file_path: str) -> str:
    """Get the appropriate markdown fence language for a file based on its extension."""
    return _FENCE_BY_EXT.get(PurePosixPath(file_path).suffix, "")


def format_snippet_block(snippet: Snippet) -> str:
    lang = _fence_language(snippet.file_path)
    lines = [format_snippet_header(snippet)]
    if snippet.location.message:
        lines.append(f"<pre>{escape(snippet.location.message)}</pre>")
    return "\n".join([*lines, f"```{lang}", snippet.body, "```"])


def format_snippet_header(snippet: Snippet) -> str:
    region = snippet.location
    for name in ("start_line", "start_column", "end_line", "end_column"):
        if getattr(region, name) < 0:
            raise ValueError(f"{name} must be non-negative for {snippet.file_path}")
    label = "Added" if snippet.change_kind == "added" else "Removed"
    location = "file-level" if snippet.location.start_line == 0 else f"line {snippet.location.start_line}"
    if region.start_column != 0:
        location += f", column {region.start_column}"
    if region.end_line not in (0, region.start_line):
        location += f" to line {region.end_line}"
    if region.end_column != 0:
        location += f", end column {region.end_column}"
    return f"**{label}** `{snippet.file_path}` ({location})"
