"""Tests for the upstream rule: upstream_triage.py, upstream_guard.py, upstream_suggest_guard.py.

Run: python3 -m unittest discover -s upstream-rule. Nothing here reaches GitHub: fork_parent is replaced,
the owners are example ones, and the ledger and config are temporary files.
"""
import io
import json
import os
import pathlib
import shutil
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from unittest import mock

HERE = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import upstream_guard as guard  # noqa: E402
import upstream_policy as policy  # noqa: E402
import upstream_suggest_guard as suggest  # noqa: E402
import upstream_triage as triage  # noqa: E402


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = pathlib.Path(tempfile.mkdtemp())
        self.ledger = mock.patch.object(policy, 'LEDGER', self.tmp / 'ledger.jsonl')
        self.ledger.start()
        self.owned = mock.patch.object(policy, 'OWNED', frozenset({'example-owner', 'example-org'}))
        self.owned.start()
        self.config = self.tmp / 'config.json'
        self.config.write_text(json.dumps({'github_owner': 'example-owner', 'repo_owners': {'kit': 'example-org'},
                                           'upstream_ledger': str(self.tmp / 'ledger.jsonl')}))
        self.parent = mock.patch.object(guard, 'fork_parent', return_value='')
        self.parent.start()

    def tearDown(self):
        self.ledger.stop()
        self.owned.stop()
        self.parent.stop()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def record(self, *argv):
        err = io.StringIO()
        with redirect_stdout(io.StringIO()), redirect_stderr(err):
            code = triage.main(list(argv))
        return code, err.getvalue()

    def check(self, command, cwd=None):
        return guard.check(command, str(cwd or self.tmp))


class TriageTests(Base):
    def test_the_2566_case_is_refused(self):
        code, err = self.record('cclgroupltd/mister-skinnylegs', 'go', '--seen', 'none', '--writer-produced', 'no',
                                '--local-guard', 'example-owner/ALEAPP#2602', '--why', 'cut gs_lp')
        self.assertEqual(code, 1)
        self.assertIn('condition 1', err)
        self.assertFalse(policy.has_go('cclgroupltd/mister-skinnylegs'))

    def test_seen_but_guarded_on_our_side_is_refused(self):
        code, err = self.record('o/r', 'go', '--seen', 'pixel7a_a14', '--writer-produced', 'yes',
                                '--local-guard', 'example-owner/ALEAPP#1', '--why', 'x')
        self.assertEqual(code, 1)
        self.assertIn('condition 2', err)

    def test_seen_and_not_containable_is_recorded(self):
        code, _ = self.record('o/r', 'go', '--seen', 'pixel7a_a14', '--writer-produced', 'yes',
                              '--local-guard', 'impossible: rows dropped inside the library', '--why', 'x')
        self.assertEqual(code, 0)
        self.assertTrue(policy.has_go('O/R'))

    def test_writer_produced_counts_as_condition_one(self):
        code, _ = self.record('o/r', 'go', '--seen', 'none', '--writer-produced', 'yes',
                              '--local-guard', 'Impossible: lost before our code', '--why', 'x')
        self.assertEqual(code, 0)

    def test_owner_said_is_recorded(self):
        code, _ = self.record('o/r', 'go', '--owner-said', 'send it upstream', '--why', 'asked')
        self.assertEqual(code, 0)
        self.assertTrue(policy.has_go('o/r'))

    def test_pin_move_must_be_our_pr(self):
        self.assertEqual(self.record('o/r', 'go', '--pin-move', 'https://github.com/o/r/pull/3', '--why', 'x')[0], 1)
        self.assertEqual(self.record('o/r', 'go', '--pin-move', 'https://github.com/example-owner/ALEAPP/pull/9',
                                     '--why', 'x')[0], 0)

    def test_our_own_repository_is_refused(self):
        self.assertEqual(self.record('example-org/x', 'hold', '--why', 'x')[0], 1)

    def test_hold_is_recorded_but_is_not_go(self):
        self.assertEqual(self.record('o/r', 'hold', '--why', 'guarded in our PR')[0], 0)
        self.assertFalse(policy.has_go('o/r'))
        self.assertTrue(policy.has_recent_verdict())

    def test_a_later_hold_takes_back_a_go(self):
        self.record('o/r', 'go', '--owner-said', 'send it', '--why', 'asked')
        self.assertTrue(policy.has_go('o/r'))
        self.assertTrue(policy.proposal_cleared('I recommend sending the upstream fix now.'))
        self.record('O/R', 'hold', '--why', 'changed our mind')
        self.assertFalse(policy.has_go('o/r'))
        self.assertFalse(policy.proposal_cleared('I recommend sending the upstream fix now.'))
        self.assertFalse(policy.proposal_cleared('Should I open the upstream PR on o/r?'))
        self.record('o/r', 'go', '--owner-said', 'send it after all', '--why', 'asked again')
        self.assertTrue(policy.has_go('o/r'))

    def test_an_old_go_expires(self):
        policy.LEDGER.write_text(json.dumps({'at': '2020-01-01T00:00:00+00:00', 'repo': 'o/r', 'verdict': 'go'}) + '\n')
        self.assertFalse(policy.has_go('o/r'))
        self.assertFalse(policy.has_recent_verdict())


