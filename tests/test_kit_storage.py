"""The one partition the port may write, read from the phone's own partition table (tools/kit_storage.py)."""
import dataclasses
from pathlib import Path
import struct
import sys
from types import SimpleNamespace
import uuid
import zlib

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'tools'))
import duet_stage
import hakios_ram
import kit_storage

TYPE, UNIQUE = uuid.UUID('11111111-2222-3333-4444-555555555555'), uuid.UUID('aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee')
GIB = 1 << 18                                       # in blocks of 4096


def table(userdata_blocks=100 * GIB, names=('persist', 'userdata'), damage=None):
    """The first 6 blocks of a disk whose partitions follow each other from block 1000 on (made-up GUIDs)."""
    entries, at = bytearray(32 * 128), 1000
    for i, name in enumerate(names):
        blocks = userdata_blocks if name == 'userdata' else 10
        struct.pack_into('<16s16sQQQ72s', entries, i * 128, TYPE.bytes_le, uuid.UUID(int=UNIQUE.int + i).bytes_le,
                         at, at + blocks - 1, 0, name.encode('utf-16-le'))
        at += blocks
    header = bytearray(struct.pack('<8sIIIIQQQQ16sQIII', b'EFI PART', 0x10000, 92, 0, 0, 1, at + 10, 6, at + 5,
                                   uuid.uuid4().bytes_le, 2, 32, 128, zlib.crc32(entries)))
    struct.pack_into('<I', header, 16, zlib.crc32(header))
    disk = bytearray(6 * 4096)
    disk[4096:4096 + 92], disk[8192:8192 + len(entries)] = header, entries
    if damage is not None:
        disk[damage] ^= 1
    return bytes(disk)


OURS = kit_storage.userdata_storage(table())
KERNEL = b'\xcf\xfa\xed\xfe' + bytes(64) + struct.pack('<QQQ', OURS.first_lba, 100 * GIB, 2042368) + b'the rest'
PLATFORM = dict(psci='smc', cores=8, io_base=1, io_size=2, gic_dist=3, gic_redist=4, core_shift=8, small_cores=15)


def payload(kernel, storage=None):
    board = hakios_ram.loader_board(PLATFORM, 0x80605870, storage).encode()
    return duet_stage.xnup([('kernel', kernel), ('ramdisk', b'disk'), ('board', board), ('cmdline', b'x=1\0')])


def test_userdata_is_read_from_the_table():
    assert OURS == kit_storage.Storage(first_lba=1010, last_lba=1010 + 100 * GIB - 1, write_first=2042368,
                                       type_guid=str(TYPE), unique_guid=str(uuid.UUID(int=UNIQUE.int + 1)))
    assert kit_storage.partitions(table())['userdata'].entry_at == 8192 + 128


def test_the_kernel_gets_this_phones_numbers_in_the_one_place():
    blank = kit_storage.blank_kernel(KERNEL, OURS)
    assert blank.count(kit_storage.BLANK) == 1 and len(blank) == len(KERNEL)
    assert kit_storage.fill_kernel(blank, OURS) == KERNEL
    for bad in (KERNEL, blank + kit_storage.BLANK):
        with pytest.raises(ValueError):
            kit_storage.fill_kernel(bad, OURS)


def test_the_empty_record_allows_no_write():
    assert struct.unpack('<QQQ', kit_storage.BLANK)[1] == 0      # board.h: blocks 0, nothing is ever written


def test_the_payload_gets_both_records():
    blank = payload(kit_storage.blank_kernel(KERNEL, OURS))
    assert b'loader.own' not in blank
    assert kit_storage.fill_payload(blank, OURS) == payload(KERNEL, dataclasses.asdict(OURS))


def test_a_payload_that_was_made_for_a_phone_is_refused():
    blank = kit_storage.blank_kernel(KERNEL, OURS)
    for bad in (payload(KERNEL), payload(blank, dataclasses.asdict(OURS))):
        with pytest.raises(ValueError):
            kit_storage.fill_payload(bad, OURS)


@pytest.mark.parametrize('bad', [
    dict(damage=4096 + 40), dict(damage=8192 + 128 + 32), dict(names=('userdata', 'userdata')), dict(names=('persist',))])
def test_a_table_that_does_not_add_up_is_refused(bad):
    with pytest.raises(ValueError):
        kit_storage.userdata_storage(table(**bad))


def test_a_table_that_is_cut_short_is_refused():
    with pytest.raises(ValueError):
        kit_storage.userdata_storage(table()[:8192])


def test_a_userdata_that_is_too_small_is_refused():
    assert kit_storage.userdata_storage(table(userdata_blocks=7077888))
    with pytest.raises(ValueError, match='27 GiB'):
        kit_storage.userdata_storage(table(userdata_blocks=7077887))


def boot_partition(at, magic=b'AVB0'):
    boot = bytearray(100663296)
    boot[at:at + 4] = magic
    struct.pack_into('>4sIIQQQ', boot, len(boot) - 64, b'AVBf', 1, 0, at, at, 896)
    return bytes(boot)


def test_the_verified_boot_record_is_found_where_this_partition_has_it():
    assert kit_storage.record_at(boot_partition(51183616)) == 51183616      # slot a of the owner's phone
    for bad in (bytes(100663296), boot_partition(51183616, b'none')):
        with pytest.raises(ValueError):
            kit_storage.record_at(bad)


def test_a_payload_for_the_kit_is_built_without_any_phones_numbers():
    blank, own = kit_storage.blank_kernel(KERNEL, OURS), {'storage': dataclasses.asdict(OURS)}
    options = lambda later: SimpleNamespace(keep_data=True, flash=True, storage_later=later)
    assert hakios_ram.kept_storage(own, options(False), KERNEL) == own['storage']
    assert hakios_ram.kept_storage({}, options(True), blank) is None
    assert hakios_ram.kept_storage(own, options(True), blank) is None       # the owner's checkout has storage { }
    for board, later, kernel in ((own, False, blank), (own, True, KERNEL), ({}, False, KERNEL)):
        with pytest.raises(SystemExit):
            hakios_ram.kept_storage(board, options(later), kernel)
