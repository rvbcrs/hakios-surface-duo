import hashlib
from pathlib import Path
import struct
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'tools'))
import ulog_ram


class ULogRamTests(unittest.TestCase):
    def test_unrecognized_source_is_rejected(self):
        for source in (b'', bytes(0x15000)):
            with self.assertRaises(ValueError):
                ulog_ram.ram_only(source)

    def test_pinned_vendor_ram_paths_remain_byte_identical(self):
        source = ROOT / '.cache/mu-andromeda' / ulog_ram.SOURCE_RELATIVE / 'ULogDxe.efi'
        if not source.exists():
            self.skipTest('Pinned private vendor checkout is not present')
        original = source.read_bytes()
        output = ulog_ram.ram_only(original)
        self.assertEqual(len(output), len(original))
        self.assertEqual(output[:ulog_ram.FILE_START], original[:ulog_ram.FILE_START])
        self.assertEqual(output[ulog_ram.FILE_END:], original[ulog_ram.FILE_END:])
        for offset in range(ulog_ram.FILE_START, ulog_ram.FILE_END, 4):
            if offset in ulog_ram.FILE_ENTRIES:
                expected = ulog_ram.UNSUPPORTED[:4]
            elif offset - 4 in ulog_ram.FILE_ENTRIES:
                expected = ulog_ram.UNSUPPORTED[4:]
            else:
                expected = ulog_ram.TRAP
            self.assertEqual(output[offset:offset + 4], expected)
        # Public file wrappers still call their original ABI-compatible targets.
        for call, target in ((0x1f20, 0x2d70), (0x1f54, 0x2a44), (0x1f88, 0x2b48)):
            word = struct.unpack_from('<I', output, call)[0]
            self.assertEqual(call + ((word & 0x3ffffff) << 2), target)
        # All RAM protocol methods and the protocol table itself stay unchanged.
        self.assertEqual(output[0x13158:0x132b8], original[0x13158:0x132b8])
        corrupted = bytearray(original)
        corrupted[0x13090] ^= 1
        with self.assertRaises(ValueError):
            ulog_ram.ram_only(corrupted)
        with self.assertRaises(ValueError):
            ulog_ram.ram_only(output)


if __name__ == '__main__':
    unittest.main()
