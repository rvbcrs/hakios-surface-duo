import ctypes
from pathlib import Path
import platform
import struct
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
PKG = ROOT / 'firmware/Duo1RamPkg'
sys.path.insert(0, str(ROOT / 'tools'))
import ram_payload
from prepare_uefi import MU


class Range(ctypes.Structure):
    _fields_ = [('base', ctypes.c_uint64), ('size', ctypes.c_uint64)]


class Handoff(ctypes.Structure):
    _fields_ = [('fdt', Range), ('payload', Range)]


class File(ctypes.Structure):
    _fields_ = [('offset', ctypes.c_uint64), ('size', ctypes.c_uint64), ('crc', ctypes.c_uint32)]


class Segment(ctypes.Structure):
    _fields_ = [('range', Range), ('reserved', ctypes.c_int)]


class Report(ctypes.Structure):
    _fields_ = [('fdt_base', ctypes.c_uint64), ('fdt_size', ctypes.c_uint64),
                ('initrd_base', ctypes.c_uint64), ('initrd_size', ctypes.c_uint64),
                ('locate_status', ctypes.c_uint32), ('reserved', ctypes.c_uint32),
                ('dxe_status', ctypes.c_uint64)]


def fixture(start=0xA2000000, end=0xA4000000, duplicate=False, soc=b'qcom,sm8150\0'):
    strings = b'compatible\0linux,initrd-start\0linux,initrd-end\0'
    token = lambda x: struct.pack('>I', x)
    padded = lambda b: b + bytes((-len(b)) % 4)
    prop = lambda off, b: token(3) + struct.pack('>II', len(b), off) + padded(b)
    begin = prop(11, struct.pack('>Q', start))
    tree = token(1) + bytes(4) + prop(0, soc) + token(1) + padded(b'chosen\0')
    tree += begin + (begin if duplicate else b'') + prop(30, struct.pack('>Q', end))
    tree += token(2) + token(2) + token(9)
    header = struct.pack('>10I', 0xd00dfeed, 56 + len(tree) + len(strings), 56,
                         56 + len(tree), 40, 17, 16, 0, len(strings), len(tree))
    return header + bytes(16) + tree + strings


class RamPayloadTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp = tempfile.TemporaryDirectory(prefix='iosduo-ram-test-')
        cls.addClassCleanup(cls.temp.cleanup)
        cls.work = Path(cls.temp.name)
        shared = cls.work / 'core.so'
        subprocess.run(['clang', '-shared', '-fPIC', '-Wall', '-Wextra', '-Werror',
                        '-I', str(ROOT / 'src'), str(PKG / 'RamPayloadCore.c'),
                        str(ROOT / 'src/fdt.c'), '-o', str(shared)], check=True)
        cls.lib = ctypes.CDLL(str(shared))
        cls.lib.rp_locate.argtypes = [ctypes.c_uint64, ctypes.POINTER(Range), ctypes.c_size_t, ctypes.POINTER(Handoff)]
        cls.lib.rp_locate_report.argtypes = cls.lib.rp_locate.argtypes + [ctypes.POINTER(Report)]
        cls.lib.rp_archive.argtypes = [ctypes.c_void_p, ctypes.c_size_t, ctypes.POINTER(File)]
        cls.lib.rp_archive_ramroot.argtypes = cls.lib.rp_archive.argtypes
        cls.lib.rp_archive_ramroot_trust.argtypes = cls.lib.rp_archive.argtypes
        cls.lib.rp_locate_ramroot_report.argtypes = cls.lib.rp_locate_report.argtypes
        cls.lib.rp_covers.argtypes = [Range, ctypes.POINTER(Range), ctypes.c_size_t]
        cls.lib.rp_split.argtypes = [Range, ctypes.POINTER(Handoff), ctypes.POINTER(Segment)]
        cls.lib.rp_split.restype = ctypes.c_size_t
        cls.payload = ram_payload.pack(bytes.fromhex('cffaedfe0c000001') + bytes(300), bytes(128))
        root = bytearray(4096)
        root[32:36] = b'NXSB'
        cls.root_payload = ram_payload.pack_ramroot(bytes.fromhex('cffaedfe0c000001') + bytes(300), bytes(128), root)
        cls.trust = struct.pack('<II', 1, 8) + struct.pack('<I16sI', 2, bytes(16), 1) + bytes(20) + bytes([2, 0, 0, 0])
        cls.trust_payload = ram_payload.pack_ramroot(bytes.fromhex('cffaedfe0c000001') + bytes(300), bytes(128), root, cls.trust)

    def locate(self, tree, payload_range=Range(0xA0000000, 0x5700000), fdt_capacity=4096, report=None):
        backing = ctypes.create_string_buffer(8192)
        addr = (ctypes.addressof(backing) + 4095) & -4096
        ctypes.memmove(addr, bytes(tree), len(tree))
        allowed = (Range * 2)(Range(addr, fdt_capacity), payload_range)
        out = Handoff()
        if report is not None:
            return self.lib.rp_locate_report(addr, allowed, 2, ctypes.byref(out), ctypes.byref(report)), out
        return self.lib.rp_locate(addr, allowed, 2, ctypes.byref(out)), out

    def test_report_identifies_failure_without_reading_rejected_memory(self):
        self.assertEqual(ctypes.sizeof(Report), 48)
        report = Report()
        allowed = (Range * 1)(Range(0xA0000000, 0x5700000))
        self.assertEqual(self.lib.rp_locate_report(8, allowed, 1, ctypes.byref(Handoff()), ctypes.byref(report)), 0)
        self.assertEqual((report.fdt_base, report.fdt_size, report.locate_status), (8, 0, 1))
        self.assertEqual((report.initrd_base, report.initrd_size, report.reserved), (0, 0, 0))
        bad_size = bytearray(fixture())
        struct.pack_into('>I', bad_size, 4, 0xffffffff)
        for tree, stage in ((bytes(40), 2), (bad_size, 3), (fixture(soc=b'qcom,sm8350\0'), 4),
                            (fixture(duplicate=True), 5), (fixture(start=0xA2000001), 6),
                            (fixture(start=0xB0000000, end=0xB1000000), 7)):
            with self.subTest(stage=stage):
                self.assertEqual(self.locate(tree, report=report)[0], 0)
                self.assertEqual(report.locate_status, stage)
                self.assertEqual(report.reserved, 0)
        self.assertEqual((report.initrd_base, report.initrd_size), (0xB0000000, 0x1000000))
        self.assertEqual(self.locate(fixture(), report=report)[0], 1)
        self.assertEqual((report.locate_status, report.initrd_base, report.initrd_size), (10, 0xA2000000, 0x2000000))

    def test_locates_only_nonoverlapping_bounded_runtime_ranges(self):
        success, handoff = self.locate(fixture())
        self.assertEqual(success, 1)
        self.assertEqual((handoff.payload.base, handoff.payload.size), (0xA2000000, 0x2000000))
        for tree in (fixture(duplicate=True), fixture(soc=b'qcom,sm8350\0'),
                     fixture(end=0xA1ffffff), fixture(start=0xA2000001),
                     fixture(end=0xA7000000), fixture(end=0xffffffffffffffff)):
            self.assertEqual(self.locate(tree)[0], 0)
        self.assertEqual(self.locate(fixture(), payload_range=Range(0xA4000000, 0x100000))[0], 0)
        self.assertEqual(self.locate(fixture(), fdt_capacity=40)[0], 0)
        # Reject the pointer before dereference when firmware does not own its pages.
        allowed = (Range * 1)(Range(0xA0000000, 0x5700000))
        self.assertEqual(self.lib.rp_locate(8, allowed, 1, ctypes.byref(Handoff())), 0)
        backing = ctypes.create_string_buffer(16384)
        addr = (ctypes.addressof(backing) + 4095) & -4096
        tree = fixture(start=addr, end=addr + 4096)
        ctypes.memmove(addr, tree, len(tree))
        allowed = (Range * 1)(Range(addr, 8192))
        self.assertEqual(self.lib.rp_locate(addr, allowed, 1, ctypes.byref(Handoff())), 0)

    def test_map_split_preserves_bytes_and_reserves_exact_pages(self):
        handoff = Handoff(Range(0xA0100120, 0x230), Range(0xA2000000, 0x2000000))
        pieces = (Segment * 5)()
        count = self.lib.rp_split(Range(0xA0000000, 0x5700000), ctypes.byref(handoff), pieces)
        self.assertEqual(count, 5)
        self.assertEqual(sum(pieces[i].range.size for i in range(count)), 0x5700000)
        reserved = [(pieces[i].range.base, pieces[i].range.size) for i in range(count) if pieces[i].reserved]
        self.assertEqual(reserved, [(0xA0100000, 4096), (0xA2000000, 0x2000000)])
        for i in range(count - 1):
            self.assertEqual(pieces[i].range.base + pieces[i].range.size, pieces[i + 1].range.base)
        self.assertEqual(self.lib.rp_split(Range(0x90000000, 0x100000), ctypes.byref(handoff), pieces), 1)
        self.assertEqual(pieces[0].reserved, 0)

    def test_coverage_requires_bounded_unique_gapless_owners(self):
        payload = Range(0xA0000000, 0x105bf000)
        owners = (Range * 2)(Range(0xA5700000, 0x17500000), Range(0xA0000000, 0x5700000))
        self.assertEqual(self.lib.rp_covers(payload, owners, 2), 1)
        self.assertEqual(self.lib.rp_covers(Range(0xA5700000, 4096), owners, 2), 1)
        for first, second in (
            (Range(0xA0000000, 0x5700000), Range(0xA5701000, 0x174ff000)),
            (Range(0xA0000000, 0x5701000), Range(0xA5700000, 0x17500000)),
            (Range(0xA0000000, 0x5700000), Range(0xA0000000, 0x5700000)),
            (Range(0xA0000000, 0x5700000), Range(0, 0)),
            (Range(0xA0000000, 0x5700000), Range(0xfffffffffffff000, 8192)),
        ):
            self.assertEqual(self.lib.rp_covers(payload, (Range * 2)(first, second), 2), 0)
        for invalid in (Range(0xA0000000, 0), Range(0xfffffffffffff000, 8192)):
            self.assertEqual(self.lib.rp_covers(invalid, owners, 2), 0)
        self.assertEqual(self.lib.rp_covers(payload, owners, 0), 0)
        self.assertEqual(self.lib.rp_covers(payload, owners, 129), 0)
        self.assertEqual(self.lib.rp_covers(payload, None, 2), 0)

    def test_ramroot_and_fdt_can_cross_only_adjacent_safe_descriptors(self):
        backing = ctypes.create_string_buffer(16384)
        page = (ctypes.addressof(backing) + 4095) & -4096
        addr = page + 4096 - 16
        tree = fixture(start=0xA0000000, end=0xB05bf000)
        ctypes.memmove(addr, tree, len(tree))
        owners = (Range * 4)(Range(0xA5700000, 0x17500000), Range(page + 4096, 4096),
                             Range(0xA0000000, 0x5700000), Range(page, 4096))
        handoff, report = Handoff(), Report()
        self.assertEqual(self.lib.rp_locate_ramroot_report(addr, owners, 4,
                         ctypes.byref(handoff), ctypes.byref(report)), 1)
        self.assertEqual(report.locate_status, 10)
        self.assertEqual((handoff.payload.base, handoff.payload.size), (0xA0000000, 0x105bf000))
        # The separate entry-diagnostic profile retains its original 64 MiB bound.
        self.assertEqual(self.lib.rp_locate_report(addr, owners, 4, ctypes.byref(handoff), ctypes.byref(report)), 0)
        self.assertEqual(report.locate_status, 6)
        owners[0].base += 4096
        owners[0].size -= 4096
        self.assertEqual(self.lib.rp_locate_ramroot_report(addr, owners, 4,
                         ctypes.byref(handoff), ctypes.byref(report)), 0)
        self.assertEqual(report.locate_status, 7)
        owners[0] = Range(0xA5700000, 0x17500000)
        owners[1].base += 4096
        self.assertEqual(self.lib.rp_locate_ramroot_report(addr, owners, 4,
                         ctypes.byref(handoff), ctypes.byref(report)), 0)
        self.assertEqual(report.locate_status, 1)

    def test_split_reserves_each_intersection_across_descriptor_boundaries(self):
        handoff = Handoff(Range(0xC0000120, 0x230), Range(0xA0000000, 0x105bf000))
        cases = (
            (Range(0xA0000000, 0x5700000), [(0xA0000000, 0x5700000, 1)]),
            (Range(0xA5700000, 0x17500000), [(0xA5700000, 0xaebf000, 1), (0xB05bf000, 0xc641000, 0)]),
            (Range(0xC0000000, 4096), [(0xC0000000, 4096, 1)]),
        )
        for region, expected in cases:
            pieces = (Segment * 5)()
            count = self.lib.rp_split(region, ctypes.byref(handoff), pieces)
            actual = [(p.range.base, p.range.size, p.reserved) for p in pieces[:count]]
            self.assertEqual(actual, expected)
            self.assertEqual(sum(size for _, size, _ in actual), region.size)
        handoff = Handoff(Range(0xA56ffff0, 64), Range(0xC0000000, 4096))
        reserved = []
        for region in (Range(0xA0000000, 0x5700000), Range(0xA5700000, 0x17500000)):
            pieces = (Segment * 5)()
            count = self.lib.rp_split(region, ctypes.byref(handoff), pieces)
            reserved.extend((p.range.base, p.range.size) for p in pieces[:count] if p.reserved)
        self.assertEqual(reserved, [(0xA56ff000, 4096), (0xA5700000, 4096)])
        pieces = (Segment * 5)()
        for invalid in (
            Handoff(Range(0xfffffffffffffff8, 16), Range(0xC0000000, 4096)),
            Handoff(Range(0xA56ffff0, 64), Range(0xfffffffffffff000, 8192)),
            Handoff(Range(0xA56ffff0, 64), Range(0xA5700000, 4096)),
        ):
            self.assertEqual(self.lib.rp_split(Range(0xA0000000, 0x5700000), ctypes.byref(invalid), pieces), 0)
        self.assertEqual(self.lib.rp_split(Range(0xfffffffffffff000, 8192), ctypes.byref(handoff), pieces), 0)

    def test_archive_layout_and_all_truncations(self):
        contents = ram_payload.inspect(self.payload)
        files = (File * 2)()
        data = ctypes.create_string_buffer(self.payload)
        self.assertEqual(self.lib.rp_archive(data, len(self.payload), files), 1)
        self.assertEqual(files[0].size, contents['kernel']['bytes'])
        for cut in range(len(self.payload)):
            self.assertEqual(self.lib.rp_archive(data, cut, files), 0)
        for offset in (0, 8, 12, 16, 24, 32, 40, 48, 64, len(self.payload) - 1):
            bad = bytearray(self.payload)
            if offset in (16, 24, 32, 40, 48):
                struct.pack_into('<Q', bad, offset, 0xffffffffffffffff)
            else:
                bad[offset] ^= 0xff
            with self.assertRaises(ValueError):
                ram_payload.inspect(bad)
            self.assertEqual(self.lib.rp_archive(ctypes.create_string_buffer(bytes(bad)), len(bad), files), 0)
        bad = bytearray(self.payload)
        bad[4096] ^= 1
        with self.assertRaises(ValueError):
            ram_payload.inspect(bad)

    def test_actual_efi_provider_ownership_crc_and_readonly_file_operations(self):
        include = MU / 'MU_BASECORE/MdePkg/Include'
        if not include.exists():
            self.skipTest('Pinned EDK headers required')
        architecture = 'AArch64' if platform.machine() == 'arm64' else 'X64'
        payload = self.work / 'payload.ram'
        payload.write_bytes(self.payload)
        executable = self.work / 'efi-provider'
        subprocess.run(['clang', '-std=c11', '-Wall', '-Wextra', '-Werror', '-fshort-wchar',
                        '-fsanitize=address,undefined', '-I', str(include), '-I', str(include / architecture),
                        '-I', str(PKG), '-I', str(ROOT / 'src'), str(ROOT / 'tests/ram_payload_host.c'),
                        str(PKG / 'RamPayloadCore.c'), str(ROOT / 'src/fdt.c'), '-o', str(executable)],
                       check=True, timeout=60)
        subprocess.run([str(executable), str(payload)], check=True, timeout=30)
        root_payload = self.work / 'root-payload.ram'
        root_payload.write_bytes(self.root_payload)
        root_executable = self.work / 'efi-root-provider'
        subprocess.run(['clang', '-std=c11', '-Wall', '-Wextra', '-Werror', '-fshort-wchar',
                        '-DIOSDUO_RAMROOT=1', '-fsanitize=address,undefined',
                        '-I', str(include), '-I', str(include / architecture),
                        '-I', str(PKG), '-I', str(ROOT / 'src'), str(ROOT / 'tests/ram_payload_host.c'),
                        str(PKG / 'RamPayloadCore.c'), str(ROOT / 'src/fdt.c'), '-o', str(root_executable)],
                       check=True, timeout=60)
        subprocess.run([str(root_executable), str(root_payload)], check=True, timeout=30)
        trusted = self.work / 'trust-payload.ram'
        trusted.write_bytes(self.trust_payload)
        subprocess.run([str(root_executable), str(trusted)], check=True, timeout=30)

    def test_trust_archive_has_its_own_exact_bounded_v3_contract(self):
        payload = self.trust_payload
        files = (File * 4)()
        data = ctypes.create_string_buffer(payload)
        contents = ram_payload.inspect_ramroot_trust(payload)
        self.assertEqual(contents['trust_cache']['bytes'], len(self.trust))
        self.assertEqual(self.lib.rp_archive_ramroot_trust(data, len(payload), files), 1)
        self.assertEqual(self.lib.rp_archive_ramroot(data, len(payload), files), 0)
        self.assertEqual(self.lib.rp_archive(data, len(payload), files), 0)
        for old in (self.payload, self.root_payload):
            self.assertEqual(self.lib.rp_archive_ramroot_trust(ctypes.create_string_buffer(old), len(old), files), 0)
        for cut in range(len(payload)):
            self.assertEqual(self.lib.rp_archive_ramroot_trust(data, cut, files), 0)
        for offset in (0, 8, 12, 16, 24, 32, 40, 48, 56, 64, 72, 80, 104, len(payload) - 1):
            bad = bytearray(payload)
            if offset in (16, 24, 32, 40, 48, 56, 64, 72, 80):
                struct.pack_into('<Q', bad, offset, 0xffffffffffffffff)
            else:
                bad[offset] ^= 0xff
            with self.subTest(offset=offset), self.assertRaises(ValueError):
                ram_payload.inspect_ramroot_trust(bad)
            self.assertEqual(self.lib.rp_archive_ramroot_trust(ctypes.create_string_buffer(bytes(bad)), len(bad), files), 0)
        for part in contents.values():
            bad = bytearray(payload)
            bad[part['offset']] ^= 1
            with self.assertRaises(ValueError): ram_payload.inspect_ramroot_trust(bad)
        # Existing three-file callers retain the literal V2 header and total.
        self.assertEqual(self.root_payload[:16], b'DUORAM02' + struct.pack('<II', 2, 88))

    def test_ramroot_archive_is_separate_bounded_and_crc_checked(self):
        files = (File * 3)()
        payload = self.root_payload
        contents = ram_payload.inspect_ramroot(payload)
        self.assertEqual(contents['root']['bytes'], 4096)
        data = ctypes.create_string_buffer(payload)
        self.assertEqual(self.lib.rp_archive_ramroot(data, len(payload), files), 1)
        self.assertEqual(self.lib.rp_archive(data, len(payload), files), 0)
        self.assertEqual(self.lib.rp_archive_ramroot(ctypes.create_string_buffer(self.payload), len(self.payload), files), 0)
        with self.assertRaises(ValueError): ram_payload.inspect(payload)
        with self.assertRaises(ValueError): ram_payload.inspect_ramroot(self.payload)
        for cut in range(len(payload)):
            self.assertEqual(self.lib.rp_archive_ramroot(data, cut, files), 0)
        for offset in (0, 8, 12, 16, 24, 32, 40, 48, 56, 64, 84, 88, len(payload) - 1):
            bad = bytearray(payload)
            if offset in (16, 24, 32, 40, 48, 56, 64):
                struct.pack_into('<Q', bad, offset, 0xffffffffffffffff)
            else:
                bad[offset] ^= 0xff
            with self.assertRaises(ValueError): ram_payload.inspect_ramroot(bad)
            # Content corruption is detected by the EFI CRC gate, not the layout parser.
            if offset != len(payload) - 1:
                self.assertEqual(self.lib.rp_archive_ramroot(ctypes.create_string_buffer(bytes(bad)), len(bad), files), 0)
        report = Report()
        backing = ctypes.create_string_buffer(8192)
        addr = (ctypes.addressof(backing) + 4095) & -4096
        tree = fixture(start=0xA2000000, end=0xB2000000)
        ctypes.memmove(addr, tree, len(tree))
        allowed = (Range * 2)(Range(addr, 4096), Range(0xA0000000, 0x20000000))
        self.assertEqual(self.lib.rp_locate_report(addr, allowed, 2, ctypes.byref(Handoff()), ctypes.byref(report)), 0)
        self.assertEqual(self.lib.rp_locate_ramroot_report(addr, allowed, 2, ctypes.byref(Handoff()), ctypes.byref(report)), 1)
        tree = fixture(start=0xA2000000, end=0xA2000000 + ram_payload.MAX_ROOT_SIZE + 4096)
        ctypes.memmove(addr, tree, len(tree))
        self.assertEqual(self.lib.rp_locate_ramroot_report(addr, allowed, 2, ctypes.byref(Handoff()), ctypes.byref(report)), 0)

    def test_actual_sec_publishes_rejection_report_and_reserves_valid_handoff(self):
        include = MU / 'MU_BASECORE/MdePkg/Include'
        if not include.exists():
            self.skipTest('Pinned EDK headers required')
        architecture = 'AArch64' if platform.machine() == 'arm64' else 'X64'
        tree = self.work / 'runtime.dtb'
        tree.write_bytes(fixture())
        for profile in ([], ['-DIOSDUO_RAMROOT=1']):
            executable = self.work / ('sec-report-root' if profile else 'sec-report')
            subprocess.run(['clang', '-std=c11', '-Wall', '-Wextra', '-Werror', '-fshort-wchar', *profile,
                        '-fsanitize=address,undefined', '-I', str(include), '-I', str(include / architecture),
                        '-I', str(MU / 'Silicon/Arm/MU_TIANO/ArmPkg/Include'),
                        '-I', str(MU / 'Platforms/AndromedaPkg/Include'),
                        '-I', str(PKG), '-I', str(ROOT / 'src'), str(ROOT / 'tests/ram_payload_sec_host.c'),
                        str(PKG / 'RamPayloadCore.c'), str(ROOT / 'src/fdt.c'), '-o', str(executable)],
                           check=True, timeout=60)
            subprocess.run([str(executable), str(tree)], check=True, timeout=30)


if __name__ == '__main__':
    unittest.main()
