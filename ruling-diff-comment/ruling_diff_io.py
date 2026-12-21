from __future__ import annotations

import json
import logging
import re
import subprocess
from dataclasses import dataclass
from pathlib import Path
from tempfile import TemporaryDirectory
from time import monotonic, sleep

from ruling_diff_core_lib.sarif import parse_sarif_report
from ruling_diff_core_lib.models_and_constants import (
    COMMENT_MARKER,
    EXPECTED_RULING_ROOTS,
    PROJECT_SOURCE_OVERRIDES,
    OptionalSarifReport,
)

PVF_REQUEST = "Calling PVF because of ruling changes, to get a broader view of the PR impact:\n\n/pvf"
PVF_REQUESTED_MARKER = "<!-- ruling-pvf-requested -->"


RULING_SOURCES_SUBMODULE = "its/sources"
SOURCES_INTERNAL_RULING_ROOT = "private/its-enterprise/sources_internal_ruling"
SOURCES_INTERNAL_NAMESPACE_RULING_ROOT = (
    "private/its-enterprise/sources_internal_namespace_ruling"
)


class CommandError(RuntimeError):
    pass


class GitHubActionIO:
    def __init__(
        self,
        ruling_root: str | None = None,
        sources_root: str = RULING_SOURCES_SUBMODULE,
        project_encodings: dict[str, str] | None = None,
    ):
        self.ruling_root = ruling_root
        self.sources_root = sources_root
        self.project_encodings = dict(project_encodings or {})

    def load_sarif_at_ref(self, path: str, ref: str) -> OptionalSarifReport:
        return load_sarif_at_ref(path, ref)

    def resolve_source_path(self, project: str, file_path: str) -> str:
        if project == "project":
            return self._resolve_project_source_path(file_path)
        source_root = PROJECT_SOURCE_OVERRIDES.get(
            project, f"{self.sources_root}/{project}"
        )
        return f"{source_root}/{file_path.lstrip('/')}"

    def _resolve_project_source_path(self, file_path: str) -> str:
        clean_path = file_path.lstrip("/")
        primary_candidate = f"{self.sources_root}/{clean_path}"
        candidates = [primary_candidate]
        candidates.extend(
            self._with_direct_children_prefixes(self.sources_root, clean_path)
        )
        candidates.append(f"{SOURCES_INTERNAL_RULING_ROOT}/{clean_path}")
        candidates.append(f"{SOURCES_INTERNAL_NAMESPACE_RULING_ROOT}/{clean_path}")
        candidates.extend(
            self._with_direct_children_prefixes(
                SOURCES_INTERNAL_NAMESPACE_RULING_ROOT, clean_path
            )
        )
        for candidate in candidates:
            if Path(candidate).is_file():
                return candidate
        return primary_candidate

    def _with_direct_children_prefixes(self, root: str, file_path: str) -> list[str]:
        root_path = Path(root)
        if not root_path.is_dir():
            return []
        return [
            f"{root}/{child.name}/{file_path}"
            for child in sorted(root_path.iterdir(), key=lambda path: path.name)
            if child.is_dir() and not child.name.startswith(".")
        ]


def run_command(command: list[str]) -> str:
    result = subprocess.run(command, capture_output=True, text=True)
    if result.returncode != 0:
        raise CommandError(
            format_command_failure(
                command, result.stdout, result.stderr, result.returncode
            )
        )
    return result.stdout


def format_command_failure(
    command: list[str], stdout: str, stderr: str, returncode: int
) -> str:
    return (
        f"Command failed with exit code {returncode}: {' '.join(command)}\n"
        f"stdout: {stdout}\n"
        f"stderr: {stderr}"
    )


def run_gh_json(command: list[str]) -> dict | list:
    output = run_command(["gh", *command])
    try:
        return json.loads(output)
    except json.JSONDecodeError as exc:
        raise CommandError(f"Could not parse JSON from gh output: {exc}") from exc


