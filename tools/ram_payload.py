#!/usr/bin/env python3
"""Package read-only RAM payloads; Restore transport may use a bounded LZMA envelope."""
import argparse
import hashlib
import json
import lzma
from pathlib import Path
import struct
import zlib

ROOT = Path(__file__).resolve().parents[1]
HEADER = struct.Struct('<8sII5Q2I')
ROOT_HEADER = struct.Struct('<8sII7Q4I')
TRUST_HEADER = struct.Struct('<8sII9Q4I')
PAGE = 4096
MAX_SIZE = 64 * 1024 * 1024
MAX_INSTALLATION_SIZE = 96 * 1024 * 1024
MAX_ROOT_SIZE = 320 * 1024 * 1024
COMPRESSED_HEADER = struct.Struct('<8sQQII')
LZMA_DICTIONARY = 16 * 1024 * 1024
MAX_ADT_SIZE = 8 * 1024 * 1024
MAX_SERVICES_ADT_SIZE = 64 * 1024 * 1024


def aligned(size):
    return (size + PAGE - 1) & -PAGE


def pack_compressed(raw, *, restore_services=False, kernel_only=False, installation_seed=False, fast=False):
    """Wrap an audited V3 Restore archive; the contained archive is unchanged."""
    if installation_seed:
        if restore_services or kernel_only:
            raise ValueError('Installation seed is a separate payload profile')
        inspect_installation_seed(raw)
    elif kernel_only:
        if restore_services:
            raise ValueError('Kernel-only compression is separate from Restore services')
        inspect(raw)
    else:
        inspect_ramroot_trust(raw, restore_services=restore_services)
    return pack_lzma(raw, fast=fast)


def pack_lzma(raw, *, fast=False):
    """The DUOLZMA1 envelope the firmware's rp_lzma_info/rp_lzma_decode take, around RAW (whole pages)."""
    if len(raw) % PAGE:
        raise ValueError('The packed data must be whole pages')
    options = {'id': lzma.FILTER_LZMA1, 'dict_size': LZMA_DICTIONARY, 'lc': 3, 'lp': 0, 'pb': 2}
    if fast:
        # Encoder search effort changes; the firmware's stream/CRC contract does not.
        options.update(mode=lzma.MODE_FAST, mf=lzma.MF_HC3, nice_len=32)
    stream = lzma.compress(raw, format=lzma.FORMAT_ALONE, filters=[options])
    total = aligned(PAGE + len(stream))
    if total > MAX_ROOT_SIZE:
        raise ValueError('Compressed RAM payload exceeds the native payload limit')
    header = COMPRESSED_HEADER.pack(b'DUOLZMA1', len(raw), len(stream), zlib.crc32(raw), zlib.crc32(stream))
    return header + bytes(PAGE - len(header)) + stream + bytes(total - PAGE - len(stream))


def unpack_compressed(data, *, restore_services=False, kernel_only=False, installation_seed=False):
    """Return the verified original V3 archive and independently derived metadata."""
    if not PAGE * 2 <= len(data) <= MAX_ROOT_SIZE or len(data) % PAGE:
        raise ValueError('Invalid compressed RAM payload length')
    magic, raw_size, compressed_size, raw_crc, compressed_crc = COMPRESSED_HEADER.unpack_from(data)
    if (magic != b'DUOLZMA1' or not PAGE <= raw_size <= MAX_ROOT_SIZE or raw_size % PAGE or
            not 13 < compressed_size <= len(data) - PAGE or len(data) != aligned(PAGE + compressed_size)):
        raise ValueError('Invalid compressed RAM payload bounds')
    if any(data[COMPRESSED_HEADER.size:PAGE]) or any(data[PAGE + compressed_size:]):
        raise ValueError('Compressed RAM payload padding must be zero')
    stream = data[PAGE:PAGE + compressed_size]
    if (stream[0] != 0x5d or struct.unpack_from('<I', stream, 1)[0] != LZMA_DICTIONARY or
            struct.unpack_from('<Q', stream, 5)[0] != 0xffffffffffffffff):
        raise ValueError('Unexpected LZMA properties or size marker')
    if zlib.crc32(stream) != compressed_crc:
        raise ValueError('Compressed RAM payload CRC mismatch')
    decoder = lzma.LZMADecompressor(format=lzma.FORMAT_ALONE, memlimit=64 * 1024 * 1024)
    try:
        raw = decoder.decompress(stream, max_length=raw_size + 1)
    except lzma.LZMAError as error:
        raise ValueError('Invalid compressed RAM payload stream') from error
    if len(raw) != raw_size or not decoder.eof or decoder.unused_data:
        raise ValueError('LZMA stream must end exactly at the declared decoded size')
    if zlib.crc32(raw) != raw_crc:
        raise ValueError('Decoded RAM payload CRC mismatch')
    if installation_seed:
        if restore_services or kernel_only:
            raise ValueError('Installation seed is a separate payload profile')
        inspect_installation_seed(raw)
    elif kernel_only:
        if restore_services:
            raise ValueError('Kernel-only compression is separate from Restore services')
        inspect(raw)
    else:
        inspect_ramroot_trust(raw, restore_services=restore_services)
    return raw, dict(kind='DUOLZMA1', format=1, algorithm='lzma-alone', dictionary_bytes=LZMA_DICTIONARY,
                     raw_bytes=raw_size, compressed_bytes=compressed_size,
                     raw_crc32=raw_crc, compressed_crc32=compressed_crc,
                     raw_sha256=hashlib.sha256(raw).hexdigest(), compressed_sha256=hashlib.sha256(stream).hexdigest())


