import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'tools'))
import hakios


def git(directory, *args):
    return subprocess.run(['git', '-C', str(directory), *args], check=True,
                          capture_output=True, text=True).stdout.strip()


def commit(directory, name):
    (directory / name).write_text(name)
    git(directory, 'add', name)
    git(directory, '-c', 'user.name=t', '-c', 'user.email=t@t', 'commit', '-q', '-m', name)
    return git(directory, 'rev-parse', 'HEAD')


class HakiosToolTests(unittest.TestCase):
    def test_reads_the_pin(self):
        url, ref, commit_id = hakios.read_pin(ROOT / 'sources.json')
        self.assertEqual((url, ref), ('https://github.com/oosexgang/hakios-xnu-kernel', 'common'))
        self.assertEqual(commit_id, 'af2c28996adea7dabcc63fe323a8170e1e8b9dd3')

    def test_patches_in_numeric_order_only(self):
        with tempfile.TemporaryDirectory() as name:
            d = Path(name)
            for f in ('0010-b.patch', '0002-a.patch', 'README.md', 'notes.patch'):
                (d / f).write_text('')
            self.assertEqual([p.name for p in hakios.ordered_patches(d)], ['0002-a.patch', '0010-b.patch'])

    def test_bringup_identity_is_marked_temporary(self):
        entry = json.loads((ROOT / 'sources.json').read_text())['hakios_bringup_ipsw']
        self.assertEqual((entry['product'], entry['build'], entry['temporary']), ('iPhone12,1', '24B119', True))

    def test_project_identity_is_unchanged(self):
        entry = json.loads((ROOT / 'sources.json').read_text())['ios_restore']
        self.assertEqual((entry['product'], entry['device_class']), ('iPhone19,4', 'v68ap'))

    def test_tool_runs_no_device_commands(self):
        source = (ROOT / 'tools/hakios.py').read_text()
        for word in ('fastboot', 'adb'):
            self.assertNotIn(word, source)

    def test_check_base_accepts_duo1_on_the_pin(self):
        with tempfile.TemporaryDirectory() as name:
            d = Path(name)
            git(d, 'init', '-q')
            pin = commit(d, 'a')
            git(d, 'checkout', '-q', '-b', 'duo1')
            commit(d, 'b')
            hakios.check_base(d, pin)

    def test_check_base_refuses_unknown_pin_and_unrelated_duo1(self):
        with tempfile.TemporaryDirectory() as name:
            d = Path(name)
            git(d, 'init', '-q')
            commit(d, 'a')
            pin = commit(d, 'b')
            git(d, 'checkout', '-q', '-b', 'duo1', 'HEAD~1')
            commit(d, 'c')
            with self.assertRaisesRegex(ValueError, 'does not descend'):
                hakios.check_base(d, pin)
            with self.assertRaisesRegex(ValueError, 'not in the checkout'):
                hakios.check_base(d, '0' * 40)


if __name__ == '__main__':
    unittest.main()