class GuardTests(Base):
    FOREIGN = [
        'gh pr create --repo cclgroupltd/mister-skinnylegs --title t --body b',
        'gh pr create -R o/r --title t --body b',
        'gh pr create --repo=o/r --title t --body b',
        'gh issue create --repo o/r --title t --body "a; b"',
        'gh repo fork cclgroupltd/mister-skinnylegs --clone=false',
        'gh repo fork https://github.com/o/r',
        'gh api repos/o/r/pulls -f title=x -f head=a:b -f base=main',
        'gh api -X POST /repos/o/r/forks',
        'gh api --method POST repos/o/r/issues --input body.json',
        "curl -s -X POST -H 'Authorization: token x' https://api.github.com/repos/o/r/issues -d '{}'",
        'cd /tmp && gh pr create --repo o/r --title t --body b',
        "bash <<'SH'\nset -e\ngh pr create --repo o/r --title 'a; b' --body c\nSH",
        '/opt/homebrew/bin/gh pr create --repo o/r --title t --body b',
    ]
    ALLOWED = [
        'git status',
        'gh pr view 1 --repo o/r',
        'gh pr list --repo o/r --state all',
        'gh issue view 5 --repo o/r --json body',
        'gh api repos/o/r/pulls',
        'gh api repos/o/r/commits?per_page=5 --jq .',
        'gh api repos/o/r/issues/5/comments --jq .',
        'gh pr create --repo example-owner/ALEAPP --title t --body b',
        'gh repo fork example-org/leapp-quality-kit',
        'gh api repos/example-owner/ALEAPP/issues -f title=t -f body=b',
        'python3 -m pylint scripts/artifacts/x.py',
    ]

    def test_foreign_outward_steps_are_refused_without_go(self):
        for command in self.FOREIGN:
            with self.subTest(command=command):
                self.assertIsNotNone(self.check(command))

    def test_foreign_outward_steps_pass_with_go(self):
        for repo in ('o/r', 'cclgroupltd/mister-skinnylegs'):
            self.record(repo, 'go', '--owner-said', 'do it', '--why', 'asked')
        for command in self.FOREIGN:
            with self.subTest(command=command):
                self.assertIsNone(self.check(command))

    def test_ordinary_commands_pass(self):
        for command in self.ALLOWED:
            with self.subTest(command=command):
                self.assertIsNone(self.check(command))

    def test_without_a_config_a_github_command_is_refused_and_others_pass(self):
        def run(command):
            payload = json.dumps({'tool_name': 'Bash', 'tool_input': {'command': command}, 'cwd': str(self.tmp)})
            env = dict(os.environ, HOME=str(self.tmp), LEAPP_QUALITY_CONFIG=str(self.tmp / 'missing.json'))
            return subprocess.run([sys.executable, str(HERE / 'upstream_guard.py')], input=payload, text=True,
                                  capture_output=True, env=env, check=True).stdout
        self.assertIn('could not check', run('gh pr create --repo o/r --title t --body b'))
        self.assertEqual(run('ls -la'), '')

    def test_a_program_heredoc_is_not_read_as_shell(self):
        program = "python3 - <<'PY'\ns = 'gh pr create --repo o/r --title t --body b'\nPY\necho done"
        self.assertIsNone(self.check(program))
        shell = "bash <<'SH'\ngh pr create --repo o/r --title t --body b\nSH"
        self.assertIsNotNone(self.check(shell))
        after = "python3 - <<'PY'\nprint(1)\nPY\ngh pr create --repo o/r --title t --body b"
        self.assertIsNotNone(self.check(after))

    def test_graphql_create_is_refused(self):
        self.assertIn('createPullRequest',
                      self.check('gh api graphql -f query=\'mutation{createPullRequest(input:{}){clientMutationId}}\''))

    def test_a_script_run_by_path_is_read(self):
        script = self.tmp / 'send.sh'
        script.write_text('#!/bin/bash\ngh pr create --repo o/r --title t --body b\n')
        self.assertIsNotNone(self.check(f'bash {script}'))
        self.assertIsNotNone(self.check(f'/bin/bash {script}'))
        clean = self.tmp / 'clean.sh'
        clean.write_text('#!/bin/bash\ngh pr view 1 --repo o/r\n')
        self.assertIsNone(self.check(f'bash {clean}'))

    def _git(self, url):
        repo = self.tmp / 'clone'
        subprocess.run(['git', 'init', '-q', str(repo)], check=True, stdin=subprocess.DEVNULL)
        subprocess.run(['git', '-C', str(repo), 'remote', 'add', 'origin', url], check=True, stdin=subprocess.DEVNULL)
        return repo

    def test_implicit_target_from_a_foreign_remote(self):
        repo = self._git('https://github.com/o/r.git')
        self.assertIn('o/r', self.check('gh pr create --title t --body b', repo))

    def test_implicit_target_from_a_fork_of_a_foreign_repo(self):
        repo = self._git('git@github.com:example-owner/r.git')
        guard.fork_parent.return_value = 'o/r'
        self.assertIn('o/r', self.check('gh pr create --title t --body b', repo))
        guard.fork_parent.return_value = ''
        self.assertIsNone(self.check('gh pr create --title t --body b', repo))
        guard.fork_parent.return_value = None
        self.assertIn('could not check', self.check('gh pr create --title t --body b', repo))

    def test_a_contributor_fork_remote_is_not_the_target(self):
        repo = self._git('https://github.com/example-owner/ALEAPP.git')
        subprocess.run(['git', '-C', str(repo), 'remote', 'add', 'contrib', 'https://github.com/someone/ALEAPP.git'],
                       check=True, stdin=subprocess.DEVNULL)
        self.assertIsNone(self.check('gh pr create --title t --body b', repo))
        subprocess.run(['git', '-C', str(repo), 'remote', 'add', 'upstream', 'https://github.com/o/r.git'],
                       check=True, stdin=subprocess.DEVNULL)
        self.assertIn('o/r', self.check('gh pr create --title t --body b', repo))
        subprocess.run(['git', '-C', str(repo), 'config', 'remote.origin.gh-resolved', 'base'],
                       check=True, stdin=subprocess.DEVNULL)
        self.assertIsNone(self.check('gh pr create --title t --body b', repo))

    def test_a_repository_in_a_variable(self):
        self.assertIsNone(self.check('R=example-owner/DLEAPP; gh pr create --repo $R --title t --body b'))
        self.assertIsNone(self.check('REPO="example-owner/GLEAPP"\ngh pr create --repo "${REPO}" --title t --body b'))
        self.assertIsNone(self.check('for r in example-owner/iLEAPP example-owner/ALEAPP; do gh pr create -R $r -t t -b b; done'))
        self.assertIsNone(self.check('declare -A RN=( [i]=example-owner/iLEAPP [a]=example-owner/ALEAPP )\n'
                                     'gh pr create --repo ${RN[$r]} --title t --body b'))
        self.assertIn('o/r', self.check('R=o/r; gh pr create --repo $R --title t --body b'))
        self.assertIn('cannot resolve', self.check('send() { gh pr create --repo $2 --title t --body b; }'))

    def test_upstream_proposal_in_our_own_text_needs_a_verdict(self):
        command = 'gh issue create --repo example-owner/ALEAPP --title t --body "To do: send the one-line fix upstream."'
        self.assertIn('proposes', self.check(command))
        body = self.tmp / 'body.md'
        body.write_text('Fixes a crash.\n\n- Send the fix upstream and move the pin once it lands.\n')
        self.assertIn('proposes', self.check(f'gh pr create --repo example-owner/ALEAPP --title t --body-file {body}'))
        self.assertIn('proposes', self.check('gh api repos/example-owner/ALEAPP/issues/3/comments '
                                             '-f body="Should I open an upstream PR?"'))
        for close in ('gh issue close 7 --repo example-owner/ALEAPP --comment "Should I send the fix upstream?"',
                      'gh pr close 7 --repo example-owner/ALEAPP -c "I recommend we send the fix upstream."',
                      'gh pr merge 7 --repo example-owner/ALEAPP --merge --body "TODO: send the fix upstream."'):
            with self.subTest(close=close):
                self.assertIn('proposes', self.check(close))
        self.record('o/r', 'hold', '--why', 'guarded here')
        self.assertIsNone(self.check(command))

    def test_a_body_read_from_stdin_is_checked(self):
        body = self.tmp / 'body.md'
        body.write_text('Fixes a crash.\n\n- Send the fix upstream once it lands.\n')
        gh = 'gh issue comment 3 --repo example-owner/ALEAPP --body-file -'
        for command in (f"{gh} <<'EOF'\nFixes a crash.\nTo do: send the fix upstream.\nEOF",
                        f"cat <<'EOF' | {gh}\nFixes a crash.\nTo do: send the fix upstream.\nEOF",
                        f'{gh} < {body}',
                        f'printf "To do: send the fix upstream." | {gh}'):
            with self.subTest(command=command):
                self.assertIn('proposes', self.check(command))
        for command in (f"{gh} <<'EOF'\nThe decoder bug is still upstream.\nEOF",
                        f"{gh} <<'EOF'\nFixes a crash.\nEOF\necho 'To do: send the fix upstream.'"):
            with self.subTest(command=command):
                self.assertIsNone(self.check(command))

    def test_text_that_only_mentions_upstream_passes(self):
        for body in ('The decoder bug is still upstream.', 'Bumps the pin to the upstream head.',
                     'Rebased on upstream main.', 'Refs #2566. The upstream fix and pin move are still open.'):
            with self.subTest(body=body):
                self.assertIsNone(self.check(f'gh pr create --repo example-owner/ALEAPP --title t --body "{body}"'))

    def test_hook_end_to_end(self):
        def run(command):
            payload = json.dumps({'tool_name': 'Bash', 'tool_input': {'command': command}, 'cwd': str(self.tmp)})
            env = dict(os.environ, HOME=str(self.tmp), LEAPP_QUALITY_CONFIG=str(self.config))
            return subprocess.run([sys.executable, str(HERE / 'upstream_guard.py')], input=payload, text=True,
                                  capture_output=True, env=env, check=True).stdout
        out = json.loads(run('gh pr create --repo o/r --title t --body b'))
        self.assertEqual(out['hookSpecificOutput']['permissionDecision'], 'deny')
        self.assertEqual(run('git status'), '')


