"""Keep Epsilon's native RAM ULog implementation, remove its file logging code.

The vendor NPA/RPMh/PDC drivers require ULog; missing it can halt dispatch.
Only the pinned Epsilon binary is supported. Private vendor bytes stay in .cache.

The PE's .text RVA equals its file offset. Static ARM64 control-flow inspection
and the Qualcomm EFIULog.h/ULogFile.c interfaces identify the file-code interval
and its three public protocol wrappers. The fourth entry is the file transport
callback. ULOG_ERR_NOTSUPPORTED is 16; the existing public wrappers preserve the
EFI_STATUS plus ULogResult-out ABI. No RAM log allocation/handle code is replaced.
"""
import hashlib
from pathlib import Path
import struct

SOURCE_SHA256 = 'c6650393565f73e1eb405f8f9202b56038213a6086dc4d8feda639daf79e5f0b'
SOURCE_RELATIVE = 'Binaries/Epsilon/BOOT.XF.3.0-00527-SM8150LZB-1/QcomPkg/Drivers/ULogDxe'
FILE_START, FILE_END = 0x1fd4, 0x3788
FILE_ENTRIES = {
    0x1fd4: bytes.fromhex('fc0f1bf8f85f01a9'),  # Alternate file transport
    0x2a44: bytes.fromhex('f30f1ef8fd7b01a9'),  # ULogFile_SetConfig
    0x2b48: bytes.fromhex('f30f1ef8fd7b01a9'),  # ULogFile_GetConfig
    0x2d70: bytes.fromhex('fc5fbca9f65701a9'),  # ULogFile_Open
}
UNSUPPORTED = struct.pack('<II', 0x52800200, 0xd65f03c0)  # mov w0, #16; ret
TRAP = struct.pack('<I', 0xd4200000)  # brk #0: removed internal paths fail closed
DEPEX = bytes.fromhex('02f6f0a3134a26f03ef2e0dec512342f3408')


def ram_only(data):
    if hashlib.sha256(data).hexdigest() != SOURCE_SHA256:
        raise ValueError('ULog source differs from the audited Epsilon binary')
    if len(data) != 0x15000:
        raise ValueError('Unexpected ULog PE size')
    for offset, expected in FILE_ENTRIES.items():
        if data[offset:offset + len(expected)] != expected:
            raise ValueError(f'Unexpected ULog file entry at {offset:#x}')
    # The only direct callers from outside the file-code interval are wrappers.
    callers = {}
    for offset in range(0x1000, 0x13000, 4):
        word = struct.unpack_from('<I', data, offset)[0]
        if word & 0x7c000000 == 0x14000000:
            displacement = word & 0x3ffffff
            if displacement & 0x2000000:
                displacement -= 0x4000000
            target = offset + displacement * 4
            if FILE_START <= target < FILE_END and not FILE_START <= offset < FILE_END:
                callers[offset] = target
    if callers != {0x1f20: 0x2d70, 0x1f54: 0x2a44, 0x1f88: 0x2b48}:
        raise ValueError('Unexpected ULog callers into removed file code')
    # Keep file callback's existing pointer valid, but it too returns unsupported.
    pointers = {offset: struct.unpack_from('<Q', data, offset)[0]
                for offset in range(0x13000, 0x14000, 8)
                if FILE_START <= struct.unpack_from('<Q', data, offset)[0] < FILE_END}
    if pointers != {0x132b8: 0x1fd4}:
        raise ValueError('Unexpected ULog file-code pointers')
    # No loader fixup is allowed to overwrite the replacement instructions.
    offset = 0x14000
    while offset + 8 <= len(data):
        page, size = struct.unpack_from('<II', data, offset)
        if size == 0:
            break
        if size < 8 or size % 2 or offset + size > len(data):
            raise ValueError('Invalid ULog relocation block')
        for entry in range(offset + 8, offset + size, 2):
            relocation = struct.unpack_from('<H', data, entry)[0]
            target = page + (relocation & 0xfff)
            if relocation >> 12 and FILE_START <= target < FILE_END:
                raise ValueError('Relocation overlaps removed ULog file code')
        offset += size
    output = bytearray(data)
    output[FILE_START:FILE_END] = TRAP * ((FILE_END - FILE_START) // 4)
    for offset in FILE_ENTRIES:
        output[offset:offset + len(UNSUPPORTED)] = UNSUPPORTED
    return bytes(output)


def prepare(mu, package):
    source = Path(mu) / SOURCE_RELATIVE
    data = (source / 'ULogDxe.efi').read_bytes()
    if (source / 'ULogDxe.depex').read_bytes() != DEPEX:
        raise ValueError('Unexpected ULog dependency expression')
    output = ram_only(data)
    Path(package, 'ULogRam.efi').write_bytes(output)
    Path(package, 'ULogRam.depex').write_bytes(DEPEX)
    return {'source_sha256': SOURCE_SHA256,
            'sha256': hashlib.sha256(output).hexdigest(),
            'removed_file_code': [FILE_START, FILE_END],
            'file_api_result': 16}
