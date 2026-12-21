"""Issue filing takes its owner from the caller and files nothing in a dry run. Nothing here calls GitHub."""
import importlib.util
import json
import re
import pathlib
import tempfile
import unittest
from unittest.mock import patch

SPEC = importlib.util.spec_from_file_location('recheck', pathlib.Path(__file__).resolve().with_name('recheck.py'))
recheck = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(recheck)


class Done:
    def __init__(self, stdout='[]', code=0):
        self.returncode, self.stdout, self.stderr = code, stdout, ''


DRIFT = {'module': 'a.py', 'artifact': 'a', 'key': 'k1', 'declared': '8', 'actual': '1'}


class FileIssues(unittest.TestCase):
    def test_dry_run_searches_the_owners_repo_and_files_nothing(self):
        calls = []
        with patch.object(recheck, 'run', side_effect=lambda cmd, **kw: calls.append(cmd) or Done()):
            filed = recheck.file_issues('example-owner', 'ALEAPP', 'abc', [{'status': 'drifted', 'drifts': [DRIFT]}], True)
        self.assertEqual(filed, [])
        self.assertEqual(len(calls), 1)
        self.assertIn('example-owner/ALEAPP', calls[0])
        self.assertNotIn('create', calls[0])

    def test_an_open_issue_with_the_marker_is_not_filed_again(self):
        body = json.dumps([{'number': 1, 'body': recheck.MARKER.format(module='a.py')}])
        calls = []
        with patch.object(recheck, 'run', side_effect=lambda cmd, **kw: calls.append(cmd) or Done(body)):
            recheck.file_issues('example-owner', 'ALEAPP', 'abc', [{'status': 'drifted', 'drifts': [DRIFT]}], False)
        self.assertFalse(any('create' in cmd for cmd in calls))

    def test_drift_on_an_untrusted_key_alone_files_nothing(self):
        with patch.object(recheck, 'run', side_effect=AssertionError):
            recheck.file_issues('example-owner', 'ALEAPP', 'abc', [{'status': 'could not check', 'drifts': [DRIFT]}], False)


class Owner(unittest.TestCase):
    def owner_used(self, config):
        """Run main() as far as the corpus check and return the owner it would file under."""
        seen = {}
        real = recheck.kit_config.need

        def need(data, name):
            value = real(data, name)
            seen.setdefault(name, value)
            return value
        with patch.object(recheck.kit_config, 'load', return_value=config), \
                patch.object(recheck.kit_config, 'need', side_effect=need), \
                patch('sys.argv', ['recheck.py', '--core', 'ALEAPP', '--file-issues', '--dry-run']):
            code = recheck.main()
        return code, seen

    BASE = {'github_owner': 'example-owner', 'repos_dir': '/nonexistent', 'corpus_roots': '/nonexistent/roots.json',
            'work_dir': '/nonexistent'}

    def test_a_bad_owner_map_cannot_check(self):
        code, _ = self.owner_used({**self.BASE, 'repo_owners': []})
        self.assertEqual(code, 2)

    def test_an_override_for_the_core_is_used(self):
        captured = {}
        with patch.object(recheck, 'file_issues', side_effect=lambda owner, *a: captured.setdefault('owner', owner)):
            code, seen = self.owner_used({**self.BASE, 'repo_owners': {'aleapp': 'example-org'}})
        self.assertEqual(code, 2)  # stops at the missing corpus, after the owner is resolved
        self.assertNotIn('github_owner', seen)


class NeedsInput(unittest.TestCase):
    def test_values_measured_with_an_input_match(self):
        for value in ('Android 16 | Signal 8.35.4, with the recovery key | 7 rows',
                      'iOS 14.3 | encrypted iTunes backup | 12 rows',
                      'Desktop app, credential supplied | 5 rows',
                      'Windows 11 | 12 rows (with --windows-user-password)',
                      'iOS 18 | 1 row (run with --keychain)',
                      'test volume; run -t raw on disk.vhd | 4 rows',
                      'flash image inside the zip, run as raw input | 1 row',
                      'iOS 12.4 | 1 row (run on the diagnostic files alone)'):
            with self.subTest(value=value):
                self.assertTrue(recheck.NEEDS_INPUT_RE.search(value))

    def test_plain_counts_do_not_match(self):
        for value in ('iOS 14.3 | 42 rows', 'Android 14 | 3 rows', 'with a keyboard | 2 rows',
                      'iTunes backup | 38 rows', 'Head unit, via -t iva | 507 rows',
                      'raw flash image | 0 rows, no config file in the listing'):
            with self.subTest(value=value):
                self.assertFalse(recheck.NEEDS_INPUT_RE.search(value))



