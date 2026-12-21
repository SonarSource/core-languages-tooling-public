"""Regressions for rules taken from SARIF ruleId and multi-language analyzer metadata."""
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import ruling_diff as cli
import ruling_diff_core as core
from ruling_diff_core_lib.sarif import parse_sarif_report
from ruling_diff_enhancer import enhance
from ruling_diff_enhancer.rendering import format_reviewed_comment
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


def sarif_with(*documents):
    return json.dumps({"runs": [run for document in documents for run in json.loads(document)["runs"]]})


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
    def test_report_filename_does_not_affect_rule_or_project(self):
        for filename in ("S1125-Akka-netstandard2.0.sarif", "S9999-misleading-net472.sarif",
                         "java-S100.sarif", "arbitrary.sarif"):
            with self.subTest(filename=filename):
                rule, = build_diffs(filename, after=sarif())
                self.assertEqual((rule.repo, rule.rule_key, rule.project), ("", "S1125", "Akka.NET"))
        self.assertIn("<b>S1125</b> on <b>Akka.NET</b>", core.format_comment(build_diffs(after=sarif())))

    def test_report_filenames_distinguish_same_rule_and_project(self):
        filenames = ("S9999-first-net472.sarif", "unrelated-second-netstandard2.0.sarif")
        rules = [build_diffs(filename, after=sarif())[0] for filename in filenames]

        for render in (core.format_comment, lambda diffs: format_reviewed_comment(diffs, [])):
            with self.subTest(renderer=render):
                comment = render(rules)
                for filename in filenames:
                    self.assertIn(f"<code>{filename}</code>", comment)
                self.assertNotIn("<b>S9999</b>", comment)
                self.assertEqual([rule.rule_key for rule in rules], ["S1125", "S1125"])

    def test_report_filename_is_escaped_in_plain_and_reviewed_comments(self):
        rules = build_diffs("report-<img src=x>&.sarif", after=sarif())
        for comment in (core.format_comment(rules), format_reviewed_comment(rules, [])):
            self.assertIn("<code>report-&lt;img src=x&gt;&amp;.sarif</code>", comment)
            self.assertNotIn("<img src=x>", comment)

    def test_qualified_rule_ids_give_repository_and_rule_key(self):
        for rule_id, expected in (
            ("java:S100", ("java", "S100")),
            ("pythonenterprise:S7471", ("pythonenterprise", "S7471")),
            ("python:python-ParsingError", ("python", "python-ParsingError")),
            ("LineLength", ("", "LineLength")),
        ):
            with self.subTest(rule_id=rule_id):
                rule, = build_diffs("misleading-S9999.sarif", after=sarif(rule_id, "a.py"))
                self.assertEqual(expected, (rule.repo, rule.rule_key))
        self.assertIn("<b>S100</b> (<code>java</code>) on", core.format_comment(build_diffs(after=sarif("java:S100"))))

    def test_empty_added_deleted_reports_get_rule_from_populated_side(self):
        empty = '{"runs": [{"results": []}]}'
        for before, after in ((None, sarif()), (sarif(), None), (empty, sarif()), (sarif(), empty)):
            with self.subTest(before=before, after=after):
                rule, = build_diffs(before=before, after=after)
                self.assertEqual(rule.rule_key, "S1125")
                self.assertEqual(rule.is_new_file, before is None)
                self.assertEqual(rule.is_deleted_file, after is None)
        self.assertEqual(build_diffs(before=empty, after=empty), [])
        self.assertEqual(build_diffs(after=empty), [])

    def test_results_without_rule_id_are_skipped_with_a_warning(self):
        document = json.loads(sarif())
        missing_id_result = json.loads(sarif(source="src/Other.cs"))["runs"][0]["results"][0]
        del missing_id_result["ruleId"]
        document["runs"][0]["results"].append(missing_id_result)
        with self.assertLogs(level="WARNING") as logs:
            rule, = build_diffs(after=json.dumps(document))
        self.assertIn("skipped 1 results without ruleId", logs.output[0])
        self.assertEqual(rule.rule_key, "S1125")
        self.assertEqual([diff.file_path for diff in rule.file_diffs], ["src/Example.cs"])

    def test_malformed_rule_ids_are_rejected(self):
        for value in (None, "", 1, " S1125", "S1125 "):
            with self.subTest(value=value):
                report = sarif(value)
                with self.assertRaisesRegex(ValueError, "ruleId"):
                    build_diffs(after=report)

    def test_invalid_rule_keys_are_skipped_with_a_warning(self):
        for rule_id in ("S 1125", "S1125/Bad", "python:bad+key", "java:", "a:b:S100"):
            with self.subTest(rule_id=rule_id), self.assertLogs(level="WARNING") as logs:
                self.assertEqual(build_diffs(after=sarif(rule_id)), [])
            self.assertIn("Invalid SARIF ruleId", logs.output[0])

    def test_each_rule_id_gets_its_own_section(self):
        rules = build_diffs(after=sarif_with(sarif(), sarif("S9999", "src/Other.cs")))
        self.assertEqual([(rule.rule_key, rule.file_diffs[0].file_path) for rule in rules],
                         [("S1125", "src/Example.cs"), ("S9999", "src/Other.cs")])

        removed, added = sorted(build_diffs(before=sarif(), after=sarif("csharpsquid:S1125")),
                                key=lambda rule: rule.repo)
        self.assertEqual((removed.repo, len(removed.file_diffs[0].removed_locations)), ("", 1))
        self.assertEqual((added.repo, len(added.file_diffs[0].added_locations)), ("csharpsquid", 1))

        unchanged_and_changed = build_diffs(
            before=sarif_with(sarif(), sarif("S9999")), after=sarif_with(sarif(), sarif("S9999", message="changed")),
        )
        self.assertEqual([rule.rule_key for rule in unchanged_and_changed], ["S9999"])

    def test_different_rules_at_the_same_location_in_one_run_stay_separate(self):
        document = json.loads(sarif())
        document["runs"][0]["results"].extend(json.loads(sarif("S9999"))["runs"][0]["results"])
        rules = build_diffs(after=json.dumps(document))
        self.assertEqual([rule.rule_key for rule in rules], ["S1125", "S9999"])
        self.assertEqual([len(rule.file_diffs[0].added_locations) for rule in rules], [1, 1])
        comment = core.format_comment(rules)
        self.assertIn("Detected changes in 2 rule sections", comment)
        self.assertIn("<b>S1125</b> on <b>Akka.NET</b>", comment)
        self.assertIn("<b>S9999</b> on <b>Akka.NET</b>", comment)

    def test_rule_key_change_between_base_and_head_is_a_removal_and_addition(self):
        removed, added = build_diffs(before=sarif(), after=sarif("S9999"))
        self.assertEqual((removed.rule_key, added.rule_key), ("S1125", "S9999"))
        self.assertEqual(len(removed.file_diffs[0].removed_locations), 1)
        self.assertEqual(removed.file_diffs[0].added_locations, [])
        self.assertEqual(len(added.file_diffs[0].added_locations), 1)
        self.assertEqual(added.file_diffs[0].removed_locations, [])
        self.assertFalse(removed.is_deleted_file)
        self.assertFalse(added.is_new_file)

    def test_invalid_rule_key_does_not_stop_other_ruling_diffs(self):
        rules = build_diffs(after=sarif_with(sarif("S1125/Bad"), sarif()))
        self.assertEqual([rule.rule_key for rule in rules], ["S1125"])

    def test_enhancer_receives_every_specification_of_the_rule_key(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            write_metadata(root, "CSH", "csharp")
            write_metadata(root, "VBNET", "vbnet")
            for rule_id in ("S1125", "csharpsquid:S1125", "vbnet:S1125"):
                with self.subTest(rule_id=rule_id):
                    rule, = build_diffs(after=sarif(rule_id))
                    inputs, = prepare_inputs(core.format_comment([rule]), root)
                    self.assertEqual(inputs["repository"], rule.repo)
                    self.assertEqual([metadata["json"]["title"] for metadata in inputs["metadata"]], ["CSH", "VBNET"])
            (root / "vbnet/rules/S1125.html").unlink()
            rule, = build_diffs(after=sarif())
            inputs, = prepare_inputs(core.format_comment([rule]), root)
            self.assertEqual([metadata["json"]["title"] for metadata in inputs["metadata"]], ["CSH"])
            (root / "csharp/rules/S1125.html").unlink()
            with self.assertRaisesRegex(ValueError, "No HTML/JSON metadata pair"):
                prepare_inputs(core.format_comment([rule]), root)

    def test_enhancement_failure_keeps_the_plain_diff(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            write_metadata(root, "CSH", "csharp")
            diffs = build_diffs(after=sarif())
            plain = core.format_comment(diffs)
            prediction = Mock(return_value={
                "opinion": "negative", "confidence": "low", "summary": "CSH review",
                "selected_examples": [{"example_id": "E1", "classification": "added_false_positive",
                                       "rationale": "The example is compliant."}],
            })
            with patch.dict(cli.os.environ, {"DSPY_MODEL": "test-model"}), patch.object(
                cli, "has_api_key", return_value=True
            ), patch.object(cli.Path, "cwd", return_value=root), patch.object(
                enhance, "model_connection", return_value=("test-model", {})
            ), patch.object(enhance, "create_predictor", return_value=prediction):
                self.assertIn("CSH review", cli.add_enhancer_review(plain, diffs))
                self.assertEqual(prediction.call_args.kwargs["rule_key"], "S1125")
                (root / "csharp/rules/S1125.html").unlink()
                with self.assertLogs(level="WARNING"):
                    self.assertEqual(cli.add_enhancer_review(plain, diffs), plain)

    def test_revision_fixture_to_enhanced_comment_for_both_dotnet_languages(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            write_metadata(root, "CSH", "first")
            write_metadata(root, "VBNET", "second")
            expected = root / "private/its/ruling/src/test/resources/expected/Samples"
            expected.mkdir(parents=True)
            sources = root / "sources/Samples"
            sources.mkdir(parents=True)
            reports = {}
            changed_paths = []
            for language in ("cs", "vb"):
                (sources / f"Example.{language}").write_text("example source", encoding="utf-8")
                path = str((expected / f"S1125-Example-{language}-net9.0.sarif").relative_to(root))
                changed_paths.append(path)
                reports[path, "HEAD~1"] = parse_sarif_report('{"runs": []}', path, "HEAD~1")
                reports[path, "HEAD"] = parse_sarif_report(
                    sarif(source=f"Example.{language}"), path, "HEAD"
                )
            predictor = Mock(side_effect=lambda **change: {
                "opinion": "negative", "confidence": "low",
                "summary": "+".join(spec["metadata"]["title"] for spec in change["rule_specifications"]) + " review",
                "selected_examples": [{"example_id": "E1", "classification": "added_false_positive",
                                       "rationale": "The example is compliant."}],
            })
            previous_directory = Path.cwd()
            try:
                os.chdir(root)
                with patch.object(cli, "get_changed_ruling_files", return_value=changed_paths), patch(
                    "ruling_diff_io.load_sarif_at_ref", side_effect=lambda path, ref: reports[path, ref]
                ), patch.dict(cli.os.environ, {"DSPY_MODEL": "test-model"}), patch.object(
                    cli, "has_api_key", return_value=True
                ), patch.object(enhance, "model_connection", return_value=("test-model", {})), patch.object(
                    enhance, "create_predictor", return_value=predictor
                ):
                    comment = cli.generate_comment("HEAD~1", "HEAD", sources_root="sources")
                    specifications = predictor.call_args.kwargs["rule_specifications"]
                    self.assertEqual([spec["sonarpedia_path"] for spec in specifications],
                                     ["first/sonarpedia.json", "second/sonarpedia.json"])
                    self.assertEqual([spec["html_path"] for spec in specifications],
                                     ["first/rules/S1125.html", "second/rules/S1125.html"])
                    self.assertEqual([spec["json_path"] for spec in specifications],
                                     ["first/rules/S1125.json", "second/rules/S1125.json"])
                    for folder in ("first", "second"):
                        (root / folder / "rules/S1125.html").unlink()
                    with self.assertLogs(level="WARNING"):
                        fallback = cli.generate_comment("HEAD~1", "HEAD", sources_root="sources")
            finally:
                os.chdir(previous_directory)
            self.assertIn("CSH+VBNET review", comment)
            self.assertIn("### S1125\n**Projects:** Samples ·", comment)
            self.assertIn("example source", comment)
            self.assertIn("## Ruling Diff Summary", fallback)
            self.assertNotIn("CSH+VBNET review", fallback)
            self.assertIn("<b>S1125</b> on <b>Samples</b>", fallback)
            self.assertIn("example source", fallback)
            # Both files report the same rule key, which the enhancer reviews once.
            self.assertEqual(predictor.call_count, 1)



if __name__ == "__main__":
    unittest.main()
