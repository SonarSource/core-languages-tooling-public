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

    def test_missing_unknown_and_malformed_opinions_suppress_pvf(self):
        for reports in ([{}], [{'opinion': 'unknown'}], [{'opinion': None}],
                        [{'opinion': ['positive']}], [None], None, {}, [], 'positive'):
            with (self.subTest(reports=reports),
                  patch.dict(cli.os.environ, {'DSPY_MODEL': 'model'}),
                  patch.object(cli, 'has_api_key', return_value=True),
                  patch.object(cli, 'review_comment', return_value=reports),
                  patch.object(cli, 'format_reviewed_comment', return_value='useful review')):
                body = cli.add_enhancer_review('original', [], True)
            self.assertTrue(body.startswith('useful review'))
            self.assertIn('Some changes need to be investigated', body)
            self.assertFalse(io.has_pvf_request(body))

    def test_failed_normalized_review_suppresses_pvf_and_keeps_review(self):
        for error in ({'type': 'ValidationError'}, {}, None):
            with (self.subTest(error=error),
                  patch.dict(cli.os.environ, {'DSPY_MODEL': 'model'}),
                  patch.object(cli, 'has_api_key', return_value=True),
                  patch.object(cli, 'review_comment', return_value=[{
                      'opinion': 'neutral', 'error': error,
                  }]),
                  patch.object(cli, 'format_reviewed_comment', return_value='failed review details')):
                body = cli.add_enhancer_review('original', [], True)
            self.assertTrue(body.startswith('failed review details'))
            self.assertIn('Some changes need to be investigated', body)
            self.assertFalse(io.has_pvf_request(body))

    def test_renderer_failure_preserves_structured_pvf_decision(self):
        cases = (
            ([{'opinion': 'positive'}], False), ([{'opinion': 'neutral'}], False),
            ([{'opinion': 'negative'}], True), ([{'opinion': 'very_negative'}], True),
            ([{'opinion': 'neutral', 'error': {}}], True),
            ([{}], True), ([{'opinion': 'unknown'}], True), (None, True), ([], True),
        )
        for reports, investigate in cases:
            with (self.subTest(reports=reports),
                  patch.dict(cli.os.environ, {'DSPY_MODEL': 'model'}),
                  patch.object(cli, 'has_api_key', return_value=True),
                  patch.object(cli, 'review_comment', return_value=reports),
                  patch.object(cli, 'format_reviewed_comment', side_effect=ValueError('renderer failed'))):
                body = cli.add_enhancer_review('original', [], True)
            self.assertTrue(body.startswith('original'))
            self.assertEqual('Some changes need to be investigated' in body, investigate)
            self.assertEqual(io.has_pvf_request(body), not investigate)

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
            comments = [{'id': 1, 'body': '<!-- ruling-diff-comment --> previous diff'}]
            comments.append({'id': 2, 'body': prior})
            with self.subTest(prior=prior), patch.object(io, 'run_command') as run:
                run.side_effect = [json.dumps(comments[:1]) + '\n' + json.dumps(comments[1:]),
                                   *('' for _ in range(6))]
                io.post_or_update_comment('1', 'org/repo', 'diff\n\n' + io.PVF_REQUEST, trigger_pvf=True)
                self.assertIn('--paginate', run.call_args_list[0].args[0])
                posted = run.call_args_list[1].args[0][-1]
                self.assertFalse(io.has_pvf_request(posted))
                self.assertIn(io.PVF_REQUESTED_MARKER, posted)
                self.assertIn('PATCH', run.call_args_list[1].args[0])

    def test_existing_ruling_comment_is_patched_after_a_separate_command_post(self):
        for previous_body in ('previous diff', 'previous diff\n```text\n/pvf\n```'):
            existing = {'id': 42, 'body': '<!-- ruling-diff-comment -->\n' + previous_body}
            with self.subTest(previous_body=previous_body), patch.object(io, 'run_command') as run:
                run.side_effect = [json.dumps([existing]), json.dumps([existing]),
                                   '{"id":43}', *('' for _ in range(6))]
                io.post_or_update_comment('1', 'org/repo', '<!-- ruling-diff-comment -->\n' + io.PVF_REQUEST,
                                          trigger_pvf=True)
                commands = [call.args[0] for call in run.call_args_list]
                self.assertEqual(commands[2][2:5], ['--method', 'POST', 'repos/org/repo/issues/1/comments'])
                command_body = commands[2][-1][5:]
                self.assertTrue(command_body.startswith('/pvf\n'))
                self.assertNotIn(io.PVF_REQUESTED_MARKER, command_body)
                self.assertEqual(commands[3][2:5], ['--method', 'PATCH', 'repos/org/repo/issues/comments/42'])
                self.assertIn(io.PVF_REQUESTED_MARKER, commands[3][-1])
                self.assertNotIn(io.PVF_REQUEST, commands[3][-1])

    def test_request_appearing_between_reads_prevents_duplicate_post(self):
        latest = [
            {'id': 42, 'body': '<!-- ruling-diff-comment --> latest diff'},
            {'id': 43, 'body': '/pvf'},
        ]
        with patch.object(io, 'run_command') as run:
            run.side_effect = ['[]', json.dumps(latest), *('' for _ in range(6))]
            io.post_or_update_comment('1', 'org/repo', io.PVF_REQUEST, trigger_pvf=True)
        commands = [call.args[0] for call in run.call_args_list]
        self.assertTrue(all('--paginate' in command for command in commands[:2]))
        self.assertEqual(commands[2][2:5], ['--method', 'PATCH', 'repos/org/repo/issues/comments/42'])
        self.assertIn(io.PVF_REQUESTED_MARKER, commands[2][-1])
        self.assertFalse(any(command[-1].startswith('body=/pvf') for command in commands))

    def test_ruling_comment_appearing_between_reads_becomes_patch_target(self):
        latest = [{'id': 42, 'body': '<!-- ruling-diff-comment --> latest diff'}]
        with patch.object(io, 'run_command') as run:
            run.side_effect = ['[]', json.dumps(latest), '{"id":43}', *('' for _ in range(6))]
            io.post_or_update_comment('1', 'org/repo', io.PVF_REQUEST, trigger_pvf=True)
        commands = [call.args[0] for call in run.call_args_list]
        self.assertTrue(commands[2][-1].startswith('body=/pvf\n'))
        self.assertEqual(commands[3][2:5], ['--method', 'PATCH', 'repos/org/repo/issues/comments/42'])
        self.assertIn(io.PVF_REQUESTED_MARKER, commands[3][-1])

    def test_failed_command_post_does_not_persist_marker_and_can_retry(self):
        existing = {'id': 42, 'body': '<!-- ruling-diff-comment --> previous diff'}
        with patch.object(io, 'run_command') as run:
            run.side_effect = [json.dumps([existing]), json.dumps([existing]), io.CommandError('POST failed')]
            with self.assertRaisesRegex(io.CommandError, 'POST failed'):
                io.post_or_update_comment('1', 'org/repo', io.PVF_REQUEST, trigger_pvf=True)
            self.assertEqual(run.call_count, 3)
            self.assertTrue(all(io.PVF_REQUESTED_MARKER not in call.args[0][-1]
                                for call in run.call_args_list))
            run.reset_mock()
            run.side_effect = [json.dumps([existing]), json.dumps([existing]),
                                   '{"id":43}', *('' for _ in range(6))]
            io.post_or_update_comment('1', 'org/repo', io.PVF_REQUEST, trigger_pvf=True)
            self.assertTrue(run.call_args_list[2].args[0][-1].startswith('body=/pvf\n'))
            self.assertIn(io.PVF_REQUESTED_MARKER, run.call_args_list[3].args[0][-1])

    def test_successful_command_prevents_retry_when_ruling_patch_fails(self):
        comments = [{'id': 42, 'body': '<!-- ruling-diff-comment --> previous diff'}]
        posted_commands = []
        patch_attempts = []
        def run(command):
            if '--paginate' in command:
                return json.dumps(comments)
            if command[-1].startswith('body='):
                body = command[-1][5:]
                if command[3] == 'PATCH':
                    patch_attempts.append(body)
                    if len(patch_attempts) == 1:
                        raise io.CommandError('ruling update failed')
                    comments[0]['body'] = body
                    return ''
                posted_commands.append(body)
                comments.append({'id': 43, 'body': body})
                return '{"id":43}'
            return ''
        with patch.object(io, 'run_command', side_effect=run):
            with self.assertRaisesRegex(io.CommandError, 'ruling update failed'):
                io.post_or_update_comment('1', 'org/repo', io.PVF_REQUEST, trigger_pvf=True)
            self.assertNotIn(io.PVF_REQUESTED_MARKER, comments[0]['body'])
            io.post_or_update_comment('1', 'org/repo', io.PVF_REQUEST, trigger_pvf=True)
        self.assertEqual(len(posted_commands), 1)
        self.assertTrue(posted_commands[0].startswith('/pvf\n'))
        self.assertIn(io.PVF_REQUESTED_MARKER, comments[0]['body'])

    def test_first_request_and_three_subsequent_updates(self):
        comments = []
        command_posts = []
        def run(command):
            if '--paginate' in command:
                return json.dumps(comments)
            if command[-1].startswith('body='):
                body = command[-1][5:]
                if command[3] == 'PATCH':
                    comment_id = int(command[4].rsplit('/', 1)[1])
                    next(comment for comment in comments if comment['id'] == comment_id)['body'] = body
                    return ''
                comment_id = len(comments) + 1
                comments.append({'id': comment_id, 'body': body})
                if body.startswith('/pvf'):
                    command_posts.append(body)
                return json.dumps({'id': comment_id})
            return ''
        with patch.object(io, 'run_command', side_effect=run):
            for _ in range(4):
                io.post_or_update_comment('1', 'org/repo', '<!-- ruling-diff-comment -->\n' + io.PVF_REQUEST,
                                          trigger_pvf=True)
                ruling = next(comment for comment in comments if '<!-- ruling-diff-comment -->' in comment['body'])
                self.assertIn(io.PVF_REQUESTED_MARKER, ruling['body'])
                self.assertEqual(len(command_posts), 1)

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