LOG = """[1/4] good [mod_a] artifact started at 01:00:00 UTC
Found 3 records
good [mod_a] artifact completed in 0.1s

[2/4] empty [mod_a] artifact started at 01:00:01 UTC
No file found
empty [mod_a] artifact completed in 0.0s

[-] broken [mod_b] artifact started at 01:00:02 UTC
Reading broken artifact had errors!
Exception Traceback: Traceback (most recent call last):
  File "x.py", line 1, in broken
AttributeError: 'Walker' object has no attribute 'gone'

broken [mod_b] artifact failed after 0.0s

[3/4] needs_dep [mod_c] artifact started at 01:00:03 UTC
ModuleNotFoundError: No module named 'somelib'
needs_dep [mod_c] artifact failed after 0.0s

[-] gated [mod_e] artifact started at 01:00:05 UTC
KeyError: 'keychain'
gated [mod_e] artifact failed after 0.0s

[-] bare [mod_f] artifact started at 01:00:06 UTC
ImportError
bare [mod_f] artifact failed after 0.0s

[4/4] cut_off [mod_d] artifact started at 01:00:04 UTC
"""

MODULES = {
    'mod_a.py': "__artifacts_v2__ = {'good': {'sample_data': {'k1': 'x | 3 rows'}},"
                " 'empty': {'sample_data': {'k1': 'x | 0 rows'}}}\n",
    'mod_b.py': "__artifacts_v2__ = {'broken': {'sample_data': {'k1': 'x | 0 rows'}}}\n",
    'mod_c.py': "__artifacts_v2__ = {'needs_dep': {'sample_data': {'k1': 'x | 2 rows'}}}\n",
    'mod_d.py': "__artifacts_v2__ = {'cut_off': {'sample_data': {'k2': 'x | 1 row'}}}\n",
    'mod_e.py': "__artifacts_v2__ = {'gated': {'sample_data': {'k1': 'x | 2 rows (run with --keychain)'}}}\n",
    'mod_f.py': "__artifacts_v2__ = {'bare': {'sample_data': {'k1': 'x | 1 row'}}}\n",
}


