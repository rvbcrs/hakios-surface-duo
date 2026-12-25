"""The pre-stage's firmware volume without what is not ours, and whole again (tools/kit_fd.py)."""
import os
from pathlib import Path
import platform
import struct
import subprocess
import sys

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'tools'))
import duet_stage
import kit_fd
import openduet
from prepare_uefi import LZMA_LIBRARY, MU

pytestmark = pytest.mark.skipif(not (duet_stage.BUILD / 'FV/SM8150_EFI.fd').exists() or not openduet.LOGO.exists(),
                                reason='needs the built pre-stage and the logo of the IPSW')


@pytest.fixture(scope='module')
def fd():
    return (duet_stage.BUILD / 'FV/SM8150_EFI.fd').read_bytes()


@pytest.fixture(scope='module')
def volume():
    return (duet_stage.BUILD / 'FV/FVMAIN.Fv').read_bytes()


@pytest.fixture(scope='module')
def again(fd, volume):
    return kit_fd.repack(fd, volume)


@pytest.fixture(scope='module')
def parts():
    return kit_fd.closed_parts()


def test_the_volume_comes_out_and_goes_back(fd, volume, again):
    assert kit_fd.inner(fd) == volume
    assert len(again) == 0x300000 and kit_fd.inner(again) == volume
    assert again[:0x1000] == fd[:0x1000]            # SEC is where ABL and BootShim jump to


def test_the_size_is_in_the_lzma_header(again):
    at = again.index(kit_fd.LZMA_GUID.bytes_le + b'\x18\x00') + 20
    assert struct.unpack_from('<Q', again, at + 5)[0] == 3989512    # Python writes "unknown", UEFI's decoder reads this


def test_uefis_own_decoder_unpacks_it(again, volume, tmp_path):
    """MU_BASECORE's LzmaDecompress.c, the code in the pre-stage's SEC, built for this computer."""
    include = MU / 'MU_BASECORE/MdePkg/Include'
    library = MU / LZMA_LIBRARY
    (tmp_path / 'host.c').write_text(r'''
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#undef NULL
#include "LzmaDecompressLibInternal.h"
VOID *EFIAPI CopyMem(VOID *a, CONST VOID *b, UINTN n) { return memmove(a, b, n); }
VOID *EFIAPI SetMem(VOID *a, UINTN n, UINT8 v) { return memset(a, v, n); }
BOOLEAN EFIAPI DebugAssertEnabled(VOID) { return TRUE; }
VOID EFIAPI DebugAssert(CONST CHAR8 *f, UINTN line, CONST CHAR8 *what) { fprintf(stderr, "%s:%d %s\n", f, (int)line, what); exit(9); }
UINT64 EFIAPI LShiftU64(UINT64 v, UINTN n) { return v << n; }
int main(int argc, char **argv) {
  static UINT8 in[4 << 20]; UINT32 size, scratch;
  UINTN n = fread(in, 1, sizeof(in), stdin);
  if (LzmaUefiDecompressGetInfo(in, (UINT32)n, &size, &scratch)) return 1;
  if (size > 64 << 20) return 2;
  UINT8 *out = malloc(size);
  if (LzmaUefiDecompress(in, n, out, malloc(scratch))) return 3;
  return fwrite(out, 1, size, stdout) == size ? 0 : 4;
}
''')
    machine = 'AArch64' if platform.machine().lower() in ('arm64', 'aarch64') else 'X64'
    subprocess.run(['clang', '-std=c11', '-w', '-fshort-wchar', '-DZ7_ST', '-D_7ZIP_ST', '-I', str(include),
                    '-I', str(include / machine), '-I', str(library), '-I', str(library / 'Sdk/C'),
                    '-I', str(MU / 'MU_BASECORE/MdeModulePkg/Include'),
                    str(tmp_path / 'host.c'), str(library / 'LzmaDecompress.c'), str(library / 'Sdk/C/LzmaDec.c'),
                    '-o', str(tmp_path / 'host')], check=True)
    at = again.index(kit_fd.LZMA_GUID.bytes_le + b'\x18\x00') - 4
    body = again[at + 24:at + int.from_bytes(again[at:at + 3], 'little')]
    out = subprocess.run([str(tmp_path / 'host')], input=body, capture_output=True, check=True).stdout
    assert out[8:] == volume


def test_nothing_closed_is_left_in_the_kits_firmware(fd, volume, parts):
    assert sum(name.startswith('driver:') for name in parts) == 20 and len(parts['logo']) == 49490
    assert sum(name.startswith('file:') for name in parts) == 32        # 33, two of them the same picture
    cut, holes = kit_fd.cut(fd, parts)
    assert len(cut) == len(fd)
    for name, part in parts.items():
        assert part not in cut and part not in kit_fd.inner(cut), name
    assert len(holes['volume']) == 53 and [h.source for h in holes['outside']] == ['file:uefiplat.cfg']
    whole = kit_fd.whole(cut, holes, parts)
    assert kit_fd.inner(whole) == volume and whole[:kit_fd.inner_at(fd)] == fd[:kit_fd.inner_at(fd)]


def test_a_volume_that_no_longer_fits_is_refused(fd):
    with pytest.raises(ValueError, match='does not fit'):
        kit_fd.repack(fd, os.urandom(len(kit_fd.inner(fd))))


def test_the_image_can_be_made_from_one_firmware_file(fd, tmp_path):
    whole = duet_stage.firmware()
    (tmp_path / 'prestage.bin').write_bytes(whole)
    assert duet_stage.firmware(tmp_path / 'prestage.bin') == whole
    for bad in (whole[:-1], whole[:56] + b'XXXX' + whole[60:]):
        (tmp_path / 'prestage.bin').write_bytes(bad)
        with pytest.raises(ValueError):
            duet_stage.firmware(tmp_path / 'prestage.bin')