def run_gh_paginated_items(endpoint: str, collection: str = "") -> list[dict]:
    command = ["gh", "api", "--paginate", endpoint]
    if collection:
        command.extend(["--jq", f".{collection}"])
    output = run_command(command)
    docs = parse_json_documents(output)
    items: list[dict] = []
    for doc in docs:
        if not isinstance(doc, list):
            raise CommandError("Unexpected response type while listing paginated items")
        for item in doc:
            if isinstance(item, dict):
                items.append(item)
    return items


def parse_json_documents(content: str) -> list[object]:
    decoder = json.JSONDecoder()
    index = 0
    documents: list[object] = []
    while index < len(content):
        while index < len(content) and content[index].isspace():
            index += 1
        if index >= len(content):
            break
        document, next_index = decoder.raw_decode(content, index)
        documents.append(document)
        index = next_index
    return documents


def get_changed_ruling_files(
    base_sha: str, head_sha: str, ruling_root: str | None = None
) -> list[str]:
    ruling_roots = (ruling_root,) if ruling_root is not None else EXPECTED_RULING_ROOTS
    output = run_command(
        [
            "git",
            "diff",
            "--name-only",
            f"{base_sha}...{head_sha}",
            "--",
            *(f"{root}/" for root in ruling_roots),
        ]
    )
    changed = [
        path
        for path in (line.strip() for line in output.splitlines())
        if is_ruling_report(path, ruling_root)
    ]
    return sorted(set(changed))


def is_ruling_report(path: str, ruling_root: str | None = None) -> bool:
    ruling_roots = (ruling_root,) if ruling_root is not None else EXPECTED_RULING_ROOTS
    return path.endswith(".sarif") and any(
        path.startswith(f"{root}/") for root in ruling_roots
    )


def _is_missing_at_ref(stderr: str) -> bool:
    return any(
        marker in stderr
        for marker in ("exists on disk, but not in", "does not exist in")
    )


def load_sarif_at_ref(path: str, ref: str) -> OptionalSarifReport:
    result = subprocess.run(
        ["git", "show", f"{ref}:{path}"], capture_output=True, text=True
    )
    if result.returncode != 0:
        if _is_missing_at_ref(result.stderr):
            return None
        raise CommandError(
            f"Failed to read file at ref: git show {ref}:{path}\nstdout: {result.stdout}\nstderr: {result.stderr}"
        )
    return parse_sarif_report(result.stdout, path, ref)



def get_existing_comment_id(pr_number: str, repository: str) -> str | None:
    comments = run_gh_paginated_items(
        f"repos/{repository}/issues/{pr_number}/comments?per_page=100"
    )
    for comment in comments:
        if COMMENT_MARKER in comment.get("body", ""):
            return str(comment["id"])
    return None


def has_pvf_request(body: str) -> bool:
    # Match the command token and separators accepted by pvf-comment.
    return any(re.match(r"^[ \t]*/pvf(?:[ ,\t]|$)", line) for line in body.splitlines())


@dataclass(frozen=True)
class PvfBuild:
    head_sha: str
    workflow: str = "build.yml"
    executable_artifact: str = ""
    wait_seconds: int = 120


def candidate_available(repository: str, build: PvfBuild) -> bool:
    runs = run_gh_paginated_items(
        f"repos/{repository}/actions/workflows/{build.workflow}/runs"
        f"?head_sha={build.head_sha}&event=pull_request&per_page=10",
        "workflow_runs",
    )
    # pvf-trigger currently checks the ten latest matching runs.
    for run in runs[:10]:
        artifacts = run_gh_paginated_items(
            f"repos/{repository}/actions/runs/{run['id']}/artifacts?per_page=100",
            "artifacts",
        )
        name = build.executable_artifact or "candidate-version"
        if not any(item.get("name") == name and item.get("expired") is False
                   for item in artifacts):
            continue
        if build.executable_artifact:
            return True
        with TemporaryDirectory() as directory:
            try:
                run_command([
                    "gh", "run", "download", str(run["id"]), "--repo", repository,
                    "-n", "candidate-version", "--dir", directory,
                ])
            except CommandError:
                continue
            version_file = Path(directory) / "candidate-version.txt"
            # pvf-trigger stops at the first successfully downloaded artifact,
            # including an invalid one; an older candidate cannot make it usable.
            return version_file.is_file() and bool(version_file.read_text(encoding="utf-8").strip())
    return False


