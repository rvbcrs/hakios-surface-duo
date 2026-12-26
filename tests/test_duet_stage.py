import ctypes
from pathlib import Path
import gzip
import lzma
import shutil
import struct
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'tools'))
import duet_stage
import ram_payload
from prepare_uefi import MU, LZMA_LIBRARY, LZMA_INPUTS

PAYLOAD_AT = 0x1000


def openduet(flags=0, payload_magic=b'XNUP'):
    """A minimal OpenDuet image as OcDuetLib packs it: arm64 header, ODCF block, payload behind it."""
    image = bytearray(PAYLOAD_AT + 0x100)
    struct.pack_into('<IIQQQ', image, 0, 0x14000040, 0, 0, 0x2000, 0xa)
    image[56:60] = b'ARMd'
    struct.pack_into('<4sIQQQQIIIIQI4xQ', image, 0x40, b'ODCF', 1, PAYLOAD_AT, 0xF0000000, 64 << 20,
                     0x9C000000, 1350, 1800, 1350, 32, 0, flags, 0)
    image[PAYLOAD_AT:PAYLOAD_AT + 4] = payload_magic
    return bytes(image)


def boot_image(kernel, ramdisk=b'\0' * 5, trees=b'\xd0\x0d\xfe\xed' + bytes(60)):
    head = bytearray(4096)
    head[:8] = b'ANDROID!'
    struct.pack_into('<10I', head, 8, len(kernel), 0x10008000, len(ramdisk), 0x11000000, 0, 0,
                     0x10000100, 4096, 2, 0)
    struct.pack_into('<IIQ', head, 1644, 1660, len(trees), 0x11f00000)
    pad = lambda b: b + bytes(-len(b) % 4096)
    return bytes(head) + pad(kernel) + pad(ramdisk) + pad(trees)


