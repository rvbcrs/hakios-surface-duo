#!/usr/bin/env python3
"""HackiOS UEFI's kit (sources.json hackios_uefi) with vendor/patches/xnu-uefi, and the Duo's UEFI image from it.

  python3 tools/openduet.py [--efi build/hackios-080/duo-081/EFI] [--out build/hackios-080/duo-081-logo]

Unpacks the pinned ZIP into build/xnu-uefi, applies the patches, builds OpenDuet from that source with Homebrew's LLVM and
makes OUT/UEFI-duo.img from a copy of the EFI folder with that OpenDuet in it: what tools/duet_stage.py --uefi-img takes.
loader.efi and the USB driver stay the kit's own. tools/prepare_uefi.py --duet takes the same Splash.h for the pre-stage.

The logo is iOS's own Apple logo, where iOS draws it after that, made here from the unpacked IPSW (LOGO); without that file it
is HackiOS's mark with its word. Images with the Apple logo are for the owner's phone and stay out of Git, like the IPSW.

No device access.
"""
import argparse
import hashlib
import io
import json
from pathlib import Path
import runpy
import shutil
import struct
import subprocess
import sys
import zipfile
import zlib

ROOT = Path(__file__).resolve().parents[1]
PATCHES = ROOT / 'vendor/patches/xnu-uefi'
ZIP = ROOT / 'build/hackios-080/Darwin-OpenCore-TWRP-0.8.1.zip'
WORK = ROOT / 'build/xnu-uefi'
KIT = WORK / 'Darwin-OpenCore'
SOURCE = KIT / 'boot/opencore/Platform/OpenDuet'
SPLASH = ('Splash.h', 'Banner.h', 'Font.h', 'Mark.h')
LOGO = (ROOT / 'inputs/hakios/v68-272/image-tree-prune/System/Library/PrivateFrameworks/ProgressUI.framework'
        / 'apple-logo@3x~iphone.png')
LOGO_AT, LOGO_WIDE = (541, 740), 261  # on the right panel, where iOS has it (measured in a screenshot, HakiOS patch 0041)


def prepare(logo=LOGO):
    """build/xnu-uefi made anew from the pinned ZIP and the patches."""
    pin = json.loads((ROOT / 'sources.json').read_text())['hackios_uefi']
    if hashlib.sha256(ZIP.read_bytes()).hexdigest() != pin['sha256']:
        raise ValueError(f'{ZIP} is not the pinned {pin["asset"]} of {pin["ref"]}')
    if WORK.exists():
        shutil.rmtree(WORK)
    WORK.mkdir(parents=True)
    with zipfile.ZipFile(ZIP) as kit:
        kit.extractall(WORK, [name for name in kit.namelist() if name.startswith('Darwin-OpenCore/')])
    for patch in sorted(PATCHES.glob('*.patch')):
        subprocess.run(['patch', '-p1', '-s', '-f', '-d', str(KIT), '-i', str(patch)], check=True)
    if logo is not None and logo.exists():
        (SOURCE / 'Mark.h').write_text(logo_mark(logo))
    return SOURCE


def ordinary_png(data):
    """An iOS PNG (Apple's own kind: a CgBI chunk, no zlib frame, colours times alpha) as any program reads it. Its
    colours stay as they are, with red and blue in each other's place."""
    out, pixels, at = data[:8], b'', 8
    if data[12:16] != b'CgBI':
        return data

    def chunk(kind, body):
        return struct.pack('>I', len(body)) + kind + body + struct.pack('>I', zlib.crc32(kind + body))

    while at < len(data):
        size, kind = struct.unpack_from('>I4s', data, at)
        body, at = data[at + 8:at + 8 + size], at + 12 + size
        if kind == b'IHDR':
            out += chunk(kind, body)
        elif kind == b'IDAT':
            pixels += body
    return out + chunk(b'IDAT', zlib.compress(zlib.decompress(pixels, -15))) + chunk(b'IEND', b'')


def logo_values(logo):
    """LOGO as a mark's distance field, a cell for each pixel of the file: width, height, and the values."""
    import numpy
    from PIL import Image
    font = runpy.run_path(str(KIT / 'tools/mk-splashfont.py'))
    fine, edge = font['FINE'], 4
    image = Image.open(io.BytesIO(ordinary_png(logo.read_bytes()))).convert('RGBA').getchannel('A')    # (the logo is white)
    image = image.crop(image.point(lambda grey: 255 * (grey > 40)).getbbox())
    drawn = numpy.asarray(image.resize((image.width * fine, image.height * fine), Image.LANCZOS)) > 127
    values = font['field'](numpy.pad(drawn, edge * fine), font['WORD_STEP'])
    return values.shape[1], values.shape[0], bytes(values.flatten().tolist())


def logo_mark(logo):
    """Mark.h with LOGO as a mark that stands alone."""
    width, height, values = logo_values(logo)
    table = runpy.run_path(str(KIT / 'tools/mk-splashfont.py'))['table']
    return (f'/* made by tools/openduet.py from {logo.name} of an IPSW: not for Git */\n'
            f'#define MARK_WIDTH {width}\n#define MARK_HEIGHT {height}\n'
            f'#define MARK_PIXELS {LOGO_WIDE}\n#define MARK_LEFT {LOGO_AT[0]}\n#define MARK_TOP {LOGO_AT[1]}\n'
            'static const unsigned char mark[MARK_WIDTH * MARK_HEIGHT] = {\n'
            + table(list(values)) + '};\n')


def splash_headers(to, logo=LOGO):
    """The patched drawing routine for the pre-stage: Splash.h and what it includes."""
    source = prepare(logo)
    to.mkdir(exist_ok=True)
    for name in SPLASH:
        shutil.copyfile(source / name, to / name)


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--efi', type=Path, default=ROOT / 'build/hackios-080/duo-081/EFI')
    parser.add_argument('--out', type=Path, default=ROOT / 'build/hackios-080/duo-081-logo')
    args = parser.parse_args()
    efi, image = args.out.resolve() / 'EFI', args.out.resolve() / 'UEFI-duo.img'
    if efi == args.efi.resolve():
        parser.error('--out would replace the EFI folder it reads')
    prepare()
    if efi.exists():
        shutil.rmtree(efi)
    shutil.copytree(args.efi, efi)
    opencore = KIT / 'boot/opencore'
    subprocess.run([sys.executable, '-c', 'import sys; from pathlib import Path; from Library import OcDuetLib; '
                    'OcDuetLib.build(Path(sys.argv[1])); print("\\n".join(OcDuetLib.warnings))',
                    str(efi / 'OC/UEFI/OpenDuet.bin')], cwd=opencore, check=True)
    subprocess.run([sys.executable, '-m', 'Platform.OpenCore', 'uefi', str(efi), '-o', str(image)], cwd=opencore, check=True)
    print('OpenDuet SHA256:', hashlib.sha256((efi / 'OC/UEFI/OpenDuet.bin').read_bytes()).hexdigest())
    print('UEFI image:', image)


if __name__ == '__main__':
    try:
        main()
    except (ValueError, OSError, subprocess.CalledProcessError) as error:
        raise SystemExit(str(error))