class SuggestTests(Base):
    def _transcript(self, final, wrap_ask=None, actions=None):
        lines = [{'type': 'user', 'message': {'content': 'is this worth it?'}},
                 {'type': 'assistant', 'message': {'content': [{'type': 'text', 'text': final}]}}]
        if wrap_ask is not None:
            lines.append({'type': 'assistant', 'message': {'content': [
                {'type': 'tool_use', 'name': 'mcp__ccd_turn__wrap_up',
                 'input': {'recap': 'r', 'ask': wrap_ask, 'actions': actions or []}}]}})
        path = self.tmp / 'transcript.jsonl'
        path.write_text('\n'.join(json.dumps(x) for x in lines))
        return {'transcript_path': str(path)}

    def run_hook(self, data):
        out = io.StringIO()
        with redirect_stdout(out):
            suggest.main_data = None
            with mock.patch('sys.stdin', io.StringIO(json.dumps(data))):
                suggest.main()
        return out.getvalue()

    def test_the_2566_closing_message_is_blocked(self):
        data = self._transcript('I recommend sending the upstream fix now. Once it lands the pin can move.\n\n'
                                'Should I fork it under your account and open that PR, or leave it?')
        self.assertIn('block', self.run_hook(data))

    def test_a_wrap_up_ask_is_read(self):
        data = self._transcript('Done.', 'Open the upstream mister-skinnylegs PR from a fork of yours?',
                                [{'label': 'Send upstream'}])
        self.assertIn('block', self.run_hook(data))

    def test_a_hold_does_not_clear_it_and_a_go_does(self):
        self.record('o/r', 'hold', '--why', 'guarded here')
        data = self._transcript('I recommend sending the upstream fix now.')
        self.assertIn('block', self.run_hook(data))
        self.record('o/r', 'go', '--owner-said', 'send it', '--why', 'asked')
        self.assertEqual(self.run_hook(data), '')

    def test_a_named_repository_needs_its_own_go(self):
        self.record('o/r', 'go', '--owner-said', 'send it', '--why', 'asked')
        named = self._transcript('Should I open the upstream PR on williballenthin/python-evtx?')
        self.assertIn('block', self.run_hook(named))
        self.assertEqual(self.run_hook(self._transcript('Should I open the upstream PR on o/r?')), '')

    def test_hook_end_to_end(self):
        data = self._transcript('I recommend sending the upstream fix now.')
        command = f'{sys.executable} "{HERE / "upstream_suggest_guard.py"}"'
        env = dict(os.environ, HOME=str(self.tmp), LEAPP_QUALITY_CONFIG=str(self.config))
        out = subprocess.run(command, shell=True, input=json.dumps(data), text=True, capture_output=True,
                             env=env, check=True).stdout
        self.assertEqual(json.loads(out)['decision'], 'block')
        self.assertIn('upstream_triage.py', json.loads(out)['reason'])
        data['stop_hook_active'] = True
        out = subprocess.run(command, shell=True, input=json.dumps(data), text=True, capture_output=True,
                             env=env, check=True).stdout
        self.assertEqual(out, '')

    def test_owners_come_from_the_config(self):
        with mock.patch.object(policy, 'OWNED', None), \
                mock.patch.dict(os.environ, {'LEAPP_QUALITY_CONFIG': str(self.config)}):
            self.assertEqual(policy.owned_owners(), frozenset({'example-owner', 'example-org'}))

    def test_blocks_only_once(self):
        data = self._transcript('I recommend sending the upstream fix now.')
        data['stop_hook_active'] = True
        self.assertEqual(self.run_hook(data), '')

    def test_no_proposal_passes(self):
        for text in ('The ALEAPP side is fixed in #2602.', 'The decoder bug is still upstream.',
                     'Rebased on upstream main.'):
            with self.subTest(text=text):
                self.assertEqual(self.run_hook(self._transcript(text)), '')


if __name__ == '__main__':
    unittest.main()
