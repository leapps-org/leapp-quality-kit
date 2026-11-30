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


if __name__ == '__main__':
    unittest.main()
