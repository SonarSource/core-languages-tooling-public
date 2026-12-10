# Prepare Ruling Artifact Action

Uploads generated ruling results as an `actual_*` artifact for
`ruling-update-and-notify`.

By default, the action selects exactly one generated-result directory:

| Layout | Maven | Gradle |
|--------|-------|--------|
| Public | `its/ruling/target/actual` | `its/ruling/build/actual` |
| Private | `private/its/ruling/target/actual` | `private/its/ruling/build/actual` |
| Python enterprise | `private/its-enterprise/ruling/target/actual` | `private/its-enterprise/ruling/build/actual` |

Set `actual-path` to use a different directory. Relative paths are resolved
from the workspace root (`GITHUB_WORKSPACE`), regardless of job-level
`defaults.run.working-directory`; absolute paths are also supported. When set,
this directory is used even if standard directories also exist.

Automatic discovery fails if none or several of these directories exist, and
the error lists the checked directories. The selected directory must contain
regular, non-symlink `.sarif` files. Each top-level project directory with a
result is a complete snapshot for that project. Projects without an artifact
keep their existing expectations. A test job whose expectations already match
its results does not need to upload an artifact.

The `empty-projects` input lists projects whose analysis finished and found no
issues. Use the directory names directly below `expected`, separated by spaces
or newlines. The action deletes old SARIF expectation files under these named
directories, even when the actual-results directory contains no files.

The calling workflow must check that analysis finished for every listed project.
Ruling tests can fail because old expectations contain issues that the analyzer
no longer reports. That is different from an analysis, build, setup, or interrupted
job error. Leave `empty-projects` unset for those errors. This action cannot tell
why a directory is empty. An empty directory without `empty-projects` is an error.

`ruling-empty-results` is a file that this action creates inside the artifact.
It is not an action input. Set `empty-projects` in the workflow; do not create or
configure `ruling-empty-results` yourself. The update action reads the names from
this file and deletes expectations only for those projects. It does not copy the
file into `expected`.

### Example: one project has no issues

Suppose `expected/my-project/php-S100.sarif` contains an old issue. Analysis of
`my-project` finishes and finds no issues, so `its/ruling/target/actual` exists
but contains no result files. After checking that analysis finished, use:

```yaml
- name: Upload empty results for my-project
  uses: SonarSource/core-languages-tooling-public/prepare-ruling-artifact@v1
  with:
    actual-path: its/ruling/target/actual
    empty-projects: my-project
```

The update action deletes `expected/my-project/php-S100.sarif` and any other
SARIF files under `expected/my-project`. It keeps other projects' expectations.
Do not use this configuration when the directory is empty because analysis failed.

### Example: two projects have no issues

After analysis finishes with no issues for both `project-a` and `project-b`, list
both directory names. Other projects can still have result files in `actual`.

```yaml
- name: Upload results and list projects with no issues
  uses: SonarSource/core-languages-tooling-public/prepare-ruling-artifact@v1
  with:
    actual-path: its/ruling/target/actual
    empty-projects: |
      project-a
      project-b
```

The update action deletes old SARIF files under `expected/project-a` and
`expected/project-b`. It also updates projects with SARIF files in the artifact.
Projects with neither result files nor an `empty-projects` entry keep their expectations.

The selected directory is uploaded directly, without copying or converting
files: a generated `actual/project/report.sarif` is stored as
`project/report.sarif` in the artifact, and `ruling-update-and-notify` copies it
to `expected/project/report.sarif`. The action installs uv with
`step-security/setup-uv` and uses it to provide Python 3.13.17; the calling
workflow does not need to set them up. The selector ignores the caller's uv
configuration and requires uv-managed Python.

## Why a Separate Action?

Ruling tests can run in separate jobs, which do not share generated files.
This action uploads those files for `ruling-update-and-notify` to consume later.

```yaml
- name: Ruling tests
  id: ruling
  continue-on-error: true
  run: ./gradlew :its:ruling:test
- name: Prepare ruling artifact
  id: prepare-ruling-artifact
  if: ${{ steps.ruling.outcome == 'failure' }}
  uses: SonarSource/core-languages-tooling-public/prepare-ruling-artifact@v1
  with:
    artifact-name: actual_${{ matrix.projects }}
- name: Fail on ruling test failure
  if: ${{ !cancelled() && steps.ruling.outcome == 'failure' && steps.prepare-ruling-artifact.outcome == 'success' }}
```

| Input | Required | Default | Purpose |
|-------|----------|---------|---------|
| `artifact-name` | No | `actual_ruling` | Use a distinct `actual_*` name when multiple jobs upload results. |
| `actual-path` | No | Automatic discovery | Directory containing generated ruling results. |
| `empty-projects` | No | Empty | Space- or newline-separated directory names below `expected` for projects whose analysis finished and found no issues. |

| Output | Purpose |
|--------|---------|
| `artifact-id` | ID of the uploaded artifact. |
| `artifact-url` | Link to the uploaded artifact, also printed as a notice and in the job summary. |

Use `artifact-url` to point to the exact uploaded artifact in diagnostic messages:

```yaml
- name: Prepare ruling artifact
  id: prepare-ruling-artifact
  if: ${{ steps.ruling.outcome == 'failure' }}
  uses: SonarSource/core-languages-tooling-public/prepare-ruling-artifact@v1
- name: Fail on ruling test failure
  if: ${{ !cancelled() && steps.ruling.outcome == 'failure' && steps.prepare-ruling-artifact.outcome == 'success' }}
  env:
    ARTIFACT_URL: ${{ steps.prepare-ruling-artifact.outputs.artifact-url }}
  run: |
    echo "Ruling tests failed. Actual results: ${ARTIFACT_URL}"
    exit 1
```

The `steps.prepare-ruling-artifact.outcome == 'success'` guard avoids printing a
misleading message when the artifact could not be uploaded; the job still fails
because of the failing `Prepare ruling artifact` step.

Run after the ruling test in each producer job. Invoke
`ruling-update-and-notify` in a downstream job after the producers finish; see
its README for a complete workflow. Jobs running in parallel must produce
results for disjoint projects, because the update job merges all artifacts.
