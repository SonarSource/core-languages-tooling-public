import argparse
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
        with (patch.object(io, 'run_command', side_effect=run),
              patch.object(io, 'pvf_readiness_reason', return_value=None)):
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

    def test_waits_for_artifact_before_emitting_request(self):
        candidates = iter((False, True))
        events = []
        def candidate(*_):
            ready = next(candidates)
            events.append(('candidate', ready))
            return ready
        def command(arguments):
            if '--paginate' in arguments:
                return '[]'
            if '/pulls/' in arguments[-1]:
                return '{"head":{"sha":"updated"}}'
            if arguments[-1].startswith('body='):
                events.append(('post', arguments[-1][5:]))
                return '{"id":42}'
            return ''
        with (patch.object(io, 'run_command', side_effect=command),
              patch.object(io, 'candidate_available', side_effect=candidate),
              patch.object(io, 'monotonic', side_effect=(0, 0)),
              patch.object(io, 'sleep') as sleep):
            io.post_or_update_comment('1', 'org/repo', io.PVF_REQUEST,
                                      trigger_pvf=True, pvf_build=io.PvfBuild('updated'))
        self.assertEqual(events[:2], [('candidate', False), ('candidate', True)])
        sleep.assert_called_once_with(10)
        self.assertIn(io.PVF_REQUESTED_MARKER, events[2][1])
        self.assertTrue(io.has_pvf_request(events[2][1]))

    def test_timeout_does_not_record_a_request_and_allows_retry(self):
        comments = []
        posted = []
        def command(arguments):
            if '--paginate' in arguments:
                return json.dumps(comments)
            if arguments[-1].startswith('body='):
                body = arguments[-1][5:]
                posted.append(body)
                comments[:] = [{'id': 42, 'body': body}]
                return '{"id":42}'
            return ''
        def lookup(arguments):
            if '/pulls/' in arguments[-1]:
                return {'head': {'sha': 'updated'}}
            return json.loads(command(['gh', *arguments]))
        with (patch.object(io, 'run_command', side_effect=command),
              patch.object(io, 'run_gh_json', side_effect=lookup),
              patch.object(io, 'candidate_available', side_effect=(False, True)),
              patch.object(io, 'monotonic', return_value=0)):
            for _ in range(2):
                io.post_or_update_comment('1', 'org/repo', '<!-- ruling-diff-comment -->\n' + io.PVF_REQUEST,
                                          trigger_pvf=True, pvf_build=io.PvfBuild('updated', wait_seconds=0))
        self.assertIn('PVF pending:', posted[0])
        self.assertNotIn(io.PVF_REQUESTED_MARKER, posted[0])
        self.assertFalse(io.has_pvf_request(posted[0]))
        self.assertTrue(io.has_pvf_request(posted[1]))
        self.assertIn(io.PVF_REQUESTED_MARKER, posted[1])

    def test_head_movement_defers_request_before_or_after_artifact_lookup(self):
        for heads in (('newer',), ('updated', 'newer')):
            with (self.subTest(heads=heads),
                  patch.object(io, 'run_gh_json', side_effect=[{'head': {'sha': head}} for head in heads]),
                  patch.object(io, 'candidate_available', return_value=True) as candidate):
                reason = io.pvf_readiness_reason('1', 'org/repo', io.PvfBuild('updated'))
                self.assertIn('PR head changed', reason)
                self.assertEqual(candidate.call_count, len(heads) - 1)

    def test_readiness_uses_pvf_trigger_run_and_artifact_scope(self):
        for expired in (False, True):
            with (self.subTest(expired=expired),
                  patch.object(io, 'run_gh_paginated_items', side_effect=[
                      [{'id': 12}], [{'name': 'native-bin', 'expired': expired}]
                  ]) as listing):
                self.assertEqual(io.candidate_available('org/repo', io.PvfBuild(
                    'updated', workflow='custom.yml', executable_artifact='native-bin')), not expired)
                self.assertIn('custom.yml/runs?head_sha=updated&event=pull_request&per_page=10',
                              listing.call_args_list[0].args[0])
                self.assertIn('/runs/12/artifacts', listing.call_args_list[1].args[0])

    def test_candidate_version_requires_downloaded_nonempty_content(self):
        for content in (None, '', '1.2.3\n'):
            def download(arguments):
                if content is not None:
                    (Path(arguments[-1]) / 'candidate-version.txt').write_text(content)
                return ''
            with (self.subTest(content=content),
                  patch.object(io, 'run_gh_paginated_items', side_effect=[
                      [{'id': 12}], [{'name': 'candidate-version', 'expired': False}]
                  ]), patch.object(io, 'run_command', side_effect=download)):
                self.assertEqual(io.candidate_available('org/repo', io.PvfBuild('updated')), bool(content))

    def test_newest_invalid_version_blocks_older_valid_candidate(self):
        for newest_content in (None, ''):
            downloaded = []
            def download(arguments):
                run_id = arguments[3]
                downloaded.append(run_id)
                content = newest_content if run_id == '12' else 'older-valid-version'
                if content is not None:
                    (Path(arguments[-1]) / 'candidate-version.txt').write_text(content)
                return ''
            with (self.subTest(newest_content=newest_content),
                  patch.object(io, 'run_gh_paginated_items', side_effect=[
                      [{'id': 12}, {'id': 11}],
                      [{'name': 'candidate-version', 'expired': False}],
                      [{'name': 'candidate-version', 'expired': False}],
                  ]) as listing,
                  patch.object(io, 'run_command', side_effect=download)):
                self.assertFalse(io.candidate_available('org/repo', io.PvfBuild('updated')))
                self.assertEqual(downloaded, ['12'])
                self.assertEqual(listing.call_count, 2)

    def test_failed_newest_download_can_use_older_candidate(self):
        downloaded = []
        def download(arguments):
            run_id = arguments[3]
            downloaded.append(run_id)
            if run_id == '12':
                raise io.CommandError('artifact not available')
            (Path(arguments[-1]) / 'candidate-version.txt').write_text('older-valid-version')
            return ''
        with (patch.object(io, 'run_gh_paginated_items', side_effect=[
                  [{'id': 12}, {'id': 11}],
                  [{'name': 'candidate-version', 'expired': False}],
                  [{'name': 'candidate-version', 'expired': False}],
              ]), patch.object(io, 'run_command', side_effect=download)):
            self.assertTrue(io.candidate_available('org/repo', io.PvfBuild('updated')))
            self.assertEqual(downloaded, ['12', '11'])

    def test_posting_forwards_readiness_configuration(self):
        with (patch.object(cli, 'generate_comment', return_value=io.PVF_REQUEST),
              patch.object(cli, 'post_or_update_comment') as post):
            cli.main(['--base-sha', 'base', '--head-sha', 'updated', '--pr-number', '1',
                      '--repository', 'org/repo', '--trigger-pvf', 'true',
                      '--pvf-build-workflow', 'custom.yml', '--pvf-executable-artifact', 'native-bin',
                      '--pvf-wait-seconds', '30'])
        self.assertEqual(post.call_args.kwargs['pvf_build'],
                         io.PvfBuild('updated', 'custom.yml', 'native-bin', 30))

    def test_prior_request_or_negative_opinion_does_not_wait(self):
        for comments, body in (([{'id': 42, 'body': '/pvf'}], io.PVF_REQUEST),
                               ([], 'Some changes need to be investigated before triggering PVF.')):
            with (self.subTest(comments=comments),
                  patch.object(io, 'run_gh_paginated_items', return_value=comments),
                  patch.object(io, 'run_gh_json', return_value={'id': 42}),
                  patch.object(io, 'run_command', return_value=''),
                  patch.object(io, 'pvf_readiness_reason') as readiness):
                io.post_or_update_comment('1', 'org/repo', body, trigger_pvf=True,
                                          pvf_build=io.PvfBuild('updated'))
                readiness.assert_not_called()

    def test_wait_limit_validation(self):
        for value in ('-1', '601', 'never'):
            with self.subTest(value=value), self.assertRaises(argparse.ArgumentTypeError):
                cli.parse_pvf_wait_seconds(value)
        for value in ('0', '120', '600'):
            self.assertEqual(cli.parse_pvf_wait_seconds(value), int(value))

    def test_action_input_forwarding(self):
        root = Path(__file__).parents[1]
        update = (root / 'ruling-update-and-notify/action.yml').read_text()
        diff = (root / 'ruling-diff-comment/action.yml').read_text()
        self.assertIn('trigger-pvf: ${{ inputs.trigger-pvf }}', update)
        self.assertIn('GH_TOKEN: ${{ inputs.github-token }}', update)
        self.assertIn('TRIGGER_PVF: ${{ inputs.trigger-pvf }}', diff)
        self.assertIn('--trigger-pvf "$TRIGGER_PVF"', diff)
        for setting in ('pvf-build-workflow', 'pvf-executable-artifact', 'pvf-wait-seconds'):
            self.assertIn(f'{setting}: ${{{{ inputs.{setting} }}}}', update)
        self.assertIn('--pvf-build-workflow "$PVF_BUILD_WORKFLOW"', diff)
        self.assertIn('--pvf-executable-artifact "$PVF_EXECUTABLE_ARTIFACT"', diff)
        self.assertIn('--pvf-wait-seconds "$PVF_WAIT_SECONDS"', diff)
