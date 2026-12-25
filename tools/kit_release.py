#!/usr/bin/env python3
"""Our side of the kit: what other people get, without anything of Apple's, Qualcomm's or Microsoft's in it.

  tools/kit_release.py                 build/release/duo-kit.zip and SHA256SUMS
  tools/kit_release.py --repository    build/release/hakios-surface-duo: the public repository, one commit. Pushes nothing

kit/files.txt and kit/repository.txt list all that goes in. Everything is made in build/release and read again there by
audit(); only what has no findings is packed, or committed. No device access.
"""
import argparse
import dataclasses
import getpass
import hashlib
import json
from pathlib import Path
import re
import shutil
import struct
import subprocess
import tempfile
import uuid
import zipfile

import duet_stage
import hakios_ram
import kit_fd
import kit_fill
import kit_storage

ROOT = Path(__file__).resolve().parents[1]
OPENDUET = ROOT / 'build/hackios-080/duo-081-applelogo/UEFI-duo.img'      # tools/openduet.py's, with the Apple logo
HAKIOS, V68 = hakios_ram.HAKIOS, hakios_ram.DUO_SYSTEM['ios']
KERNEL = str(hakios_ram.KERNEL.relative_to(ROOT))
ENGINE = 'build/hackios-080/arcturus-obj/ArcturusEngine'
PINS = 'kit_ipsw', 'kit_twrp', 'sm8150_gpu_reference'                      # of sources.json: what the kit fetches
MORE_PINS = ('hakios', 'hackios_uefi', 'duo_firmware_reference',          # and what its parts are built from and tried with
             'hakios_bringup_ipsw', 'ios_restore')
AUTHOR = 'rvbcrs <11782065+rvbcrs@users.noreply.github.com>'
STORAGE = ROOT / 'inputs/hakios/epsilon-storage.dts'                      # this phone's partition, never in the kit
NOBODY = b'@users.noreply.github.com', b'@example.com', b'@example.org'     # addresses that reach nobody
NOTICES = re.compile(r'(^|/)(LICENSES?|NOTICE)(\.md)?(/|$)')               # (their authors' addresses are part of them)
LONG = 1024      # bytes in a row that say a piece of a closed file is there. Shorter ones are the open EDK2's texts and tables,
                 # which the closed drivers have in them too: 699 bytes at most in the release of 2026-12-23
SHA_H = '#include <CommonCrypto/CommonDigest.h>\n' + ''.join(            # macOS's own, for a Mac without OpenSSL
    f'#define SHA{n} CC_SHA{n}\n#define SHA{n}_DIGEST_LENGTH CC_SHA{n}_DIGEST_LENGTH\n' for n in (1, 256, 384))


def files(listing='kit/files.txt'):
    """{path in the kit: the file it is a copy of, or None when it is made here}, from LISTING."""
    found = {}
    for line in (ROOT / listing).read_text().splitlines():
        if not line or line.startswith('#'):
            continue
        name, _, source = line.partition(' = ')
        path = ROOT / (source or name)
        if source == 'made':
            found[name] = None
        elif path.is_dir():
            inside = subprocess.run(['git', 'ls-files', '-z'], cwd=path, check=True, capture_output=True, text=True).stdout
            found.update({f'{name}/{file}': path / file for file in inside.split('\0') if file})
        else:
            found[name] = path
    return found


def _sources():
    """{name: where its public repository has it, at the commit checked out here, its length and SHA-256}."""
    sources, commits = {}, {}
    for name, path in kit_fd.closed_files().items():
        root, rest = (kit_fd.MU / 'Binaries', path.relative_to('Binaries')) if path.parts[0] == 'Binaries' else (kit_fd.MU, path)
        if root not in commits:
            commits[root] = subprocess.run(['git', '-C', root, 'rev-parse', 'HEAD'], check=True, capture_output=True,
                                           text=True).stdout.strip()
        repository = 'SurfaceDuoBinaries' if root.name == 'Binaries' else 'mu_andromeda_platforms'
        data = (kit_fd.MU / path).read_bytes()
        sources[name] = {'url': f'https://raw.githubusercontent.com/WOA-Project/{repository}/{commits[root]}/{rest.as_posix()}',
                         'bytes': len(data), 'sha256': hashlib.sha256(data).hexdigest()}
    return sources


