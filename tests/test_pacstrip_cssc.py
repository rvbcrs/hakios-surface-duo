"""pacstrip's code for the CSSC instructions the Cortex-A76 lacks (build/hakios, arch/arm64/tools/pacstrip.c), run on this Mac.

PACSTRIP_WORDS=FILE (a word in hexadecimal a line) runs those of a real cache as well."""
import hashlib
import os
from pathlib import Path
import platform
import random
import struct
import subprocess

import pytest

ROOT = Path(__file__).resolve().parents[1]
SOURCE = ROOT / 'build/hakios/arch/arm64/tools/pacstrip.c'
pytestmark = pytest.mark.skipif(platform.machine() != 'arm64' or not SOURCE.exists() or b'move_cssc' not in SOURCE.read_bytes(),
                                reason='needs an Apple chip, and HakiOS with the patches')
SHA_H = '#include <CommonCrypto/CommonDigest.h>\n' + ''.join(
    f'#define SHA{n} CC_SHA{n}\n#define SHA{n}_DIGEST_LENGTH CC_SHA{n}_DIGEST_LENGTH\n' for n in (1, 256, 384))
PAIRS = 2, 4, 6, 8, 10, 12, 14, 16, 20, 22, 24, 26, 28               # (x18 is macOS's)
SAVED = '\n'.join(f'OP x{a}, x{a + 1}, [sp, #{a * 8 - 136}]' for a in range(19, 29, 2))
ENTER = '\n'.join(['stp x29, x30, [sp, #-112]!', SAVED.replace('OP', 'stp'), 'adrp x0, _before@PAGE', 'add x0, x0, _before@PAGEOFF',
                   'mov x1, sp', 'str x1, [x0, #272]', 'ldr x1, [x0, #248]', 'msr nzcv, x1', 'ldr q31, [x0, #256]',
                   *(f'ldp x{a}, x{a + 1}, [x0, #{8 * a}]' for a in PAIRS), 'ldr x19, [x0, #152]', 'ldr x30, [x0, #240]',
                   'ldp x0, x1, [x0]'])
LEAVE = '\n'.join(['str x0, [sp, #96]', 'adrp x0, _after@PAGE', 'add x0, x0, _after@PAGEOFF', 'str x1, [x0, #8]', 'mrs x1, nzcv',
                   'str x1, [x0, #248]', 'str q31, [x0, #256]', 'mov x1, sp', 'str x1, [x0, #272]', 'ldr x1, [sp, #96]',
                   'str x1, [x0]', *(f'stp x{a}, x{a + 1}, [x0, #{8 * a}]' for a in PAIRS), 'str x19, [x0, #152]',
                   'str x30, [x0, #240]', SAVED.replace('OP', 'ldp'), 'ldp x29, x30, [sp], #112', 'ret'])


@pytest.fixture(scope='module')
def pacstrip(tmp_path_factory):
    folder = tmp_path_factory.mktemp('pacstrip')
    (folder / 'openssl').mkdir()
    (folder / 'openssl/sha.h').write_text(SHA_H)
    subprocess.run(['cc', '-O2', '-w', '-I', folder, '-o', folder / 'pacstrip', SOURCE], check=True)
    return folder / 'pacstrip'


def forms():
    """CSSC words: every operation and width, registers of all kinds, the same one twice or three times, every immediate."""
    pick, words = random.Random(1), set()
    pairs = [(0, 0), (0, 1), (1, 0), (5, 31), (30, 29), (16, 17), (2, 30)]
    for sf in 0, 1 << 31:
        for d, n in pairs + [(pick.randrange(31), pick.randrange(31)) for _ in range(20)]:
            for op in 0x5ac01800, 0x5ac01c00, 0x5ac02000:
                words.add(sf | op | n << 5 | d)
            for op in range(4):
                for m in d, n, 31, pick.randrange(31):
                    words.add(sf | 0x1ac06000 | m << 16 | op << 10 | n << 5 | d)
                if n != 31:
                    words.update(sf | 0x11c00000 | op << 18 | k << 10 | n << 5 | d
                                 for k in (0, 1, 127, 128, 129, 255, pick.randrange(256)))
        words.update(sf | 0x11c00000 | op << 18 | k << 10 | 3 << 5 | d for op in range(4) for k in range(256) for d in (3, 4))
    return sorted(words)


