#!/usr/bin/env python3
"""A Surface Duo 1 made of files, for tests/test_kit_install.py: on the PATH as both adb and fastboot.

FAKE_PHONE is its folder: phone.json (what mode it is in and what is wrong with it), part/ with a file for each
partition, and calls and writes, what was asked of it and which partitions were written. What a shell in TWRP is asked
runs here in sh, with part/ for /dev/block/by-name and tmp/ for /tmp.
"""
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import zipfile

HOME = Path(os.environ['FAKE_PHONE'])
STATE = HOME / 'phone.json'
phone = json.loads(STATE.read_text())
program, args = Path(sys.argv[0]).name, sys.argv[1:]
with (HOME / 'calls').open('a') as calls:
    calls.write(f'{phone["mode"]} {program} {" ".join(args)}\n')


def become(**changes):
    phone.update(changes)
    STATE.write_text(json.dumps(phone))


def fail(message):
    print(message, file=sys.stderr)
    raise SystemExit(1)


def wrote(name):
    with (HOME / 'writes').open('a') as writes:
        writes.write(name + '\n')


LOG = b'''Darwin Kernel Version 27.2.0
com.apple.xpc.launchd| hello
wifid[80]: joined SSID MyOwnNetwork
reboot_to: SOFT_RB_SPARE (0x88f, channel 249) was 0, %s
Duo SpringBoard[44]: up, the phone is %s, serialnumber: %s
'''

if args == ['devices']:
    here = {'fastboot': ('abl', 'loader'), 'adb': ('twrp',)}[program]
    if program == 'adb':
        print('List of devices attached')
    for i in range(phone['devices'] if phone['mode'] in here else 0):
        print(f'{phone["serial"]}{i or ""}\t{"fastboot" if program == "fastboot" else "recovery"}')
    raise SystemExit
if args[0] != '-s' or args[1] != phone['serial']:
    fail(f'{program}: more than one device or a wrong one')
args = args[2:]

if program == 'fastboot' and phone['mode'] == 'abl':
    if args[0] == 'getvar':
        if args[1] not in phone['vars']:
            fail(f'getvar:{args[1]} FAILED (remote: \'GetVar Variable Not found\')')
        fail_text = f'{args[1]}: {phone["vars"][args[1]]}\nFinished. Total time: 0.000s'
        print(fail_text, file=sys.stderr)
    elif args[0] == 'boot':
        image = Path(args[1]).read_bytes()
        if image == b'TWRP':
            become(mode='twrp' if phone['twrp'] else 'gone')
        else:
            become(mode='loader', result='nothing runs')
    elif args == ['reboot']:
        become(mode='ios')
    elif args[:2] == ['flash', 'userdata']:
        if phone['gone_in_flash']:
            become(mode='gone', gone_in_flash=False)
            fail(f'FAILED (Status read failed (Device not configured)) {phone["serial"]}')
        with (HOME / 'part/userdata').open('r+b') as data:
            data.write(Path(args[2]).read_bytes())
        wrote('userdata')
        become(serial=phone['serial_after_flash'] or phone['serial'])
    else:
        fail(f'ABL does not know {args}')
elif program == 'fastboot' and phone['mode'] == 'loader':
    if args == ['getvar', 'product']:
        print('product: xnuloader', file=sys.stderr)
    elif args == ['getvar', 'result']:
        print(f'result: {phone["result"]}', file=sys.stderr)
    elif args == ['oem', 'run']:
        become(result='running')
    elif args == ['oem', 'stop']:
        become(result='returned 0')
    elif args == ['oem', 'log']:
        pass
    elif args[0] == 'get_staged':
        text = LOG % (b'written 0x4, reads 0x4' if phone['read_back'] else b'nothing written', phone['serial'].encode(),
                      phone['serial'].encode())
        Path(args[1]).write_bytes(text + (b'hakios: the boot logo goes, the wallpaper is there\n' if phone['lockscreen'] else b''))
    elif args == ['reboot']:
        become(mode='abl' if phone['read_back'] else 'gone')
    else:
        fail(f'The loader does not know {args}')
elif program == 'adb' and phone['mode'] == 'twrp':
    def here(text):
        return text.replace('/dev/block/by-name/', f'{HOME}/part/').replace('/tmp/', f'{HOME}/tmp/')

    if args[0] in ('shell', 'exec-out'):
        for name in re.findall(r'of=/dev/block/by-name/(\w+)', args[1]):
            wrote(name)
        if args[1].startswith('twrp install '):
            slot = phone['vars']['current-slot']
            if phone['gone_in_zip']:
                become(mode='gone', gone_in_zip=False)
                wrote(f'boot_{slot}')
                fail('error: closed')
            with zipfile.ZipFile(here(args[1]).split()[2]) as archive:
                with (HOME / f'part/boot_{slot}').open('r+b') as boot:
                    boot.write(archive.read('boot.img') if phone['zip_works'] else b'half')
            wrote(f'boot_{slot}')
            print('Done: written and read back the same.' if phone['zip_works'] else f'! boot_{slot} is as it was.')
            raise SystemExit
        script = f'''getprop() {{ case $1 in ro.product.device) echo duo;; ro.boot.slot_suffix) echo _{phone["vars"]["current-slot"]};; esac; }}
cat() {{ case $1 in */capacity) echo {phone["battery"]};; *) command cat "$@";; esac; }}
blockdev() {{ [ "$1" != --getsize64 ] || {{ [ -e "$2" ] && echo $(($(wc -c < "$2"))); }}; }}
''' + here(args[1])
        code = subprocess.run(['/bin/sh', '-c', script]).returncode
        raise SystemExit(code if args[0] == 'shell' else 0)     # (exec-out says 0 whatever the command did)
    if args[0] == 'push':
        shutil.copyfile(args[1], here(args[2]) if not args[2].endswith('/') else here(args[2]) + Path(args[1]).name)
    elif args == ['reboot', 'bootloader']:
        become(mode='abl')
    elif args == ['reboot']:
        become(mode='ios')
    else:
        fail(f'TWRP does not know {args}')
else:
    fail(f'error: device \'{phone["serial"]}\' not found')