def images(out):
    """OUT/prestage.bin and OUT/openduet.img: our two UEFI images with zeros where something is not ours; OUT/images.json
    says what goes there. tools/kit_build.py uefi() makes them whole."""
    parts, whole, source = kit_fd.closed_parts(), duet_stage.firmware(), OPENDUET.read_bytes()
    shim, fd = whole[:-kit_fd.FD_BYTES], whole[-kit_fd.FD_BYTES:]
    cut, holes = kit_fd.cut(fd, parts)
    duet = duet_stage.duet_image(source)
    duet_cut, duet_holes = kit_fill.punch(duet, {'logo': parts['logo']})
    # A boot image's first page with what tools/duet_stage.py reads of it alone: no command line, no name, no trees yet.
    fields = list(duet_stage.header(source))
    fields[0], fields[2] = len(duet), 0
    page = bytearray(duet_stage.PAGE)
    page[:8] = b'ANDROID!'
    struct.pack_into('<10I', page, 8, *fields)
    struct.pack_into('<IIQ', page, 1644, 1660, 0, struct.unpack_from('<Q', source, 1652)[0])
    out.mkdir(parents=True, exist_ok=True)
    (out / 'prestage.bin').write_bytes(shim + cut)
    (out / 'openduet.img').write_bytes(bytes(page) + duet_cut)

    def rows(some):
        return [list(dataclasses.astuple(hole)) for hole in some]

    (out / 'images.json').write_text(json.dumps({
        'sources': _sources(),
        'prestage': {'volume': rows(holes['volume']), 'outside': rows(holes['outside']),
                     'sha256': hashlib.sha256(kit_fd.inner(fd)).hexdigest()},
        'openduet': {'holes': rows(duet_holes), 'sha256': hashlib.sha256(duet).hexdigest()},
        'trees': hashlib.sha256(duet_stage.dtb(source)).hexdigest()}, indent=1) + '\n')


def neutral(program, folder, user):
    """PROGRAM without the FOLDER and the USER name it was built with. The names keep their length, so the code is the
    very code that ran on the phone."""
    program = program.replace(folder.encode(), b'/hakios'.ljust(len(folder), b'_')[:len(folder)])
    return re.sub(rb'(?<![A-Za-z0-9])' + re.escape(user.encode()) + rb'(?![A-Za-z0-9])',
                  b'hakios'.ljust(len(user), b'_')[:len(user)], program)


def prebuilt(folder):
    """What the kit has in place of a compiler and the iOS SDK: our programs for the phone, the two HakiOS makes for the
    computer, and an empty data volume."""
    for name in files():
        if name.startswith('kit/prebuilt/obj/'):
            to = folder / name.removeprefix('kit/prebuilt/')
            to.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(V68 / to.relative_to(folder), to)
    shutil.copy2(V68 / 'root26-darwin-tree/etc/var-apfs.tmpl', folder / 'var-apfs.tmpl')
    mac_programs(folder)


def mac_programs(folder):
    cc = 'cc', '-O2', '-w', '-mmacosx-version-min=14.0'
    source = HAKIOS / 'kernel/deps/build/lzbitmap'
    subprocess.run([*cc, '-o', folder / 'unzbm', source / 'unzbm.c', source / 'libzbitmap.c'], check=True)
    with tempfile.TemporaryDirectory() as include:
        (Path(include) / 'openssl').mkdir()
        (Path(include) / 'openssl/sha.h').write_text(SHA_H)
        subprocess.run([*cc, '-I', include, '-o', folder / 'pacstrip', HAKIOS / 'arch/arm64/tools/pacstrip.c'],
                       check=True)


def closed():
    """{name: bytes} of what is Qualcomm's, Microsoft's and Apple's and is on this computer because the kit's user gets it."""
    parts = {name: part for name, part in kit_fd.closed_parts().items()}
    folders = ROOT / '.cache/duo1-gpu-firmware', ROOT / '.cache/duo1-wifi', hakios_ram.SENSOR_FILES
    for path in (V68 / 'DeviceTree.im4p', V68 / 'DeviceTree.bin', *(path for folder in folders for path in folder.rglob('*'))):
        if path.is_file() and path.name != 'firmware.json':          # (our own list of the files beside it)
            parts[path.name] = path.read_bytes()
    return parts


def pinned():
    """Every SHA-256 of sources.json: of files we name and do not give."""
    return set(re.findall(r'\b[0-9a-f]{64}\b', (ROOT / 'sources.json').read_text()))


