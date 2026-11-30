from __future__ import annotations

import json
import os
import subprocess
import unittest
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import call, patch

from trigger import TriggerError, WorkflowInputs, dispatch_workflow, main, trigger_pvf


REPO = "owner/analyzer"
PULL = json.dumps({"head": {"ref": "feature/pvf", "sha": "abc123"}, "title": "Faster checks: S123"})
PULL_CALL = call("api", f"repos/{REPO}/pulls/42")
PERMISSION_CALL = call("api", f"repos/{REPO}/collaborators/alice/permission", "--jq", ".permission")


class TriggerPvfTests(unittest.TestCase):
    def setUp(self) -> None:
        gh_patch = patch("trigger.run_gh")
        self.gh = gh_patch.start()
        self.addCleanup(gh_patch.stop)

    def test_dispatches_latest_available_candidate_version_on_pr_ref(self) -> None:
        download_dirs = []

        def gh(*args, **kwargs):
            if args == PULL_CALL.args:
                return PULL
            if args[0] == "api":
                return "300\n200\n100\n"
            if args[:2] == ("run", "download"):
                directory = Path(args[-1])
                download_dirs.append(directory)
                version_file = directory / "candidate-version.txt"
                if args[2] == "300":
                    version_file.write_text("stale", encoding="utf-8")
                    raise subprocess.CalledProcessError(1, "gh run download")
                self.assertEqual(args[2], "200")
                self.assertFalse(version_file.exists())
                version_file.write_bytes(b"1.2.3\n")
                return ""
            return "Dispatched\n"

        self.gh.side_effect = gh
        result = trigger_pvf(WorkflowInputs(REPO, "42", rules_request="S123,S456", mode="light"))

        self.assertEqual(result, "Dispatched\n")
        self.assertEqual(self.gh.call_args_list[0], PULL_CALL)
        self.assertEqual(self.gh.call_args_list[1], call(
            "api", f"repos/{REPO}/actions/workflows/build.yml/runs?head_sha=abc123&event=pull_request&per_page=10",
            "--jq", ".workflow_runs[].id",
        ))
        self.assertEqual(self.gh.call_args_list[2:4], [
            call("run", "download", run_id, "--repo", REPO, "-n", "candidate-version", "--dir", str(directory))
            for run_id, directory in zip(("300", "200"), download_dirs, strict=True)
        ])
        self.assertTrue(all(not directory.exists() for directory in download_dirs))
        self.gh.assert_called_with(
            "workflow", "run", "performance-validation.yml", "--repo", REPO, "--ref", "feature/pvf",
            "-f", "candidate-version=1.2.3", "-f", "rules-request=S123,S456", "-f", "mode=light",
            "-f", "pr-number=42", "-f", "run-description=Faster checks: S123", token="", merge_output=True,
        )

    @patch("trigger.sleep")
    def test_retries_permission_check_and_dispatches_executable_to_host(self, sleep_mock) -> None:
        self.gh.side_effect = [
            subprocess.CalledProcessError(1, "gh api"),
            "admin\n",
            PULL,
            "400\n300\n200\n100\n",
            subprocess.CalledProcessError(1, "gh api"),
            '{"artifacts": [{"name": "native", "expired": true}]}',
            '{"artifacts": [{"name": "native", "expired": false}]}',
            "Dispatched\n",
        ]
        inputs = WorkflowInputs(
            REPO, "42", build_workflow="native.yml", executable_artifact="native",
            target_repo="owner/host", target_ref="master", target_workflow="native-pvf.yml",
            dispatch_token="dispatch-token", baseline_version="DEV", use_fast_run="false",
            required_permission="write", comment_author="alice",
        )

        self.assertEqual(trigger_pvf(inputs), "Dispatched\n")
        sleep_mock.assert_called_once_with(5)
        self.assertEqual(self.gh.call_args_list, [
            PERMISSION_CALL, PERMISSION_CALL, PULL_CALL,
            call("api", f"repos/{REPO}/actions/workflows/native.yml/runs?head_sha=abc123&event=pull_request&per_page=10",
                 "--jq", ".workflow_runs[].id"),
            call("api", f"repos/{REPO}/actions/runs/400/artifacts?per_page=100"),
            call("api", f"repos/{REPO}/actions/runs/300/artifacts?per_page=100"),
            call("api", f"repos/{REPO}/actions/runs/200/artifacts?per_page=100"),
            call("workflow", "run", "native-pvf.yml", "--repo", "owner/host", "--ref", "master",
                 "-f", "uploaded-executable-run-id=200", "-f", "executable-artifact=native",
                 "-f", "rules-request=", "-f", "mode=", "-f", "pr-number=42", "-f", "run-description=Faster checks: S123",
                 "-f", f"analyzer-repo={REPO}", "-f", "baseline-version=DEV", "-f", "use-fast-run=false",
                 token="dispatch-token", merge_output=True),
        ])

    def test_denies_commenter_without_required_permission(self) -> None:
        self.gh.return_value = "read\n"
        with self.assertRaisesRegex(TriggerError, "/pvf needs write access .* alice has read access"):
            trigger_pvf(WorkflowInputs(REPO, "42", required_permission="write", comment_author="alice"))
        self.gh.assert_called_once_with(*PERMISSION_CALL.args)

    def test_fails_when_no_build_uploaded_the_candidate(self) -> None:
        self.gh.side_effect = [PULL, "300\n", subprocess.CalledProcessError(1, "gh run download")]
        with self.assertRaisesRegex(TriggerError, "No candidate-version artifact for abc123"):
            trigger_pvf(WorkflowInputs(REPO, "42"))
        self.assertEqual(self.gh.call_count, 3)

    def test_fails_when_downloaded_candidate_has_no_version_file(self) -> None:
        self.gh.side_effect = [PULL, "300\n200\n", ""]
        with self.assertRaisesRegex(TriggerError, "candidate-version artifact for abc123 is missing or empty"):
            trigger_pvf(WorkflowInputs(REPO, "42"))
        self.assertEqual(self.gh.call_count, 3)

    def test_requires_target_ref_for_cross_repo_dispatch(self) -> None:
        self.gh.side_effect = [PULL, "200\n", '{"artifacts": [{"name": "native", "expired": false}]}']
        with self.assertRaisesRegex(TriggerError, "target-ref is required for cross-repo dispatch to owner/host"):
            trigger_pvf(WorkflowInputs(REPO, "42", executable_artifact="native", target_repo="owner/host"))
        self.assertEqual(self.gh.call_count, 3)

    def test_checks_workflow_at_dispatch_ref_before_forwarding_extra_flags(self) -> None:
        inputs = WorkflowInputs(
            REPO, "42", target_repo="owner/host", target_ref="master", dispatch_token="dispatch-token",
            extra_tokens='["java","--fast","--"]',
        )
        flag = 'extra-flags=["--fast"]'
        missing = "::warning::Target workflow does not declare extra-flags. Dispatching without the extra flags.\n"
        unverified = "::warning::Could not verify extra-flags support. Dispatching with the extra flags.\n"
        for source, expected, warning in (
            ("on:\n  workflow_dispatch:\n    inputs:\n      extra-flags:\n        type: string", [flag], ""),
            ("'on': {workflow_dispatch: {inputs: {extra-flags: {}}}}", [flag], ""),
            ("on: workflow_dispatch", [], missing),
            ("on: {workflow_call: {inputs: {extra-flags: {}}}}", [], missing),
            ("on: [", [flag], unverified),
            ("name: Missing on", [flag], unverified),
            (subprocess.CalledProcessError(1, "gh workflow view"), [flag], unverified),
        ):
            with self.subTest(source=source), redirect_stdout(StringIO()) as output:
                self.gh.reset_mock()
                self.gh.side_effect = [source, "Dispatched\n"]

                dispatch_workflow(inputs, "feature/pvf", "Title", {"candidate-version": "1.2.3"})

                self.assertEqual(self.gh.call_args_list[0], call(
                    "workflow", "view", "performance-validation.yml", "--repo", "owner/host",
                    "--ref", "master", "--yaml", token="dispatch-token",
                ))
                fields = self.gh.call_args.args
                self.assertEqual([field for field in fields if field.startswith("extra-flags=")], expected)
                self.assertEqual(output.getvalue(), warning)

    def test_cli_writes_dispatch_failure_as_single_line_output(self) -> None:
        self.gh.side_effect = [
            PULL,
            "200\n",
            '{"artifacts": [{"name": "native", "expired": false}]}',
            subprocess.CalledProcessError(1, "gh workflow run", output="HTTP 422\nInvalid workflow\r\n"),
        ]
        reason = (
            f"{REPO} rejected the dispatch of performance-validation.yml on feature/pvf: "
            "HTTP 422 Invalid workflow"
        )
        with TemporaryDirectory() as directory, redirect_stderr(StringIO()) as stderr:
            output = Path(directory) / "output"
            with patch.dict(os.environ, {"GITHUB_OUTPUT": str(output), "DISPATCH_TOKEN": "cli-token"}):
                status = main(["--repository", REPO, "--pr-number", "42", "--executable-artifact", "native"])
            self.assertEqual(status, 1)
            self.assertEqual(stderr.getvalue(), f"{reason}\n")
            self.assertEqual(output.read_text(encoding="utf-8"), f"reason={reason}\n")
            self.assertEqual(self.gh.call_args.kwargs, {"token": "cli-token", "merge_output": True})


if __name__ == "__main__":
    unittest.main()
