# Ruling Update and Notify Action

Consumes ruling artifacts after test failures, commits the updated expectations
directly to the triggering PR branch, and posts a ruling diff comment. This
action only supports same-repository PR events.

## Example Usage

Keep test jobs read-only and publish their ruling artifacts from a separate
job with write permissions. Both jobs must check out the triggering PR's head
SHA, not GitHub's synthetic PR merge commit.

For `pull_request` workflows, the default `actions/checkout` ref is GitHub's
temporary merge commit. Its tree includes changes from the target branch, and
its head is not the PR head's. This action checks the last
commit for its auto-update marker and verifies that the checkout matches the
event's PR head SHA before committing ruling results. Set `ref` explicitly in
every job that invokes this action.

```yaml
name: Build

on:
  pull_request:

jobs:
  ruling:
    runs-on: ubuntu-latest
    permissions:
      contents: read
    outputs:
      ruling-failed: ${{ steps.ruling.outcome == 'failure' }}
    steps:
      - uses: actions/checkout@v4
        with:
          ref: ${{ github.event.pull_request.head.sha }}
          fetch-depth: 0

      - name: Set up JDK
        uses: actions/setup-java@v4
        with:
          java-version: '17'
          distribution: 'temurin'

      - name: Run ruling tests
        id: ruling
        continue-on-error: true
        run: mvn clean test -Pruling

      - name: Prepare ruling artifact
        if: ${{ always() && steps.ruling.outcome == 'failure' }}
        uses: SonarSource/core-languages-tooling-public/prepare-ruling-artifact@v1

  ruling-update-notify:
    needs: ruling
    if: >-
      always() && needs.ruling.result == 'success' &&
      github.event.pull_request.head.repo.full_name == github.repository
    runs-on: ubuntu-latest
    permissions:
      contents: write
      pull-requests: write
    steps:
      - uses: actions/checkout@v4
        with:
          ref: ${{ github.event.pull_request.head.sha }}
          fetch-depth: 0

      - name: Update ruling and notify
        uses: SonarSource/core-languages-tooling-public/ruling-update-and-notify@v1
        with:
          ruling-failed: ${{ needs.ruling.outputs.ruling-failed }}
```

## Inputs

| Input | Description | Required |
|-------|-------------|----------|
| `ruling-failed` | Whether the ruling test failed (`true` or `false`) | Yes |

The PR number, head branch, and tested head SHA come from the event. Fork PRs,
push events, and other events without PR context are rejected. Only invoke this
action for same-repository PRs, as in the example above.

When ruling tests fail, the action detects exactly one of these layouts:

| Expectations directory | Sources directory |
|------------------------|-------------------|
| `its/ruling/src/test/resources/expected` | `its/sources` |
| `private/its/ruling/src/test/resources/expected` | `private/its/sources` |
| `private/its-enterprise/ruling/src/test/resources/expected` | `private/its-enterprise/sources_ruling` |

Missing or ambiguous expectation directories are errors. Passing tests do not
require a ruling directory or artifacts.

## Artifacts

Test jobs upload `actual_*` artifacts using `prepare-ruling-artifact`. The
update job merges all of them into one ruling update. Producers must write
disjoint project paths, or choose one platform as the source for overlapping
projects.

Each artifact contains `.sarif` result files relative to its `actual`
directory, for example `project/report.sarif`. The action copies these files
into the detected `expected` directory. Other files and symlinks are ignored,
and non-SARIF expectation files are kept. For each top-level project directory
represented by SARIF results, the action removes its old SARIF expectations
before copying the combined results for that project. This deletes stale rules
while preserving projects absent from the artifacts. For example, a test job
whose results already match its expectations might not upload an artifact.
Its expectations stay unchanged, as do PR-analysis results absent from the artifacts. Each uploaded
project must contain all its current results. Root-level SARIF files are copied
without clearing other files.

A project with no SARIF result files keeps its existing expectations. This
includes a project whose last reported issue disappears. This case is not
supported by this action.

Missing downloads, failed downloads, and artifacts without SARIF results fail
before expectations change. Symlinks in the expected path and conflicting
artifact paths also cause an error before expectations change.

## Behavior

1. Validates the failure flag and same-repository PR context.
2. If tests passed, does nothing further.
3. If the last commit carries the auto-update marker, skips the update to
   prevent loops.
4. Downloads ruling artifacts and syncs them into the detected expectations.
5. Verifies that the checkout and remote branch still match the triggering
   PR head SHA. Stale runs fail instead of applying old results to newer code.
6. Uses a temporary worktree to commit only ruling changes with the bot
   identity. The caller's checkout and unrelated changes remain untouched.
7. Pushes the commit directly to the PR branch with an explicit expected-SHA
   lease. The new commit extends the verified PR head; the push fails if the
   remote tip no longer matches, including after an advance, rewind, or branch
   deletion. Push failures report the branch, expected SHA, and Git's rejection
   message. No differences means no commit or push.
8. Posts or updates the ruling diff comment on the original PR, comparing
   the previous head with the newly pushed ruling commit. The comment includes
   the temporary review-time survey and its preset reaction choices.

The action never creates update branches or additional PRs, and does not
manage or close existing PRs.

