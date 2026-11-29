"""The parts of prepare.py that read a diff and a source file. No network, no checkout."""
import os
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
import prepare  # noqa: E402

PATCH = '''diff --git a/tool.py b/tool.py
index 1111111..2222222 100644
--- a/tool.py
+++ b/tool.py
@@ -3,6 +3,7 @@ def main():
     args = parse()
     if args.bad:
-        return
+        print('bad')
+        sys.exit(1)
     run(args)

 def run(args):
@@ -20,2 +22,3 @@ def run(args):
     work(args)
+    finish(args)
     return True
diff --git a/new_test.py b/new_test.py
new file mode 100644
--- /dev/null
+++ b/new_test.py
@@ -0,0 +1,2 @@
+def test_it():
+    assert True
diff --git a/gone.py b/gone.py
deleted file mode 100644
--- a/gone.py
+++ /dev/null
@@ -1 +0,0 @@
-x = 1
'''

HEAD_SOURCE = '''import sys


def main():
    args = parse()
    if args.bad:
        print('bad')
        sys.exit(1)
    run(args)


class Runner:
    def go(self):
        helper_call()
'''


class TestLinkedIssues(unittest.TestCase):

    def test_closing_words_and_github_list_are_merged(self):
        body = 'Fixes #12. Also closes #7, and see #99 for context. Resolved: #3'
        refs = [{'number': 12, 'repository': {'name': 'X', 'owner': {'login': 'o'}}},
                {'number': 40, 'repository': {'name': 'X', 'owner': {'login': 'o'}}}]
        self.assertEqual(prepare.linked_issues('o/X', body, refs),
                         [('o/X', 3), ('o/X', 7), ('o/X', 12), ('o/X', 40)])

    def test_an_issue_in_another_repository_keeps_its_repository(self):
        refs = [{'number': 5, 'repository': {'name': 'Other', 'owner': {'login': 'p'}}}]
        self.assertEqual(prepare.linked_issues('o/X', 'Fixes q/Third#9', refs),
                         [('p/Other', 5), ('q/Third', 9)])

    def test_a_mention_is_not_a_link(self):
        self.assertEqual(prepare.linked_issues('o/X', 'see #5 and #6'), [])


class TestChangedLines(unittest.TestCase):

    def test_new_and_old_line_numbers(self):
        files = prepare.changed_lines(PATCH)
        self.assertEqual(files['tool.py']['added'], {5, 6, 23})
        self.assertEqual(files['tool.py']['removed'], {5})
        self.assertEqual(files['new_test.py']['added'], {1, 2})

    def test_a_deleted_file_keeps_its_old_path_and_lines(self):
        files = prepare.changed_lines(PATCH)
        self.assertEqual(files['gone.py'], {'added': set(), 'removed': {1}})

    def test_a_renamed_file_names_its_old_path(self):
        patch = """diff --git a/old.py b/new.py
similarity index 90%
rename from old.py
rename to new.py
--- a/old.py
+++ b/new.py
@@ -1 +1 @@
-a = 1
+a = 2
"""
        self.assertEqual(prepare.changed_lines(patch),
                         {'new.py': {'added': {1}, 'removed': {1}, 'old_path': 'old.py'}})

    def test_content_that_looks_like_a_header_is_content(self):
        patch = """diff --git a/a.py b/a.py
--- a/a.py
+++ b/a.py
@@ -1,2 +1,2 @@
--- old text
+++ new text
 kept
"""
        self.assertEqual(prepare.changed_lines(patch), {'a.py': {'added': {1}, 'removed': {1}}})


