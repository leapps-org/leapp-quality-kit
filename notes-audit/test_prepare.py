"""Which registry keys a notes-audit round may use."""
import json
import pathlib
import sys
import tempfile
import unittest

HERE = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import prepare  # noqa: E402


class UsableKeys(unittest.TestCase):
    def keys(self, samples):
        with tempfile.TemporaryDirectory() as folder:
            registry = pathlib.Path(folder) / 'samples.json'
            registry.write_text(json.dumps({'samples': samples}))
            return prepare.usable_keys(registry)

    def test_a_written_privacy_basis_does_not_make_a_public_key_private(self):
        public = {'match': {'zip': 'a.zip'}, 'private': False, 'privacy_basis': 'Made on a test device.'}
        self.assertEqual(self.keys({'emu_public': public}), {'emu_public'})

    def test_a_private_key_stays_out_whatever_its_basis_says(self):
        samples = {'emu_flagged': {'match': {'zip': 'a.zip'}, 'private': True, 'privacy_basis': 'A colleague device.'},
                   'private_named': {'match': {'zip': 'b.zip'}, 'private': False},
                   'emu_other_flag': {'match': {'zip': 'c.zip'}, 'private_reason': 'provider'}}
        self.assertEqual(self.keys(samples), set())

    def test_a_key_that_is_not_an_archive_is_left_out(self):
        self.assertEqual(self.keys({'emu_dir': {'match': {'zip': 'folder'}, 'private': False}}), set())


class Created(unittest.TestCase):
    def test_the_earliest_artifact_date_counts_and_slashes_are_read(self):
        meta = {'a': {'creation_date': '2023-05-01'}, 'b': {'creation_date': '2021/04/17'}, 'c': {}}
        self.assertEqual(prepare.created(meta), '2021-04-17')

    def test_a_date_that_cannot_be_read_gives_nothing(self):
        self.assertEqual(prepare.created({'a': {'creation_date': 'May 2020'}, 'b': {}}), '')


class Select(unittest.TestCase):
    def module(self, name, created='2026-01-01', notes=1000, keys=('k1',)):
        return {'module': name, 'keys': list(keys), 'created': created, 'notes': notes}

    def picks(self, *args, **kwargs):
        return {c['module']: c['pick'] for c in prepare.select('CORE', *args, **kwargs)}

    def test_the_oldest_part_goes_by_date_and_takes_short_notes(self):
        pool = [self.module(f'new{i}') for i in range(6)] + [self.module('old_b', '2021-01-01', 0), self.module('old_a', '2020-01-01', 10)]
        picks = self.picks(pool, 4, 2, 8)
        self.assertEqual([m for m, p in picks.items() if p == 'oldest'], ['old_a', 'old_b'])
        self.assertEqual(sum(p == 'order' for p in picks.values()), 2)

    def test_the_rest_keep_the_notes_minimum(self):
        pool = [self.module('short', notes=prepare.MIN_NOTES - 1), self.module('enough', notes=prepare.MIN_NOTES)]
        self.assertEqual(self.picks(pool, 2, 0, 8), {'enough': 'order'})

    def test_a_module_past_the_image_cap_is_passed_over_for_the_next(self):
        pool = [self.module('a', '2020-01-01', keys=('k1',)), self.module('b', '2021-01-01', keys=('k2', 'k3')),
                self.module('c', '2022-01-01', keys=('k1', 'k2'))]
        self.assertEqual(self.picks(pool, 2, 2, 2), {'a': 'oldest', 'c': 'oldest'})

    def test_an_undated_module_is_never_an_oldest_pick(self):
        self.assertEqual(self.picks([self.module('undated', '')], 2, 1, 8), {'undated': 'order'})

    def test_the_hash_order_part_does_not_depend_on_the_input_order(self):
        pool = [self.module(f'm{i}') for i in range(9)]
        self.assertEqual(list(self.picks(pool, 4, 0, 8)), list(self.picks(pool[::-1], 4, 0, 8)))


if __name__ == '__main__':
    unittest.main()
