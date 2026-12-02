"""Run order and drive choice for run_corpus.sh, on made-up folders. Nothing here reads a corpus."""
import json
import os
import pathlib
import subprocess
import sys
import tempfile
import unittest

HERE = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import plan_run  # noqa: E402

SIZES = {'small': 10, 'big': 300, 'mid': 200, 'tiny': 1, 'archive': 5}
TARS = {'archive'}


class Fixture(unittest.TestCase):
    def setUp(self):
        self.tmp = pathlib.Path(tempfile.mkdtemp())
        self.corpus = self.tmp / 'corpus main'
        self.mirror = self.tmp / 'backup' / 'corpus main'
        for root in (self.corpus, self.mirror):
            (root / 'Android Extractions' / 'sub dir').mkdir(parents=True)
        samples = {}
        for key, size in SIZES.items():
            rel = f'sub dir/{key} image.' + ('tar' if key in TARS else 'zip')
            for root in (self.corpus, self.mirror):
                (root / 'Android Extractions' / rel).write_bytes(b'x' * size)
                os.utime(root / 'Android Extractions' / rel, (1_700_000_000, 1_700_000_000))
            samples[key] = {'match': {'zip': rel}}
        self.registry = self.corpus / 'Android Extractions' / 'samples.json'
        self.registry.write_text(json.dumps({'samples': samples}))
        self.round = self.tmp / 'ALEAPP round 1'
        (self.round / 'src').mkdir(parents=True)
        (self.round / 'round.json').write_text(json.dumps({'core': 'Fake', 'registry': str(self.registry),
                                                          'profile': 'p.alprofile'}))
        (self.round / 'keys.txt').write_text(''.join(f'{k}\n' for k in sorted(SIZES)))
        self.pairs = [(self.corpus, self.mirror)]

    def tearDown(self):
        subprocess.run(['rm', '-rf', str(self.tmp)], check=True)


class Plan(Fixture):
    def test_tars_first_then_largest_first_all_from_main_without_split(self):
        rows = plan_run.plan(self.round, False, self.pairs)
        self.assertEqual([r[0] for r in rows], ['archive', 'big', 'mid', 'small', 'tiny'])
        self.assertEqual({r[2] for r in rows}, {'main'})

    def test_split_sends_every_second_key_to_a_matching_mirror(self):
        rows = plan_run.plan(self.round, True, self.pairs)
        self.assertEqual([r[2] for r in rows], ['main', 'mirror', 'main', 'mirror', 'main'])
        self.assertTrue(str(rows[1][1]).startswith(str(self.mirror)))
        self.assertTrue(str(rows[0][1]).startswith(str(self.corpus)))

    def test_a_mirror_copy_that_differs_falls_back_to_main(self):
        copy = self.mirror / 'Android Extractions' / 'sub dir' / 'big image.zip'
        os.utime(copy, (1_700_000_100, 1_700_000_100))
        (self.mirror / 'Android Extractions' / 'sub dir' / 'small image.zip').write_bytes(b'xy')
        rows = plan_run.plan(self.round, True, self.pairs)
        self.assertEqual([r[2] for r in rows], ['main', 'main', 'main', 'main', 'main'])

    def test_a_missing_mirror_copy_falls_back_to_main(self):
        (self.mirror / 'Android Extractions' / 'sub dir' / 'big image.zip').unlink()
        rows = plan_run.plan(self.round, True, self.pairs)
        self.assertEqual(rows[1][2], 'main')
        self.assertEqual(rows[3][2], 'mirror')

    def test_an_image_outside_every_source_stays_on_main(self):
        rows = plan_run.plan(self.round, True, [(self.tmp / 'elsewhere', self.mirror)])
        self.assertEqual({r[2] for r in rows}, {'main'})

    def test_an_unresolved_key_is_kept_for_the_runner_to_report(self):
        with open(self.round / 'keys.txt', 'a', encoding='utf-8') as f:
            f.write('not_in_registry\n')
        rows = plan_run.plan(self.round, True, self.pairs)
        self.assertIn(('not_in_registry', '-', 'unresolved'), rows)
        self.assertEqual(len(rows), len(SIZES) + 1)

    def test_a_later_mirror_is_tried_when_the_first_has_no_copy(self):
        empty = self.tmp / 'empty mirror'
        empty.mkdir()
        rows = plan_run.plan(self.round, True, [(self.corpus, empty), (self.corpus, self.mirror)])
        self.assertEqual(rows[1][2], 'mirror')
        self.assertTrue(str(rows[1][1]).startswith(str(self.mirror)))

    def test_a_malformed_mirror_setting_is_refused(self):
        with self.assertRaises(plan_run.kit_config.ConfigError):
            plan_run.mirrors({'corpus_mirrors': [{'source': '/a'}]})
        self.assertEqual(plan_run.mirrors({}), [])


