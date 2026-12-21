import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).parent))
import ruling_diff as cli
import ruling_diff_io as io


class AutomaticPvfTests(unittest.TestCase):
    def test_command_matching_agrees_with_pvf_parser(self):
        sys.path.insert(0, str(Path(__file__).parents[1] / 'pvf-comment'))
        from pvf_comment_parser import _extract_pvf_payload
        for body in ('/pvf', ' \t/pvf S100', '/pvf,all', '/pvf\tfull',
                     'Mention /pvf', '`/pvf`', '/pvfoo', '> /pvf', '/PVF'):
            with self.subTest(body=body):
                self.assertEqual(io.has_pvf_request(body), _extract_pvf_payload(body) is not None)

    def test_negative_opinions_suppress_request_without_parsing_markdown(self):
        for opinion in ('negative', 'very_negative', 'neutral', 'positive'):
            with (self.subTest(opinion=opinion),
                  patch.dict(cli.os.environ, {'DSPY_MODEL': 'model'}),
                  patch.object(cli, 'has_api_key', return_value=True),
                  patch.object(cli, 'review_comment', return_value=[{'opinion': 'positive'}, {'opinion': opinion}]),
                  patch.object(cli, 'format_reviewed_comment', return_value='reviewed')):
                body = cli.add_enhancer_review('original', [], True)
            self.assertEqual(io.has_pvf_request(body), opinion in ('neutral', 'positive'))
            self.assertEqual('Some changes need to be investigated' in body,
                             opinion in ('negative', 'very_negative'))

    def test_unavailable_ai_allows_opt_in_and_default_is_unchanged(self):
        for environment in ({'DSPY_MODEL': ''}, {'DSPY_MODEL': 'model'}):
            with (patch.dict(cli.os.environ, environment),
                  patch.object(cli, 'has_api_key', return_value=True),
                  patch.object(cli, 'review_comment', side_effect=RuntimeError('unavailable'))):
                self.assertTrue(io.has_pvf_request(cli.add_enhancer_review('original', [], True)))
                self.assertEqual(cli.add_enhancer_review('original', []), 'original')

    def test_failing_api_key_check_keeps_the_original_comment(self):
        with (patch.dict(cli.os.environ, {'DSPY_MODEL': 'model'}),
              patch.object(cli, 'has_api_key', side_effect=RuntimeError('broken'))):
            body = cli.add_enhancer_review('original', [], True)
        self.assertTrue(body.startswith('original'))
        self.assertTrue(io.has_pvf_request(body))

    def test_paginated_prior_requests_are_not_repeated(self):
        for prior in ('/pvf S100', io.PVF_REQUESTED_MARKER, io.PVF_REQUEST):
            with self.subTest(prior=prior), patch.object(io, 'run_command') as run:
                run.side_effect = ['[{"id":1,"body":"unrelated"}]\n' + json.dumps([
                    {'id': 2, 'body': '<!-- ruling-diff-comment -->\n' + prior}]),
                    *('' for _ in range(6))]
                io.post_or_update_comment('1', 'org/repo', 'diff\n\n' + io.PVF_REQUEST, trigger_pvf=True)
                self.assertIn('--paginate', run.call_args_list[0].args[0])
                posted = run.call_args_list[1].args[0][-1]
                self.assertFalse(io.has_pvf_request(posted))
                self.assertIn(io.PVF_REQUESTED_MARKER, posted)
                self.assertIn('PATCH', run.call_args_list[1].args[0])

    def test_first_request_and_three_subsequent_updates(self):
        comments = []
        def run(command):
            if '--paginate' in command:
                return json.dumps(comments)
            if command[-1].startswith('body='):
                body = command[-1][5:]
                comments[:] = [{'id': 42, 'body': body}]
                return '{"id":42}'
            return ''
        with patch.object(io, 'run_command', side_effect=run):
            for iteration in range(4):
                io.post_or_update_comment('1', 'org/repo', '<!-- ruling-diff-comment -->\n' + io.PVF_REQUEST,
                                          trigger_pvf=True)
                self.assertEqual(io.has_pvf_request(comments[0]['body']), iteration == 0)
                self.assertIn(io.PVF_REQUESTED_MARKER, comments[0]['body'])

    def test_request_marker_survives_negative_review_and_disabling(self):
        previous = [{'id': 42, 'body': '<!-- ruling-diff-comment -->\n' + io.PVF_REQUEST
                     + '\n' + io.PVF_REQUESTED_MARKER}]
        for enabled, current in ((True, 'Some changes need to be investigated before triggering PVF.'),
                                 (False, 'ordinary diff'), (True, io.PVF_REQUEST)):
            with patch.object(io, 'run_command') as run:
                run.side_effect = [json.dumps(previous), *('' for _ in range(6))]
                io.post_or_update_comment('1', 'org/repo', '<!-- ruling-diff-comment -->\n' + current,
                                          trigger_pvf=enabled)
                posted = run.call_args_list[1].args[0][-1][5:]
                self.assertFalse(io.has_pvf_request(posted))
                self.assertIn(io.PVF_REQUESTED_MARKER, posted)
                previous = [{'id': 42, 'body': posted}]

    def test_read_failure_does_not_post(self):
        with patch.object(io, 'run_command', side_effect=io.CommandError('lookup failed')) as run:
            with self.assertRaises(io.CommandError):
                io.post_or_update_comment('1', 'org/repo', io.PVF_REQUEST, trigger_pvf=True)
            self.assertEqual(run.call_count, 1)

    def test_opt_in_previews_do_not_read_or_write_github(self):
        with tempfile.TemporaryDirectory() as directory:
            for preview in (['--dry-run'], ['--output-file', str(Path(directory) / 'out.md')]):
                with (patch.object(cli, 'get_changed_ruling_files', return_value=['ruling.sarif']),
                      patch.object(cli, 'build_rule_diffs', return_value=['diff']),
                      patch.object(cli, 'format_comment', return_value='diff'),
                      patch.dict(cli.os.environ, {'DSPY_MODEL': ''}),
                      patch.object(io, 'run_command') as github):
                    cli.main([*preview, '--trigger-pvf', 'true', '--base-sha', 'base', '--head-sha', 'head'])
                    github.assert_not_called()

    def test_opt_in_without_deltas_does_not_contact_github(self):
        for files in ([], ['ruling.sarif']):
            with (patch.object(cli, 'get_changed_ruling_files', return_value=files),
                  patch.object(cli, 'build_rule_diffs', return_value=[]),
                  patch.object(io, 'run_command') as github):
                cli.main(['--trigger-pvf', 'true', '--base-sha', 'base', '--head-sha', 'head',
                          '--pr-number', '1', '--repository', 'org/repo'])
                github.assert_not_called()

    def test_disabled_by_default_and_rejects_invalid_flags(self):
        arguments = ['--dry-run', '--base-sha', 'base', '--head-sha', 'head']
        self.assertEqual(cli.parse_args(arguments).trigger_pvf, 'false')
        with self.assertRaises(SystemExit):
            cli.parse_args([*arguments, '--trigger-pvf', 'yes'])

    def test_action_input_forwarding(self):
        root = Path(__file__).parents[1]
        update = (root / 'ruling-update-and-notify/action.yml').read_text()
        diff = (root / 'ruling-diff-comment/action.yml').read_text()
        self.assertIn('trigger-pvf: ${{ inputs.trigger-pvf }}', update)
        self.assertIn('GH_TOKEN: ${{ inputs.github-token }}', update)
        self.assertIn('TRIGGER_PVF: ${{ inputs.trigger-pvf }}', diff)
        self.assertIn('--trigger-pvf "$TRIGGER_PVF"', diff)
