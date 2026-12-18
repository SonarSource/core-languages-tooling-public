"""Regressions for SARIF identity and multi-language analyzer metadata."""
import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from dataclasses import replace
from unittest.mock import Mock, patch

import ruling_diff as cli
import ruling_diff_core as core
from ruling_diff_core_lib.sarif import parse_sarif_report
from ruling_diff_enhancer import enhance
from ruling_diff_enhancer.ruling_diff_inputs import prepare_inputs
from ruling_diff_io import GitHubActionIO


def sarif(rule_id="S1125", source="src/Example.cs", message="new"):
    return json.dumps({"runs": [{"results": [{
        "ruleId": rule_id, "message": {"text": message},
        "locations": [{"physicalLocation": {
            "artifactLocation": {"uri": source}, "region": {"startLine": 1},
        }}],
    }]}]})


def write_metadata(root, language, directory):
    folder = root / directory
    folder.mkdir()
    (folder / "sonarpedia.json").write_text(json.dumps({
        "languages": [language], "rules-metadata-path": "rules",
    }), encoding="utf-8")
    rules = folder / "rules"
    rules.mkdir()
    (rules / "S1125.json").write_text(json.dumps({"sqKey": "S1125", "title": language}), encoding="utf-8")
    (rules / "S1125.html").write_text(f"<p>{language} specification</p>", encoding="utf-8")


def build_diffs(filename="S1125-Akka-netstandard2.0.sarif", before=None, after=None):
    path = f"private/its/ruling/src/test/resources/expected/Akka.NET/{filename}"
    contents = {
        "base": parse_sarif_report(before, path, "base") if before is not None else None,
        "head": parse_sarif_report(after, path, "head") if after is not None else None,
    }
    action_io = GitHubActionIO()
    with patch.object(action_io, "load_sarif_at_ref", side_effect=lambda _, ref: contents[ref]), patch(
        "ruling_diff_core_lib.snippet_generation.Path.read_text", return_value="source code"
    ):
        return core.build_rule_diffs([path], "base", "head", action_io)