def compressed_transport_requires_relocation(layout):
    return layout['fdt'] < 0x83722000 or layout['initrd_end'] > 0x85700000


def verify_compressed_transport_layout(kernel_size, payload_size, allow_relocation=False):
    from bootimage import stock_load_layout
    layout = stock_load_layout(kernel_size, payload_size)
    if compressed_transport_requires_relocation(layout) and not allow_relocation:
        raise ValueError('Compressed Restore transport must fit entirely in native HLOS1')
    return layout


def pack(kernel, adt):
    if not 32 <= len(kernel) <= 48 * 1024 * 1024 or kernel[:8] != bytes.fromhex('cffaedfe0c000001'):
        raise ValueError('Expected the built ARM64 Mach-O kernel (maximum 48 MiB)')
    if not 8 <= len(adt) <= 8 * 1024 * 1024:
        raise ValueError('ADT size outside the kernel-only payload limit')
    tree_offset = aligned(PAGE + len(kernel))
    total = aligned(tree_offset + len(adt))
    if total > MAX_SIZE:
        raise ValueError('Payload exceeds 64 MiB')
    header = HEADER.pack(b'DUORAM01', 1, HEADER.size, total, PAGE, len(kernel),
                         tree_offset, len(adt), zlib.crc32(kernel), zlib.crc32(adt))
    return (header + bytes(PAGE - len(header)) + kernel + bytes(tree_offset - PAGE - len(kernel)) +
            adt + bytes(total - tree_offset - len(adt)))


def inspect(data):
    if len(data) < PAGE or len(data) > MAX_SIZE:
        raise ValueError('Invalid RAM payload length')
    magic, version, header, total, ko, ks, ao, ads, kc, ac = HEADER.unpack_from(data)
    if (magic != b'DUORAM01' or version != 1 or header != HEADER.size or total != len(data) or
            ko != PAGE or not 32 <= ks <= 48 * 1024 * 1024 or not 8 <= ads <= 8 * 1024 * 1024 or
            ao != aligned(ko + ks) or total != aligned(ao + ads)):
        raise ValueError('Invalid RAM payload layout')
    if any(data[header:ko]) or any(data[ko + ks:ao]) or any(data[ao + ads:total]):
        raise ValueError('RAM payload padding must be zero')
    if zlib.crc32(data[ko:ko + ks]) != kc or zlib.crc32(data[ao:ao + ads]) != ac:
        raise ValueError('RAM payload CRC mismatch')
    return {'kernel': {'offset': ko, 'bytes': ks, 'crc32': kc},
            'adt': {'offset': ao, 'bytes': ads, 'crc32': ac}}


