import bz2
import hashlib
import io
import lzma
from pathlib import Path
import struct
import subprocess
import sys
import tempfile
import unittest
import zipfile
from unittest.mock import patch
import base64

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'tools'))
import prepare_gpu_firmware as firmware
import check_public_sources as public


class GpuInputTests(unittest.TestCase):
    def test_full_ota_partition_and_operation_hashes(self):
        data = b'A' * 4096
        blob = lzma.compress(data)
        manifest = firmware.manifest_type()()
        manifest.block_size = 4096
        part = manifest.partitions.add(partition_name='vendor')
        part.new_partition_info.size = len(data)
        part.new_partition_info.hash = hashlib.sha256(data).digest()
        operation = part.operations.add(type=8, data_offset=0, data_length=len(blob), data_sha256_hash=hashlib.sha256(blob).digest())
        operation.dst_extents.add(start_block=0, num_blocks=1)
        raw = manifest.SerializeToString()
        header = b'CrAU' + struct.pack('>QQI', 2, len(raw), 0)
        pin = dict(vendor_bytes=len(data), vendor_sha256=hashlib.sha256(data).hexdigest(),
                   metadata_sha256_base64=base64.b64encode(hashlib.sha256(header + raw).digest()).decode())
        archive = io.BytesIO()
        with zipfile.ZipFile(archive, 'w', compression=zipfile.ZIP_STORED) as out:
            out.writestr('payload.bin', header + raw + blob)
        with tempfile.TemporaryDirectory() as temp, patch.object(firmware, 'pins', return_value=pin):
            destination = Path(temp) / 'vendor.img'
            firmware.extract_vendor(io.BytesIO(archive.getvalue()), destination)
            self.assertEqual(destination.read_bytes(), data)
            bad = bytearray(archive.getvalue())
            at = bad.index(blob)
            bad[at + len(blob) // 2] ^= 1
            with self.assertRaisesRegex(ValueError, 'operation hash'):
                firmware.extract_vendor(io.BytesIO(bad), Path(temp) / 'bad.img')

    def test_any_partition_of_the_update_by_its_own_hash(self):
        images = {'vendor': b'V' * 4096, 'modem': bytes(range(256)) * 32}
        manifest, blobs = firmware.manifest_type()(), b''
        manifest.block_size = 4096
        for name, data in images.items():
            part = manifest.partitions.add(partition_name=name)
            part.new_partition_info.size = len(data)
            part.new_partition_info.hash = hashlib.sha256(data).digest()
            blob = bz2.compress(data)
            operation = part.operations.add(type=1, data_offset=len(blobs), data_length=len(blob),
                                            data_sha256_hash=hashlib.sha256(blob).digest())
            operation.dst_extents.add(start_block=0, num_blocks=len(data) // 4096)
            blobs += blob
        raw = manifest.SerializeToString()
        header = b'CrAU' + struct.pack('>QQI', 2, len(raw), 0)
        pin = dict(metadata_sha256_base64=base64.b64encode(hashlib.sha256(header + raw).digest()).decode())
        with tempfile.TemporaryDirectory() as temp, patch.object(firmware, 'pins', return_value=pin):
            ota, out = Path(temp) / 'update.zip', Path(temp) / 'modem.img'
            with zipfile.ZipFile(ota, 'w', compression=zipfile.ZIP_STORED) as archive:
                archive.writestr('payload.bin', header + raw + blobs)
            firmware.extract_partition(ota, 'modem', out)
            self.assertEqual(out.read_bytes(), images['modem'])
            with self.assertRaisesRegex(ValueError, 'dsp'):
                firmware.extract_partition(ota, 'dsp', Path(temp) / 'dsp.img')

    def test_the_wifi_board_data_comes_out_of_the_modem_partition(self):
        board = b'board data' * 9
        pin = dict(modem_files={'image/bdwlan.bin': dict(bytes=len(board), sha256=hashlib.sha256(board).hexdigest())})
        with tempfile.TemporaryDirectory() as temp, patch.object(firmware, 'pins', return_value=pin):
            modem, out = Path(temp) / 'modem.img', Path(temp) / 'wifi/bdwlan.bin'     # (7-Zip reads a ZIP as it reads FAT)
            with zipfile.ZipFile(modem, 'w') as archive:
                archive.writestr('image/bdwlan.bin', board)
            firmware.extract_wifi_board(modem, out)
            self.assertEqual(out.read_bytes(), board)
            # the real image's file system says it is larger than the partition: 7-Zip reads it and ends with an error
            modem.write_bytes(modem.read_bytes()[:-1] + b'\x09')
            firmware.extract_wifi_board(modem, out)
            self.assertEqual(out.read_bytes(), board)
            with zipfile.ZipFile(modem, 'w') as archive:
                archive.writestr('image/bdwlan.bin', b'another')
            with self.assertRaisesRegex(ValueError, 'bdwlan.bin'):
                firmware.extract_wifi_board(modem, Path(temp) / 'no.bin')
            self.assertFalse((Path(temp) / 'no.bin').exists())

    def test_blobs_stay_out_of_git_where_there_is_a_git(self):
        with tempfile.TemporaryDirectory() as temp, patch.object(firmware, 'ROOT', Path(temp).resolve()):
            inside = firmware.ROOT / 'fw/a.bin'
            firmware.require_private(inside)                    # the kit, unpacked from a ZIP
            with self.assertRaises(ValueError):
                firmware.require_private(Path('/elsewhere/a.bin'))
            subprocess.run(['git', 'init', '-q', temp], check=True)
            with self.assertRaises(ValueError):
                firmware.require_private(inside)
            (Path(temp) / '.gitignore').write_text('/fw/\n')
            firmware.require_private(inside)

    def test_bounded_decompression_and_rejection_of_delta_ops(self):
        data = b'A' * 4096
        for kind, blob in ((0, data), (1, bz2.compress(data)), (8, lzma.compress(data)), (6, b'')):
            self.assertEqual(len(firmware.decode_operation(kind, blob, 4096)), 4096)
            if kind in (1, 8):
                with self.assertRaises(ValueError):
                    firmware.decode_operation(kind, blob, 2048)
                with self.assertRaises(ValueError):
                    firmware.decode_operation(kind, blob + blob, 4096)
        with self.assertRaisesRegex(ValueError, 'Only full OTA'):
            firmware.decode_operation(9, data, 4096)

    def test_publication_guard_catches_disguised_blobs_and_keeps_text_source(self):
        with tempfile.TemporaryDirectory() as temp:
            temp = Path(temp)
            source = temp / 'Driver.cpp'
            source.write_text('/* SPDX-License-Identifier: MIT */\nint gpu_ready;\n')
            self.assertIsNone(public.problem(source))
            disguised = temp / 'innocent.cpp'
            disguised.write_bytes(b'\xcf\xfa\xed\xfe' + bytes(32))
            self.assertIsNotNone(public.problem(disguised))
            self.assertIsNotNone(public.problem(temp / 'a640_zap.b02'))
            self.assertIsNotNone(public.problem(temp / 'device.ipsw'))


if __name__ == '__main__':
    unittest.main()
