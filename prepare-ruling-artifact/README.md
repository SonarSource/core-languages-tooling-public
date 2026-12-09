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
regular, non-symlink `.sarif` files or be empty. An empty directory tree receives
an empty `ruling-empty-results` marker so it can be uploaded. Nonempty directories
without SARIF files remain errors. The consumer uses the marker to distinguish
valid empty output from missing artifacts.

The combined artifacts must cover all current results for the selected expected
directory. Updating expectations removes SARIF files absent from that snapshot,
including every old SARIF expectation when all results are empty.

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