FAKE_CORE = '''import sys
args = sys.argv[1:]
image = args[args.index('-i') + 1]
with open(args[args.index('-o') + 1] + '/input.txt', 'w') as f:
    f.write(image)
print('Report generation Completed')
'''


class Runner(Fixture):
    """run_corpus.sh end to end with a stand-in core, paths with spaces included."""

    def run_corpus(self, *extra):
        (self.round / 'src' / 'fake.py').write_text(FAKE_CORE)
        # The config sits at its default place under HOME, which the runner later replaces with a private one.
        config = self.tmp / 'home' / '.config' / 'leapp-quality-kit' / 'config.json'
        config.parent.mkdir(parents=True)
        config.write_text(json.dumps({'corpus_mirrors': [{'source': str(self.corpus), 'mirror': str(self.mirror)}]}))
        env = dict(os.environ, LEAPP_PYTHON=sys.executable, HOME=str(self.tmp / 'home'))
        env.pop('LEAPP_QUALITY_CONFIG', None)
        return subprocess.run(['bash', str(HERE / 'run_corpus.sh'), str(self.round), *extra],
                              capture_output=True, text=True, env=env, stdin=subprocess.DEVNULL, check=False)

    def inputs(self):
        return {k: (self.round / 'run_output' / k / 'input.txt').read_text() for k in SIZES}

    def test_split_run_reads_half_from_the_mirror(self):
        done = self.run_corpus('2', '--split')
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertNotIn('FAIL', done.stdout)
        got = self.inputs()
        self.assertEqual(sorted(k for k, v in got.items() if v.startswith(str(self.mirror))), ['big', 'small'])
        self.assertEqual(sorted(k for k, v in got.items() if v.startswith(str(self.corpus))), ['archive', 'mid', 'tiny'])
        plan = (self.round / 'run_plan.tsv').read_text().splitlines()
        self.assertEqual([line.split('\t')[0] for line in plan], ['archive', 'big', 'mid', 'small', 'tiny'])

    def test_plain_run_reads_only_the_corpus(self):
        done = self.run_corpus()
        self.assertNotIn('FAIL', done.stdout, done.stdout + done.stderr)
        self.assertTrue(all(v.startswith(str(self.corpus)) for v in self.inputs().values()))

    def test_an_unresolved_key_fails_alone(self):
        with open(self.round / 'keys.txt', 'a', encoding='utf-8') as f:
            f.write('not_in_registry\n')
        done = self.run_corpus('2')
        self.assertIn('FAIL registry not_in_registry', done.stdout)
        self.assertEqual(done.stdout.count('FAIL'), 1, done.stdout)
        self.assertEqual(len(self.inputs()), len(SIZES))

    def test_zero_jobs_is_refused(self):
        done = self.run_corpus('0')
        self.assertIn('FAIL jobs must be 1 or more', done.stdout)
        self.assertFalse((self.round / 'run_output').exists())

    def test_an_unknown_argument_is_refused(self):
        done = self.run_corpus('--splt')
        self.assertIn('FAIL unknown argument', done.stdout)
        self.assertFalse((self.round / 'run_output').exists())


if __name__ == '__main__':
    unittest.main()
