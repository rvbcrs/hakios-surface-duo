#!/usr/bin/env python3
"""The files the Surface Duo's sensor DSP asks for, from the phone's own vendor image, for tools/hakios_ram.py --sensors.

    tools/prepare_sensor_files.py VENDOR_IMG        (a raw or sparse image of the vendor partition)

Local input, never in Git: Qualcomm's and Microsoft's. No device is touched. HakiOS serves what is under OUT at Android's
paths (build/hakios/drivers/board/fastrpc.c), and lists directories from OUT/manifest.
"""
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / 'inputs/hakios/epsilon-sensors'
DEBUGFS = shutil.which('debugfs') or '/opt/homebrew/opt/e2fsprogs/sbin/debugfs'
# What Android's kernel says of the phone, which the hub chooses its configuration by. The platform and the SoC are what
# the Duo's own configuration files (surfaceduo_*.json) are for; the others were not read from the phone: they decide
# only on the TXC light sensors of later units (platform_subtype_id 11 to 18), which nothing here uses.
SOC0 = {'hw_platform': 'Surface', 'soc_id': '339', 'platform_subtype': 'Unknown', 'platform_subtype_id': '0',
        'platform_version': '65536', 'revision': '2.0'}


def for_the_duo(config):
    """Whether the hub, on this phone, takes a configuration file: its "config" says which phones it is for."""
    wanted = config.get('config', {})
    return all(SOC0[key] in values if key in SOC0 else False for key, values in wanted.items())


def make(image, out=OUT):
    """OUT from IMAGE, a vendor partition."""
    out.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=out.parent) as work:
        work = Path(work)
        with image.open('rb') as f:
            sparse = f.read(4) == b'\x3a\xff\x26\xed'
        if sparse:
            subprocess.run(['simg2img', image, work / 'raw'], check=True)
            image = work / 'raw'
        subprocess.run([DEBUGFS, '-R', f'rdump /etc/sensors {work}', image], check=True, stderr=subprocess.DEVNULL)
        files = {f'sys/devices/soc0/{name}': (value + '\n').encode() for name, value in SOC0.items()}
        files['vendor/etc/sensors/sns_reg_config'] = (work / 'sensors/sns_reg_config').read_bytes()
        for path in sorted((work / 'sensors/config').glob('*.json')):
            # (the hub would read the others too, one by one over FastRPC, to find that they are not for it)
            if for_the_duo(json.loads(path.read_bytes())):
                files[f'vendor/etc/sensors/config/{path.name}'] = path.read_bytes()
    if not any('surfaceduo_lsm6dso' in name for name in files):
        raise ValueError(f'{image}: no surfaceduo_lsm6dso_*.json: not a Surface Duo\'s vendor image')
    shutil.rmtree(out, ignore_errors=True)
    for name, data in files.items():
        (out / name).parent.mkdir(parents=True, exist_ok=True)
        (out / name).write_bytes(data)
    (out / 'manifest').write_text(''.join(f'{name}\n' for name in sorted(files)))
    print(f'{out}: {len(files)} files')


def main():
    if len(sys.argv) != 2:
        raise SystemExit(__doc__)
    make(Path(sys.argv[1]))


if __name__ == '__main__':
    try:
        main()
    except ValueError as error:
        raise SystemExit(str(error))