class ToolLog(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.tree = pathlib.Path(self.dir.name)
        (self.tree / 'scripts' / 'artifacts').mkdir(parents=True)
        for name, text in MODULES.items():
            (self.tree / 'scripts' / 'artifacts' / name).write_text(text)
        recheck.sample_values.cache_clear()

    def tearDown(self):
        self.dir.cleanup()
        recheck.sample_values.cache_clear()

    def test_blocks(self):
        blocks = recheck.parse_tool_log(LOG)
        self.assertFalse(blocks['good']['failed'])
        self.assertTrue(blocks['empty']['no_file'])
        self.assertTrue(blocks['broken']['failed'])
        self.assertIn('AttributeError', blocks['broken']['error'])
        self.assertTrue(blocks['cut_off']['failed'], 'a block that never ends is not a pass')

    def test_findings_sort_crashes_environment_and_hollow_zeros(self):
        crashes, hollow, environment = recheck.tool_log_findings(self.tree, 'k1', recheck.parse_tool_log(LOG))
        self.assertEqual([c['artifact'] for c in crashes], ['broken'])
        self.assertEqual([e['artifact'] for e in environment], ['bare', 'needs_dep'],
                         'a bare ImportError line is an environment error; a gated count is skipped')
        self.assertEqual([h['artifact'] for h in hollow], ['empty'])
        self.assertEqual(crashes[0]['module'], 'mod_b.py', 'module spelled as the issue marker spells it')

    def test_an_unfinished_block_counts_as_raised(self):
        crashes, _, _ = recheck.tool_log_findings(self.tree, 'k2', recheck.parse_tool_log(LOG))
        self.assertEqual([c['artifact'] for c in crashes], ['cut_off'])

    def test_a_crash_on_a_trusted_key_is_filed(self):
        crash = {'module': 'mod_b.py', 'artifact': 'broken', 'key': 'k1', 'declared': 0,
                 'error': "AttributeError: '/private/case/evidence.db' has no attribute"}
        made = []

        def fake(cmd, **kw):
            made.append(cmd)
            return Done('[]' if 'list' in cmd else 'https://example.invalid/1')
        with patch.object(recheck, 'run', side_effect=fake):
            recheck.file_issues('example-owner', 'DLEAPP', 'abc',
                                [{'status': 'drifted', 'drifts': [], 'crashes': [crash]}], False)
        body = next(c for c in made if 'create' in c)
        text = body[body.index('--body') + 1]
        self.assertIn('the artifact raised AttributeError', text)
        self.assertNotIn('evidence.db', text, 'the exception message stays local')
        self.assertIn(recheck.MARKER.format(module='mod_b.py'), text)


class Report(unittest.TestCase):
    def test_a_crash_on_an_untrusted_key_is_reported(self):
        crash = {'module': 'mod_b.py', 'artifact': 'broken', 'key': 'k1', 'declared': 0, 'error': 'AttributeError: x'}
        result = {'key': 'k1', 'status': 'could not check', 'drifts': [], 'crashes': [crash], 'hollow': [],
                  'tool_log': None, 'run_errors': ['ERROR x'], 'exit': 1, 'seconds': 1}
        with tempfile.TemporaryDirectory() as d:
            recheck.write_report(pathlib.Path(d), 'DLEAPP', 'abc', [result], [], [], [])
            text = (pathlib.Path(d) / 'report.md').read_text()
        self.assertIn('broken on k1: declares 0, the artifact raised AttributeError: x', text)
        self.assertIn('## Tool run log missing', text)


DB_LOG = """[1/2] fine [mod_a] artifact started at 01:00:00 UTC
fine [mod_a] artifact completed in 0.1s

[2/2] schema [mod_b] artifact started at 01:00:01 UTC
- no such column: latitude
schema [mod_b] artifact completed in 0.1s
"""
GUARD = ("ERROR    --run 'k1': an artifact caught a database error, so any short table below may be the "
         "error and not the evidence: - no such column: latitude")
CAUGHT = re.compile(r"no such column|no such table", re.I)


class DatabaseErrorBlame(unittest.TestCase):
    def test_a_caught_line_inside_one_block_blames_only_that_artifact(self):
        blamed, left = recheck.blame_database_errors([GUARD], DB_LOG, CAUGHT)
        self.assertEqual(blamed, {'schema': '- no such column: latitude'})
        self.assertEqual(left, [])

    def test_a_caught_line_outside_any_block_keeps_the_key_unchecked(self):
        log = "- no such column: latitude\n" + DB_LOG
        self.assertEqual(recheck.blame_database_errors([GUARD], log, CAUGHT), (None, [GUARD]))

    def test_a_reported_line_missing_from_the_log_keeps_the_key_unchecked(self):
        log = DB_LOG.replace('latitude', 'longitude')
        self.assertEqual(recheck.blame_database_errors([GUARD], log, CAUGHT)[0], None)

    def test_other_run_errors_stay(self):
        other = "ERROR    --run 'k1': ileapp.py exited 0 but never printed 'Report generation Completed.'"
        _, left = recheck.blame_database_errors([GUARD, other], DB_LOG, CAUGHT)
        self.assertEqual(left, [other])

    def test_the_pattern_is_read_from_the_trees_validator(self):
        with tempfile.TemporaryDirectory() as d:
            v = pathlib.Path(d) / 'admin' / 'scripts'
            v.mkdir(parents=True)
            (v / 'validate_sample_data.py').write_text(
                'import re\nCAUGHT_ERROR_RE = re.compile(\n    r"no such column|"\n    r"no such table", re.I)\n')
            rx = recheck.caught_error_re(d)
        self.assertTrue(rx.search('- No such table: X'))
        self.assertFalse(rx.search('file is not a database'))

    def test_a_pattern_the_kit_cannot_rebuild_keeps_the_guard(self):
        with tempfile.TemporaryDirectory() as d:
            v = pathlib.Path(d) / 'admin' / 'scripts'
            v.mkdir(parents=True)
            (v / 'validate_sample_data.py').write_text('import re\nCAUGHT_ERROR_RE = re.compile(b"x")\n')
            self.assertIsNone(recheck.caught_error_re(d))


class ReaderPins(unittest.TestCase):
    A, B = 'a' * 40, 'b' * 40

    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.tree = pathlib.Path(self.dir.name)
        art = self.tree / 'scripts' / 'artifacts'
        art.mkdir(parents=True)
        (self.tree / 'requirements-lock.txt').write_text(
            f'# old_reader @ git+https://example.invalid/o.git@{self.B}\n'
            f'some-reader @ git+https://example.invalid/r.git@{self.A}\nplain==1.0\n')
        (art / 'direct.py').write_text('def f():\n    from some_reader import x\n    return x\n')
        (art / 'dynamic.py').write_text("import importlib\nM = importlib.import_module('some_reader.sub')\n")
        (art / 'through.py').write_text('from scripts.helper import y\n')
        (art / 'other.py').write_text('# some_reader is only named here\nimport json\n')
        (self.tree / 'scripts' / 'helper.py').write_text('import some_reader\nimport scripts.artifacts.through\n')

    def tearDown(self):
        self.dir.cleanup()

    def test_only_a_different_commit_is_stale(self):
        self.assertEqual(recheck.git_pins(self.tree), {'some_reader': self.A})
        with patch.object(recheck, 'installed_commit', return_value=self.A):
            self.assertEqual(recheck.stale_pins(self.tree), {})
        for have in (self.B, None):
            with patch.object(recheck, 'installed_commit', return_value=have):
                self.assertEqual(recheck.stale_pins(self.tree), {'some_reader': (self.A, have)})

    def test_modules_that_import_the_reader(self):
        self.assertEqual(recheck.modules_using(self.tree, {'some_reader'}), {'direct.py', 'dynamic.py', 'through.py'})

    def test_an_import_cycle_hides_nothing(self):
        art = self.tree / 'scripts' / 'artifacts'
        (art / 'a_first.py').write_text('import scripts.artifacts.b_second\nimport some_reader\n')
        (art / 'b_second.py').write_text('import scripts.artifacts.a_first\n')
        self.assertLessEqual({'a_first.py', 'b_second.py'}, recheck.modules_using(self.tree, {'some_reader'}))

    def check(self, stale_modules):
        text = ("ERROR direct.py:a declares 39 row(s) for 'k1' but the run's LAVA output holds 0\n"
                "--run 'k1': compared 1 artifact(s)\n1 error(s), 0 warning(s)\n")
        recheck.sample_values.cache_clear()
        with tempfile.TemporaryDirectory() as out, patch.object(recheck, 'run', return_value=Done(text)):
            return recheck.check_key(self.tree, 'k1', 'samples.json', pathlib.Path(out), '', stale_modules)

    def test_a_difference_with_another_reader_version_is_set_aside_and_reported(self):
        self.assertEqual(self.check(frozenset())['status'], 'drifted')
        result = self.check({'direct.py'})
        self.assertEqual((result['status'], result['drifts']), ('could not check', []))
        self.assertIn('1 difference(s)', result['run_errors'][0])
        self.assertEqual([d['artifact'] for d in result['other_reader']], ['a'])
        with tempfile.TemporaryDirectory() as d:
            recheck.write_report(pathlib.Path(d), 'ALEAPP', 'abc', [result], [], [], [], {'some_reader': (self.A, None)})
            text = (pathlib.Path(d) / 'report.md').read_text()
        self.assertIn('- some_reader: pinned aaaaaaaa, installed none from git', text)
        self.assertIn('- direct.py a on k1: declares 39, main gives 0', text)


class NotRegisteredNoise(unittest.TestCase):
    def test_the_line_names_the_key(self):
        line = "ERROR    corpus 'other_key' is cited by 3 artifact(s) but is not in the registry (first: a.py:a)"
        self.assertEqual(recheck.NOT_REGISTERED_RE.search(line).group('key'), 'other_key')


if __name__ == '__main__':
    unittest.main()
