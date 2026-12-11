from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path
from tempfile import TemporaryDirectory
from time import sleep


PERMISSION_RANK = {"read": 1, "write": 2, "admin": 3}
DEFAULT_TARGET_WORKFLOW = "performance-validation.yml"
NO_SCANNER_PROPERTIES = "", "{}"


@dataclass(frozen=True)
class WorkflowInputs:
    repository: str
    pr_number: str
    rules_request: str = ""
    mode: str = ""
    build_workflow: str = "build.yml"
    executable_artifact: str = ""
    target_repo: str = ""
    target_ref: str = ""
    dispatch_token: str = field(default="", repr=False)
    target_workflow: str = DEFAULT_TARGET_WORKFLOW
    baseline_version: str = ""
    use_fast_run: str = ""
    required_permission: str = ""
    comment_author: str = ""
    extra_scanner_properties: str = ""
    baseline_overrides: str = ""
    candidate_overrides: str = ""


class TriggerError(Exception):
    pass


def run_gh(*args: str, token: str = "", merge_output: bool = False) -> str:
    result = subprocess.run(
        ["gh", *args],
        env={**os.environ, "GH_TOKEN": token} if token else None,
        check=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT if merge_output else subprocess.PIPE,
        encoding="utf-8",
        errors="replace",
    )
    return result.stdout


def check_permission(inputs: WorkflowInputs) -> None:
    required = inputs.required_permission
    if not required:
        return
    if required not in PERMISSION_RANK:
        raise TriggerError(f"required-permission must be read, write or admin, got {required}")

    endpoint = f"repos/{inputs.repository}/collaborators/{inputs.comment_author}/permission"
    for attempt in range(3):
        try:
            permission = run_gh("api", endpoint, "--jq", ".permission").rstrip("\n")
            break
        except subprocess.CalledProcessError:
            if attempt < 2:
                sleep(5)
    else:
        permission = ""

    if not permission:
        raise TriggerError(f"Could not look up the permission of {inputs.comment_author} on {inputs.repository}")
    if PERMISSION_RANK.get(permission, 0) < PERMISSION_RANK[required]:
        raise TriggerError(
            f"/pvf needs {required} access to {inputs.repository}, "
            f"{inputs.comment_author} has {permission} access"
        )


def list_build_runs(inputs: WorkflowInputs, head_sha: str) -> list[str]:
    endpoint = (
        f"repos/{inputs.repository}/actions/workflows/{inputs.build_workflow}/runs"
        f"?head_sha={head_sha}&event=pull_request&per_page=10"
    )
    try:
        return run_gh("api", endpoint, "--jq", ".workflow_runs[].id").split()
    except subprocess.CalledProcessError as error:
        raise TriggerError(f"Failed to list {inputs.build_workflow} runs for {head_sha}") from error


def find_executable_run(inputs: WorkflowInputs, head_sha: str, run_ids: list[str]) -> str:
    for run_id in run_ids:
        endpoint = f"repos/{inputs.repository}/actions/runs/{run_id}/artifacts?per_page=100"
        try:
            artifacts = json.loads(run_gh("api", endpoint))["artifacts"]
        except Exception:
            # If anything fails when retrieving the artifact, just skip it
            continue
        if any(
            artifact.get("name") == inputs.executable_artifact and artifact.get("expired") is False
            for artifact in artifacts
        ):
            return run_id
    raise TriggerError(f"No {inputs.executable_artifact} artifact for {head_sha}; wait for Build to finish")


def read_candidate_version(inputs: WorkflowInputs, head_sha: str, run_ids: list[str]) -> str:
    for run_id in run_ids:
        with TemporaryDirectory() as directory:
            try:
                run_gh(
                    "run", "download", run_id, "--repo", inputs.repository,
                    "-n", "candidate-version", "--dir", directory,
                )
            except subprocess.CalledProcessError:
                continue

            version_file = Path(directory) / "candidate-version.txt"
            version = version_file.read_bytes().decode("utf-8") if version_file.is_file() else ""
            if not version:
                raise TriggerError(f"candidate-version artifact for {head_sha} is missing or empty")
            return version.rstrip("\n")
    raise TriggerError(f"No candidate-version artifact for {head_sha}; wait for Build to finish")


