"""./duo without a command: the whole installation, from a Mac with nothing on it to iOS on the phone.

It looks what is done and does the rest, with the functions of the separate commands. It keeps no notes of its own, and what
is written on a phone is written by kit_install.py alone, after the word typed there.
"""
import os
from pathlib import Path
import shutil
import subprocess
import sys
import time

import kit_build
import kit_device
import kit_install

WARNINGS = '''Before you begin:

  - Everything on the phone will be erased: Android, apps, photos, messages. You are asked once more before that.
  - Microsoft's last update, 2022.902.48, has to be on the phone first. It cannot be installed any more afterwards.
  - The bootloader has to be unlocked. README.md says how; that erases the phone too.
  - There is no sound, Bluetooth, camera, calls or mobile data, and what you put on it is not protected.

It takes hours, most of it for a download of 16 GB. You can stop it with Ctrl-C at any question, and go on later.
'''


def ask(question):
    try:
        return input(question).strip().lower()
    except EOFError:
        raise ValueError('Nothing can be typed here any more') from None


# ---- the stages: whether one is done, and what does it ----

def command():
    return str(kit_build.ROOT / 'duo')          # (whole: who pasted the line in Terminal is not in the kit's folder)


def begun():
    return (kit_build.WORK / 'done').exists()


def begin():
    print(WARNINGS)
    ask('Press Enter to go on: ')


def phone_programs():
    return all(shutil.which(name) for name in ('adb', 'fastboot'))


def mac_ready():
    return phone_programs() and not kit_build.check_computer()


def ready_mac():
    names, phone = kit_build.missing(), not phone_programs()
    if names or phone:
        print(f'These programs are missing: {", ".join(names + ["adb and fastboot"] * phone)}.')
        if ask('Install them with Homebrew now? [y/N] ') not in ('y', 'yes'):
            raise ValueError('Nothing was installed')
        for some in ([names] if names else []) + ([['--cask', 'android-platform-tools']] if phone else []):
            if subprocess.run(['brew', 'install', *some]).returncode:
                raise ValueError('Homebrew could not install all of it. What it said is above')
    if problems := kit_build.check_computer():
        raise ValueError('\n'.join(problems))


def twrp_there():
    try:
        return bool(kit_install.find_twrp())
    except ValueError:
        return False


def twrp_from_downloads():
    """Copies TWRP to its place from Downloads, whatever it is called there. Whether it did."""
    pin = kit_install.twrp_pin()
    try:
        for path in (Path.home() / 'Downloads').iterdir():
            if path.is_file() and path.stat().st_size == pin['bytes'] and kit_build.digest(path) == pin['sha256']:
                part = kit_build.ROOT / (pin['file'] + '.part')
                shutil.copyfile(path, part)
                part.rename(kit_build.ROOT / pin['file'])
                return True
    except FileNotFoundError:                   # (no such folder, or a download that was renamed just now)
        pass
    return False


def other_twrps(but):
    """{name: bytes} of what else is called TWRP in Downloads: another version, or this one while it comes."""
    try:
        return {path.name: path.stat().st_size for path in (Path.home() / 'Downloads').iterdir()
                if 'twrp' in path.name.lower() and path.suffix in ('.img', '.zip') and path.name not in but}
    except OSError:
        return {}


def get_twrp():
    pin, readable = kit_install.twrp_pin(), True

    def there():
        nonlocal readable
        try:
            return readable and twrp_from_downloads() or twrp_there()
        except PermissionError:
            readable = False
            print(f'macOS does not let Terminal look into Downloads. Put {pin["file"]} beside duo yourself, in {kit_build.ROOT}.')
            return twrp_there()

    if there():
        return
    print(f'TWRP is not in the kit. Its page opens in your browser now: download {pin["file"]} there.\n  {pin["url"]}\n'
          'This goes on by itself when the file is in Downloads.', flush=True)
    subprocess.run(['open', pin['url']])
    named, before = set(), {}
    while not there():
        now = other_twrps(named)
        for name in [name for name, size in now.items() if size and size == before.get(name)]:      # (it does not grow any more)
            named.add(name)
            print(f'{name} is not the one this kit was tried with. It needs {pin["file"]}, {pin["bytes"]:,} bytes.', flush=True)
        before = now
        time.sleep(kit_device.PAUSE)


def look_at_phone():
    print(f'So that you do not download for hours for a phone that cannot take iOS: {kit_device.FASTBOOT_KEYS}, and connect it. '
          'Nothing is changed on it.')
    while ask('Press Enter when it is there, or type skip: ') != 'skip':
        if kit_device.present():
            return kit_install.look_only(command())
        print('No phone in fastboot is seen. Does it say fastboot, and does the cable carry data?')
    return 'skip'


def make_images():
    while True:
        try:
            return kit_build.build(after='')
        except kit_build.NoConnection as error:
            print(f'{error}.\nThis tries again in a minute, until you stop it with Ctrl-C.', flush=True)
            time.sleep(60)


def install():
    if not kit_device.present():
        print(f'Now the phone: {kit_device.FASTBOOT_KEYS}, connect it, and leave it connected until the end. '
              'If macOS asks whether the accessory may connect, allow it. This goes on when the phone is there.', flush=True)
        while not kit_device.present():
            time.sleep(kit_device.PAUSE)
    kit_install.guided(command())


STAGES = [
    ('before you begin', begun, begin),
    ('this Mac and its programs', mac_ready, ready_mac),
    ('TWRP, which starts the phone for the installation', twrp_there, get_twrp),
    ('a first look at the phone', begun, look_at_phone),           # (a build that has begun came after it)
    ('making the images: hours, most of it downloading', lambda: kit_build.finished(), make_images),
    ('installing', lambda: False, install)]


def guide():
    if not sys.stdin.isatty():
        raise ValueError('This asks you things, so it has to be run in Terminal itself')
    subprocess.Popen(['caffeinate', '-i', '-w', str(os.getpid())])          # the Mac stays awake until this ends
    marks = []
    for words, done, do in STAGES:
        if done():
            marks.append('done')
            continue
        print('\niOS 27.2 for a Surface Duo 1\n')
        for (name, _, _), mark in zip(STAGES, marks + ['now'] + [''] * len(STAGES)):
            print(f'  {f"[{mark:4}]":8}{name}')
        print(flush=True)
        marks.append(do() or 'done')
