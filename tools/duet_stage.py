#!/usr/bin/env python3
"""Wrap HackiOS UEFI (OpenDuet, as the TWRP ZIP built it on the phone) in the Duo 1 display pre-stage.

The stock ABL powers the display controller down before it starts a boot image, so OpenDuet draws into a
framebuffer nobody scans out. The pre-stage is our WOA UEFI (tools/build_uefi.sh --duet): its vendor DisplayDxe
lights the panel with autorefresh, then DuetBds starts OpenDuet unchanged, with ABL's device tree. Here:

    boot.img = kernel: BootShim + the pre-stage FD, RAM disk: OpenDuet's image (from UEFI-NAME.img, ungzipped),
               DTB: the phone's own trees (UEFI-NAME.img's, which the ZIP took from the phone's boot image)

With --payload (tools/hakios_ram.py's XNUP: kernel, disks, boot arguments) the RAM disk also carries the full payload,
LZMA-packed behind OpenDuet: the loader, the kernel and --resident's disk in one XNUP. The pre-stage unpacks it to
OpenDuet's payload place and the loader finds a kernel; where unpacking fails OpenDuet keeps its small payload, the loader
alone, which answers adb. With the "usb" entry kept the loader waits for fastboot's "oem run"; --one-shot drops it, and
the loader then starts the kernel by itself.

No device access. Boot it with: python3 tools/boot.py --serial S --hakios OUT [--execute].
"""
import argparse
import gzip
import hashlib
import json
from pathlib import Path
import struct
import subprocess
import sys
import uuid

import bootimage
import ram_payload
from prepare_uefi import MU, ROOT

PAGE = 4096
BOOT_LINE_MOST = 1023 - 119    # XNU takes 1023 characters, and on the Duo the loader puts 119 of its own first (run.c, seen 2026-12-26)
BUILD = MU / 'Build/Duo1RamPkg-Duet/DEBUG_CLANGPDB'
DUET_BDS_GUID = '5d1f0c2e-8b7a-4c63-9e4d-2f6a1b3c7d90'   # firmware/Duo1RamPkg/DuetBds.inf
HLOS1 = (0x83722000, 0x85700000)                         # WOA map: RamPayloadSec may reserve ABL's tree/RAM disk here
FB_RESERVED = (0x80600000, 0x82A00000)                   # WOA "Display Reserved"


def header(image):
    if image[:8] != b'ANDROID!':
        raise ValueError('Not an Android boot image')
    fields = struct.unpack_from('<10I', image, 8)
    if fields[8] != 2 or fields[7] != PAGE or fields[4]:
        raise ValueError('Expected boot image v2, 4096-byte pages, no second stage')
    return fields


