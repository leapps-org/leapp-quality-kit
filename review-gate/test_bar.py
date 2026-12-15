"""The bar verdicts: what each kind needs, what the gate refuses, and what the push and reply guard refuses.
Nothing here reaches GitHub; every gh call is replaced."""
import datetime
import io
import json
import pathlib
import tempfile
import unittest
from unittest.mock import patch

import bar
import bar_guard as guard
import bar_triage as triage
import review_gate as gate

HEAD = 'a' * 40
OLD = 'b' * 40
CONFIG = {'github_owner': 'example-owner', 'owner_id': 1000,
          'greptile_repos': ['iLEAPP', 'ALEAPP'], 'mac_review_repos': ['iLEAPP', 'ALEAPP', 'DLEAPP'],
          'owner_mac_review_repos': ['DLEAPP'], 'app_review_repos': ['GLEAPP'], 'checks_only_repos': ['LAVA']}
MARK = '\n\n' + bar.REVIEWER_MARK


def finding(comment=11, head=HEAD, resolved=False, created='2026-12-11T12:00:00Z', mac=True, replies=0):
    first = {'databaseId': comment, 'createdAt': created, 'originalCommit': {'oid': head},
             'author': {'login': 'example-owner' if mac else 'greptile-apps'},
             'body': 'Finding: x' + (MARK if mac else '')}
    rest = [{'databaseId': comment + 100 + n, 'author': {'login': 'example-owner'}, 'body': 'reply'}
            for n in range(replies)]
    return {'id': f'PRRT_{comment}', 'isResolved': resolved, 'isOutdated': False, 'path': 'a.py', 'line': 5,
            'comments': {'nodes': [first, *rest]}}


def person(comment=50):
    return {'id': f'PRRT_{comment}', 'isResolved': False, 'path': 'a.py', 'line': 1,
            'comments': {'nodes': [{'databaseId': comment, 'createdAt': '2026-12-11T12:00:00Z',
                                    'author': {'login': 'someone'}, 'body': 'please rename'}]}}


BLOCK = {'verdict': 'block', 'criterion': 1, 'natural': True, 'why': 'normal mail drops rows'}
DECLINE = {'verdict': 'decline', 'why': 'needs a crafted file'}


class Verdicts(unittest.TestCase):
    def test_each_kind_needs_its_evidence(self):
        self.assertIsNone(bar.valid(BLOCK))
        self.assertIsNone(bar.valid(DECLINE))
        self.assertIsNone(bar.valid({'verdict': 'later', 'why': 'w', 'issue': 'https://github.com/o/r/issues/3'}))
        self.assertIsNone(bar.valid({'verdict': 'owner-fix', 'why': 'w', 'owner_said': 'Yes, push the guard'}))
        for bad in ({**BLOCK, 'criterion': None}, {**BLOCK, 'criterion': 5}, {**DECLINE, 'why': ' '},
                    {'verdict': 'later', 'why': 'w', 'issue': 'see later'}, {'verdict': 'owner-fix', 'why': 'w'},
                    {'verdict': 'maybe', 'why': 'w'}):
            self.assertIsNotNone(bar.valid(bad), bad)

    def test_crafted_input_cannot_be_recorded_as_a_block(self):
        self.assertIn('Crafted input is below the bar', bar.valid({**BLOCK, 'natural': False}))
        self.assertIsNotNone(bar.valid({k: v for k, v in BLOCK.items() if k != 'natural'}))

    def test_only_review_bot_threads_are_findings(self):
        self.assertTrue(bar.is_finding(finding()))
        self.assertTrue(bar.is_finding(finding(mac=False)))
        self.assertFalse(bar.is_finding(person()))
        self.assertFalse(bar.is_finding({'comments': {'nodes': []}}))

    def test_a_ledger_drops_entries_that_are_not_valid(self):
        with tempfile.TemporaryDirectory() as folder:
            path = bar.ledger_path(pathlib.Path(folder), 'ALEAPP', 1)
            path.parent.mkdir(parents=True)
            path.write_text(json.dumps({'11': BLOCK, '12': {**BLOCK, 'natural': False}}), encoding='utf-8')
            self.assertEqual(list(bar.load(pathlib.Path(folder), 'ALEAPP', 1)), ['11'])
            path.write_text('[', encoding='utf-8')
            with self.assertRaises(bar.LedgerError):
                bar.load(pathlib.Path(folder), 'ALEAPP', 1)