def pack_ramroot(kernel, adt, root, trust_cache=None, *, restore_services=False):
    if not 32 <= len(kernel) <= 128 * 1024 * 1024 or kernel[:8] != bytes.fromhex('cffaedfe0c000001'):
        raise ValueError('Expected the APFS-prelinked ARM64 kernel within the loader 128 MiB limit')
    adt_limit = MAX_SERVICES_ADT_SIZE if restore_services and trust_cache is not None else MAX_ADT_SIZE
    if not 8 <= len(adt) <= adt_limit:
        raise ValueError('ADT size outside the RAM-root payload limit')
    if (not PAGE <= len(root) <= 256 * 1024 * 1024 or len(root) % PAGE or root[32:36] != b'NXSB'):
        raise ValueError('Expected a page-aligned raw APFS ramdisk within the loader 256 MiB limit')
    tree_offset = aligned(PAGE + len(kernel))
    root_offset = aligned(tree_offset + len(adt))
    trust_offset = aligned(root_offset + len(root))
    total = trust_offset
    if trust_cache is not None:
        import trust_cache as trust
        trust.inspect(trust_cache)
        total = aligned(trust_offset + len(trust_cache))
    if total > MAX_ROOT_SIZE:
        raise ValueError('RAM-root payload exceeds 320 MiB')
    data = bytearray(total)
    if trust_cache is None:
        ROOT_HEADER.pack_into(data, 0, b'DUORAM02', 2, ROOT_HEADER.size, total,
                              PAGE, len(kernel), tree_offset, len(adt), root_offset, len(root),
                              zlib.crc32(kernel), zlib.crc32(adt), zlib.crc32(root), 0)
    else:
        TRUST_HEADER.pack_into(data, 0, b'DUORAM03', 3, TRUST_HEADER.size, total,
                               PAGE, len(kernel), tree_offset, len(adt), root_offset, len(root),
                               trust_offset, len(trust_cache), zlib.crc32(kernel), zlib.crc32(adt),
                               zlib.crc32(root), zlib.crc32(trust_cache))
        data[trust_offset:trust_offset + len(trust_cache)] = trust_cache
    data[PAGE:PAGE + len(kernel)] = kernel
    data[tree_offset:tree_offset + len(adt)] = adt
    data[root_offset:root_offset + len(root)] = root
    return bytes(data)


def inspect_ramroot(data, *, restore_services=False):
    if data[:8] == b'DUORAM03':
        return inspect_ramroot_trust(data, restore_services=restore_services)
    if not PAGE <= len(data) <= MAX_ROOT_SIZE:
        raise ValueError('Invalid RAM-root payload length')
    magic, version, header, total, ko, ks, ao, ads, ro, rs, kc, ac, rc, reserved = ROOT_HEADER.unpack_from(data)
    if (magic != b'DUORAM02' or version != 2 or header != ROOT_HEADER.size or reserved or total != len(data) or
            ko != PAGE or not 32 <= ks <= 128 * 1024 * 1024 or not 8 <= ads <= 8 * 1024 * 1024 or
            not PAGE <= rs <= 256 * 1024 * 1024 or rs % PAGE or ao != aligned(ko + ks) or
            ro != aligned(ao + ads) or total != aligned(ro + rs)):
        raise ValueError('Invalid RAM-root payload layout')
    if any(data[header:ko]) or any(data[ko + ks:ao]) or any(data[ao + ads:ro]) or any(data[ro + rs:total]):
        raise ValueError('RAM-root payload padding must be zero')
    contents = {'kernel': {'offset': ko, 'bytes': ks, 'crc32': kc},
                'adt': {'offset': ao, 'bytes': ads, 'crc32': ac},
                'root': {'offset': ro, 'bytes': rs, 'crc32': rc}}
    view = memoryview(data)
    for item in contents.values():
        if zlib.crc32(view[item['offset']:item['offset'] + item['bytes']]) != item['crc32']:
            raise ValueError('RAM-root payload CRC mismatch')
    if data[ro + 32:ro + 36] != b'NXSB':
        raise ValueError('RAM-root file is not raw APFS')
    return contents


