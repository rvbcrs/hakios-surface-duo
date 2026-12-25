"""Run the real Restore DXE provider and native decoder against owned host memory."""
import lzma
from pathlib import Path
import platform
import shutil
import struct
import subprocess
import sys
import tempfile
import unittest
import zlib
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'tools'))
import ram_payload
from prepare_uefi import MU, LZMA_LIBRARY, LZMA_INPUTS
from check_uefi import verify_compressed_provider
import check_uefi


def wire(raw):
    stream = lzma.compress(raw, format=lzma.FORMAT_ALONE, filters=[
        {'id': lzma.FILTER_LZMA1, 'dict_size': 16777216, 'lc': 3, 'lp': 0, 'pb': 2}])
    header = struct.pack('<8sQQII', b'DUOLZMA1', len(raw), len(stream), zlib.crc32(raw), zlib.crc32(stream))
    total = ram_payload.aligned(4096 + len(stream))
    return header + bytes(4096 - len(header)) + stream + bytes(total - 4096 - len(stream))


class RamPayloadLzmaTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        include = MU / 'MU_BASECORE/MdePkg/Include'
        if not include.exists() or not shutil.which('clang'):
            raise unittest.SkipTest('Pinned EDK2 headers and clang are required')
        temporary = tempfile.TemporaryDirectory(prefix='iosduo-native-lzma-')
        cls.addClassCleanup(temporary.cleanup)
        cls.work = Path(temporary.name)
        package = cls.work / 'package'
        (package / 'NativeLzma').mkdir(parents=True)
        for relative in LZMA_INPUTS:
            shutil.copyfile(MU / LZMA_LIBRARY / relative, package / 'NativeLzma' / Path(relative).name)
        for name in ('RamPayloadLzma.c', 'RamPayloadLzma.h', 'RamPayloadCore.h'):
            shutil.copyfile(ROOT / 'firmware/Duo1RamPkg' / name, package / name)
        # Use the native host ABI for the codec; the actual firmware build covers EFIAPI.
        (package / 'decoder.c').write_text('#include "RamPayloadLzma.c"\n')
        architecture = 'AArch64' if platform.machine().lower() in ('arm64', 'aarch64') else 'X64'
        cls.executable = cls.work / 'provider'
        cls.compile_command = ['clang', '-std=c11', '-Wall', '-Wextra', '-Werror', '-fshort-wchar',
                        '-DIOSDUO_RAMROOT=1', '-DIOSDUO_RESTORE_LOADER=1', '-fsanitize=address,undefined',
                        '-I', str(include), '-I', str(include / architecture),
                        '-I', str(ROOT / 'firmware/Duo1RamPkg'), '-I', str(ROOT / 'src'),
                        str(ROOT / 'tests/ram_payload_lzma_host.c'), str(package / 'decoder.c'),
                        str(ROOT / 'firmware/Duo1RamPkg/RamPayloadCore.c'), str(ROOT / 'src/fdt.c'),
                        '-o', str(cls.executable)]
        subprocess.run(cls.compile_command, check=True, timeout=60)
        kernel = bytes.fromhex('cffaedfe0c000001') + bytes(300)
        root = bytearray(4096)
        root[32:36] = b'NXSB'
        trust = struct.pack('<II', 1, 8) + struct.pack('<I16sI', 2, bytes(16), 1) + bytes(20) + bytes([2, 0, 0, 0])
        cls.raw = ram_payload.pack_ramroot(kernel, bytes(128), root, trust)
        cls.raw_path = cls.work / 'raw.ram'
        cls.raw_path.write_bytes(cls.raw)
        cls.payload = cls.work / 'compressed.ram'
        cls.payload.write_bytes(ram_payload.pack_compressed(cls.raw))
        corrupted = bytearray(cls.raw)
        corrupted[4096] ^= 1
        cls.bad_archive = cls.work / 'archive-crc.ram'
        cls.bad_archive.write_bytes(wire(corrupted))
        cls.old_archive = cls.work / 'archive-version.ram'
        cls.old_archive.write_bytes(wire(ram_payload.pack_ramroot(kernel, bytes(128), root)))

    def run_case(self, scenario, payload=None):
        subprocess.run([str(self.executable), scenario, str(payload or self.payload), str(self.raw_path)],
                       check=True, timeout=15)

    def test_native_decode_and_legacy_plain_provider_publish_original_bytes(self):
        self.run_case('success')
        self.run_case('plain')

    def test_fast_encoder_uses_same_native_decoder_and_integrity_checks(self):
        payload = self.work / 'fast-compressed.ram'
        payload.write_bytes(ram_payload.pack_compressed(self.raw, fast=True))
        self.assertEqual(ram_payload.unpack_compressed(payload.read_bytes())[0], self.raw)
        for scenario in ('success', 'raw-crc', 'compressed-crc', 'truncated', 'trailing'):
            with self.subTest(scenario=scenario):
                self.run_case(scenario, payload)

    def test_installation_decoder_preserves_v1_and_rejects_restore_archives(self):
        executable = self.work / 'provider-installation'
        command = [v for v in self.compile_command if v not in ('-DIOSDUO_RAMROOT=1', '-DIOSDUO_RESTORE_LOADER=1')]
        command.insert(1, '-DIOSDUO_INSTALLATION=1')
        command[-1] = str(executable)
        subprocess.run(command, check=True, timeout=60)
        raw = ram_payload.pack(bytes.fromhex('cffaedfe0c000001') + bytes(300), bytes(128))
        original, payload = self.work / 'v1.ram', self.work / 'v1-compressed.ram'
        original.write_bytes(raw)
        payload.write_bytes(ram_payload.pack_compressed(raw, kernel_only=True))
        self.assertEqual(ram_payload.unpack_compressed(payload.read_bytes(), kernel_only=True)[0], raw)
        with self.assertRaises(ValueError):
            ram_payload.unpack_compressed(payload.read_bytes())
        for scenario in ('success', 'plain', 'raw-crc', 'compressed-crc', 'allocate-failure', 'scratch-failure',
                         'destination-owner', 'destination-overlap', 'truncated', 'trailing', 'install-failure'):
            subprocess.run([str(executable), scenario, str(payload), str(original)], check=True, timeout=15)
        subprocess.run([str(executable), 'archive-version', str(self.payload), str(self.raw_path)],
                       check=True, timeout=15)

    def test_only_services_provider_decodes_and_publishes_an_oversized_v3_adt(self):
        services = self.work / 'provider-services'
        command = self.compile_command.copy()
        command.insert(1, '-DIOSDUO_RESTORE_SERVICES=1')
        command[-1] = str(services)
        subprocess.run(command, check=True, timeout=60)
        layout = ram_payload.inspect_ramroot_trust(self.raw)
        parts = {name: self.raw[item['offset']:item['offset'] + item['bytes']]
                 for name, item in layout.items()}
        large = ram_payload.pack_ramroot(parts['kernel'], bytes(9 * 1024 * 1024),
                                         parts['root'], parts['trust_cache'], restore_services=True)
        raw_path, payload = self.work / 'large-v3.ram', self.work / 'large-v3.lzma.ram'
        raw_path.write_bytes(large)
        payload.write_bytes(ram_payload.pack_compressed(large, restore_services=True))
        for executable, scenario in ((services, 'success'), (self.executable, 'archive-capacity')):
            with self.subTest(executable=executable.name, archive='V3'):
                subprocess.run([str(executable), scenario, str(payload), str(raw_path)], check=True, timeout=30)
        layout = ram_payload.inspect_ramroot_trust(large, restore_services=True)
        kernel, tree, root = (layout[name] for name in ('kernel', 'adt', 'root'))
        old = bytearray(large[:layout['trust_cache']['offset']])
        old[:ram_payload.PAGE] = bytes(ram_payload.PAGE)
        ram_payload.ROOT_HEADER.pack_into(old, 0, b'DUORAM02', 2, ram_payload.ROOT_HEADER.size, len(old),
            kernel['offset'], kernel['bytes'], tree['offset'], tree['bytes'], root['offset'], root['bytes'],
            kernel['crc32'], tree['crc32'], root['crc32'], 0)
        old_path, old_payload = self.work / 'large-v2.ram', self.work / 'large-v2.lzma.ram'
        old_path.write_bytes(old)
        old_payload.write_bytes(wire(old))
        for executable in (services, self.executable):
            with self.subTest(executable=executable.name, archive='V2'):
                subprocess.run([str(executable), 'archive-capacity', str(old_payload), str(old_path)],
                               check=True, timeout=30)

    def test_native_cache_capability_mask_accepts_source_and_decoded_output(self):
        self.run_case('native-capabilities')
        self.run_case('plain-native-capabilities')

    def test_malformed_and_unowned_sources_are_rejected(self):
        for scenario in ('source-owner', 'header-padding', 'tail-padding', 'properties', 'raw-zero', 'raw-overflow'):
            with self.subTest(scenario=scenario):
                self.run_case(scenario)

    def test_crc_truncation_trailing_data_and_expansion_are_rejected(self):
        for scenario in ('compressed-crc', 'raw-crc', 'trailing', 'truncated', 'overexpansion'):
            with self.subTest(scenario=scenario):
                self.run_case(scenario)

    def test_owned_output_and_scratch_are_freed_on_all_failed_publication_paths(self):
        for scenario in ('allocate-failure', 'scratch-failure', 'destination-owner', 'destination-readonly',
                         'destination-readprotected', 'destination-runtime', 'destination-unknown-attribute', 'install-failure'):
            with self.subTest(scenario=scenario):
                self.run_case(scenario)
        self.run_case('archive-crc', self.bad_archive)
        self.run_case('archive-version', self.old_archive)

    def test_service_failures_and_overlapping_allocations_never_publish(self):
        for scenario in ('compressed-crc-service-failure', 'decoded-crc-service-failure',
                         'component-crc-service-failure', 'source-map-read-failure',
                         'destination-map-read-failure', 'destination-overlap'):
            with self.subTest(scenario=scenario):
                self.run_case(scenario)

    def test_compiled_capability_marker_must_match_restore_profile(self):
        verify_compressed_provider(b'plain provider', False)
        verify_compressed_provider(b'provider DUOLZMA1 native decoder', True)
        for provider, enabled in ((b'plain provider', True), (b'DUOLZMA1', False)):
            with self.assertRaises(ValueError):
                verify_compressed_provider(provider, enabled)

    def test_relocation_capability_requires_both_compiled_phases_and_matching_sources(self):
        names = ('RamPayloadCore.c', 'RamPayloadCore.h', 'RamPayloadSec.c', 'RamPayload.h',
                 'RamPayloadMemoryMap.inf', 'RamPayloadDxe.c', 'RamPayloadDxe.inf')
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            source = root / 'firmware/Duo1RamPkg'
            staged = root / 'staged'
            source.mkdir(parents=True)
            staged.mkdir()
            for name in names:
                (source / name).write_text(name)
                (staged / name).write_text(name)
            with patch.object(check_uefi, 'ROOT', root), patch.object(check_uefi, 'PKG', staged):
                sec, provider = b'SEC DUOLZMA1', b'DXE DUOLZMA1'
                flags = 'RamPayloadSec RamPayloadCore'
                result = check_uefi.audit_compressed_relocation(sec, provider, flags, 'RamPayloadLzma')
                self.assertEqual(set(result['source_sha256']), set(names))
                self.assertTrue(result['wrapper_crc_before_commit'])
                self.assertEqual(result['decoded_validation_phase'], 'DXE')
                for a, b, c, d in ((b'SEC', provider, flags, 'RamPayloadLzma'),
                                    (sec, b'DXE', flags, 'RamPayloadLzma'),
                                    (sec, provider, flags + ' RamPayloadLzma', 'RamPayloadLzma'),
                                    (sec, provider, 'RamPayloadSec', 'RamPayloadLzma'),
                                    (sec, provider, flags, 'RamPayloadCore')):
                    with self.assertRaises(ValueError):
                        check_uefi.audit_compressed_relocation(a, b, c, d)
                for name in names:
                    (staged / name).write_text('changed')
                    with self.assertRaises(ValueError):
                        check_uefi.audit_compressed_relocation(sec, provider, flags, 'RamPayloadLzma')
                    (staged / name).write_text(name)


if __name__ == '__main__':
    unittest.main()
