from __future__ import annotations

import os
import re
import sys
from pathlib import Path


RESULT_SUFFIX = ".sarif"
EMPTY_RESULTS_MARKER = "ruling-empty-results"
DEFAULT_ACTUAL_ROOTS = (
    Path("its/ruling/target/actual"),
    Path("private/its/ruling/target/actual"),
    Path("private/its-enterprise/ruling/target/actual"),
    Path("its/ruling/build/actual"),
    Path("private/its/ruling/build/actual"),
    Path("private/its-enterprise/ruling/build/actual"),
)


def select_actual_root(configured_actual_root: str | None = None) -> Path:
    if configured_actual_root:
        root = Path(configured_actual_root)
        if not root.is_absolute():
            root = Path(os.environ["GITHUB_WORKSPACE"]) / root
        if not root.is_dir():
            raise ValueError(f"Configured actual-path is not a directory: {root}")
        return root

    candidates = [root for root in DEFAULT_ACTUAL_ROOTS if root.is_dir()]
    checked_roots = ", ".join(str(root) for root in DEFAULT_ACTUAL_ROOTS)
    if len(candidates) > 1:
        found_roots = ", ".join(str(root) for root in candidates)
        raise ValueError(
            f"Multiple generated ruling directories found: {found_roots}. "
            f"Expected exactly one of: {checked_roots}"
        )
    if not candidates:
        raise ValueError(f"No generated ruling directory found. Checked: {checked_roots}")
    return candidates[0]


def has_result_files(root: Path) -> bool:
    return any(
        path.suffix == RESULT_SUFFIX and path.is_file() and not path.is_symlink()
        for path in root.rglob("*")
    )


def main() -> int:
    if not re.fullmatch(r"actual_[a-zA-Z0-9_.-]+", os.environ["ARTIFACT_NAME"]):
        raise ValueError(
            "artifact-name must begin with actual_ and contain only letters, numbers, _, ., or -"
        )

    actual_root = select_actual_root(os.environ.get("ACTUAL_PATH"))
    empty_project_names = set(os.environ.get("EMPTY_PROJECTS", "").split())
    if any(
        project in {".", ".."} or not re.fullmatch(r"[a-zA-Z0-9_.-]+", project)
        for project in empty_project_names
    ):
        raise ValueError("empty-projects must contain top-level project names")
    if not has_result_files(actual_root) and (
        not empty_project_names or any(
            path.is_symlink() or not path.is_dir() for path in actual_root.rglob("*")
        )
    ):
        raise ValueError(f"No generated ruling SARIF files found in {actual_root}")
    if empty_project_names:
        # Upload explicit scope because artifact archives omit empty directories.
        # Empty output alone does not prove that a project completed analysis.
        with (actual_root / EMPTY_RESULTS_MARKER).open("x", encoding="utf-8") as marker:
            marker.write("\n".join(sorted(empty_project_names)) + "\n")

    # The directory is uploaded as is: actual/project/report.sarif is stored
    # as project/report.sarif in the artifact.
    with Path(os.environ["GITHUB_OUTPUT"]).open("a", encoding="utf-8") as output:
        output.write(f"path={actual_root}\n")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (OSError, ValueError) as error:
        print(f"::error::{error}", file=sys.stderr)
        sys.exit(1)