def inspect_ramroot_trust(data, *, restore_services=False):
    if not PAGE <= len(data) <= MAX_ROOT_SIZE:
        raise ValueError('Invalid trusted RAM-root payload length')
    magic, version, header, total, ko, ks, ao, ads, ro, rs, to, ts, kc, ac, rc, tc = TRUST_HEADER.unpack_from(data)
    adt_limit = MAX_SERVICES_ADT_SIZE if restore_services else MAX_ADT_SIZE
    if (magic != b'DUORAM03' or version != 3 or header != TRUST_HEADER.size or total != len(data) or
            ko != PAGE or not 32 <= ks <= 128 * 1024 * 1024 or not 8 <= ads <= adt_limit or
            not PAGE <= rs <= 256 * 1024 * 1024 or rs % PAGE or ao != aligned(ko + ks) or
            ro != aligned(ao + ads) or to != aligned(ro + rs) or not 32 <= ts <= 16 * 1024 * 1024 or
            total != aligned(to + ts)):
        raise ValueError('Invalid trusted RAM-root payload layout')
    if (any(data[header:ko]) or any(data[ko + ks:ao]) or any(data[ao + ads:ro]) or
            any(data[ro + rs:to]) or any(data[to + ts:total])):
        raise ValueError('Trusted RAM-root padding must be zero')
    contents = {'kernel': {'offset': ko, 'bytes': ks, 'crc32': kc},
                'adt': {'offset': ao, 'bytes': ads, 'crc32': ac},
                'root': {'offset': ro, 'bytes': rs, 'crc32': rc},
                'trust_cache': {'offset': to, 'bytes': ts, 'crc32': tc}}
    view = memoryview(data)
    for item in contents.values():
        if zlib.crc32(view[item['offset']:item['offset'] + item['bytes']]) != item['crc32']:
            raise ValueError('Trusted RAM-root CRC mismatch')
    if data[ro + 32:ro + 36] != b'NXSB':
        raise ValueError('RAM-root file is not raw APFS')
    import trust_cache
    trust_cache.inspect(data[to:to + ts])
    return contents