def duet_image(image):
    """OpenDuet with its payload behind it, as ABL would decompress it, padded to whole pages."""
    kernel_size = header(image)[0]
    kernel = image[PAGE:PAGE + kernel_size]
    raw = gzip.decompress(kernel) if kernel[:2] == b'\x1f\x8b' else kernel
    if len(raw) < 0x90 or raw[56:60] != b'ARMd' or raw[0x40:0x44] != b'ODCF':
        raise ValueError('The boot image holds no OpenDuet (arm64 header and ODCF block)')
    flags = struct.unpack_from('<I', raw, 0x80)[0]
    if flags & 1:
        raise ValueError('OpenDuet expects its payload in the RAM disk (an LK phone): not this route')
    image_size = struct.unpack_from('<Q', raw, 16)[0]
    padded = raw + bytes(-len(raw) % PAGE)
    if len(padded) > -(-image_size // PAGE) * PAGE:
        raise ValueError('OpenDuet image is larger than its header says')
    return padded


def xnup_entries(data, at=0):
    """(name, bytes) of the XNUP payload at AT (arch/arm64/boot/mkpayload.py's format)."""
    if data[at:at + 4] != b'XNUP':
        raise ValueError('No XNUP payload there')
    end, p = at + 8 + struct.unpack_from('<I', data, at + 4)[0], at + 8
    if end > len(data):
        raise ValueError('The XNUP payload is cut short')
    while p + 24 <= end:
        name, size, _ = struct.unpack_from('<16sII', data, p)
        name = name.rstrip(b'\0').decode()
        if not name:
            return
        if p + 24 + size > end:
            raise ValueError(f'XNUP entry {name} runs past the payload')
        yield name, data[p + 24:p + 24 + size]
        p += 24 + size + (-size % 16)
    raise ValueError('The XNUP payload has no end entry')


def xnup(entries):
    body = b''.join(struct.pack('<16sII', name.encode(), len(data), 0) + data + bytes(-len(data) % 16)
                    for name, data in entries) + bytes(24)
    return struct.pack('<II', 0x50554E58, len(body)) + body


def full_payload(duet, payload, resident=None, boot_args='', one_shot=False):
    """OpenDuet's own entries (loader.efi, usb-driver, usb), then the kernel payload's, then RESIDENT; whole pages."""
    own = dict(xnup_entries(duet, struct.unpack_from('<Q', duet, 0x48)[0]))
    if 'loader.efi' not in own:
        raise ValueError('OpenDuet\'s payload has no loader.efi')
    if one_shot:
        own.pop('usb', None)
    theirs = dict(xnup_entries(payload))
    if 'kernel' not in theirs or {'loader.efi', 'usb-driver', 'usb', 'resident'} & theirs.keys():
        raise ValueError('The kernel payload needs a kernel, and no entry of OpenDuet\'s or a resident disk')
    # A packed payload is always the first kernel since the phone restarted: TrustZone (SM8150) does not come back
    # from giving up a zap shader it never loaded (drivers/board/adreno.c). First, so these win (the first match does).
    # One-shot: iOS stays; the loader would restart the phone when the kernel comes back (hakios_ram.py: 3600 s).
    # And there is no computer to go back to when iOS is turned off: the phone goes off (loader_return.c).
    # boot_args can say otherwise, for a test that ends by itself.
    stays = one_shot and 'loader_return_after=' not in boot_args
    first = ('adreno_zap_unload=0 ' + ('loader_return_after=0 poweroff=1 ' if stays else '') + boot_args).strip().encode()
    # An argument given here replaces the payload's of the same name: the loader takes the first of two
    # (run.c, loader_return_after) and XNU the last (PE_parse_boot_argn), so two of a name mean two things.
    names = {word.split(b'=')[0] for word in first.split()}
    if one_shot:
        names.add(b'epoch')     # the time this image was built, wrong at every start: the PMIC's clock has it (init.c, clock_rtc)
    kept = [word for word in theirs.get('cmdline', b'\0').rstrip(b'\0').split() if word.split(b'=')[0] not in names]
    theirs['cmdline'] = b' '.join([first] + kept) + b'\0'
    if len(theirs['cmdline']) - 1 > BOOT_LINE_MOST:
        raise ValueError(f'The boot line is {len(theirs["cmdline"]) - 1} characters, {BOOT_LINE_MOST} at most: '
                         'the loader would not start the kernel')
    if resident is not None:
        theirs['resident'] = resident
    raw = xnup(list(own.items()) + list(theirs.items()))
    room = struct.unpack_from('<Q', duet, 0x58)[0]
    raw += bytes(-len(raw) % PAGE)
    if len(raw) > room:
        raise ValueError(f'The full payload ({len(raw)} bytes) does not fit OpenDuet\'s payload place ({room})')
    return raw


def dtb(image):
    kernel_size, _, ramdisk_size = header(image)[:3]
    size = struct.unpack_from('<I', image, 1648)[0]
    if struct.unpack_from('<I', image, 1632)[0]:
        raise ValueError('Recovery DTBO layout not supported')
    offset = PAGE + bootimage.align(kernel_size) + bootimage.align(ramdisk_size)
    blob = image[offset:offset + size]
    if not 40 <= size <= 8 << 20 or len(blob) != size or blob[:4] != b'\xd0\x0d\xfe\xed':
        raise ValueError('The boot image has no device trees')
    return blob


def layout(kernel_size, ramdisk_size):
    """Where the stock ABL puts the RAM disk and the tree; both must be in the WOA map's HLOS 1."""
    placed = bootimage.stock_load_layout(kernel_size, ramdisk_size)
    for start, end in ((placed['fdt'], placed['fdt'] + 0x200000), (placed['initrd'], placed['initrd_end'])):
        if not HLOS1[0] <= start < end <= HLOS1[1]:
            raise ValueError('ABL would place the tree or OpenDuet outside the pre-stage reservation')
    return placed


def shim_checked(shim):
    if not 64 <= len(shim) <= PAGE or shim[56:60] != b'ARM\x64' or struct.unpack_from('<QQ', shim, 8) != (0x9fc00000, 0x300000):
        raise ValueError('Unexpected Duo 1 BootShim header')
    return shim


def firmware(path=None):
    """BootShim and the pre-stage's FD: from the build, or from the one file PATH that has both (the kit's)."""
    if path is not None:
        whole = path.read_bytes()
        shim = shim_checked(whole[:max(len(whole) - 0x300000, 0)])
        if whole[len(shim) + 40:len(shim) + 44] != b'_FVH':
            raise ValueError(f'{path} has no pre-stage firmware')
        return whole
    fd = (BUILD / 'FV/SM8150_EFI.fd').read_bytes()
    if len(fd) != 0x300000:
        raise ValueError('Unexpected pre-stage firmware size')
    if uuid.UUID(DUET_BDS_GUID).bytes_le not in (BUILD / 'FV/FVMAIN.Fv').read_bytes():
        raise ValueError('The firmware has no DuetBds')
    sec = (BUILD / 'AARCH64/Duo1RamPkg/PrePi/PeiUniCore/OUTPUT/static_library_files.lst').read_text()
    if 'RamPayloadMemoryMap/OUTPUT/Duo1RamPayloadMemoryMap.lib' not in sec:
        raise ValueError('SEC does not reserve ABL tree and RAM disk')
    return shim_checked((MU / 'BootShim/BootShim.bin').read_bytes()) + fd


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--uefi-img', type=Path, required=True, help='UEFI-NAME.img the HackiOS ZIP made on the phone')
    parser.add_argument('--out', type=Path, default=ROOT / 'build/hackios-080/duet')
    parser.add_argument('--payload', type=Path, help="tools/hakios_ram.py's XNUP (epsilon-flash.payload): packed in")
    parser.add_argument('--resident', type=Path, help='its resident disk (flashboot.apfs), into the same payload')
    parser.add_argument('--boot-args', default='', help='boot arguments put before the payload\'s, each in place of the payload\'s of that name')
    parser.add_argument('--one-shot', action='store_true', help='no "usb" entry: the loader starts the kernel itself')
    parser.add_argument('--firmware', type=Path, help='BootShim and the pre-stage in one file, in place of the build\'s')
    args = parser.parse_args()
    if (args.resident or args.boot_args or args.one_shot) and not args.payload:
        parser.error('--resident, --boot-args and --one-shot belong to --payload')
    source = args.uefi_img.read_bytes()
    fields = header(source)
    kernel, ramdisk, trees = firmware(args.firmware), duet_image(source), dtb(source)
    full = None
    if args.payload:
        full = full_payload(ramdisk, args.payload.read_bytes(), args.resident.read_bytes() if args.resident else None,
                            args.boot_args, args.one_shot)
        if len(ramdisk) != -(-struct.unpack_from('<Q', ramdisk, 16)[0] // PAGE) * PAGE:
            raise ValueError('The packed payload must start at OpenDuet\'s image size, a page boundary (DuetHandoff.h)')
        ramdisk += ram_payload.pack_lzma(full)
    placed = layout(len(kernel), len(ramdisk))
    args.out.mkdir(parents=True, exist_ok=True)
    for name, data in (('kernel.bin', kernel), ('duet.ram', ramdisk), ('phone.dtb', trees)):
        (args.out / name).write_bytes(data)
    image = args.out / 'boot.img'
    os_version = fields[9] >> 11
    subprocess.run([sys.executable, str(MU / 'ImageResources/mkbootimg.py'),
                    '--kernel', str(args.out / 'kernel.bin'), '--ramdisk', str(args.out / 'duet.ram'),
                    '--dtb', str(args.out / 'phone.dtb'), '--header_version', '2', '--pagesize', str(PAGE),
                    '--base', '0', '--kernel_offset', str(fields[1]), '--ramdisk_offset', str(fields[3]),
                    '--tags_offset', str(fields[6]), '--dtb_offset', str(struct.unpack_from('<Q', source, 1652)[0]),
                    '--os_version', f'{os_version >> 14}.{(os_version >> 7) & 127}.{os_version & 127}',
                    '--cmdline', 'androidboot.hardware=surfaceduo iosduo.duet=1', '-o', str(image)], check=True)
    packed = image.read_bytes()
    if (packed[PAGE:PAGE + len(kernel)] != kernel or duet_image_raw(packed) != ramdisk or dtb(packed) != trees):
        raise SystemExit('Packed image round-trip mismatch')
    digest = hashlib.sha256(packed).hexdigest()
    (args.out / 'SHA256SUMS').write_text(f'{digest}  boot.img\n')
    manifest = {'kind': 'duo1-duet-prestage', 'image': 'boot.img', 'bytes': len(packed), 'sha256': digest,
                'source_uefi_img_sha256': hashlib.sha256(source).hexdigest(),
                'duet_sha256': hashlib.sha256(ramdisk).hexdigest(), 'stock_transport_layout': placed,
                'contains_xnu': full is not None, 'contains_ios': False, 'writes_storage': False,
                'full_payload': None if full is None else {
                    'bytes': len(full), 'sha256': hashlib.sha256(full).hexdigest(),
                    'entries': [name for name, _ in xnup_entries(full)], 'one_shot': args.one_shot,
                    'cmdline': dict(xnup_entries(full))['cmdline'].rstrip(b'\0').decode()},
                'framebuffer': 'WOA Display Reserved 0x80600000; OpenDuet config patched in RAM from GOP',
                'physical_boot_qualified': False}
    (args.out / 'manifest.json').write_text(json.dumps(manifest, indent=2) + '\n')
    print('Pre-stage boot image:', image)
    print('SHA256:', digest)


def duet_image_raw(packed):
    kernel_size, _, ramdisk_size = header(packed)[:3]
    offset = PAGE + bootimage.align(kernel_size)
    return packed[offset:offset + ramdisk_size]


if __name__ == '__main__':
    try:
        main()
    except (ValueError, OSError, subprocess.CalledProcessError) as error:
        raise SystemExit(str(error))
