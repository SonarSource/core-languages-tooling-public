# PVF Trigger

Composite action that, on a `/pvf` PR comment, resolves the candidate from the latest **Build** run
and dispatches the host workflow (`performance-validation.yml` by default). The candidate is a plugin
version by default, or the artifact named by `executable-artifact` when that input is set.

It is a composite action (not a reusable workflow) on purpose: it runs as steps inside the caller's
job, so it adds no workflow-nesting level and does not consume the GitHub 4-level reusable-workflow
budget already used by the PVF framework chain.

Internally it calls the [`pvf-comment`](../pvf-comment) parser action. When a `/pvf` command is found
it invokes the host workflow (`performance-validation.yml` by default) in the target-repo (caller by default).

`/pvf` runs all rules in light mode by default. Use `/pvf full` to run all rules in
full mode. Rule filters work in either mode, for example `/pvf S123` or `/pvf full S123`.
The action always forwards the parsed mode as `-f mode=light` or `-f mode=full`;
the host workflow must declare a `mode` input and forward it to PVF.

`/pvf --params key=value flag` hands scanner properties to the analyzers, see
[`pvf-comment`](../pvf-comment#analyzer-parameters). They are forwarded as
`-f extra-scanner-properties=<JSON object>` only when the comment has any, so a host workflow
that does not declare the input keeps working. A host workflow that does declare it passes it on
to the PVF `extra-scanner-properties` input. Use `required-permission`: the properties reach the
scanner of every sample project, so any commenter who can trigger `/pvf` can set them.

`/pvf --overrides artifactId:version` is forwarded the same way, as `-f baseline-overrides` and
`-f candidate-overrides`, and only for a side that received a value. A host workflow that does not
declare those inputs keeps working as long as the comment has no `--overrides`.

## Feedback on the comment

On a successful dispatch the triggering comment is reacted to with 👀. Otherwise the action replies on
the PR with the reason, e.g. a missing `candidate-version` artifact or, with `required-permission`
set, a commenter without enough access.

## Two variants

- **Same-repo (default):** the host workflow (`performance-validation.yml` by default) lives in the
  caller repo and publishes to the caller's own GitHub Pages.
- **Cross-repo:** a **public** analyzer repo dispatches into a separate dashboard-host repo.
  The dashboard-host runs the  benchmark and publishes to its Pages. 
  Set `target-repo`, `target-ref` and `dispatch-token`, plus `target-workflow` when the host
  workflow is not `performance-validation.yml`.

## Inputs

| Input | Description | Required | Default |
|-------|-------------|----------|---------|
| `comment` | Comment body to scan for a `/pvf` command | Yes | |
| `pr-number` | Pull request number the comment was posted on | Yes | |
| `build-workflow` | Filename of the build workflow that uploads the `candidate-version` artifact (or the artifact named by `executable-artifact` when set) | No | `build.yml` |
| `executable-artifact` | Name of a build artifact to validate instead of a plugin version. Empty ⇒ the `candidate-version` model. | No | `''` |
| `rule-prefixes` | Space-separated rule-key prefixes passed to the parser | No | `S` |
| `target-repo` | `owner/name` of the repo hosting the host workflow (`performance-validation.yml` by default). Cross-repo target for a gated dashboard. | No | current repo |
| `target-ref` | Ref to dispatch on in `target-repo`. Empty ⇒ the PR head ref (same-repo). Set to the target's default branch (e.g. `master`) for cross-repo. | No | `''` |
| `dispatch-token` | Token used **only** for the cross-repo dispatch (needs `actions:write` on `target-repo`). Empty ⇒ `github.token` (same-repo only). | No | `''` |
| `target-workflow` | Filename of the host workflow to dispatch in `target-repo`. Lets one host repo serve several analyzers via per-analyzer host workflows (e.g. `performance-validation-html.yml`). | No | `performance-validation.yml` |
| `baseline-version` | Forwarded as `-f baseline-version=<value>`, e.g. `DEV`. Only passed when set, so the host workflow default applies otherwise; the host workflow must declare the input. | No | `''` |
| `use-fast-run` | Forwarded as `-f use-fast-run=<value>` (`true`/`false`). Only passed when set; the host workflow must declare the input. | No | `''` |
| `required-permission` | Permission the commenter needs on the caller repo to dispatch: `read`, `write` or `admin`. Checked through the GitHub API, as an `author_association` gate in the caller also lets read-only organization members through. Empty ⇒ no check. | No | `''` |

On cross-repo dispatch the action additionally passes `-f analyzer-repo=<caller repo>` so the host
can post the dashboard link back onto the analyzer PR.

## Requirements

- **Same-repo:** the caller job grants `actions:write`, `contents:read` and `pull-requests:write`.
- **Cross-repo:** the caller job grants `actions:read`, `contents:read`, `pull-requests:write`, `id-token:write`,
  and provides a `dispatch-token` with `actions:write` on `target-repo`.
- **Candidate-version model (default):** the build workflow must upload a `candidate-version` artifact
  containing the deployed plugin version in `candidate-version.txt`.
- **Executable-artifact model (`executable-artifact` set):** the build workflow must upload an artifact
  with that name; the host workflow downloads it by run id (the action forwards `uploaded-executable-run-id`
  and `executable-artifact` instead of `candidate-version`).

## Development

Run these commands from `pvf-trigger/`.

```sh
python trigger.py --help
python -m unittest discover -v
```
