"""The one partition the port may write, userdata, read from the phone's own partition table.

The kernel and the loader each hold its bounds and refuse a write outside them. The kit's kernel has an empty record in
that place and its payload has none for the loader: with those nothing is ever written. `duo install` fills in both.
"""
from dataclasses import asdict, dataclass
import struct
import uuid
import zlib

import duet_stage

BLOCK = 4096
TABLE_BYTES = 6 * BLOCK             # protective MBR, header, and four blocks of entries
WRITE_FIRST = 2042368               # past the system image fastboot puts at the start of userdata (in blocks, of userdata)
LEAST_BLOCKS = 7077888              # where the kernel's data volume ends: 12 GiB + 15 GiB
# The empty record: board.h's three numbers, of which blocks 0 means that nothing is written. The other two are only a mark
# that is found again ("KIT_FIRS", "KIT_WRIT").
BLANK = struct.pack('<QQQ', 0x4B49545F46495253, 0, 0x4B49545F57524954)


@dataclass(frozen=True)
class Storage:
    first_lba: int
    last_lba: int
    write_first: int
    type_guid: str
    unique_guid: str


@dataclass(frozen=True)
class Partition:
    name: str
    type_guid: str
    unique_guid: str
    first_lba: int
    last_lba: int
    entry_at: int                   # of its 128 bytes, from the disk's start


def partitions(table):
    """{name: Partition} from TABLE, the first 6 blocks of the disk."""
    header = bytearray(table[BLOCK:BLOCK + 92])
    if len(table) != TABLE_BYTES or header[:8] != b'EFI PART' or struct.unpack_from('<I', header, 12)[0] != 92:
        raise ValueError('No partition table there')
    crc = struct.unpack_from('<I', header, 16)[0]
    header[16:20] = bytes(4)
    my_lba, _, first_usable, last_usable = struct.unpack_from('<QQQQ', header, 24)
    entries_lba, count, size, entries_crc = struct.unpack_from('<QIII', header, 72)
    entries = table[2 * BLOCK:2 * BLOCK + count * size]
    if (zlib.crc32(header) != crc or my_lba != 1 or entries_lba != 2 or size != 128 or len(entries) != count * size or
            zlib.crc32(entries) != entries_crc):
        raise ValueError('The partition table does not match its own checksums')
    found = {}
    for i in range(count):
        kind, unique, first, last, _, name = struct.unpack_from('<16s16sQQQ72s', entries, i * size)
        if kind == bytes(16):
            continue
        name = name.decode('utf-16-le').split('\0')[0]
        if name in found or not first_usable <= first <= last <= last_usable:
            raise ValueError(f'The partition table has {name} twice, or outside the disk')
        found[name] = Partition(name, str(uuid.UUID(bytes_le=kind)), str(uuid.UUID(bytes_le=unique)), first, last,
                                2 * BLOCK + i * size)
    return found


def userdata_storage(table):
    part = partitions(table).get('userdata')
    if part is None:
        raise ValueError('The phone has no partition called userdata')
    if part.last_lba - part.first_lba + 1 < LEAST_BLOCKS:
        raise ValueError('userdata is too small: iOS and its data use 27 GiB')
    return Storage(part.first_lba, part.last_lba, WRITE_FIRST, part.type_guid, part.unique_guid)


def _record(s):
    return struct.pack('<QQQ', s.first_lba, s.last_lba - s.first_lba + 1, s.write_first)


def _swap(kernel, old, new, what):
    if kernel.count(old) != 1:
        raise ValueError(f'The kernel has {what} {kernel.count(old)} times, not once')
    return kernel.replace(old, new)


def blank_kernel(kernel, s):
    """KERNEL as built for the phone with storage S, without that phone's numbers."""
    return _swap(kernel, _record(s), BLANK, 'the storage record')


def fill_kernel(kernel, s):
    return _swap(kernel, BLANK, _record(s), 'an empty storage record')


def loader_lines(own):
    """The loader's record of the partition it serves writes into, in every field of its entry in the table (the OpenCore
    kit's tools/boarddata.py: a GUID as the table has it, the first three parts little-endian)."""
    return [f'loader.own.type {uuid.UUID(own["type_guid"]).bytes_le.hex()}',
            f'loader.own.unique {uuid.UUID(own["unique_guid"]).bytes_le.hex()}',
            *(f'loader.own.{key} {own[key]}' for key in ('first_lba', 'last_lba', 'write_first'))]


def fill_payload(payload, s):
    """PAYLOAD (tools/hakios_ram.py --storage-later) for the phone with storage S."""
    entries = dict(duet_stage.xnup_entries(payload))
    if b'loader.own.' in entries['board']:
        raise ValueError('The payload was made for a phone already')
    entries['kernel'] = fill_kernel(entries['kernel'], s)
    entries['board'] += ('\n'.join(loader_lines(asdict(s))) + '\n').encode()
    return duet_stage.xnup(list(entries.items()))


def record_at(boot):
    """Where the boot partition's verified-boot record begins, from the footer in its last 64 bytes."""
    magic, _, _, _, at, size = struct.unpack('>4sIIQQQ', boot[-64:-28])
    if magic != b'AVBf' or not 0 < at < at + size <= len(boot) - 64 or boot[at:at + 4] != b'AVB0':
        raise ValueError('The boot partition has no verified-boot record: it is not as Microsoft\'s update leaves it')
    return at