class Push(unittest.TestCase):
    def test_no_finding_on_the_head_allows_the_push(self):
        self.assertIsNone(bar.push_problem([finding(head=OLD), person()], {}, HEAD, 'ALEAPP', 1))

    def test_a_resolved_finding_on_the_head_still_counts(self):
        self.assertIn('no bar verdict', bar.push_problem([finding(resolved=True)], {}, HEAD, 'ALEAPP', 1))
        self.assertIn('a reply, not a push', bar.push_problem([finding(resolved=True)], {'11': DECLINE}, HEAD, 'ALEAPP', 1))

    def test_a_finding_on_the_head_with_no_verdict_blocks(self):
        self.assertIn('no bar verdict', bar.push_problem([finding()], {}, HEAD, 'ALEAPP', 1))

    def test_only_below_bar_verdicts_means_reply_not_push(self):
        problem = bar.push_problem([finding()], {'11': DECLINE}, HEAD, 'ALEAPP', 1)
        self.assertIn('a reply, not a push', problem)

    def test_a_block_or_the_owners_words_allow_the_push(self):
        self.assertIsNone(bar.push_problem([finding(), finding(12)], {'11': BLOCK, '12': DECLINE}, HEAD, 'ALEAPP', 1))
        owner = {'verdict': 'owner-fix', 'why': 'w', 'owner_said': 'Yes, push the cleanup'}
        self.assertIsNone(bar.push_problem([finding()], {'11': owner}, HEAD, 'ALEAPP', 1))

    def test_a_block_on_a_withheld_finding_of_this_head_allows_the_push(self):
        ledger = {'11': DECLINE, bar.withheld_key(HEAD, 1): BLOCK}
        self.assertIsNone(bar.push_problem([finding()], ledger, HEAD, 'ALEAPP', 1))
        for other in ({'11': DECLINE, bar.withheld_key(OLD, 1): BLOCK}, {'11': DECLINE, bar.withheld_key(HEAD, 1): DECLINE}):
            self.assertIn('a reply, not a push', bar.push_problem([finding()], other, HEAD, 'ALEAPP', 1))
        self.assertIn('no bar verdict', bar.push_problem([finding()], {bar.withheld_key(HEAD, 1): BLOCK}, HEAD, 'ALEAPP', 1))

    def test_the_withheld_list_is_read_from_its_own_section_only(self):
        report = ('## Findings posted on this revision\n\n1. `a.py:3`: posted\n\n'
                  '## Findings withheld from the PR, to judge here\n\n1. `b.py:7`: kept\n2. `c.py:9`: kept\n\n'
                  '## Other\n\n3. `d.py:1`: no\n')
        self.assertEqual(bar.withheld_findings(report), {1: 'b.py:7', 2: 'c.py:9'})


