#!/usr/bin/env python3
"""Extract pinned Duo GPU firmware locally; never redistribute blobs or access a device."""
import argparse
import base64
import bz2
import hashlib
import json
import lzma
from pathlib import Path
import shutil
import struct
import subprocess
import sys
import tempfile
import zipfile

ROOT = Path(__file__).resolve().parents[1]


def require(ok, message):
    if not ok:
        raise ValueError(message)


def pins():
    return json.loads((ROOT / 'sources.json').read_text())['sm8150_gpu_reference']['firmware']


def sha(path):
    with Path(path).open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def manifest_type():
    from google.protobuf import descriptor_pb2, descriptor_pool, message_factory
    proto = descriptor_pb2.FileDescriptorProto(name='duo_gpu_ota.proto', package='duo_gpu_ota', syntax='proto2')
    for name, fields in (
        ('Extent', [(1, 'start_block', 4, False, None), (2, 'num_blocks', 4, False, None)]),
        ('PartitionInfo', [(1, 'size', 4, False, None), (2, 'hash', 12, False, None)]),
        ('InstallOperation', [(1, 'type', 5, False, None), (2, 'data_offset', 4, False, None),
            (3, 'data_length', 4, False, None), (6, 'dst_extents', 11, True, 'Extent'), (8, 'data_sha256_hash', 12, False, None)]),
        ('PartitionUpdate', [(1, 'partition_name', 9, False, None), (7, 'new_partition_info', 11, False, 'PartitionInfo'),
            (8, 'operations', 11, True, 'InstallOperation')]),
        ('Manifest', [(3, 'block_size', 13, False, None), (12, 'minor_version', 13, False, None),
            (13, 'partitions', 11, True, 'PartitionUpdate')])):
        message = proto.message_type.add(name=name)
        for number, field, kind, repeated, target in fields:
            value = message.field.add(name=field, number=number, label=3 if repeated else 1, type=kind)
            if target:
                value.type_name = '.duo_gpu_ota.' + target
    pool = descriptor_pool.DescriptorPool()
    pool.Add(proto)
    descriptor = pool.FindMessageTypeByName('duo_gpu_ota.Manifest')
    return (message_factory.GetMessageClass(descriptor) if hasattr(message_factory, 'GetMessageClass')
            else message_factory.MessageFactory(pool).GetPrototype(descriptor))


def decode_operation(kind, blob, expected):
    require(0 < expected <= 16 << 20 and len(blob) <= 16 << 20, 'OTA operation exceeds size limit')
    if kind == 0:
        decoded = blob
    elif kind in (1, 8):
        decoder = bz2.BZ2Decompressor() if kind == 1 else lzma.LZMADecompressor(memlimit=128 << 20)
        decoded = decoder.decompress(blob, max_length=expected + 1)
        require(decoder.eof and not decoder.unused_data, 'Incomplete or concatenated OTA operation')
    elif kind == 6:
        require(not blob, 'ZERO operation contains data')
        decoded = bytes(expected)
    else:
        raise ValueError('Only full OTA REPLACE, REPLACE_BZ, REPLACE_XZ and ZERO operations are supported')
    require(len(decoded) == expected, 'OTA operation output size differs')
    return decoded


def extract_vendor(ota, output):
    """The vendor partition out of OTA (an open file), which has to be the pinned one."""
    pin = pins()
    _extract(ota, 'vendor', output, (pin['vendor_bytes'], pin['vendor_sha256']))


def extract_partition(ota, name, output):
    """Partition NAME out of the pinned Microsoft update OTA (a path), checked with the hashes in the update's own
    manifest, whose hash is pinned."""
    with Path(ota).open('rb') as stream:
        _extract(stream, name, output)


