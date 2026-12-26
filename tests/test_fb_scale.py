from pathlib import Path
import platform
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
DRIVERS = ROOT / 'build/hakios/drivers/iokit'


@unittest.skipUnless(DRIVERS.is_dir() and platform.machine() == 'arm64', 'needs the HakiOS tree and an arm64 Mac')
class FbScaleTests(unittest.TestCase):
    def test_the_rows_are_the_old_formulas_and_nothing_past_them_is_read(self):
        with tempfile.TemporaryDirectory() as name:
            program = Path(name) / 'fb-scale'
            built = subprocess.run(['xcrun', 'clang', '-O2', '-Wall', '-Werror', '-I', str(DRIVERS), str(ROOT / 'tests/fb_scale.c'),
                                    '-o', str(program)], capture_output=True, text=True)
            self.assertEqual(built.returncode, 0, built.stderr)
            self.assertEqual(subprocess.run([str(program)], capture_output=True).returncode, 0)