class Gate(unittest.TestCase):
    def setUp(self):
        gate.configure(CONFIG)

    def pr(self):
        return {'repo': 'ALEAPP', 'number': 1, 'head': HEAD, 'author_id': 2, 'state': 'open', 'draft': False,
                'mergeable': True}

    def decide(self, threads, ledger, since):
        runs = [{'id': 1, 'name': 't', 'status': 'completed', 'conclusion': 'success', 'app': {'slug': 'x'}}]
        with patch.object(gate, 'BAR_SINCE', since):
            return gate.decide(self.pr(), runs, [], threads, True, HEAD, HEAD, ledger)[1]

    def test_findings_since_the_cutoff_need_a_verdict(self):
        since = bar.parse_time('2026-12-11T00:00:00Z')
        answered = finding(resolved=True, replies=1)
        self.assertTrue(any('has no bar verdict' in p for p in self.decide([answered], {}, since)))
        self.assertEqual(self.decide([answered], {'11': DECLINE}, since), [])

    def test_older_findings_and_no_cutoff_are_not_checked(self):
        older = finding(resolved=True, replies=1, created='2026-12-10T00:00:00Z')
        self.assertEqual(self.decide([older], {}, bar.parse_time('2026-12-11T00:00:00Z')), [])
        self.assertEqual(self.decide([finding(resolved=True, replies=1)], {}, None), [])

    def test_the_cutoff_must_carry_a_zone(self):
        for value in ('2026-12-11T00:00:00', 'soon'):
            with self.assertRaises(gate.kit_config.ConfigError):
                gate.configure({**CONFIG, 'bar_verdicts_since': value})
        gate.configure({**CONFIG, 'bar_verdicts_since': '2026-12-11T00:00:00Z'})
        self.assertIsNotNone(gate.BAR_SINCE)


class Triage(unittest.TestCase):
    def run_triage(self, folder, *argv):
        out = io.StringIO()
        with patch.object(triage.kit_config, 'load', return_value={**CONFIG, 'attestations_dir': folder}), \
                patch.object(triage.gate, 'read_threads', return_value=[finding(), person()]), \
                patch('sys.stdout', out):
            code = triage.main(['ALEAPP', '1', *argv])
        return code, out.getvalue()

    def test_records_a_valid_verdict_and_refuses_the_rest(self):
        with tempfile.TemporaryDirectory() as folder:
            code, text = self.run_triage(folder, '11', 'block', '--criterion', '1', '--natural', 'no', '--why', 'x')
            self.assertEqual(code, 1)
            self.assertIn('Crafted input', text)
            self.assertEqual(self.run_triage(folder, '50', 'decline', '--why', 'x')[0], 1)
            self.assertEqual(self.run_triage(folder, '11', 'decline', '--why', 'crafted')[0], 0)
            ledger = bar.load(pathlib.Path(folder), 'ALEAPP', 1)
            self.assertEqual(ledger['11']['verdict'], 'decline')
            self.assertEqual(ledger['11']['thread'], 'PRRT_11')
            self.assertIn('comment 11 at a.py:5 (open): decline', self.run_triage(folder)[1])

    def test_a_withheld_finding_is_recorded_from_the_report_on_its_head(self):
        with tempfile.TemporaryDirectory() as folder:
            store = pathlib.Path(folder) / 'store' / 'reviews.sqlite3'
            (store.parent / 'reports').mkdir(parents=True)
            (store.parent / 'reports' / f'PR-1-{HEAD}.md').write_text(
                '## Findings withheld from the PR, to judge here\n\n1. `b.py:7`: kept\n', encoding='utf-8')
            with patch.object(triage.gate, 'mac_store', return_value=store):
                self.assertEqual(self.run_triage(folder, '--withheld', f'{HEAD}:2', 'decline', '--why', 'x')[0], 1)
                self.assertEqual(self.run_triage(folder, '--withheld', f'{OLD}:1', 'decline', '--why', 'x')[0], 2)
                self.assertEqual(self.run_triage(folder, '--withheld', 'abc:1', 'decline', '--why', 'x')[0], 1)
                self.assertEqual(self.run_triage(folder, '--withheld', f'{HEAD}:\u0661', 'decline', '--why', 'x')[0], 1)
                code, text = self.run_triage(folder, '--withheld', f'{HEAD}:1', 'block', '--criterion', '1',
                                             '--natural', 'yes', '--why', 'x')
                self.assertEqual(code, 0, text)
                self.assertEqual(bar.load(pathlib.Path(folder), 'ALEAPP', 1)[bar.withheld_key(HEAD, 1)]['at'], 'b.py:7')
                self.assertIn('withheld item 1 on aaaaaaaa at b.py:7: block', self.run_triage(folder)[1])

    def test_a_repo_under_another_owner_is_refused(self):
        out = io.StringIO()
        with patch.object(triage.kit_config, 'load', return_value=CONFIG), patch('sys.stdout', out):
            self.assertEqual(triage.main(['someone-else/ALEAPP', '1']), 2)
        self.assertIn('is not under example-owner', out.getvalue())


