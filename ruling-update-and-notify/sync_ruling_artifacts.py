"""Copy downloaded ruling results into the selected expected directory.

The action merges ``actual_*`` artifacts into ``ARTIFACT_DIRECTORY``. Each
artifact contains the generated results relative to the actual directory, so
``project/report.sarif`` updates ``<expected-root>/project/report.sarif``. This
script validates the download, copies only regular SARIF files, and
removes the temporary directory. It replaces SARIF expectations only under
project directories named by incoming result paths or the empty-project marker.
For example, project/report.sarif replaces that project's old SARIF files;
other project directories remain unchanged. A later step commits the update
to the PR branch.
"""

from __future__ import annotations

import os
import re
import shutil
import sys
from pathlib import Path


RESULT_SUFFIX = ".sarif"
EMPTY_RESULTS_MARKER = "ruling-empty-results"
INVALID_EMPTY_MARKER = "Artifact has no valid empty marker"


def print_diagnostics() -> None:
    repository = os.environ.get("GITHUB_REPOSITORY", "")
    run_id = os.environ.get("GITHUB_RUN_ID", "")
    print("Diagnostic information:")
    print(f"  Run ID: {run_id}")
    print(f"  Workflow run URL: https://github.com/{repository}/actions/runs/{run_id}")
    for name in ("GITHUB_REPOSITORY", "GITHUB_EVENT_NAME", "GITHUB_REF", "GITHUB_SHA"):
        print(f"  {name}: {os.environ.get(name, '')}")
    print("Possible causes:")
    print("  1. No artifacts with pattern 'actual_*' were uploaded in previous jobs")
    print("  2. Artifacts expired or are not yet available")
    print("  3. Insufficient permissions to access artifacts")


def find_result_files(artifact_directory: Path) -> list[Path]:
    """Return regular SARIF files, relative to the artifact directory."""
    return sorted(
        relative_path
        for relative_path in (
            path.relative_to(artifact_directory) for path in artifact_directory.rglob("*")
        )
        if relative_path.suffix == RESULT_SUFFIX
        and not has_symlink(artifact_directory, relative_path)
        and (artifact_directory / relative_path).is_file()
    )


def has_symlink(root: Path, relative_path: Path) -> bool:
    """Whether the path or one of its parents below root is a symlink."""
    current = root
    for part in relative_path.parts:
        current = current / part
        if current.is_symlink():
            return True
    return False


def empty_projects(root: Path) -> set[str]:
    """Read the producer's explicit scope for projects with no results."""
    marker = root / EMPTY_RESULTS_MARKER
    if not marker.exists() and not marker.is_symlink():
        return set()
    if marker.is_symlink() or not marker.is_file() or marker.stat().st_size > 65536:
        raise RuntimeError(INVALID_EMPTY_MARKER)
    try:
        projects = set(marker.read_text(encoding="utf-8").splitlines())
    except UnicodeError as error:
        raise RuntimeError(INVALID_EMPTY_MARKER) from error
    if not projects or any(
        project in {".", ".."} or not re.fullmatch(r"[a-zA-Z0-9_.-]+", project)
        for project in projects
    ):
        raise RuntimeError(INVALID_EMPTY_MARKER)
    return projects


def validate_download(
    artifact_directory: Path, download_outcome: str
) -> tuple[list[tuple[Path, Path]], set[str]]:
    if download_outcome != "success":
        print_diagnostics()
        raise RuntimeError(f"Failed to download artifacts (outcome: {download_outcome})")
    if not artifact_directory.is_dir():
        print_diagnostics()
        raise RuntimeError("No artifacts were downloaded (directory does not exist)")
    if not any(artifact_directory.iterdir()):
        raise RuntimeError("Artifact directory is empty; no 'actual_*' artifacts found")
    isolated = sorted(
        child for child in artifact_directory.iterdir()
        if child.is_dir() and not child.is_symlink() and child.name.startswith("actual_")
    )
    roots = isolated or [artifact_directory]
    result_files = []
    covered_projects = set()
    for root in roots:
        files = find_result_files(root)
        declared_empty = empty_projects(root)
        if not files and not declared_empty:
            raise RuntimeError("Downloaded artifacts contain no regular SARIF result files or valid empty marker")
        covered_projects.update(declared_empty)
        covered_projects.update(path.parts[0] for path in files if len(path.parts) > 1)
        result_files.extend((root, relative_path) for relative_path in files)
    return result_files, covered_projects


def validate_destinations(
    expected_root: Path, result_files: list[tuple[Path, Path]]
) -> list[Path]:
    """Validate the complete destination tree before removing any expectations."""
    if not expected_root.is_dir():
        raise RuntimeError(f"Expected ruling directory does not exist: {expected_root}")
    if any(path.is_symlink() for path in (expected_root, *expected_root.parents)):
        raise RuntimeError(f"Refusing to write through a symlink: {expected_root}")
    existing_paths = list(expected_root.rglob("*"))
    if any(path.is_symlink() for path in existing_paths):
        raise RuntimeError(f"Refusing to write through a symlink: {expected_root}")
    incoming_paths = {relative_path for _, relative_path in result_files}
    for relative_path in incoming_paths:
        if any(parent in incoming_paths for parent in relative_path.parents):
            raise RuntimeError(f"Conflicting result paths: {relative_path}")
        destination = expected_root / relative_path
        if destination.exists() and not destination.is_file():
            raise RuntimeError(f"Result destination is not a regular file: {destination}")
        if any(parent.is_file() for parent in destination.parents):
            raise RuntimeError(f"Result parent is not a directory: {destination}")
    return existing_paths


def sync_artifacts(expected_root: Path, artifact_directory: Path, download_outcome: str) -> None:
    try:
        result_files, covered_projects = validate_download(artifact_directory, download_outcome)
        existing_paths = validate_destinations(expected_root, result_files)
        # Validate the entire download before removing expectations. Clear once so
        # disjoint artifacts do not erase each other's results.
        for path in existing_paths:
            if (
                path.suffix == RESULT_SUFFIX and path.is_file()
                and len(path.relative_to(expected_root).parts) > 1
                and path.relative_to(expected_root).parts[0] in covered_projects
            ):
                path.unlink()
        print(f"Copying {len(result_files)} result files into {expected_root}")
        for source_root, relative_path in result_files:
            destination = expected_root / relative_path
            destination.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(source_root / relative_path, destination)
    finally:
        if artifact_directory.is_dir():
            shutil.rmtree(artifact_directory)
    print("Artifact sync complete")


def main() -> int:
    print("::group::Syncing ruling artifacts")
    try:
        sync_artifacts(
            Path(os.environ["EXPECTED_ROOT"]),
            Path(os.environ["ARTIFACT_DIRECTORY"]),
            os.environ["DOWNLOAD_OUTCOME"],
        )
    except (OSError, RuntimeError) as error:
        print(f"::error::{error}", flush=True)
        return 1
    finally:
        print("::endgroup::")
    return 0


if __name__ == "__main__":
    sys.exit(main())