def uses(word, register):
    return register in (word & 31, word >> 5 & 31) or ((word & 0x7fe0f000) == 0x1ac06000 and word >> 16 & 31 == register)


def test_every_replacement_does_what_the_instruction_does(pacstrip, tmp_path):
    words = forms()
    if os.environ.get('PACSTRIP_WORDS'):
        words = sorted({*words, *(int(line, 16) for line in Path(os.environ['PACSTRIP_WORDS']).read_text().split())})
    words = [word for word in words if not uses(word, 18)]
    said = ''.join(subprocess.run([pacstrip, 'word', *(f'{word:08x}' for word in words[at:at + 5000])], check=True,
                                  capture_output=True, text=True).stdout for at in range(0, len(words), 5000))
    code, table, word, left = ['.text', '.p2align 2'], [], None, 0
    for line in said.splitlines():
        if not line.startswith(' '):
            word = line.split()[0]
            continue
        kind, _, body = line.strip().partition(':')
        if not body:
            left += 1
            continue
        code += [f'r{len(table)}:', ENTER, '.long ' + ', '.join(f'0x{w}' for w in body.split()), LEAVE]
        table.append(f'.long 0x{word}, {int(kind == "keep")}\n.quad r{len(table)}')
    assert left == 2 * sum(w & 31 == 31 or ((w & 0x7ff00000) == 0x11c00000 and w >> 5 & 31 == 31) for w in words)
    code += ['.section __DATA,__const', '.globl _words, _nwords', '.p2align 3', '_nwords: .quad ' + str(len(table)), '_words:', *table]
    (tmp_path / 'words.s').write_text('\n'.join(code) + '\n')
    subprocess.run(['cc', '-O1', '-w', '-o', tmp_path / 'run', ROOT / 'tests/pacstrip_cssc_host.c', tmp_path / 'words.s'], check=True)
    ran = subprocess.run([tmp_path / 'run'], capture_output=True, text=True)
    print(ran.stdout)
    assert ran.returncode == 0, ran.stdout
    assert ran.stdout.endswith(f'{len(table)} words, {40 * len(table)} runs, 0 wrong\n')


PAGE, NOP, RET, SMAX, BEQ = 0x4000, 0xd503201f, 0xd65f03c0, 0x1ac16000, 0x54000040       # SMAX W0, W0, W1; B.EQ .+8


def cache_file(address, words, flags, images=()):
    """A dyld cache file: a page with the header, a page with the words (an image's code when there are IMAGES), the signature."""
    head = bytearray(PAGE)
    head[:16] = b'dyld_v1arm64e\0\0\0'
    struct.pack_into('<II', head, 0x10, 0x238, 1)
    struct.pack_into('<QQ', head, 0x28, 2 * PAGE, PAGE)
    struct.pack_into('<II', head, 0x138, 0x270, 1)
    struct.pack_into('<QQQII', head, 0x238, address, 2 * PAGE, 0, 5, 5)
    struct.pack_into('<QQQQQQII', head, 0x270, address, 2 * PAGE, 0, 0, 0, flags, 5, 5)
    struct.pack_into('<II', head, 0x1c0, 0x400, len(images))
    for number, path in enumerate(images):
        struct.pack_into('<QQQII', head, 0x400 + 32 * number, address + 0x1000 * (number + 1), 0, 0, 0x800 + 0x100 * number, 0)
        struct.pack_into(f'{len(path) + 1}s', head, 0x800 + 0x100 * number, path.encode())
        code = address + PAGE + 0x100 * number
        struct.pack_into('<IIIIIIII', head, 0x1000 * (number + 1), 0xfeedfacf, 0x100000c, 2, 6, 1, 152, 0, 0)
        struct.pack_into('<II16sQQQQIIII', head, 0x1000 * (number + 1) + 32, 0x19, 152, b'__TEXT', address, 2 * PAGE, 0, 2 * PAGE,
                         5, 5, 1, 0)
        struct.pack_into('<16s16sQQIIIIIIII', head, 0x1000 * (number + 1) + 104, b'__text', b'__TEXT', code, 0x100, 0, 2, 0, 0,
                         0x80000400, 0, 0, 0)
    body = bytes(head) + b''.join(struct.pack('<I', word) for word in words).ljust(PAGE, b'\0')
    directory = struct.pack('>IIIIIIIIIBBBBIIIIQQQQ', 0xfade0c02, 88 + 2 + 32 * 4, 0x20400, 2, 88 + 2 + 64, 88, 2, 2, 2 * PAGE, 32, 2,
                            0, 14, *[0] * 8) + b'x\0' + bytes(4 * 32)
    more = struct.pack('>III', 0xfade0c01, 12, 0), struct.pack('>II', 0xfade0b01, 8)
    offsets = 36, 36 + len(directory), 36 + len(directory) + 12
    blob = struct.pack('>III', 0xfade0cc0, offsets[2] + 8, 3) + b''.join(
        struct.pack('>II', kind, at) for kind, at in zip((0, 2, 0x10000), offsets)) + directory + b''.join(more)
    return body + blob.ljust(PAGE, b'\0')