def dispatch_workflow(
    inputs: WorkflowInputs, head_ref: str, title: str, candidate: dict[str, str],
) -> str:
    repository = inputs.target_repo or inputs.repository
    workflow = inputs.target_workflow or DEFAULT_TARGET_WORKFLOW
    ref = inputs.target_ref or head_ref
    fields = {
        **candidate,
        "rules-request": inputs.rules_request,
        "mode": inputs.mode,
        "pr-number": inputs.pr_number,
        "run-description": title,
    }
    if repository != inputs.repository:
        if not inputs.target_ref:
            raise TriggerError(
                f"target-ref is required for cross-repo dispatch to {repository}; "
                "set it to the host repo default branch (e.g. master)"
            )
        fields["analyzer-repo"] = inputs.repository
    if inputs.baseline_version:
        fields["baseline-version"] = inputs.baseline_version
    if inputs.use_fast_run:
        fields["use-fast-run"] = inputs.use_fast_run
    if inputs.extra_scanner_properties.strip() not in NO_SCANNER_PROPERTIES:
        fields["extra-scanner-properties"] = inputs.extra_scanner_properties
    if inputs.baseline_overrides.strip():
        fields["baseline-overrides"] = inputs.baseline_overrides
    if inputs.candidate_overrides.strip():
        fields["candidate-overrides"] = inputs.candidate_overrides

    args = ["workflow", "run", workflow, "--repo", repository, "--ref", ref]
    for name, value in fields.items():
        args.extend(("-f", f"{name}={value}"))
    try:
        return run_gh(*args, token=inputs.dispatch_token, merge_output=True)
    except subprocess.CalledProcessError as error:
        detail = (error.stdout or "").rstrip("\r\n")
        raise TriggerError(f"{repository} rejected the dispatch of {workflow} on {ref}: {detail}") from error


def trigger_pvf(inputs: WorkflowInputs) -> str:
    check_permission(inputs)
    try:
        pull = json.loads(run_gh("api", f"repos/{inputs.repository}/pulls/{inputs.pr_number}"))
    except subprocess.CalledProcessError as error:
        raise TriggerError(f"Failed to read PR #{inputs.pr_number} in {inputs.repository}") from error

    head_sha = pull["head"]["sha"]
    run_ids = list_build_runs(inputs, head_sha)
    if inputs.executable_artifact:
        candidate = {
            "uploaded-executable-run-id": find_executable_run(inputs, head_sha, run_ids),
            "executable-artifact": inputs.executable_artifact,
        }
    else:
        candidate = {"candidate-version": read_candidate_version(inputs, head_sha, run_ids)}
    return dispatch_workflow(inputs, pull["head"]["ref"], pull["title"], candidate)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Resolve the PR's build candidate and dispatch PVF.",
                                     argument_default=argparse.SUPPRESS)
    parser.add_argument("--repository", required=True)
    parser.add_argument("--pr-number", required=True)
    parser.add_argument("--rules-request")
    parser.add_argument("--mode")
    parser.add_argument("--build-workflow")
    parser.add_argument("--executable-artifact")
    parser.add_argument("--target-repo")
    parser.add_argument("--target-ref")
    parser.add_argument("--target-workflow")
    parser.add_argument("--baseline-version")
    parser.add_argument("--use-fast-run")
    parser.add_argument("--required-permission")
    parser.add_argument("--comment-author")
    parser.add_argument("--extra-scanner-properties")
    parser.add_argument("--baseline-overrides")
    parser.add_argument("--candidate-overrides")
    args = parser.parse_args(argv)
    inputs = WorkflowInputs(**vars(args), dispatch_token=os.environ.get("DISPATCH_TOKEN", ""))

    try:
        output = trigger_pvf(inputs)
    except Exception as error:
    # We want to catch any exception to surface them to the user
        reason = " ".join(str(error).splitlines())
        print(reason, file=sys.stderr)
        if github_output := os.environ.get("GITHUB_OUTPUT"):
            with Path(github_output).open("a", encoding="utf-8") as output_file:
                output_file.write(f"reason={reason}\n")
        return 1
    print(output.rstrip("\n"))
    return 0


if __name__ == "__main__":
    sys.exit(main())