class TestSource(unittest.TestCase):

    def test_enclosing_functions_are_innermost(self):
        self.assertEqual(prepare.enclosing_functions(HEAD_SOURCE, {7}), ['main'])
        self.assertEqual(prepare.enclosing_functions(HEAD_SOURCE, {14}), ['Runner.go'])
        self.assertEqual(prepare.enclosing_functions(HEAD_SOURCE, {1}), [])

    def test_calls_come_from_code_not_strings(self):
        source = 'def f():\n    x = "a word (in a string)"\n    sys.exit(1)\n    do_work(x)\n    print(x)\n'
        self.assertEqual(prepare.called_names(source, {2, 3, 4, 5}), ['sys.exit', 'do_work'])

    def test_a_long_method_is_named_alone(self):
        source = 'def f(seeker):\n    seeker.search_files(1)\n'
        self.assertEqual(prepare.called_names(source, {2}), ['search_files'])

    def test_a_file_that_does_not_parse_gives_nothing(self):
        self.assertEqual(prepare.enclosing_functions('def (', {1}), [])
        self.assertEqual(prepare.called_names('def (', {1}), [])

    def test_test_files(self):
        self.assertTrue(prepare.is_test('admin/test/scripts/test_x.py'))
        self.assertTrue(prepare.is_test('tests/helper.py'))
        self.assertFalse(prepare.is_test('scripts/artifacts/latest.py'))


class TestGrep(unittest.TestCase):

    def _git(self, returncode, stdout='', stderr=''):
        done = subprocess.CompletedProcess([], returncode, stdout, stderr)
        return mock.patch.object(prepare, 'run', return_value=done)

    def test_no_match_is_zero(self):
        with self._git(1):
            self.assertEqual(prepare.grep('/c', 'r', 'name'), {'count': 0, 'shown': []})

    def test_a_failed_search_is_not_zero(self):
        with self._git(128, stderr='fatal: bad revision'):
            found = prepare.grep('/c', 'r', 'name')
        self.assertIsNone(found['count'])
        self.assertIn('bad revision', found['error'])


class TestNewFolder(unittest.TestCase):

    def test_each_packet_gets_its_own_private_folder(self):
        with tempfile.TemporaryDirectory() as temp:
            parent = Path(temp, 'approach-review')
            first = prepare.new_folder(parent, 'X-PR1-aaaaaaa-vs-bbbbbbb')
            second = prepare.new_folder(parent, 'X-PR1-aaaaaaa-vs-bbbbbbb')
            self.assertNotEqual(first, second)
            self.assertEqual(second.name, 'X-PR1-aaaaaaa-vs-bbbbbbb-2')
            for folder in (parent, first, second):
                self.assertEqual(stat.S_IMODE(os.stat(folder).st_mode), 0o700)


