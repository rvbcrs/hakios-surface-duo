"""The pre-stage's firmware (SM8150_EFI.fd) without the files that are not ours, and whole again.

The FD is one firmware volume with three files: SEC, uefiplat.cfg, and an LZMA section that holds the volume with
everything else (FVMAIN). Qualcomm's and Microsoft's drivers and data files and Apple's logo are cut out of both
(tools/kit_fill.py). To do that inside the packed volume it is unpacked, changed and packed again. Its packed bytes then
depend on the liblzma that packed them: what the kit checks is the unpacked volume.
"""
import lzma
from pathlib import Path
import re
import struct
import uuid

import kit_fill
import openduet
from prepare_uefi import MU
import ulog_ram

LZMA_GUID = uuid.UUID('EE4E5898-3914-4259-9D6E-DC7BD79403CF')
FD_BYTES = 0x300000
FDF = MU / 'Platforms/Duo1RamPkg/Duo1Ram.fdf'               # made by tools/prepare_uefi.py --duet
ROOTS = ('Binaries', 'Platforms', 'Silicon/QC/Sm8150')      # where that file's paths begin
OUTSIDE = ('file:uefiplat.cfg',)                            # SEC reads it before anything is unpacked
TIMES = {'file:battery_plugged_in_low.bmp': 2}              # battery_plugged_in.bmp is the same picture


def _packed(fd):
    """(offset of the file, offset of its LZMA section, offset of the section's end) in FD."""
    if len(fd) != FD_BYTES or fd[40:44] != b'_FVH':
        raise ValueError('Not the pre-stage\'s firmware')
    offset, length = (struct.unpack_from('<H', fd, 48)[0] + 7) & ~7, struct.unpack_from('<Q', fd, 32)[0]
    while offset + 24 <= length and fd[offset:offset + 24] != b'\xff' * 24:
        size = int.from_bytes(fd[offset + 20:offset + 23], 'little')
        if size < 24:
            break
        section = offset + 24
        if fd[section + 3] == 2 and fd[section + 4:section + 20] == LZMA_GUID.bytes_le:
            end = section + int.from_bytes(fd[section:section + 3], 'little')
            if struct.unpack_from('<H', fd, section + 20)[0] != 24 or end != offset + size:
                raise ValueError('Unexpected LZMA section in the firmware')
            return offset, section, end
        offset = (offset + size + 7) & ~7
    raise ValueError('The firmware has no LZMA section')


def inner_at(fd):
    """Where the file with the packed volume begins: all before it stays as it is when the volume changes."""
    return _packed(fd)[0]


def _unpack(fd):
    _, section, end = _packed(fd)
    body = fd[section + 24:end]
    size = struct.unpack_from('<Q', body, 5)[0]
    # The build's stream ends with its size, ours has an end mark besides; liblzma takes that only without the size.
    for said in (body[5:13], b'\xff' * 8):
        try:
            raw = lzma.LZMADecompressor(format=lzma.FORMAT_ALONE).decompress(body[:5] + said + body[13:])
        except lzma.LZMAError:
            continue
        if len(raw) == size:
            return raw
    raise ValueError('The firmware\'s LZMA section does not unpack')


def inner(fd):
    """FVMAIN.Fv: what the LZMA section holds behind the 8 bytes of its own section headers."""
    raw = _unpack(fd)
    if raw[8 + 40:8 + 44] != b'_FVH' or struct.unpack_from('<Q', raw, 8 + 32)[0] != len(raw) - 8:
        raise ValueError('The LZMA section does not hold one firmware volume')
    return raw[8:]


def repack(fd, volume):
    """FD with VOLUME, of the same length, in place of the one it has."""
    offset, section, _ = _packed(fd)
    raw = _unpack(fd)
    if len(volume) != len(raw) - 8:
        raise ValueError('The volume has another length')
    raw = raw[:8] + volume
    body = lzma.compress(raw, format=lzma.FORMAT_ALONE, filters=[
        {'id': lzma.FILTER_LZMA1, 'dict_size': 1 << 24, 'lc': 3, 'lp': 0, 'pb': 2, 'preset': 9 | lzma.PRESET_EXTREME}])
    body = body[:5] + struct.pack('<Q', len(raw)) + body[13:]    # liblzma says "unknown" there, UEFI's decoder reads it
    size = 24 + len(body)
    if section + size > len(fd):
        raise ValueError(f'The packed volume ({len(body)} bytes) does not fit the firmware')
    file = bytearray(fd[offset:section])
    file[20:23] = (24 + size).to_bytes(3, 'little')
    file[16] = 0                                                 # the header's checksum, without the file's own and the state
    file[16] = -(sum(file) - file[17] - file[23]) & 0xff
    new = fd[:offset] + bytes(file) + size.to_bytes(3, 'little') + fd[section + 3:section + 24] + body
    return new + b'\xff' * (len(fd) - len(new))


def closed_files():
    """{name: path under MU} of the files in the pre-stage that are Qualcomm's and Microsoft's, from its FDF."""
    text = '\n'.join(line for line in FDF.read_text().split('\n') if not line.lstrip().startswith('#'))
    files, seen = {}, {}

    def add(name, path):
        data = (MU / path).read_bytes()
        if data not in seen:                                     # (TIMES has the one that is there twice)
            files[name] = seen[data] = path

    for inf in dict.fromkeys(re.findall(r'^\s*INF\s+(?:\w+\s*=\s*\S+\s+)?(\S+)', text, re.M)):
        root = next((root for root in ROOTS if (MU / root / inf).exists()), None)
        binary = root and re.search(r'^\s*PE32\s*\|\s*([^\s|]+)', (MU / root / inf).read_text(errors='replace'), re.M)
        if not binary:
            continue                                             # compiled from source
        if binary[1] == 'ULogRam.efi':                           # ours only in that file code is taken out of it
            add('driver:ULogRam.efi', Path(ulog_ram.SOURCE_RELATIVE) / 'ULogDxe.efi')
        else:
            add('driver:' + Path(binary[1]).name, (Path(root) / inf).parent / binary[1])
    for raw in re.findall(r'SECTION RAW\s*=\s*(\S+)', text):
        add('file:' + Path(raw).name, Path(next(root for root in ROOTS if (MU / root / raw).exists())) / raw)
    return files


def closed_parts(logo=openduet.LOGO):
    """{name: bytes} of everything in the pre-stage that is not ours to give."""
    parts = {name: (MU / path).read_bytes() for name, path in closed_files().items()}
    parts['driver:ULogRam.efi'] = ulog_ram.ram_only(parts['driver:ULogRam.efi'])
    parts['logo'] = openduet.logo_values(logo)[2]
    return parts


def cut(fd, parts):
    """FD without PARTS, and the holes: {'volume': [...], 'outside': [...]}."""
    volume, inside = kit_fill.punch(inner(fd), {name: part for name, part in parts.items() if name not in OUTSIDE}, TIMES)
    fd, outside = kit_fill.punch(repack(fd, volume), {name: parts[name] for name in OUTSIDE})
    return fd, {'volume': inside, 'outside': outside}


def whole(fd, holes, parts):
    """The firmware cut() made its FD from, filled in from PARTS."""
    fd = kit_fill.fill(fd, holes['outside'], parts)
    return repack(fd, kit_fill.fill(inner(fd), holes['volume'], parts))