class Hook(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()  # pylint: disable=consider-using-with
        self.config = {**CONFIG, 'attestations_dir': self.folder.name}

    def tearDown(self):
        self.folder.cleanup()

    def hook(self, command, threads=(), pulls=None, ledger=None, node=None):
        if ledger:
            bar.save(pathlib.Path(self.folder.name), 'ALEAPP', 7, ledger)

        def fake_gh(*args):
            if args[1].startswith('repos/') and '/pulls?' in args[1]:
                return pulls if pulls is not None else [{'number': 7, 'head': {'sha': HEAD}}]
            if args[1] == 'graphql':
                return node or {}
            raise AssertionError(args)
        out = io.StringIO()
        payload = {'tool_name': 'Bash', 'tool_input': {'command': command}, 'cwd': self.folder.name}
        with patch.object(guard.kit_config, 'load', return_value=self.config), \
                patch.object(guard.gate, 'gh', side_effect=fake_gh), \
                patch.object(guard.gate, 'read_threads', return_value=list(threads)), \
                patch('sys.stdin', io.StringIO(json.dumps(payload))), patch('sys.stdout', out):
            self.assertEqual(guard.main(), 0)
        text = out.getvalue()
        return json.loads(text)['hookSpecificOutput']['permissionDecisionReason'] if text else None

    FORK_PUSH = ('cd /x/wt && git push --force-with-lease=feat/x:abc https://github.com/contrib/ALEAPP.git '
                 'HEAD:refs/heads/feat/x')

    def test_a_push_to_a_fork_answering_a_declined_finding_is_refused(self):
        self.assertIn('a reply, not a push', self.hook(self.FORK_PUSH, [finding()], ledger={'11': DECLINE}))

    def test_a_push_with_an_unrecorded_finding_is_refused_even_indented_in_a_script(self):
        self.assertIn('no bar verdict', self.hook('bash <<\'SH\'\n  ' + self.FORK_PUSH + '\nSH', [finding()]))

    def test_a_push_answering_a_block_goes_ahead(self):
        self.assertIsNone(self.hook(self.FORK_PUSH, [finding()], ledger={'11': BLOCK}))

    def test_pushes_with_no_pr_or_no_head_finding_or_an_uncovered_repo_go_ahead(self):
        self.assertIsNone(self.hook(self.FORK_PUSH, [finding()], pulls=[]))
        self.assertIsNone(self.hook(self.FORK_PUSH, [finding(head=OLD)]))
        self.assertIsNone(self.hook('git push https://github.com/someone/other.git main', [finding()]))
        self.assertIsNone(self.hook('git push https://github.com/contrib/ALEAPP.git --delete feat/x', [finding()]))

    def test_an_unreadable_push_to_a_covered_repo_is_refused(self):
        self.assertIn('could not be read', self.hook('git push https://github.com/contrib/ALEAPP.git HEAD:$B'))

    def test_a_reply_to_a_finding_needs_its_verdict(self):
        reply = 'gh api -X POST repos/example-owner/ALEAPP/pulls/7/comments/11/replies -F body=@r.md'
        self.assertIn('no bar verdict', self.hook(reply, [finding()]))
        self.assertIsNone(self.hook(reply, [finding()], ledger={'11': DECLINE}))
        people = 'gh api -X POST repos/example-owner/ALEAPP/pulls/7/comments/50/replies -F body=@r.md'
        self.assertIsNone(self.hook(people, [person()]))

    def test_resolving_a_finding_needs_its_verdict(self):
        node = {'data': {'node': {'pullRequest': {'number': 7, 'repository': {
            'name': 'ALEAPP', 'owner': {'login': 'example-owner'}}}}}}
        command = 'gh api graphql -f query="mutation{resolveReviewThread(input:{threadId:\\"PRRT_11\\"}){thread{isResolved}}}"'
        self.assertIn('no bar verdict', self.hook(command, [finding()], node=node))
        self.assertIsNone(self.hook(command, [finding()], node=node, ledger={'11': DECLINE}))

    def test_ordinary_commands_are_not_touched(self):
        for command in ('ls -la', 'git status', 'python3 -m unittest'):
            self.assertIsNone(self.hook(command))

    def test_a_gh_failure_on_a_covered_push_is_refused(self):
        with patch.object(guard, 'open_prs', side_effect=gate.CouldNotCheck('gh api failed (exit 1)')):
            self.assertIn('could not check', self.hook(self.FORK_PUSH, [finding()]))


    def test_a_plain_push_checks_the_destination_git_would_use(self):
        answers = {('remote', 'get-url', 'fork'): 'https://github.com/contrib/ALEAPP.git',
                   ('rev-parse', '--abbrev-ref', '--symbolic-full-name', '@{push}'): 'fork/feat/x',
                   ('branch', '--show-current'): 'local-name'}
        seen = []

        def fake_pulls(owner, repo, branch):
            seen.append((owner, repo, branch))
            return [{'number': 7, 'head': {'sha': HEAD}}]
        with patch.object(guard, 'git', side_effect=lambda d, *a: answers.get(a)), \
                patch.object(guard, 'open_prs', side_effect=fake_pulls):
            self.assertIn('no bar verdict', self.hook('git push', [finding()]))
        self.assertEqual(seen, [('contrib', 'ALEAPP', 'feat/x')])

    def test_every_open_pr_on_the_branch_is_checked(self):
        pulls = [{'number': 8, 'head': {'sha': OLD}}, {'number': 7, 'head': {'sha': HEAD}}]
        self.assertIn('no bar verdict', self.hook(self.FORK_PUSH, [finding()], pulls=pulls))

    def test_a_thread_id_passed_as_a_variable_is_checked_and_an_unnamed_one_refused(self):
        node = {'data': {'node': {'pullRequest': {'number': 7, 'repository': {
            'name': 'ALEAPP', 'owner': {'login': 'example-owner'}}}}}}
        variable = ('gh api graphql -f query=\'mutation($t:ID!){resolveReviewThread(input:{threadId:$t})'
                    '{thread{isResolved}}}\' -f threadId=PRRT_11')
        self.assertIn('no bar verdict', self.hook(variable, [finding()], node=node))
        unnamed = 'gh api graphql --input body.json  # resolveReviewThread'
        self.assertIn('does not name its thread', self.hook(unnamed))

    def test_the_ledger_is_owner_only(self):
        bar.save(pathlib.Path(self.folder.name), 'ALEAPP', 9, {'11': DECLINE})
        mode = bar.ledger_path(pathlib.Path(self.folder.name), 'ALEAPP', 9).stat().st_mode & 0o777
        self.assertEqual(mode, 0o600)


    def test_a_branch_name_cannot_change_the_pr_filter(self):
        seen = []
        with patch.object(guard.gate, 'gh', side_effect=lambda *a: seen.append(a[1]) or []):
            guard.gate.configure(self.config)
            guard.open_prs('contrib', 'ALEAPP', 'feat&state=closed')
        self.assertIn('head=contrib%3Afeat%26state%3Dclosed', seen[0])

    def test_a_thread_id_field_without_the_mutation_is_not_checked(self):
        self.assertIsNone(self.hook('gh api graphql -f query=@q.graphql -f threadId=PRRT_11 # push'))

    def test_a_failed_check_of_a_push_inside_a_script_denies(self):
        script = pathlib.Path(self.folder.name) / 'ship.sh'
        script.write_text(self.FORK_PUSH + '\n', encoding='utf-8')
        with patch.object(guard, 'open_prs', side_effect=gate.CouldNotCheck('gh api failed (exit 1)')):
            self.assertIn('could not check', self.hook(f'bash {script}', [finding()]))


if __name__ == '__main__':
    unittest.main()