## Outputs

| Output | Description |
|--------|-------------|
| `has-differences` | `true` when a ruling update was committed and pushed; otherwise `false` |
| `update-sha` | SHA pushed to the PR branch, or empty when no commit was pushed |

## Requirements

- The `gh` CLI must be available on the runner.
- The caller must check out `github.event.pull_request.head.sha` in both
  the test and update jobs and upload `actual_*` artifacts on ruling failures.
- The update job needs `contents: write` and `pull-requests: write`
  permissions, with authenticated Git push access supplied by checkout.
- The action installs uv 0.13.9 when a ruling update is needed and uses it to
  provide Python 3.13.17 for its scripts. The scripts ignore the caller's uv
  configuration and require uv-managed Python.

GitHub's built-in `GITHUB_TOKEN` does not trigger push workflows, and PR
synchronization workflows caused by it can require manual approval. If the
ruling commit must trigger unattended CI, configure checkout with an
appropriately scoped GitHub App token or PAT instead. See GitHub's
[workflow triggering documentation](https://docs.github.com/en/actions/how-tos/writing-workflows/choosing-when-your-workflow-runs/triggering-a-workflow).
This action does not dispatch or rerun workflows itself.

## Implementation

- `find_ruling_directory.py` detects the expectation and source paths.
- `sync_ruling_artifacts.py` copies downloaded artifacts.
- `commit_ruling_update.py` handles the Git operations and publishes the
  before/after commit SHAs used by the ruling diff comment.

## License

Copyright 2024-2025 SonarSource SA.

## Project source encodings

Set `project-encodings` to a JSON object whose keys are the exact ruling project
keys (the directories below `expected`) and whose values are Python text encoding
names. For example:

```yaml
with:
  project-encodings: '{"legacy-project": "windows-1252", "modern-project": "utf-8"}'
```

Unspecified projects use UTF-8. For root-level reports, use the key `project`.
The update action forwards this input to the diff comment action. Local previews
accept the same JSON with `--project-encodings`.
Invalid configuration fails with an argument diagnostic. If a source file cannot
be decoded, the action logs its path and encoding and shows an unavailable-source
placeholder. Other snippets remain available. Source files are never rewritten
or transcoded.

## Automatic PVF requests

Set `trigger-pvf: 'true'` only in repositories already onboarded to PVF.
The default is `'false'`. When ruling issue deltas exist, the diff comment
includes an explanation followed by a standalone `/pvf` command.
A `negative` or `very_negative` AI opinion suppresses the command and adds:
`Some changes need to be investigated before triggering PVF.`
If AI review is disabled or unavailable, the opt-in request is still allowed.

The action reads all pages of PR comments before posting. An existing valid
command prevents another request. Later updates remove the automatic command
and retain a hidden marker to prevent repeated requests on subsequent runs.
The marker records a request, not a successful PVF run. Concurrent action runs
must be serialized by the calling workflow to prevent simultaneous requests.

The optional `github-token` input controls the token used to post the diff
comment. Its default is `${{ github.token }}`. To trigger the PVF comment
workflow, pass an existing appropriately scoped GitHub App token or PAT:

```yaml
with:
  ruling-failed: ${{ needs.ruling.outputs.ruling-failed }}
  trigger-pvf: 'true'
  github-token: ${{ secrets.PVF_COMMENT_TOKEN }}
```

The token must permit PR comment writes and reactions. Configure the caller's
secret using the repository's credential process. This input does not change
checkout or Git push authentication. The built-in token cannot trigger the PVF
comment workflow. Enabling the input alone does not onboard a repository.

### Wait for the current head's build candidate

The automatic request waits for the exact compared PR head to have a usable
PVF candidate. This matters after `ruling-update-and-notify` pushes a new ruling
commit: the previous head's build is not a candidate for that new head.

| Input | Default | Meaning |
|-------|---------|---------|
| `pvf-build-workflow` | `build.yml` | The same workflow configured as `build-workflow` in `pvf-trigger` |
| `pvf-executable-artifact` | Empty | The same executable artifact configured in `pvf-trigger`; empty uses `candidate-version` |
| `pvf-wait-seconds` | `120` | Maximum polling wait, from `0` to `600` seconds |

The comment token needs Actions read access to inspect and download candidate
artifacts. The action checks pull-request runs for the exact head SHA, ignores
expired artifacts, and requires nonempty `candidate-version.txt` content for the
version model. It rechecks the PR head before adding the command.

The candidate artifact must be uploaded independently of this waiting job.
Do not enable a wait when the candidate upload depends on this job finishing.
A caller's concurrency cancellation can also interrupt the wait. Configure the
workflow so that the comment job can complete when a ruling commit starts a new
build. The action does not dispatch builds or guarantee a later automatic retry.

If the wait expires or the PR head changes, the diff comment says `PVF pending`
and contains neither a new command nor a new request marker. After the build
artifact is available, rerun `ruling-diff-comment` with the current head SHA,
`trigger-pvf: 'true'`, the matching build settings, and the original base SHA
that includes the ruling changes. Rerun the diff action directly: the update
action's loop guard can skip an already generated ruling commit.