class DuetStageTests(unittest.TestCase):
    def test_handoff_checks_and_points_the_screen(self):
        harness = r'''
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include "DuetHandoff.h"
int main(int argc, char **argv) {
  static uint8_t image[0x4000];
  FILE *f = fopen(argv[1], "rb");
  size_t n = fread(image, 1, sizeof image, f);
  DUET_IMAGE info;
  int r = duet_configure(image, n, 0x80600000ull, 1350, 1800, 1352, &info);
  printf("%d %llx %llx %llx %u %u %u %u\n", r, (unsigned long long)info.text_offset,
         (unsigned long long)info.image_size, (unsigned long long)duet_le(image + 0x60, 8),
         (unsigned)duet_le(image + 0x68, 4), (unsigned)duet_le(image + 0x6c, 4),
         (unsigned)duet_le(image + 0x70, 4), (unsigned)duet_le(image + 0x74, 4));
  return 0;
}
'''
        with tempfile.TemporaryDirectory() as tmp:
            source, binary = Path(tmp) / 'h.c', Path(tmp) / 'h'
            source.write_text(harness)
            subprocess.run(['cc', '-std=c11', '-Wall', '-Werror', '-fsanitize=address,undefined',
                            '-I', str(ROOT / 'firmware/Duo1RamPkg'), str(source), '-o', str(binary)], check=True)
            def run(image):
                path = Path(tmp) / 'image'
                path.write_bytes(image)
                return subprocess.run([str(binary), str(path)], capture_output=True, text=True, check=True).stdout.split()
            self.assertEqual(run(openduet()), ['0', '0', '2000', '80600000', '1350', '1800', '1352', '32'])
            self.assertEqual(run(openduet(flags=1))[0], '3')                   # payload in the RAM disk: refused
            self.assertEqual(run(openduet(payload_magic=b'NOPE'))[0], '3')
            self.assertEqual(run(openduet().replace(b'ARMd', b'ARMx'))[0], '2')
            self.assertEqual(run(openduet() + bytes(0x1000))[0], '4')          # more than the header's image_size

    def test_window_centres_ios_screen_unscaled(self):
        harness = r'''
#include <stdio.h>
#include "DuetHandoff.h"
int main(void) {
  uint64_t fb = 0x80600000ull; uint32_t w = 1350, h = 1800;
  duet_window(&fb, &w, &h, 1350, 828, 1792);
  printf("%llx %u %u\n", (unsigned long long)fb, w, h);
  fb = 0x80600000ull; w = 800; h = 1800;
  duet_window(&fb, &w, &h, 800, 828, 1792);
  printf("%llx %u %u\n", (unsigned long long)fb, w, h);
  fb = 0x80600000ull; w = 2784; h = 1800;   /* the two panels and the hinge as one screen: the iPhone Duo's unfolded picture */
  duet_window(&fb, &w, &h, 2816, 2556, 1800);
  printf("%llx %u %u\n", (unsigned long long)fb, w, h);
  return 0;
}
'''
        with tempfile.TemporaryDirectory() as tmp:
            source, binary = Path(tmp) / 'h.c', Path(tmp) / 'h'
            source.write_text(harness)
            subprocess.run(['cc', '-std=c11', '-Wall', '-Werror', '-fsanitize=address,undefined',
                            '-I', str(ROOT / 'firmware/Duo1RamPkg'), str(source), '-o', str(binary)], check=True)
            out = subprocess.run([str(binary)], capture_output=True, text=True, check=True).stdout.split('\n')
        # (260, 4): 4 rows of 1350 pixels and 260 pixels, 4 bytes each = 0x5870
        self.assertEqual(out[0], '80605870 828 1792')
        self.assertEqual(out[1], '80600000 800 1800')   # too narrow: left as it is
        self.assertEqual(out[2], '806001c0 2556 1800')  # 114 pixels of margin at each side, rounded down to 112

    def test_ufs_route_planned_as_abl_leaves_it(self):
        # The APPS SMMU as the pre-stage measured it after ExitBootServices: 94 SMRs, 56 banks, three streams.
        harness = r'''
#include <stdio.h>
#include "DuetHandoff.h"
int main(void) {
  uint32_t smr[94] = {0x800006A0, 0x800006C0, 0x84200800}, s2cr[94] = {0, 0, 1}, n = 99, bank = 99;
  int r = duet_smmu_plan(smr, s2cr, 94, 56, 0x300, &n, &bank);
  printf("%d %u %x\n", r, n, bank);
  smr[3] = 0x80000300; s2cr[3] = 0x37;
  printf("%d\n", duet_smmu_plan(smr, s2cr, 94, 56, 0x300, &n, &bank));
  smr[3] = 0; s2cr[0] = 1;
  printf("%d\n", duet_smmu_plan(smr, s2cr, 3, 56, 0x300, &n, &bank));
  printf("%d\n", duet_smmu_plan(smr, s2cr, 94, 2, 0x300, &n, &bank));
  return 0;
}
'''
        with tempfile.TemporaryDirectory() as tmp:
            source, binary = Path(tmp) / 's.c', Path(tmp) / 's'
            source.write_text(harness)
            subprocess.run(['cc', '-std=c11', '-Wall', '-Werror', '-fsanitize=address,undefined',
                            '-I', str(ROOT / 'firmware/Duo1RamPkg'), str(source), '-o', str(binary)], check=True)
            out = subprocess.run([str(binary)], capture_output=True, text=True, check=True).stdout.split('\n')
        self.assertEqual(out[0], '0 3 37')      # added: first free SMR, highest bank no stream uses
        self.assertEqual(out[1], '1')           # a route for 0x300 already there: left alone
        self.assertEqual(out[2], '2')           # no free SMR
        self.assertEqual(out[3], '2')           # banks 0 and 1 both in use: no free bank

    def test_packed_payload_found_behind_the_image_and_ramdisk_mode_set(self):
        harness = r"""
#include <stdio.h>
#include <string.h>
#include "DuetHandoff.h"
int main(int argc, char **argv) {
  static uint8_t image[0x8000];
  FILE *f = fopen(argv[1], "rb");
  size_t n = fread(image, 1, sizeof image, f);
  DUET_IMAGE info;
  uint64_t at = duet_packed_at(image, n);
  int r = duet_configure(image, at ? at : n, 0x80600000ull, 1350, 1800, 1352, &info);
  duet_take_ramdisk(image);
  printf("%llx %d %llx %llx %llx %x\n", (unsigned long long)at, r, (unsigned long long)duet_payload_base(image),
         (unsigned long long)duet_payload_max(image), (unsigned long long)duet_le(image + 0x48, 8),
         (unsigned)duet_le(image + 0x80, 4));
  return 0;
}
"""
        with tempfile.TemporaryDirectory() as tmp:
            source, binary = Path(tmp) / 'h.c', Path(tmp) / 'h'
            source.write_text(harness)
            subprocess.run(['cc', '-std=c11', '-Wall', '-Werror', '-fsanitize=address,undefined',
                            '-I', str(ROOT / 'firmware/Duo1RamPkg'), str(source), '-o', str(binary)], check=True)
            def run(image):
                path = Path(tmp) / 'image'
                path.write_bytes(image)
                return subprocess.run([str(binary), str(path)], capture_output=True, text=True, check=True).stdout.split()
            image = openduet() + bytes(0x2000 - len(openduet()))
            self.assertEqual(run(image + b'DUOLZMA1' + bytes(0x1000 - 8)),
                             ['2000', '0', 'f0000000', '4000000', '0', '1'])
            self.assertEqual(run(image + b'DUOLZMA2' + bytes(0x1000 - 8))[:2], ['0', '4'])   # not packed: too big
            self.assertEqual(run(image)[:2], ['0', '0'])                                       # nothing behind it

    def test_full_payload_holds_the_loader_the_kernel_and_the_resident_disk(self):
        own = duet_stage.xnup([('loader.efi', b'L' * 100), ('usb-driver', b'U'), ('usb', b'1\0')])
        duet = bytearray(openduet())
        duet[PAYLOAD_AT:] = own
        kernel = duet_stage.xnup([('kernel', b'K' * 5000), ('cmdline', b'ufs=2\0')])
        full = duet_stage.full_payload(bytes(duet), kernel, b'R' * 3000, 'reboot_to=bootloader')
        self.assertEqual(len(full) % 4096, 0)
        entries = dict(duet_stage.xnup_entries(full))
        self.assertEqual(list(entries), ['loader.efi', 'usb-driver', 'usb', 'kernel', 'cmdline', 'resident'])
        self.assertEqual(entries['cmdline'], b'adreno_zap_unload=0 reboot_to=bootloader ufs=2\0')
        self.assertEqual(entries['resident'], b'R' * 3000)
        one_shot = dict(duet_stage.xnup_entries(duet_stage.full_payload(bytes(duet), kernel, one_shot=True)))
        self.assertNotIn('usb', one_shot)
        self.assertEqual(one_shot['cmdline'], b'adreno_zap_unload=0 loader_return_after=0 poweroff=1 ufs=2\0')
        # an argument given replaces the payload's of that name: the loader reads the first of two, XNU the last
        twice = duet_stage.xnup([('kernel', b'K' * 5000), ('cmdline', b'cpufreq=0  ufs=2 loader_return_after=3600\0')])
        replaced = dict(duet_stage.xnup_entries(duet_stage.full_payload(bytes(duet), twice, boot_args='cpufreq=1', one_shot=True)))
        self.assertEqual(replaced['cmdline'], b'adreno_zap_unload=0 loader_return_after=0 poweroff=1 cpufreq=1 ufs=2\0')
        # the host's time is the build's: not in an image that starts by itself; a test of one can end by itself
        timed = duet_stage.xnup([('kernel', b'K' * 5000), ('cmdline', b'ufs=2 loader_return_after=3600 epoch=1797951938\0')])
        for one_shot, boot_args, line in (
                (True, '', b'adreno_zap_unload=0 loader_return_after=0 poweroff=1 ufs=2\0'),
                (True, 'loader_return_after=600', b'adreno_zap_unload=0 loader_return_after=600 ufs=2\0'),
                (False, '', b'adreno_zap_unload=0 ufs=2 loader_return_after=3600 epoch=1797951938\0')):
            made = dict(duet_stage.xnup_entries(duet_stage.full_payload(bytes(duet), timed, None, boot_args, one_shot)))
            self.assertEqual(made['cmdline'], line)
        with self.assertRaises(ValueError):
            duet_stage.full_payload(bytes(duet), duet_stage.xnup([('cmdline', b'x\0')]))       # no kernel
        packed = ram_payload.pack_lzma(full)
        self.assertEqual(packed[:8], b'DUOLZMA1')
        stream = packed[4096:4096 + struct.unpack_from('<Q', packed, 16)[0]]
        self.assertEqual(lzma.decompress(stream, format=lzma.FORMAT_ALONE), full)

    def test_a_boot_line_the_loader_would_refuse_is_not_packed(self):
        duet = bytearray(openduet())
        duet[PAYLOAD_AT:] = duet_stage.xnup([('loader.efi', b'L' * 100)])
        kernel = duet_stage.xnup([('kernel', b'K' * 5000), ('cmdline', b'ufs=2\0')])
        room = duet_stage.BOOT_LINE_MOST - len('adreno_zap_unload=0 x= ufs=2')
        duet_stage.full_payload(bytes(duet), kernel, boot_args='x=' + 'a' * room)
        with self.assertRaisesRegex(ValueError, 'boot line'):
            duet_stage.full_payload(bytes(duet), kernel, boot_args='x=' + 'a' * (room + 1))

    def test_firmware_unpacks_the_packed_payload_and_points_the_tree_at_it(self):
        """RamPayloadCore.c and the pinned decoder as DuetBds builds them (IOSDUO_DUET_PACKED)."""
        if not (MU / LZMA_LIBRARY).exists() or not shutil.which('clang'):
            raise unittest.SkipTest('The pinned EDK2 LZMA SDK and clang are required')
        from test_ram_payload import Handoff, Range, fixture
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            (work / 'NativeLzma').mkdir()
            for relative in LZMA_INPUTS:
                shutil.copyfile(MU / LZMA_LIBRARY / relative, work / 'NativeLzma' / Path(relative).name)
            for name in ('RamPayloadLzma.c', 'RamPayloadLzma.h', 'RamPayloadCore.h'):
                shutil.copyfile(ROOT / 'firmware/Duo1RamPkg' / name, work / name)
            shared = work / 'duet.so'
            subprocess.run(['clang', '-shared', '-fPIC', '-Wall', '-Wextra', '-Werror', '-DIOSDUO_DUET_PACKED=1',
                            '-I', str(work), '-I', str(ROOT / 'src'), str(work / 'RamPayloadLzma.c'),
                            str(ROOT / 'firmware/Duo1RamPkg/RamPayloadCore.c'), str(ROOT / 'src/fdt.c'),
                            '-o', str(shared)], check=True, timeout=120)
            lib = ctypes.CDLL(str(shared))
            lib.rp_lzma_info.argtypes = [ctypes.c_void_p, ctypes.c_size_t, ctypes.c_void_p]
            lib.rp_lzma_decode.argtypes = [ctypes.c_void_p, ctypes.c_size_t, ctypes.c_void_p, ctypes.c_size_t,
                                           ctypes.c_void_p, ctypes.c_size_t]
            lib.rp_patch_relocated_fdt.argtypes = [ctypes.c_void_p, ctypes.c_size_t, ctypes.POINTER(Handoff)]
            raw = duet_stage.xnup([('loader.efi', bytes(range(256)) * 40), ('kernel', b'K' * 9000)])
            raw += bytes(-len(raw) % 4096)
            packed = ctypes.create_string_buffer(ram_payload.pack_lzma(raw), len(ram_payload.pack_lzma(raw)))
            info = (ctypes.c_uint64 * 3)()
            self.assertEqual(lib.rp_lzma_info(packed, len(packed), info), 1)
            self.assertEqual(info[0], len(raw))
            out = ctypes.create_string_buffer(len(raw))
            scratch = (ctypes.c_uint64 * (65536 // 8))()
            self.assertEqual(lib.rp_lzma_decode(packed, len(packed), out, len(raw), scratch, 65536), 1)
            self.assertEqual(out.raw, raw)
            self.assertEqual(lib.rp_lzma_decode(packed, len(packed) - 4096, out, len(raw), scratch, 65536), 0)
            tree = ctypes.create_string_buffer(fixture(), len(fixture()))
            target = Handoff(Range(0, len(tree)), Range(0xF0000000, len(raw)))
            self.assertEqual(lib.rp_patch_relocated_fdt(tree, len(tree), ctypes.byref(target)), 1)
            self.assertIn(struct.pack('>Q', 0xF0000000), tree.raw)
            self.assertIn(struct.pack('>Q', 0xF0000000 + len(raw)), tree.raw)

    def test_wrapper_takes_the_phone_built_openduet_and_trees(self):
        raw = openduet()
        source = boot_image(gzip.compress(raw, mtime=0))
        ramdisk = duet_stage.duet_image(source)
        self.assertEqual(ramdisk[:len(raw)], raw)
        self.assertEqual(len(ramdisk) % 4096, 0)
        self.assertEqual(duet_stage.dtb(source)[:4], b'\xd0\x0d\xfe\xed')
        with self.assertRaises(ValueError):
            duet_stage.duet_image(boot_image(gzip.compress(openduet(flags=1), mtime=0)))

    def test_abl_places_tree_and_ramdisk_inside_hlos1(self):
        placed = duet_stage.layout(0x301000, 0x1dc000)
        self.assertEqual(placed['initrd'], 0x85700000 - 0x1dc000 - 0x1000)
        self.assertGreaterEqual(placed['fdt'], duet_stage.HLOS1[0])
        with self.assertRaises(ValueError):
            duet_stage.layout(0x301000, 0x1e00000)                           # 30 MiB: below HLOS 1


if __name__ == '__main__':
    unittest.main()
