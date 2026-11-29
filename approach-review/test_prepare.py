"""The parts of prepare.py that read a diff and a source file. No network, no checkout."""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import prepare  # noqa: E402

PATCH = '''diff --git a/tool.py b/tool.py
index 1111111..2222222 100644
--- a/tool.py
+++ b/tool.py
@@ -3,6 +3,8 @@ def main():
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
        self.assertEqual(prepare.linked_issues(body, [12, 40]), [3, 7, 12, 40])

    def test_a_mention_is_not_a_link(self):
        self.assertEqual(prepare.linked_issues('see #5 and #6'), [])


class TestChangedLines(unittest.TestCase):

    def test_new_and_old_line_numbers(self):
        files = prepare.changed_lines(PATCH)
        self.assertEqual(files['tool.py']['added'], {5, 6, 23})
        self.assertEqual(files['tool.py']['removed'], {5})
        self.assertEqual(files['new_test.py']['added'], {1, 2})
        self.assertNotIn('gone.py', files)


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


class TestMarkdown(unittest.TestCase):

    def test_packet_names_the_pins_and_the_problem(self):
        packet = {
            'repo': 'XLEAPP', 'slug': 'owner/XLEAPP', 'checkout': '/c',
            'pr': {'number': 5, 'url': 'u', 'title': 'T', 'body': 'B', 'author': 'a', 'files': ['tool.py']},
            'issues': [{'number': 4, 'title': 'It exits 0', 'body': 'Problem text'}],
            'base': 'b' * 40, 'merge_base': 'm' * 40, 'head': 'h' * 40, 'head_ref': 'refs/approach-review/pr-5',
            'entry_points': ['xleapp.py'], 'changed_functions': {'tool.py': ['main']}, 'names': ['main'],
            'uses_at_base': {'main': {'count': 1, 'shown': ['tool.py:3:def main():']}},
            'siblings': {'YLEAPP': {'rev': 'y' * 40, 'entry_points': [], 'names': {'main': {'count': 0, 'shown': []}}}}}
        text = prepare.markdown(packet)
        for needle in ('b' * 40, 'h' * 40, 'Issue 4: It exits 0', 'Problem text', '`xleapp.py`',
                       '### `main`: 1 hits', 'YLEAPP at'):
            self.assertIn(needle, text)


if __name__ == '__main__':
    unittest.main()