def inspect_packed_seed(data):
    if not 32 <= len(data) <= 256 << 20:
        raise ValueError('Encoded Data seed exceeds the existing packed loader limit')
    magic, version, page, logical, count = struct.unpack_from('<8sIIQQ', data)
    if (magic != b'DBRDISK1' or version != 1 or page != PAGE or not 0 < logical <= 1 << 40 or
            logical % PAGE or count > 65536 or count > (len(data) - 32) // 16):
        raise ValueError('Invalid packed Data seed header')
    cursor, end = 32 + count * 16, 0
    for index in range(count):
        offset, length = struct.unpack_from('<QQ', data, 32 + index * 16)
        if (not length or (offset | length) % PAGE or offset < end or
                offset > logical or length > logical - offset or length > len(data) - cursor):
            raise ValueError('Packed Data seed extent overlaps or exceeds its source/destination')
        end = offset + length
        cursor += length
    if cursor != len(data):
        raise ValueError('Packed Data seed has trailing bytes')
    return dict(encoded_bytes=len(data), logical_bytes=logical, extents=count)


def pack_installation_seed(kernel, adt, seed, trust_cache):
    inspect_packed_seed(seed)
    if not 32 <= len(kernel) <= 48 << 20 or kernel[:8] != bytes.fromhex('cffaedfe0c000001'):
        raise ValueError('Installation seed requires the bounded ordinary ARM64 kernel')
    if not 8 <= len(adt) <= MAX_ADT_SIZE:
        raise ValueError('Installation seed ADT exceeds its existing bound')
    import trust_cache as trust
    if not 32 <= len(trust_cache) <= 16 << 20:
        raise ValueError('Installation trust cache exceeds its existing loader bound')
    trust.inspect(trust_cache)
    ao = aligned(PAGE + len(kernel)); ro = aligned(ao + len(adt)); to = aligned(ro + len(seed))
    total = aligned(to + len(trust_cache))
    if total > MAX_INSTALLATION_SIZE:
        raise ValueError('Installation seed payload exceeds the 96 MiB installation handoff limit')
    data = bytearray(total)
    TRUST_HEADER.pack_into(data, 0, b'DUORAM04', 4, TRUST_HEADER.size, total,
        PAGE, len(kernel), ao, len(adt), ro, len(seed), to, len(trust_cache),
        zlib.crc32(kernel), zlib.crc32(adt), zlib.crc32(seed), zlib.crc32(trust_cache))
    for offset, blob in ((PAGE, kernel), (ao, adt), (ro, seed), (to, trust_cache)):
        data[offset:offset + len(blob)] = blob
    return bytes(data)


def inspect_installation_seed(data):
    if not PAGE <= len(data) <= MAX_INSTALLATION_SIZE:
        raise ValueError('Invalid installation seed payload length')
    magic, version, header, total, ko, ks, ao, ads, ro, rs, to, ts, kc, ac, rc, tc = TRUST_HEADER.unpack_from(data)
    if (magic != b'DUORAM04' or version != 4 or header != TRUST_HEADER.size or total != len(data) or
            ko != PAGE or not 32 <= ks <= 48 << 20 or not 8 <= ads <= MAX_ADT_SIZE or rs < 32 or
            ao != aligned(ko + ks) or ro != aligned(ao + ads) or to != aligned(ro + rs) or
            not 32 <= ts <= 16 << 20 or total != aligned(to + ts)):
        raise ValueError('Invalid installation seed payload layout')
    if (any(data[header:ko]) or any(data[ko + ks:ao]) or any(data[ao + ads:ro]) or
            any(data[ro + rs:to]) or any(data[to + ts:total])):
        raise ValueError('Installation seed padding must be zero')
    contents = {name: dict(offset=o, bytes=n, crc32=c) for name, o, n, c in
        [('kernel', ko, ks, kc), ('adt', ao, ads, ac), ('data_seed', ro, rs, rc), ('trust_cache', to, ts, tc)]}
    for entry in contents.values():
        if zlib.crc32(memoryview(data)[entry['offset']:entry['offset'] + entry['bytes']]) != entry['crc32']:
            raise ValueError('Installation seed payload CRC mismatch')
    contents['data_seed'].update(inspect_packed_seed(memoryview(data)[ro:ro + rs]))
    import trust_cache
    trust_cache.inspect(data[to:to + ts])
    return contents


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--ramroot', action='store_true', help='Create the separate DUORAM02 RAM-root archive')
    parser.add_argument('--kernel', type=Path)
    parser.add_argument('--adt', type=Path)
    parser.add_argument('--output', type=Path)
    parser.add_argument('--root-apfs', type=Path)
    parser.add_argument('--trust-cache', action='store_true', help='Include the pinned original Apple static trust cache')
    args = parser.parse_args()
    if args.root_apfs and not args.ramroot:
        parser.error('--root-apfs requires the explicit --ramroot profile')
    if args.trust_cache and not args.ramroot:
        parser.error('--trust-cache requires the explicit --ramroot profile')
    directory = ROOT / ('build/xnu-apfs' if args.ramroot else 'build/xnu')
    args.kernel = args.kernel or directory / ('kernel.apfs.macho' if args.ramroot else 'kernel.macho')
    args.adt = args.adt or args.kernel.with_suffix(args.kernel.suffix + ('.trust.adt' if args.trust_cache else '.adt'))
    args.output = args.output or directory / ('duo1-ramroot-trust.ram' if args.trust_cache else 'duo1-ramroot.ram' if args.ramroot else 'duo1-kernel.ram')
    kernel, tree = args.kernel.read_bytes(), args.adt.read_bytes()
    root = (args.root_apfs or ROOT / 'build/ios27-inputs/restore.apfs').read_bytes() if args.ramroot else None
    cache = None
    if args.trust_cache:
        import trust_cache
        cache, _ = trust_cache.prepare_static()
    data = pack(kernel, tree) if root is None else pack_ramroot(kernel, tree, root, cache)
    contents = inspect(data) if root is None else inspect_ramroot(data)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_bytes(data)
    report = {'kind': 'duo1-kernel-only-ram-payload' if root is None else 'duo1-ramroot-payload', 'bytes': len(data),
              'sha256': hashlib.sha256(data).hexdigest(), 'contents': contents,
              'kernel_sha256': hashlib.sha256(kernel).hexdigest(),
              'adt_sha256': hashlib.sha256(tree).hexdigest(),
              'physical_boot_qualified': False}
    if root is not None:
        report['root_sha256'] = hashlib.sha256(root).hexdigest()
        report['ios_userspace_identity_verified'] = False
    else:
        report['contains_ios_userspace'] = False
    args.output.with_suffix(args.output.suffix + '.json').write_text(json.dumps(report, indent=2) + '\n')
    print(json.dumps(report, indent=2))


if __name__ == '__main__':
    main()