class TestPacketEdges(unittest.TestCase):

    def test_a_form_feed_inside_a_line_is_not_a_line_break(self):
        for separator in ('\x0c', '\u2028'):
            with self.subTest(repr(separator)):
                patch = ('diff --git a/t.py b/t.py\n--- a/t.py\n+++ b/t.py\n@@ -1,3 +1,5 @@\n a = 1\n'
                         f'+b = 2  # {separator} inside\n+c = 3\n d = 4\n e = 5\n')
                self.assertEqual(prepare.changed_lines(patch)['t.py']['added'], {2, 3})

    def test_a_side_with_no_changes_is_not_read(self):
        unread = []
        with mock.patch.object(prepare, 'run') as run:
            self.assertEqual(prepare.source_at('/c', 'r' * 40, 'a.py', set(), unread), '')
        run.assert_not_called()
        self.assertEqual(unread, [])

    def test_a_failed_read_is_recorded_not_taken_for_an_empty_file(self):
        unread = []
        done = subprocess.CompletedProcess([], 128, stdout='', stderr='fatal: bad object')
        with mock.patch.object(prepare, 'run', return_value=done):
            self.assertEqual(prepare.source_at('/c', 'r' * 40, 'a.py', {3}, unread), '')
        self.assertEqual(unread, [{'path': 'a.py', 'rev': 'r' * 40, 'error': 'fatal: bad object'}])

    def test_the_file_list_comes_from_the_comparison(self):
        with tempfile.TemporaryDirectory() as folder:
            def git(*args):
                return subprocess.run(['git', '-C', folder, '-c', 'user.name=t', '-c', 'user.email=t@t', *args],
                                      check=True, capture_output=True, text=True, stdin=subprocess.DEVNULL).stdout.strip()
            git('init', '-q')
            Path(folder, 'kept.py').write_text('a = 1\n', encoding='utf-8')
            git('add', '.')
            git('commit', '-q', '-m', 'one')
            base = git('rev-parse', 'HEAD')
            Path(folder, 'kept.py').write_text('a = 2\n', encoding='utf-8')
            Path(folder, 'odd "name\u00e9.py').write_text('b = 1\n', encoding='utf-8')
            git('add', '.')
            git('commit', '-q', '-m', 'two')
            head = git('rev-parse', 'HEAD')
            self.assertEqual(sorted(prepare.changed_files(folder, base, head)), ['kept.py', 'odd "name\u00e9.py'])

    def test_an_unread_file_is_marked_in_the_packet(self):
        packet = {
            'repo': 'XLEAPP', 'slug': 'owner/XLEAPP', 'checkout': '/c',
            'pr': {'number': 5, 'url': 'u', 'title': 'T', 'body': 'B', 'author': 'a', 'files': ['tool.py']},
            'issues': [], 'base_merged': True, 'base': 'b' * 40, 'merge_base': 'm' * 40, 'head': 'h' * 40,
            'head_ref': 'refs/approach-review/pr-5', 'entry_points': [], 'changed_functions': {'tool.py': []},
            'unread': [{'path': 'tool.py', 'rev': 'h' * 40, 'error': 'fatal: x'}],
            'names': [], 'uses_at_base': {}, 'siblings': {}}
        self.assertIn('`tool.py` at `' + 'h' * 40 + '`: NOT READ (fatal: x)', prepare.markdown(packet))


class TestMarkdown(unittest.TestCase):

    def test_packet_names_the_pins_and_the_problem(self):
        packet = {
            'repo': 'XLEAPP', 'slug': 'owner/XLEAPP', 'checkout': '/c',
            'pr': {'number': 5, 'url': 'u', 'title': 'T', 'body': 'B', 'author': 'a', 'files': ['tool.py']},
            'issues': [{'repo': 'owner/XLEAPP', 'number': 4, 'title': 'It exits 0', 'body': 'Problem text'},
                       {'repo': 'owner/XLEAPP', 'number': 8, 'title': '(could not be read)', 'body': '',
                        'error': 'not found'}],
            'base_merged': False,
            'base': 'b' * 40, 'merge_base': 'm' * 40, 'head': 'h' * 40, 'head_ref': 'refs/approach-review/pr-5',
            'entry_points': ['xleapp.py'], 'changed_functions': {'tool.py': ['main']}, 'names': ['main', 'gone'],
            'uses_at_base': {'main': {'count': 1, 'shown': ['tool.py:3:def main():']},
                             'gone': {'count': None, 'shown': [], 'error': 'fatal: x'}},
            'siblings': {'YLEAPP': {'rev': 'y' * 40, 'entry_points': [], 'names': {'main': {'count': 0, 'shown': []}}},
                         'ZLEAPP': {'unavailable': 'no checkout at /z'}}}
        text = prepare.markdown(packet)
        for needle in ('b' * 40, 'h' * 40, 'Issue owner/XLEAPP#4: It exits 0', 'Problem text', '`xleapp.py`',
                       '### `main`: 1 hits', 'SEARCH FAILED, not a count: fatal: x', 'YLEAPP at',
                       'Could not be read: not found', 'ZLEAPP: NOT CHECKED (no checkout at /z)',
                       'NOT on the PR\'s base branch'):
            self.assertIn(needle, text)


if __name__ == '__main__':
    unittest.main()