def signed(data):
    """Whether the signature is whole, ends the file and has every page's hash."""
    at, size = struct.unpack_from('<QQ', data, 0x28)
    blob = data[at:]
    count, directory = struct.unpack_from('>I', blob, 8)[0], blob[36:]
    ends = [struct.unpack_from('>I', blob, 16 + 8 * k)[0] for k in range(count)]
    hashes, _, _, slots, limit = struct.unpack_from('>IIIII', directory, 16)
    assert at + size == len(data) and limit == at and slots == at // PAGE
    assert [struct.unpack_from('>I', blob, end)[0] for end in ends] == [0xfade0c02, 0xfade0c01, 0xfade0b01]
    return all(directory[hashes + 32 * k:][:32] == hashlib.sha256(data[PAGE * k:][:PAGE]).digest() for k in range(slots))


def target(word, at):
    assert word >> 26 == 5
    return at + ((word & 0x3ffffff ^ 0x2000000) - 0x2000000) * 4


@pytest.mark.parametrize('before', [False, True], ids=['the islands after the code', 'the ones before it'])
def test_a_cache_gets_them_behind_its_stub_islands(pacstrip, tmp_path, before):
    base = 0x180000000
    code = [SMAX, BEQ, NOP, RET, SMAX, RET, 0x3fe6c16c, SMAX, 0x3fc2f3b6]
    text, stubs = (base + 0x400000, base) if before else (base, base + 2 * PAGE)
    # (a third file at once behind the code, or one page further than the islands need)
    files = {'c': cache_file(text, code + [0] * (64 - len(code)) + [SMAX, RET], 0, ('/usr/lib/liba.dylib', '/usr/lib/system/libcorecrypto.dylib')),
             'c.1': cache_file(stubs, [RET], 8), 'c.2': cache_file(text + 2 * PAGE if before else stubs + 4 * PAGE, [RET], 8 if before else 0)}
    if before:
        files['c.3'] = cache_file(text + 4 * PAGE, [RET], 0)
    for name, data in files.items():
        (tmp_path / name).write_bytes(data)
    (tmp_path / 'out').mkdir()
    subprocess.run([pacstrip, 'cache', tmp_path / 'out', *(tmp_path / name for name in files)], check=True, capture_output=True)
    made = {name: (tmp_path / 'out' / name).read_bytes() for name in files}
    assert all(signed(data) for data in made.values())
    now = struct.unpack_from('<66I', made['c'], PAGE)
    grown = made['c.1']
    assert struct.unpack_from('<Q', grown, 0x240)[0] == struct.unpack_from('<Q', grown, 0x278)[0] == 3 * PAGE
    assert grown[PAGE:2 * PAGE] == files['c.1'][PAGE:2 * PAGE]

    def out_of_line(index):
        at = text + PAGE + 4 * index
        there = target(now[index], at) - stubs
        assert 2 * PAGE <= there < 3 * PAGE
        words = []
        while (word := struct.unpack_from('<I', grown, there + 4 * len(words))[0]) >> 26 != 5:
            words.append(word)
        assert target(word, stubs + there + 4 * len(words)) == at + 4
        return words

    assert len(out_of_line(0)) == 6 and out_of_line(0)[1] & ~31 == 0xd53b4200      # the B.EQ after it reads the flags
    assert out_of_line(4) == [0x6b01001f, 0x1a81a000]                                # nothing does before the RET
    assert now[1:4] == tuple(code[1:4]) and now[5:9] == tuple(code[5:9])           # the double in the table is no SMAX
    assert now[64] == SMAX                                                         # libcorecrypto's
    assert len(made['c']) == len(files['c'])