def _extract(ota, name, output, expected_image=None):
    """Use per-operation and full partition hashes, without trusting other OTA partitions."""
    pin = pins()
    with zipfile.ZipFile(ota) as archive:
        entry = archive.getinfo('payload.bin')
        require(entry.compress_type == 0, 'OTA payload must be stored without ZIP compression')
        ota.seek(entry.header_offset)
        header = ota.read(30)
        require(len(header) == 30 and header[:4] == b'PK\x03\x04', 'Invalid OTA ZIP local header')
        names, extra = struct.unpack_from('<HH', header, 26)
        payload = entry.header_offset + 30 + names + extra
        ota.seek(payload)
        header = ota.read(24)
        require(len(header) == 24 and header[:4] == b'CrAU', 'Invalid OTA payload header')
        version, length, signature = struct.unpack_from('>QQI', header, 4)
        require(version == 2 and 0 < length < 2 << 20 and signature < 65536, 'Unsupported OTA header')
        raw = ota.read(length)
        require(base64.b64encode(hashlib.sha256(header + raw).digest()).decode() == pin['metadata_sha256_base64'],
                'OTA metadata differs from the pinned Microsoft package')
        manifest = manifest_type()()
        manifest.ParseFromString(raw)
        block = manifest.block_size or 4096
        require(manifest.minor_version == 0 and block == 4096, 'Delta OTAs are not supported')
        matches = [p for p in manifest.partitions if p.partition_name == name]
        require(len(matches) == 1, f'OTA has no unique {name} partition')
        part, = matches
        size, digest = part.new_partition_info.size, part.new_partition_info.hash.hex()
        require(expected_image in (None, (size, digest)), f'Manifest of {name} differs')
        require(0 < size <= 8 << 30 and size % block == 0, f'Size of {name} is not one of a partition')
        data_at = payload + 24 + length + signature
        written = bytearray(size // block)
        with Path(output).open('xb') as stream:
            stream.truncate(size)
            for operation in part.operations:
                require(operation.data_offset <= entry.file_size and operation.data_length <= 16 << 20 and
                        data_at - payload + operation.data_offset + operation.data_length <= entry.file_size,
                        'OTA operation exceeds payload')
                expected = sum(e.num_blocks for e in operation.dst_extents) * block
                ota.seek(data_at + operation.data_offset)
                blob = ota.read(operation.data_length)
                require(len(blob) == operation.data_length, 'Short OTA operation')
                if blob:
                    require(len(operation.data_sha256_hash) == 32 and hashlib.sha256(blob).digest() == operation.data_sha256_hash,
                            'OTA operation hash differs')
                decoded = decode_operation(operation.type, blob, expected)
                cursor = 0
                for extent in operation.dst_extents:
                    begin, end = extent.start_block, extent.start_block + extent.num_blocks
                    require(0 <= begin < end <= len(written) and not any(written[begin:end]),
                            'OTA extent overlaps or exceeds the partition')
                    stream.seek(begin * block)
                    stream.write(decoded[cursor:cursor + (end - begin) * block])
                    cursor += (end - begin) * block
                    written[begin:end] = bytes([1]) * (end - begin)
        require(all(written) and sha(output) == digest, f'Full {name} hash differs')


def require_private(path):
    """Proprietary output lives behind this repository's ignore boundary; the kit is unpacked without a repository."""
    require(path.is_relative_to(ROOT) and (not (ROOT / '.git').exists() or subprocess.run(
        ['git', '-C', str(ROOT), 'check-ignore', '-q', str(path)], capture_output=True).returncode == 0),
        'GPU firmware output must be Git-ignored inside this checkout')


def extract_wifi_board(modem, output):
    """The Wi-Fi board data out of the modem partition's FAT image."""
    (name, identity), = pins()['modem_files'].items()
    tool = shutil.which('7zz') or shutil.which('7z')
    require(tool is not None, 'Install 7-Zip to read the modem image')
    # (without check: the image's file system is larger than the partition, which 7-Zip calls an error; the hash decides)
    data = subprocess.run([tool, 'e', '-so', str(modem), name], capture_output=True, timeout=60).stdout
    require(len(data) == identity['bytes'] and hashlib.sha256(data).hexdigest() == identity['sha256'],
            'The Wi-Fi board data differs: ' + name)
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_bytes(data)


def extract_firmware(vendor, output):
    pin, vendor, output = pins(), Path(vendor).resolve(), Path(output).resolve()
    require(vendor.stat().st_size == pin['vendor_bytes'] and sha(vendor) == pin['vendor_sha256'],
            'Require the pinned original Microsoft vendor image')
    require(not output.exists(), 'Refuse existing GPU firmware output')
    require_private(output / 'a640_gmu.bin')
    debugfs = shutil.which('debugfs') or '/opt/homebrew/opt/e2fsprogs/sbin/debugfs'
    require(Path(debugfs).is_file(), 'Install e2fsprogs to read the original ext4 vendor image')
    output.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix='gpu-firmware-', dir=output.parent) as temporary:
        temporary = Path(temporary)
        records = {}
        for name, identity in pin['files'].items():
            target = temporary / name
            command = 'dump /firmware/' + name + ' ' + json.dumps(str(target))
            subprocess.run([debugfs, '-R', command, str(vendor)], check=True, capture_output=True, timeout=60)
            require(target.is_file() and target.stat().st_size == identity['bytes'] and sha(target) == identity['sha256'],
                    'GPU firmware differs: ' + name)
            records[name] = identity
        receipt = dict(kind='duo1-local-gpu-firmware', source_url=pin['ota_url'], android_build=pin['android_build'],
                       vendor_sha256=pin['vendor_sha256'], vendor_hash_verified=True, firmware=records,
                       tool_sha256=sha(__file__), redistribution=False, device_operations=[])
        (temporary / 'firmware.json').write_text(json.dumps(receipt, indent=2) + '\n')
        temporary.rename(output)
    return receipt


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    inputs = parser.add_mutually_exclusive_group(required=True)
    inputs.add_argument('--vendor-image', type=Path)
    inputs.add_argument('--ota', help='Original Microsoft OTA ZIP path or HTTPS URL')
    parser.add_argument('--output', type=Path, default=ROOT / '.cache/duo1-gpu-firmware')
    args = parser.parse_args()
    require(shutil.disk_usage(ROOT).free > (10 << 30) + pins()['vendor_bytes'] + (512 << 20),
            'Preserve the 10 GiB local reserve')
    if args.vendor_image:
        result = extract_firmware(args.vendor_image, args.output)
    else:
        with tempfile.TemporaryDirectory(prefix='gpu-ota-', dir=ROOT / '.cache') as temporary:
            image = Path(temporary) / 'vendor.img'
            if args.ota.startswith('https://'):
                # Reuse the same source-pinned HTTP range reader used by the IPSW builder.
                kernel = ROOT / '.cache/UniXNU-epsilon-reference'
                expected = json.loads((ROOT / 'sources.json').read_text())['epsilon_reference']['kernel_commit']
                require(subprocess.check_output(['git', '-C', str(kernel), 'rev-parse', 'HEAD'], text=True).strip() == expected,
                        'Fetch the pinned reference source before a remote OTA extraction')
                sys.path.insert(0, str(kernel / 'scripts'))
                from unixnu.ipsw import RangeFile
                stream = RangeFile(args.ota)
            else:
                stream = Path(args.ota).open('rb')
            try:
                extract_vendor(stream, image)
            finally:
                stream.close()
            result = extract_firmware(image, args.output)
    print(json.dumps(result, indent=2))


if __name__ == '__main__':
    main()