def _pieces(parts):
    """({8 bytes as one number: [(part, how far into WHAT they are, WHAT)]}, the numbers in order), where WHAT has to be there:
    each of PARTS whole, and its LONG - 64 bytes from every 64th place on, of which a row of LONG bytes always has one whole.
    Each is found by its most telling 8 bytes near its beginning. A stretch without any is left out: a table of zeros is
    in every program."""
    import numpy
    places = {}
    for name, part in parts.items():
        if len(part) < 64:                                       # (a number or a name)
            continue
        whats = [(part, 4096)] + [(part[at:at + LONG - 64], 64) for at in range(0, len(part) - LONG + 1, 64)]
        for what, near in whats:
            at = max(range(min(len(what), near) - 7), key=lambda at: len(set(what[at:at + 8])))
            if len(set(what[at:at + 8])) > 4:
                places.setdefault(struct.unpack_from('<Q', what, at)[0], []).append((name, at, what))
    return places, numpy.array(sorted(places), dtype='<u8')


def _closed_in(data, places, numbers):
    """The names of the parts that are in DATA whole, or with LONG bytes in a row."""
    import numpy
    found = set()
    for shift in range(8 if len(numbers) else 0):
        words = numpy.frombuffer(data, '<u8', (len(data) - shift) // 8, shift) if len(data) >= shift + 8 else numbers[:0]
        spots = numpy.searchsorted(numbers, words).clip(max=len(numbers) - 1)
        for i in numpy.flatnonzero(numbers[spots] == words):
            for name, before, what in places[int(words[i])]:
                first = shift + 8 * int(i) - before
                if name not in found and first >= 0 and data.startswith(what, first):
                    found.add(name)
    return found


def _own():
    """The storage record of this checkout's phone, which its kernel was built with; None without one."""
    if not STORAGE.exists():
        return None
    own = dict(re.findall(r'([a-z-]+)\s*=\s*["<]([^">]+)[">]', STORAGE.read_text()))
    return kit_storage.Storage(int(own['first-lba']), int(own['last-lba']), int(own['write-first']), own['type-guid'],
                               own['unique-guid'])


def _one_phone(own):
    """What says which phone OWN belongs to: the GUID of its userdata as text, as its partition table has it, and as the
    loader's line does; and the kernel's record."""
    if own is None:
        return []
    guid = uuid.UUID(own.unique_guid)
    return [str(guid).encode(), guid.bytes, guid.bytes_le, guid.hex.encode(), guid.bytes_le.hex().encode(),
            struct.pack('<QQQ', own.first_lba, own.last_lba - own.first_lba + 1, own.write_first)]


def no_address(patch):
    """PATCH, as git format-patch writes it, without its author's address."""
    return re.sub(rb'\A(From [0-9a-f]+ .*\n)From: .*\n', lambda match: match[1] + f'From: {AUTHOR}\n'.encode(), patch)


def audit(kit, listing='kit/files.txt'):
    """What is in the folder KIT and must not go to other people, a line each. Nothing: it can."""
    listed, hashes, parts, phone, found = files(listing), pinned(), closed(), _one_phone(_own()), []
    places, numbers = _pieces(parts)
    user = re.compile(rb'(?<![A-Za-z0-9])' + re.escape(getpass.getuser().encode()) + rb'(?![A-Za-z0-9])')
    for path in sorted(kit.rglob('*')):
        name = path.relative_to(kit).as_posix()
        if path.is_symlink():
            found.append(f'{name}: a link')
            continue
        if path.is_dir():
            continue
        data = path.read_bytes()
        if name not in listed:
            found.append(f'{name}: not in {listing}')
        if hashlib.sha256(data).hexdigest() in hashes:
            found.append(f'{name}: a file sources.json names')
        if name == 'kit/prestage.bin' and len(data) > kit_fd.FD_BYTES:
            data += kit_fd.inner(data[-kit_fd.FD_BYTES:])        # (packed in there, where nothing below would see it)
        found += [f'{name}: has a piece of {part}' for part in sorted(_closed_in(data, places, numbers))]
        homes = set(re.findall(rb'/(?:Users|home)/[A-Za-z0-9_]+', data)) - {b'/home/user', b'/home/runner', b'/home/NAME'}
        found += [f'{name}: names {home.decode()}' for home in sorted(homes)]
        if b'\0' in data and not homes and user.search(data):
            found.append(f'{name}: names the user who built it')
        if not NOTICES.search(name) and b'\0' not in data:
            found += [f'{name}: has the address {address.decode()}' for address in sorted(set(re.findall(
                rb'[A-Za-z0-9._+-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*\.(?!(?:png|img)\b)[A-Za-z]{2,}\b', data)))
                      if not address.endswith(NOBODY)]
        if name == KERNEL:
            if data.count(kit_storage.BLANK) != 1:
                found.append(f'{name}: its storage record is not the empty one')
        elif any(mark in data or mark in data.lower() for mark in phone):
            found.append(f'{name}: has the partition of one phone')
    return found


def pack(kit, to):
    """The folder KIT as the ZIP file TO: the same bytes for the same files."""
    with zipfile.ZipFile(to, 'w', zipfile.ZIP_DEFLATED, compresslevel=9) as packed:
        for path in sorted(path for path in kit.rglob('*') if path.is_file()):
            info = zipfile.ZipInfo(f'{kit.name}/{path.relative_to(kit).as_posix()}', (2026, 1, 1, 0, 0, 0))
            info.create_system, info.compress_type = 3, zipfile.ZIP_DEFLATED
            info.external_attr = (0o100755 if path.stat().st_mode & 0o100 else 0o100644) << 16
            packed.writestr(info, path.read_bytes())
    return to


def _copy(folder, listing, pins):
    """FOLDER anew, with the files LISTING takes from here, and the PINS of sources.json."""
    if folder.exists():
        shutil.rmtree(folder)
    for name, source in files(listing).items():
        (folder / name).parent.mkdir(parents=True, exist_ok=True)
        if source:
            shutil.copyfile(source, folder / name)
            (folder / name).chmod(0o755 if source.stat().st_mode & 0o100 else 0o644)
    every = json.loads((ROOT / 'sources.json').read_text())
    (folder / 'sources.json').write_text(json.dumps({key: every[key] for key in pins}, indent=2) + '\n')


def make(out):
    """OUT/duo-kit, with everything in it that kit/files.txt lists."""
    kit = out / 'duo-kit'
    _copy(kit, 'kit/files.txt', PINS)
    images(kit / 'kit')
    prebuilt(kit / 'kit/prebuilt')
    shutil.copyfile(ROOT / ENGINE, kit / ENGINE)
    kernel = neutral(hakios_ram.KERNEL.read_bytes(), str(ROOT / 'build'), getpass.getuser())
    (kit / KERNEL).write_bytes(kit_storage.blank_kernel(kernel, _own()))
    missing = [name for name in files() if not (kit / name).is_file()]
    if missing:
        raise SystemExit(f'Not made: {", ".join(missing)}')
    return kit


def repository(out):
    """OUT/hakios-surface-duo, with everything in it that kit/repository.txt lists."""
    folder = out / 'hakios-surface-duo'
    _copy(folder, 'kit/repository.txt', PINS + MORE_PINS)
    for patch in folder.glob('vendor/patches/*/*.patch'):
        patch.write_bytes(no_address(patch.read_bytes()))
    return folder


def commit(folder):
    """The one commit of the public repository in FOLDER, by nobody's address; the repository keeps it for later ones."""
    name, address = AUTHOR.removesuffix('>').split(' <')
    for command in (['init', '--quiet'], ['config', 'user.name', name], ['config', 'user.email', address],
                    ['config', 'commit.gpgsign', 'false'], ['checkout', '--quiet', '-B', 'main'], ['add', '--all'],
                    ['commit', '--quiet', '-m', 'iOS 27.2 on a Surface Duo 1: the kit and its sources']):
        subprocess.run(['git', *command], cwd=folder, check=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--repository', action='store_true')
    public, out = parser.parse_args().repository, ROOT / 'build/release'
    folder = repository(out) if public else make(out)
    found = audit(folder, 'kit/repository.txt' if public else 'kit/files.txt')
    print(*found, f'{len(found)} findings', sep='\n')
    if found:
        raise SystemExit(1)
    if public:
        commit(folder)
        print(folder)
        return
    packed = pack(folder, out / 'duo-kit.zip')
    (out / 'SHA256SUMS').write_text(f'{hashlib.sha256(packed.read_bytes()).hexdigest()}  {packed.name}\n')
    print(packed, f'{packed.stat().st_size:,} bytes')


if __name__ == '__main__':
    main()
