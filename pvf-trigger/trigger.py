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
import yaml

PERMISSION_RANK = {"read": 1, "write": 2, "admin": 3}
DEFAULT_TARGET_WORKFLOW = "performance-validation.yml"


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
    extra_tokens: str = "[]"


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
        except (subprocess.CalledProcessError, json.JSONDecodeError, KeyError):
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


def workflow_declares_parameter(source: str, parameter: str) -> bool:
    # BaseLoader keeps the unquoted workflow key "on" as a string.
    workflow = yaml.load(source, Loader=yaml.BaseLoader)
    if not isinstance(workflow, dict) or "on" not in workflow:
        raise ValueError("Expected a workflow with an on key")
    events = workflow["on"]
    dispatch = events.get("workflow_dispatch") if isinstance(events, dict) else None
    inputs = dispatch.get("inputs") if isinstance(dispatch, dict) else None
    return isinstance(inputs, dict) and parameter in inputs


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

    flags = [token for token in json.loads(inputs.extra_tokens) if token.startswith("--") and len(token) > 2]
    if flags:
        try:
            source = run_gh(
                "workflow", "view", workflow, "--repo", repository, "--ref", ref, "--yaml",
                token=inputs.dispatch_token,
            )
            declares_flags = workflow_declares_parameter(source, "extra-flags")
        except (subprocess.CalledProcessError, OSError, ValueError, yaml.YAMLError):
            print("::warning::Could not verify extra-flags support. Dispatching with the extra flags.")
            declares_flags = True
        if declares_flags:
            fields["extra-flags"] = json.dumps(flags, ensure_ascii=False, separators=(",", ":"))
        else:
            print("::warning::Target workflow does not declare extra-flags. Dispatching without the extra flags.")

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
    parser = argparse.ArgumentParser(description="Resolve the PR's build candidate and dispatch PVF.")
    parser.add_argument("--repository", required=True)
    parser.add_argument("--pr-number", required=True)
    parser.add_argument("--rules-request", default="")
    parser.add_argument("--mode", default="")
    parser.add_argument("--extra-tokens", default="[]")
    parser.add_argument("--build-workflow", default="build.yml")
    parser.add_argument("--executable-artifact", default="")
    parser.add_argument("--target-repo", default="")
    parser.add_argument("--target-ref", default="")
    parser.add_argument("--target-workflow", default=DEFAULT_TARGET_WORKFLOW)
    parser.add_argument("--baseline-version", default="")
    parser.add_argument("--use-fast-run", default="")
    parser.add_argument("--required-permission", default="")
    parser.add_argument("--comment-author", default="")
    args = parser.parse_args(argv)
    inputs = WorkflowInputs(**vars(args), dispatch_token=os.environ.get("DISPATCH_TOKEN", ""))

    try:
        output = trigger_pvf(inputs)
    except (TriggerError, OSError, ValueError) as error:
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
