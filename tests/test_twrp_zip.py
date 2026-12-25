"""The ZIP's own script, run here with files for the partitions and stand-ins for getprop and blockdev."""
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
import zipfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'tools'))
import twrp_zip

CMDLINE = 'loader_return_after=0 root_apfs=ufs_darwin ufs_write=1 var_apfs=1'
IMAGE = b'ANDROID!' + bytes(range(256)) * 40
OLD = b'before' * 3000
ENTRY = bytes(range(100, 228))                      # userdata's 128 bytes in the partition table, at 8960


def manifest(cmdline=CMDLINE, one_shot=True):
    return {'kind': 'duo1-duet-prestage', 'image': 'boot.img', 'bytes': len(IMAGE),
            'sha256': hashlib.sha256(IMAGE).hexdigest(), 'full_payload': {'one_shot': one_shot, 'cmdline': cmdline}}


class Builder(unittest.TestCase):
    def test_only_an_image_that_starts_ios_by_itself(self):
        twrp_zip.check(manifest(), IMAGE)
        for bad in (manifest(one_shot=False), manifest(CMDLINE + ' reboot_to=bootloader'),
                    manifest(CMDLINE + ' loader_return_after=600'), manifest(CMDLINE.replace('var_apfs=1', '')),
                    manifest(CMDLINE.replace('loader_return_after=0', ''))):
            with self.assertRaises(ValueError):
                twrp_zip.check(bad, IMAGE)
        with self.assertRaises(ValueError):
            twrp_zip.check(manifest(), IMAGE + b'x')

    def test_an_image_that_reaches_the_record_is_refused(self):
        twrp_zip.check(manifest(), IMAGE, len(IMAGE))
        with self.assertRaises(ValueError):
            twrp_zip.check(manifest(), IMAGE, len(IMAGE) - 1)


class Script(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.at = Path(folder.name)
        (self.at / 'image').mkdir()
        (self.at / 'image/boot.img').write_bytes(IMAGE)
        (self.at / 'image/manifest.json').write_text(json.dumps(manifest()))
        self.zip = self.at / 'x.zip'
        twrp_zip.make(self.at / 'image', self.zip)
        (self.at / 'bin').mkdir()
        self.boot, self.data = self.at / 'boot_b', self.at / 'userdata'
        self.boot.write_bytes(OLD)
        (self.at / 'boot_a').write_bytes(OLD)
        self.disk = self.at / 'sda'
        self.disk.write_bytes(bytes(8960) + ENTRY + bytes(500))
        (self.at / 'sda7').write_bytes(bytes(32) + b'NXSB' + bytes(5000))
        self.data.symlink_to(self.at / 'sda7')
        self.size = twrp_zip.PARTITION_BYTES

    def tool(self, name, text):
        (self.at / 'bin' / name).write_text('#!/bin/sh\n' + text)
        (self.at / 'bin' / name).chmod(0o755)

    def run_zip(self, device='duo', slot='_b'):
        self.tool('getprop', f'case $1 in ro.product.device) echo {device};; ro.boot.slot_suffix) echo {slot};; esac\n')
        self.tool('blockdev', f'[ "$1" = --setrw ] || echo {self.size}\n')
        with zipfile.ZipFile(self.zip) as archive:
            script = archive.read('META-INF/com/google/android/update-binary').decode()
        for real, here in (('/dev/block/by-name/', f'{self.at}/'), ('/tmp/', f'{self.at}/tmp-'),
                           ('/proc/self/fd/$fd', f'{self.at}/said'), ('/proc/sys/vm/drop_caches', '/dev/null')):
            self.assertIn(real, script)
            script = script.replace(real, here)
        (self.at / 'said').write_text('')
        done = subprocess.run(['sh', '-c', script, 'update-binary', '3', '1', str(self.zip)],
                              env=dict(os.environ, PATH=f"{self.at / 'bin'}:{os.environ['PATH']}"))
        return done.returncode, (self.at / 'said').read_text()

    def test_writes_and_keeps_the_copy(self):
        code, said = self.run_zip()
        self.assertEqual(code, 0, said)
        self.assertEqual(self.boot.read_bytes(), IMAGE + OLD[len(IMAGE):])
        self.assertEqual((self.at / 'tmp-boot_b-before.img').read_bytes(), OLD)

    def test_refuses_and_writes_nothing(self):
        def refused(**given):
            code, said = self.run_zip(**given)
            self.assertEqual((code, self.boot.read_bytes()), (1, OLD), said)
            self.assertIn('Nothing was written', said)
        refused(device='flame')
        refused(slot='_a')
        self.size = 4096
        refused()
        self.size = twrp_zip.PARTITION_BYTES
        self.data.write_bytes(bytes(5000))
        refused()

    def test_slot_a_is_written_when_it_is_the_one_in_use(self):
        twrp_zip.make(self.at / 'image', self.zip, slot='a')
        code, said = self.run_zip(slot='_a')
        self.assertEqual(code, 0, said)
        self.assertEqual((self.at / 'boot_a').read_bytes(), IMAGE + OLD[len(IMAGE):])
        self.assertEqual(self.boot.read_bytes(), OLD)
        self.assertNotIn('boot_b', said)

    def test_a_zip_for_a_refuses_a_phone_that_runs_b(self):
        twrp_zip.make(self.at / 'image', self.zip, slot='a')
        code, said = self.run_zip()
        self.assertEqual((code, self.boot.read_bytes(), (self.at / 'boot_a').read_bytes()), (1, OLD, OLD), said)
        self.assertIn('Nothing was written.', said)
        with self.assertRaises(ValueError):
            twrp_zip.make(self.at / 'image', self.zip, slot='c')

    def test_another_phones_userdata_is_refused(self):
        twrp_zip.make(self.at / 'image', self.zip, entry=(8960, hashlib.sha256(ENTRY).hexdigest()))
        code, said = self.run_zip()
        self.assertEqual(code, 0, said)
        self.boot.write_bytes(OLD)
        self.disk.write_bytes(bytes(8960) + ENTRY[:-1] + b'x' + bytes(500))
        code, said = self.run_zip()
        self.assertEqual((code, self.boot.read_bytes()), (1, OLD), said)
        self.assertIn('another phone', said)

    def test_puts_the_copy_back(self):
        # a dd that spoils the first write of boot.img
        self.tool('dd', f'/bin/dd "$@"; code=$?\ncase "$*" in *tmp-iosduo/boot.img*) '
                        f'printf X | /bin/dd of="{self.boot}" bs=1 seek=9 conv=notrunc 2> /dev/null;; esac\nexit $code\n')
        code, said = self.run_zip()
        self.assertEqual((code, self.boot.read_bytes()), (1, OLD), said)
        self.assertIn('boot_b is as it was', said)


if __name__ == '__main__':
    unittest.main()