def pvf_readiness_reason(pr_number: str, repository: str, build: PvfBuild | None) -> str | None:
    if build is None or not build.head_sha:
        return "PVF pending: the compared PR head SHA is required before requesting PVF."
    deadline = monotonic() + build.wait_seconds
    while True:
        pull = run_gh_json(["api", f"repos/{repository}/pulls/{pr_number}"])
        if pull["head"]["sha"] != build.head_sha:
            return "PVF pending: the PR head changed. Rerun the diff action for the current head."
        if candidate_available(repository, build):
            # Do not request a candidate for a head that moved while artifacts were read.
            pull = run_gh_json(["api", f"repos/{repository}/pulls/{pr_number}"])
            if pull["head"]["sha"] == build.head_sha:
                return None
            return "PVF pending: the PR head changed. Rerun the diff action for the current head."
        remaining = deadline - monotonic()
        if remaining <= 0:
            return ("PVF pending: no build candidate is available for the compared PR head. "
                    "Rerun the diff action after its Build artifact is available.")
        logging.info("Waiting for the PVF build candidate for %s", build.head_sha)
        sleep(min(10, remaining))


def prepare_pvf_request(body: str, comments: list[dict]) -> str:
    already_requested = any(
        has_pvf_request(comment.get("body") or "")
        or PVF_REQUESTED_MARKER in (comment.get("body") or "")
        for comment in comments
    )
    if already_requested:
        body = body.replace(PVF_REQUEST, "PVF was already requested for this PR.")
    if already_requested or PVF_REQUEST in body:
        body = f"{body}\n\n{PVF_REQUESTED_MARKER}"
    return body


def post_or_update_comment(
    pr_number: str, repository: str, body: str, *, trigger_pvf: bool = False,
    pvf_build: PvfBuild | None = None,
) -> None:
    comments = run_gh_paginated_items(
        f"repos/{repository}/issues/{pr_number}/comments?per_page=100"
    )
    prepared = prepare_pvf_request(body, comments)
    if trigger_pvf and PVF_REQUEST in prepared:
        reason = pvf_readiness_reason(pr_number, repository, pvf_build)
        if reason:
            body = body.replace(PVF_REQUEST, reason)
        else:
            # Another request can arrive during the bounded artifact wait.
            comments = run_gh_paginated_items(
                f"repos/{repository}/issues/{pr_number}/comments?per_page=100"
            )
    comment_id = next((str(comment["id"]) for comment in comments
                       if COMMENT_MARKER in (comment.get("body") or "")), None)
    if trigger_pvf or any(
        PVF_REQUESTED_MARKER in (comment.get("body") or "") for comment in comments
    ):
        body = prepare_pvf_request(body, comments)
    if comment_id is None:
        logging.info("Posting new ruling diff comment on PR #%s", pr_number)
        comment = run_gh_json(
            [
                "api",
                "--method",
                "POST",
                f"repos/{repository}/issues/{pr_number}/comments",
                "-f",
                f"body={body}",
            ]
        )
        comment_id = str(comment["id"])
    else:
        logging.info(
            "Updating existing ruling diff comment %s on PR #%s", comment_id, pr_number
        )
        run_command(
            [
                "gh",
                "api",
                "--method",
                "PATCH",
                f"repos/{repository}/issues/comments/{comment_id}",
                "-f",
                f"body={body}",
            ]
        )

    for reaction in ("+1", "laugh", "hooray", "confused", "eyes"):
        try:
            run_command(
                [
                    "gh",
                    "api",
                    "--method",
                    "POST",
                    f"repos/{repository}/issues/comments/{comment_id}/reactions",
                    "-f",
                    f"content={reaction}",
                ]
            )
        except CommandError as exc:
            logging.warning("Failed to add %s reaction: %s", reaction, exc)