class SarifIdentityTests(unittest.TestCase):
    def test_dotnet_project_and_framework_are_labels_and_not_rule_identity(self):
        for filename in ("S1125-Akka-netstandard2.0.sarif", "S1125-Akka.Cluster-net9.0.sarif",
                         "S9999-misleading-net472.sarif", "arbitrary.sarif"):
            with self.subTest(filename=filename):
                rule, = build_diffs(filename, after=sarif())
                self.assertEqual((rule.repo, rule.rule_key), ("csharpsquid", "S1125"))
                self.assertIn("Akka.NET", rule.project)
                self.assertIn(filename.removesuffix(".sarif").removeprefix("S1125-"), rule.project)
        self.assertIn("Akka.NET (Akka-netstandard2.0)", core.format_comment(build_diffs(after=sarif())))

    def test_existing_layouts_and_legacy_keys_use_sarif_only(self):
        for filename, rule_id, source, expected in (
            ("java-S100.sarif", "java:S100", "src/A.java", ("java", "S100")),
            ("python-S100.sarif", "python:S100", "src/a.py", ("python", "S100")),
            ("pythonenterprise-S7471.sarif", "pythonenterprise:S7471", "a.py", ("pythonenterprise", "S7471")),
            ("python-LineLength.sarif", "python:LineLength", "a.py", ("python", "LineLength")),
            ("misleading-S9999.sarif", "python:python-ParsingError", "a.py", ("python", "python-ParsingError")),
            ("unrelated.sarif", "LineLength", "a.py", ("python", "LineLength")),
        ):
            with self.subTest(rule_id=rule_id):
                rule, = build_diffs(filename, after=sarif(rule_id, source))
                actual = (rule.repo, rule.rule_key)
                self.assertEqual(actual, expected)

    def test_empty_added_deleted_reports_get_identity_from_populated_side(self):
        empty = '{"runs": [{"results": []}]}'
        for before, after in ((None, sarif()), (sarif(), None), (empty, sarif()), (sarif(), empty)):
            with self.subTest(before=before, after=after):
                rule, = build_diffs(before=before, after=after)
                self.assertEqual(rule.rule_key, "S1125")
                self.assertEqual(rule.is_new_file, before is None)
                self.assertEqual(rule.is_deleted_file, after is None)
        self.assertEqual(build_diffs(before=empty, after=empty), [])
        self.assertEqual(build_diffs(after=empty), [])

    def test_missing_or_invalid_rule_ids_are_not_recovered_from_filename(self):
        for value in (None, "", 1, " S1125", "S1125 "):
            content = sarif(value)
            with self.subTest(value=value), self.assertRaisesRegex(ValueError, "ruleId"):
                build_diffs(after=content)

        document = json.loads(sarif())
        del document["runs"][0]["results"][0]["ruleId"]
        content = json.dumps(document)
        parsed = parse_sarif_report(content, "report.sarif", "head")
        self.assertEqual(parsed.rule_ids, set())
        self.assertEqual(len(parsed), 1)
        with self.assertLogs(level="WARNING") as logs:
            self.assertEqual(build_diffs(after=content), [])
        self.assertIn("Inconsistent or missing SARIF ruleId", logs.output[0])

        # One result without an ID does not prevent valid results in the same report being used.
        document = json.loads(sarif())
        missing_id_result = json.loads(sarif("S9999"))["runs"][0]["results"][0]
        del missing_id_result["ruleId"]
        document["runs"][0]["results"].append(missing_id_result)
        rule, = build_diffs(after=json.dumps(document))
        self.assertEqual(rule.rule_key, "S1125")
        self.assertEqual(len(rule.file_diffs[0].added_locations), 1)

    def test_mixed_rule_ids_and_changed_identity_are_skipped(self):
        document = json.loads(sarif())
        document["runs"].extend(json.loads(sarif("S9999"))["runs"])
        for before, after in ((None, json.dumps(document)), (sarif(), sarif("S9999", message="changed")),
                              (None, sarif("java:")), (None, sarif(":S1125"))):
            with self.subTest(before=before), self.assertLogs(level="WARNING"):
                self.assertEqual(build_diffs(before=before, after=after), [])

    def test_invalid_rule_keys_are_skipped_with_a_warning(self):
        for rule_id in ("S 1125", "S1125/Bad", "python:bad+key"):
            with self.subTest(rule_id=rule_id), self.assertLogs(level="WARNING") as logs:
                self.assertEqual(build_diffs(after=sarif(rule_id)), [])
            self.assertIn("Invalid SARIF ruleId", logs.output[0])

    def test_inconsistent_report_identity_does_not_stop_other_ruling_diffs(self):
        bad_path = "private/its/ruling/src/test/resources/expected/Akka.NET/bad.sarif"
        good_path = "private/its/ruling/src/test/resources/expected/Akka.NET/good.sarif"
        inconsistent = json.loads(sarif())
        inconsistent["runs"].extend(json.loads(sarif("S9999"))["runs"])
        reports = {
            (bad_path, "base"): None,
            (bad_path, "head"): parse_sarif_report(json.dumps(inconsistent), bad_path, "head"),
            (good_path, "base"): None,
            (good_path, "head"): parse_sarif_report(sarif(), good_path, "head"),
        }
        action_io = GitHubActionIO()
        with patch.object(
            action_io, "load_sarif_at_ref", side_effect=lambda path, ref: reports[(path, ref)]
        ), patch("ruling_diff_core_lib.snippet_generation.Path.read_text", return_value="source"):
            with self.assertLogs(level="WARNING") as logs:
                diffs = core.build_rule_diffs([bad_path, good_path], "base", "head", action_io)
        self.assertIn("Inconsistent or missing SARIF ruleId", logs.output[0])
        self.assertEqual([diff.rule_key for diff in diffs], ["S1125"])

    def test_metadata_language_uses_all_results_not_just_rendered_examples(self):
        document = json.loads(sarif())
        document["runs"].extend(json.loads(sarif(source="src/Example.vb"))["runs"])
        rule, = build_diffs(after=json.dumps(document))
        self.assertEqual(rule.repo, "unknown")
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            write_metadata(root, "CSH", "csharp")
            write_metadata(root, "VBNET", "vbnet")
            with self.assertRaisesRegex(ValueError, "Ambiguous metadata"):
                prepare_inputs(core.format_comment([rule]), root)

    def test_language_qualified_id_does_not_depend_on_source_or_report_names(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            write_metadata(root, "CSH", "first")
            write_metadata(root, "VBNET", "second")
            for repository, expected in (("csharpsquid", "CSH"), ("vbnet", "VBNET")):
                rule, = build_diffs("misleading-java-S9999.sarif", after=sarif(f"{repository}:S1125", "src/file"))
                inputs, = prepare_inputs(core.format_comment([rule]), root)
                self.assertEqual(inputs["metadata"]["json"]["title"], expected)

    def test_dotnet_end_to_end_enhancement_and_plain_diff_fallback(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            write_metadata(root, "CSH", "first")
            write_metadata(root, "VBNET", "second")
            for source, expected in (("src/A.cs", "CSH"), ("src/A.vb", "VBNET")):
                with self.subTest(source=source):
                    diffs = build_diffs(after=sarif(source=source))
                    plain = core.format_comment(diffs)
                    prediction = Mock(return_value={
                        "opinion": "negative", "confidence": "low", "summary": f"{expected} review",
                        "selected_examples": [{"example_id": "E1", "classification": "added_false_positive",
                                               "rationale": "The example is compliant."}],
                    })
                    with patch.dict(cli.os.environ, {"DSPY_MODEL": "test-model"}), patch.object(
                        cli, "has_api_key", return_value=True
                    ), patch.object(cli.Path, "cwd", return_value=root), patch.object(
                        enhance, "model_connection", return_value=("test-model", {})
                    ), patch.object(enhance, "create_predictor", return_value=prediction):
                        enhanced = cli.add_enhancer_review(plain, diffs)
                        self.assertIn(f"{expected} review", enhanced)
                        self.assertEqual(prediction.call_args.kwargs["rule_metadata"]["title"], expected)
                        self.assertEqual(prediction.call_args.kwargs["rule_key"], "S1125")
                        (root / ("first" if expected == "CSH" else "second") / "rules/S1125.html").unlink()
                        with self.assertLogs(level="WARNING"):
                            self.assertEqual(cli.add_enhancer_review(plain, diffs), plain)
                        # Restore the pair so the next language can exercise both configurations.
                        (root / ("first" if expected == "CSH" else "second") / "rules/S1125.html").write_text("rule", encoding="utf-8")

    def test_no_snippets_still_selects_language_from_full_report(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            write_metadata(root, "CSH", "first")
            write_metadata(root, "VBNET", "second")
            for source, expected in (("a.cs", "CSH"), ("a.vb", "VBNET")):
                rule, = build_diffs(after=sarif(source=source))
                inputs, = prepare_inputs(core.format_comment([replace(rule, snippets=[])]), root)
                self.assertEqual(inputs["metadata"]["json"]["title"], expected)

    def test_real_git_diff_to_enhanced_comment_for_both_dotnet_languages(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            write_metadata(root, "CSH", "first")
            write_metadata(root, "VBNET", "second")
            expected = root / "private/its/ruling/src/test/resources/expected/Samples"
            expected.mkdir(parents=True)
            sources = root / "sources/Samples"
            sources.mkdir(parents=True)
            for language in ("cs", "vb"):
                (sources / f"Example.{language}").write_text("example source", encoding="utf-8")
                (expected / f"S1125-Example-{language}-net9.0.sarif").write_text('{"runs": []}', encoding="utf-8")

            def git(*arguments):
                subprocess.run([
                    "git", "-c", "user.name=Test", "-c", "user.email=test@example.test",
                    "-c", "commit.gpgsign=false", "-c", "core.hooksPath=/dev/null", *arguments,
                ], cwd=root, check=True, capture_output=True, text=True)

            git("init")
            git("add", ".")
            git("commit", "-m", "base")
            for language in ("cs", "vb"):
                (expected / f"S1125-Example-{language}-net9.0.sarif").write_text(
                    sarif(source=f"Example.{language}"), encoding="utf-8",
                )
            git("add", ".")
            git("commit", "-m", "head")
            predictor = Mock(side_effect=lambda **change: {
                "opinion": "negative", "confidence": "low",
                "summary": f"{change['rule_metadata']['title']} review",
                "selected_examples": [{"example_id": "E1", "classification": "added_false_positive",
                                       "rationale": "The example is compliant."}],
            })
            previous_directory = Path.cwd()
            try:
                os.chdir(root)
                with patch.dict(cli.os.environ, {"DSPY_MODEL": "test-model"}), patch.object(
                    cli, "has_api_key", return_value=True
                ), patch.object(enhance, "model_connection", return_value=("test-model", {})), patch.object(
                    enhance, "create_predictor", return_value=predictor
                ):
                    comment = cli.generate_comment("HEAD~1", "HEAD", sources_root="sources")
            finally:
                os.chdir(previous_directory)
            self.assertIn("CSH review", comment)
            self.assertIn("VBNET review", comment)
            self.assertIn("Samples (Example-cs-net9.0)", comment)
            self.assertIn("Samples (Example-vb-net9.0)", comment)
            self.assertIn("example source", comment)
            self.assertEqual(predictor.call_count, 2)

    def test_same_language_duplicates_remain_ambiguous_and_wrong_language_is_missing(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            write_metadata(root, "CSH", "first")
            write_metadata(root, "CSH", "second")
            csharp_comment = core.format_comment(build_diffs(after=sarif()))
            vb_comment = core.format_comment(build_diffs(after=sarif(source="a.vb")))
            with self.assertRaisesRegex(ValueError, "Ambiguous metadata"):
                prepare_inputs(csharp_comment, root)
            with self.assertRaisesRegex(ValueError, "No HTML/JSON metadata pair"):
                prepare_inputs(vb_comment, root)


if __name__ == "__main__":
    unittest.main()
