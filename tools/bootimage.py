"""Android boot v2 packaging for the Duo 1 entry probe, using an owned backup."""
import gzip
import hashlib
import struct


def align(n, page=4096):
    return (n + page - 1) // page * page


def stock_load_layout(kernel_size, ramdisk_size, page=4096):
    """Bound the transport using the verified 2022.815.527 stock loader arena."""
    if page != 4096 or not 0 < kernel_size < 2**32 or not 0 < ramdisk_size < 2**32:
        raise ValueError('Invalid stock boot transport sizes')
    kernel = 0x80080000
    end = 0x85700000
    ramdisk = end - align(ramdisk_size, page) - page
    tree = ramdisk - 0x200000 - page
    if tree < kernel + align(kernel_size, page):
        raise ValueError('RAM payload exceeds the verified stock bootloader load window')
    return dict(kernel=kernel, kernel_end=kernel + align(kernel_size, page),
                fdt=tree, initrd=ramdisk, initrd_end=ramdisk + ramdisk_size, arena_end=end)


def verify_stock_transport(data):
    inspect_stock(data)
    kernel, _, ramdisk, _, _, _, _, page = struct.unpack_from('<8I', data, 8)
    return stock_load_layout(kernel, ramdisk, page)


def inspect_stock(data):
    if len(data) < 4096 or data[:8] != b"ANDROID!":
        raise ValueError("Not an Android boot image")
    fields = struct.unpack_from("<10I", data, 8)
    kernel, _, ramdisk, _, second, _, _, page, version, _ = fields
    if version != 2 or page != 4096 or second:
        raise ValueError("Expected Duo 1 boot v2, 4096-byte pages, no second stage")
    if struct.unpack_from("<I", data, 1644)[0] != 1660:
        raise ValueError("Unexpected v2 header size")
    cmdline = data[64:576].split(b"\0")[0] + data[608:1632].split(b"\0")[0]
    if b"androidboot.hardware=surfaceduo" not in cmdline.split():
        raise ValueError("Backup does not identify Surface Duo 1")
    recovery_size = struct.unpack_from("<I", data, 1632)[0]
    if recovery_size:
        raise ValueError("Recovery DTBO layout not supported by this probe packager")
    dtb_size = struct.unpack_from("<I", data, 1648)[0]
    offset = page + align(kernel) + align(ramdisk)
    if not kernel or not ramdisk or not 40 <= dtb_size <= 8 * 1024 * 1024 or offset + dtb_size > len(data):
        raise ValueError("Truncated or invalid boot components")
    dtb = data[offset:offset + dtb_size]
    pos = 0
    sm8150 = False
    count = 0
    while pos < len(dtb):
        if len(dtb) - pos < 40 or dtb[pos:pos + 4] != b"\xd0\x0d\xfe\xed":
            raise ValueError("Invalid concatenated DTB table")
        size = struct.unpack_from(">I", dtb, pos + 4)[0]
        if not 40 <= size <= len(dtb) - pos:
            raise ValueError("Invalid DTB length")
        sm8150 |= b"qcom,sm8150\0" in dtb[pos:pos + size]
        count += 1
        pos += size
    if not sm8150:
        raise ValueError("No SM8150 device tree in backup")
    return dtb, count


def empty_ramdisk():
    # Valid empty newc archive. This probe never reads or executes it.
    name = b"TRAILER!!!\0"
    fields = [0, 0, 0, 0, 1, 0, 0, 0, 0, 0, 0, len(name), 0]
    cpio = b"070701" + b"".join(f"{x:08x}".encode() for x in fields) + name
    cpio += bytes((-len(cpio)) % 4)
    return gzip.compress(cpio, mtime=0)


def package(stock, image):
    dtb, count = inspect_stock(stock)
    if len(image) < 64 or image[56:60] != b"ARM\x64":
        raise ValueError("Probe lacks the ARM64 Image header")
    if struct.unpack_from("<Q", image, 16)[0] != len(image) or len(image) > 1024 * 1024:
        raise ValueError("Probe size does not match its header or exceeds 1 MiB")
    header = bytearray(stock[:1660])
    rd = empty_ramdisk()
    struct.pack_into("<I", header, 8, len(image))
    struct.pack_into("<I", header, 16, len(rd))
    struct.pack_into("<I", header, 24, 0)
    header[64:576] = bytes(512)
    header[608:1632] = bytes(1024)
    cmdline = b"androidboot.hardware=surfaceduo iosduo.entry_probe=1"
    header[64:64 + len(cmdline)] = cmdline
    struct.pack_into("<IQI", header, 1632, 0, 0, 1660)
    digest = hashlib.sha1()
    for part in (image, rd, b"", b"", dtb):
        digest.update(part)
        digest.update(struct.pack("<I", len(part)))
    header[576:608] = digest.digest() + bytes(12)
    result = bytes(header) + bytes(4096 - len(header))
    for part in (image, rd, dtb):
        result += part + bytes(align(len(part)) - len(part))
    return result, {"dtb_sha256": hashlib.sha256(dtb).hexdigest(), "dtb_count": count,
                    "kernel_bytes": len(image), "dtb_bytes": len(dtb), "ramdisk_bytes": len(rd)}
