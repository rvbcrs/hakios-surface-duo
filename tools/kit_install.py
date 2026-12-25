"""duo install, update, restore, log and check: everything the kit does with a Surface Duo 1.

An installation is checked, backed up, and tried from RAM before the phone starts it by itself. Written are userdata and the boot partition of the slot in use, nothing else. Everything that can refuse does so before the
first write; after it, whatever goes wrong is said with the state the phone is in and what to do.
"""
import hashlib
import json
from pathlib import Path
import shutil
import subprocess
import sys
import time
import types

import kit_build
import kit_device
import kit_log
import kit_storage
import twrp_zip

ROOT = Path(__file__).resolve().parents[1]
BACKUP, LOGS = ROOT / 'backup', ROOT / 'logs'
PARTITIONS = ('boot_a', 'boot_b', 'persist', 'modemst1', 'modemst2', 'fsg', 'fsc', 'misc')
DATA_BLOCK = 3145728                            # where in userdata the volume with iOS's data begins (HakiOS's init)
OURS = b'iosduo.duet=1'                         # in the command line of every image of ours (tools/duet_stage.py)
WAIT = {'twrp': 120, 'loader': 90, 'lockscreen': 300, 'fastboot': 180}      # seconds
# The modem firmware the port has run with, by the SHA-256 of the partition's first so many bytes.
KNOWN_MODEM = {
    '8e4c1b91831d00195290851cc09070101bf9af00a3bb0afb7e64368db6c6c1ad': 142774272}     # Microsoft's update 2022.902.48


def twrp_pin():
    return kit_build.pins()['kit_twrp']


def _digest(path):
    with path.open('rb') as f:
        return hashlib.file_digest(f, 'sha256').hexdigest()


def _by_name(name):
    return f'/dev/block/by-name/{name}'


# ---- the steps; RUN carries what one finds to the next ----

def built(run):
    if not kit_build.finished():
        raise ValueError('There is nothing to install yet: run ./duo build first')
    if (kit_build.OUT / 'ios.img').stat().st_size > kit_storage.WRITE_FIRST * kit_storage.BLOCK:
        raise ValueError('out/ios.img is too large: it would reach into the place of iOS\'s data')


def find_twrp():
    pin = twrp_pin()
    path = kit_build.ROOT / pin['file']
    if not path.exists() or _digest(path) != pin['sha256']:
        raise ValueError(f'{path} is missing, or another version than the one this kit was tried with. '
                         f'Get {pin["file"]} from {pin["url"]} and put it there')
    return path


def identify(run):
    run.twrp = find_twrp()
    run.serial = kit_device.to_fastboot(kit_build.WORK, WAIT['fastboot'])
    if kit_device.variable(run.serial, 'unlocked') not in ('yes', 'true'):
        raise ValueError('The bootloader is locked. Unlocking it erases the phone: see README.md')
    run.slot = kit_device.variable(run.serial, 'current-slot').removeprefix('_')
    if run.slot not in ('a', 'b'):
        raise ValueError(f'The phone does not say which slot it uses ("{run.slot}")')
    if kit_device.variable(run.serial, 'battery-soc-ok') == 'no':
        raise ValueError('The battery is too low. Charge the phone first')


def _again(run):
    """The same phone in fastboot once more."""
    if kit_device.to_fastboot(kit_build.WORK, WAIT['fastboot']) != run.serial:
        raise ValueError('This is another phone than before')
    return run.serial


def start_twrp(run):
    kit_device.fastboot(_again(run), 'boot', run.twrp, timeout=120)
    if not kit_device.wait(kit_device.twrp, WAIT['twrp']):
        raise ValueError(f'TWRP did not start within {WAIT["twrp"]} seconds')
    time.sleep(3 * kit_device.PAUSE)            # (it answers before it is ready)
    said = kit_device.shell('getprop ro.product.device; getprop ro.boot.slot_suffix').split()
    if said != ['duo', f'_{run.slot}']:
        raise ValueError(f'TWRP says this is {" ".join(said)}, not a Surface Duo 1 on slot {run.slot}')


def _table():
    """The partition table of the disk userdata is on."""
    path = kit_build.WORK / 'phone/partition-table.bin'
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open('wb') as out:
        kit_device.adb('exec-out', f'disk=$(readlink -f {_by_name("userdata")} | sed "s/[0-9]*$//"); '
                                   f'dd if=$disk bs=4096 count={kit_storage.TABLE_BYTES // 4096} 2>/dev/null', out=out)
    return path.read_bytes()


def read_table(run):
    run.table = _table()


def read_phone(run):
    charge = kit_device.shell('cat /sys/class/power_supply/battery/capacity || true')
    if charge.isdigit() and int(charge) < 30:
        raise ValueError(f'The battery is at {charge} per cent. Charge the phone to 30 or more first')
    read_table(run)
    kit_storage.userdata_storage(run.table)
    known = any(kit_device.sha256(f'head -c {size} {_by_name(f"modem_{run.slot}")}') == digest
                for digest, size in KNOWN_MODEM.items())
    if not known and not getattr(run, 'other_firmware', False):
        raise ValueError('This phone has other modem firmware than the port was tried with. Install Microsoft\'s last update '
                         '(2022.902.48) first: that is not possible any more afterwards. To go on all the same: '
                         './duo install --other-firmware')


def back_up(run):
    day, number = time.strftime('%Y-%m-%d'), 1
    while (folder := BACKUP / (day if number == 1 else f'{day}-{number}')).exists():
        number += 1
    folder.mkdir(parents=True)
    sums = {f'{name}.img': kit_device.copy(name, folder / f'{name}.img') for name in PARTITIONS}
    (folder / 'partition-table.bin').write_bytes(run.table)
    sums['partition-table.bin'] = hashlib.sha256(run.table).hexdigest()
    (folder / 'SHA256SUMS').write_text(''.join(f'{digest}  {name}\n' for name, digest in sums.items()))
    run.boot = (folder / f'boot_{run.slot}.img').read_bytes()
    print(f'  The phone\'s own partitions are in {folder}. Keep them: they are the way back, and the calibration of its '
          'radio is in them. They hold this phone\'s own numbers and are not to be shared.')


def _pack(out, payload, *options):
    kit_build._run(f'pack-{out.name}', [
        sys.executable, kit_build.ROOT / 'tools/duet_stage.py', '--uefi-img', kit_build.WORK / 'UEFI-duo.img',
        '--firmware', kit_build.WORK / 'prestage.bin', '--resident', kit_build.WORK / 'flashboot.apfs',
        '--payload', payload, '--out', out, *options])


def make_images(table, boot, slot):
    """The image that starts from RAM over USB, and the ZIP for the boot partition, for the phone with this partition TABLE
    and what is in its boot partition now."""
    folder = kit_build.WORK / 'phone'
    folder.mkdir(parents=True, exist_ok=True)
    payload = folder / 'ios.payload'
    payload.write_bytes(kit_storage.fill_payload((kit_build.WORK / 'ios.payload').read_bytes(), kit_storage.userdata_storage(table)))
    _pack(folder / 'usb', payload, '--boot-args', 'reboot_to=bootloader')
    _pack(folder / 'standalone', payload, '--one-shot')
    at = kit_storage.partitions(table)['userdata'].entry_at
    archive = kit_build.OUT / 'iOSDUO.zip'
    twrp_zip.make(folder / 'standalone', archive, slot, kit_storage.record_at(boot),
                  (at, hashlib.sha256(table[at:at + 128]).hexdigest()))
    return folder / 'usb/boot.img', archive


def _whose(run):
    return hashlib.sha256(run.serial.encode()).hexdigest()


def images(run):
    whose = kit_build.WORK / 'phone/whose'
    whose.unlink(missing_ok=True)
    run.usb, run.zip = make_images(run.table, run.boot, run.slot)
    whose.write_text(_whose(run))               # ./duo log starts the first of the two again, on this phone alone


def ask(run):
    print('\n  Now Android and everything on the phone will be erased: apps, photos, messages, all of it.\n'
          '  What you want to keep has to be somewhere else already. The copies made here have none of that in them.\n')
    _word('ERASE')


def _word(word):
    try:
        said = input(f'  Type {word} to go on: ')
    except EOFError:
        said = ''
    if said.strip() != word:
        raise ValueError(f'{word} was not typed')


def clear_data(run):
    """Without its first blocks a data volume of an earlier installation is none, and iOS makes a new one."""
    run.written = 'userdata'
    kit_device.shell(f'dd if=/dev/zero of={_by_name("userdata")} bs=4096 seek={DATA_BLOCK} count=256 conv=notrunc 2>/dev/null; '
                     'sync; echo 3 > /proc/sys/vm/drop_caches 2>/dev/null || true')
    if kit_device.sha256(f'dd if={_by_name("userdata")} bs=4096 skip={DATA_BLOCK} count=256 2>/dev/null') != \
            hashlib.sha256(bytes(1 << 20)).hexdigest():
        raise ValueError('userdata reads back differently from what was written')


def write_system(run):
    serial = _again(run)
    run.written = 'userdata'
    kit_device.fastboot(serial, 'flash', 'userdata', kit_build.OUT / 'ios.img', timeout=1800)
    run.written = 'system'


def _start_usb(run):
    """iOS from RAM over USB: the loader, and how far its log came."""
    kit_device.fastboot(_again(run), 'boot', run.usb, timeout=120)
    loader = kit_device.wait(lambda: kit_device.one('xnuloader'), WAIT['loader'])
    if not loader:
        raise ValueError(f'The start image did not answer over USB within {WAIT["loader"]} seconds')
    kit_device.fastboot(loader, 'oem', 'run', timeout=30)
    log, end = b'', time.monotonic() + WAIT['lockscreen']
    while kit_log.reached(log) != 'lockscreen' and time.monotonic() < end:
        time.sleep(5 * kit_device.PAUSE)
        try:
            log = kit_device.loader_log(loader, kit_build.WORK / 'last-log.bin')
        except ValueError:
            pass                                # (busy; asked again until the time is over)
    return log


def save_log(log, serial):
    LOGS.mkdir(parents=True, exist_ok=True)
    path = LOGS / f'{time.strftime("%Y-%m-%d-%H%M%S")}.txt'
    path.write_bytes(kit_log.clean(log).replace(serial.encode(), b'<serial>'))
    return path


def try_from_ram(run):
    print('  This takes up to five minutes. The phone shows the Apple logo, then the lock screen.')
    log = _start_usb(run)
    far = kit_log.reached(log)
    if far != 'lockscreen':
        print(f'  It came as far as: {far}. The log is {save_log(log, run.serial)}')
    _again(run)
    if far != 'lockscreen':
        raise ValueError('iOS did not reach its lock screen. Where the log of it is, is said above')


def write_boot(run):
    start_twrp(run)
    if _table() != run.table:
        raise ValueError('This is another phone than before')
    kit_device.adb('push', run.zip, '/tmp/iOSDUO.zip', timeout=120)
    if kit_device.sha256('cat /tmp/iOSDUO.zip') != _digest(run.zip):
        raise ValueError('The ZIP did not reach the phone whole')
    before, run.written = run.written, 'boot'
    said = kit_device.adb('shell', 'twrp install /tmp/iOSDUO.zip', timeout=300)
    if 'written and read back the same' not in said:
        if 'is as it was' in said or 'Nothing was written' in said:
            run.written = before
        raise ValueError('TWRP did not install the ZIP: ' + ' '.join(line.strip() for line in said.splitlines() if '!' in line))
    image = kit_build.WORK / 'phone/standalone/boot.img'
    record = kit_storage.record_at(run.boot)
    boot = _by_name(f'boot_{run.slot}')
    if (kit_device.sha256(f'head -c {image.stat().st_size} {boot}') != _digest(image) or
            kit_device.sha256(f'tail -c +{record + 1} {boot}') != hashlib.sha256(run.boot[record:]).hexdigest()):
        raise ValueError(f'boot_{run.slot} reads back differently')
    run.written = 'done'
    kit_device.adb('reboot')
    print('\nDone. The phone restarts into iOS now, and does so by itself from here on.')


def look(run):
    built(run)
    identify(run)


INSTALL = [
    ('looking at the phone', look), ('starting TWRP from RAM', start_twrp), ('reading its partitions', read_phone),
    ('copying what is the phone\'s own', back_up), ('making the images for this phone', images), ('asking you', ask),
    ('clearing old data', clear_data), ('writing iOS to userdata, some minutes', write_system),
    ('starting iOS once from RAM', try_from_ram), ('writing the boot partition', write_boot)]
# What to say when a step does not finish, by how far the writing had come.
AGAIN = '\nTo try again, {keys}, and run: {command}'
HALF = ('{boot} may be half written, and the phone does not start with it then. Leave the phone on: TWRP runs from its memory and '
        'needs nothing of {boot}. See that the cable is in, and run: {command}\n'
        'Only if the phone is off or does not answer any more: {keys}. That works without {boot} as well. Then run the same.')
STATE = {
    None: 'Nothing was written to the phone.' + AGAIN,
    'userdata': 'Android\'s data is gone from the phone. Its boot partitions are as they were.' + AGAIN,
    'system': 'iOS is on userdata, and Android\'s data is gone. The boot partitions are as they were.' + AGAIN,
    'boot': HALF + '\nIf it goes wrong once more: ./duo restore puts back what was in it before iOS.',
    'done': '{boot} is written and checked, and only the restart did not come. Hold the power button until the phone restarts.'}


def _go(steps, command, state=STATE, run=None, before=0, total=None, **options):
    """STEPS one after the other. They can be the rest of a longer row: of TOTAL, with BEFORE done by RUN already."""
    run, total = run or types.SimpleNamespace(written=None, **options), total or len(steps)
    for number, (words, step) in enumerate(steps, before + 1):
        print(f'{number} of {total}: {words}', flush=True)
        try:
            step(run)
        except (Exception, KeyboardInterrupt) as error:     # (all of them: a fault of ours is no reason to leave the phone unsaid)
            why = str(error) if isinstance(error, (ValueError, OSError, subprocess.SubprocessError)) else \
                'stopped by you' if isinstance(error, KeyboardInterrupt) else f'{type(error).__name__}: {error}'
            now = state[run.written].format(boot=f'boot_{getattr(run, "slot", "")}', command=command, keys=kit_device.FASTBOOT_KEYS)
            raise ValueError(f'Step {number} of {total}, {words}, did not finish: {why}.\n{now}') from error
    return run


def install(other_firmware=False):
    _go(INSTALL, './duo install' + (' --other-firmware' if other_firmware else ''), other_firmware=other_firmware)


# ---- update ----

def has_ios():
    return kit_device.shell(f'dd if={_by_name("userdata")} bs=4096 count=1 2>/dev/null | '
                            'dd bs=1 skip=32 count=4 2>/dev/null || true') == 'NXSB'


def look_at_system(run):
    """Whether iOS is on the phone, and whether it is the one built here."""
    if not has_ios():
        raise ValueError('There is no iOS on this phone to update. ./duo install puts it there')
    image = kit_build.OUT / 'ios.img'
    run.same = kit_device.sha256(f'head -c {image.stat().st_size} {_by_name("userdata")}') == _digest(image)


def ask_update(run):
    print('\n  ' + ('iOS itself is the same as on the phone; only what starts it is new.' if run.same else
                    'iOS on the phone is written anew, and the one that is on it now cannot be put back.') +
          ' Your data on it stays.\n')
    _word('UPDATE')


def update_system(run):
    if run.same:
        print('  the same as on the phone: not written')
    else:
        write_system(run)


UPDATE = [
    ('looking at the phone', look), ('starting TWRP from RAM', start_twrp), ('reading its partitions', read_phone),
    ('looking at the iOS on it', look_at_system), ('copying what is the phone\'s own', back_up),
    ('making the images for this phone', images), ('asking you', ask_update),
    ('writing iOS to userdata', update_system), ('starting iOS once from RAM', try_from_ram),
    ('writing the boot partition', write_boot)]


UPDATE_STATE = {
    **STATE, 'userdata': 'iOS on the phone may be half written, and does not start then. Your data on it is as it was.' + AGAIN,
    'system': 'The new iOS is on the phone, and the one before it cannot be put back. Your data and the boot partitions are as '
              'they were.' + AGAIN}


def update():
    # (Whatever modem firmware iOS was installed over: Microsoft's update cannot be put under it any more.)
    _go(UPDATE, './duo update', UPDATE_STATE, other_firmware=True)


# ---- the guide's way: one of the two, by what is on the phone ----

def choose(run):
    run.update = False
    if not has_ios():
        return
    print('\n  There is iOS on this phone already.\n'
          '    1  bring it up to date: your data on it stays\n'
          '    2  install it anew: everything on it is erased. Also when an installation stopped halfway\n')
    try:
        said = input('  Type 1 or 2: ').strip()
    except EOFError:
        said = ''
    if said not in ('1', '2'):
        raise ValueError('neither 1 nor 2 was typed')
    run.update = run.other_firmware = said == '1'


def guided(command):
    """A whole installation or update of the phone that is there."""
    total = len(INSTALL) + 1                    # (UPDATE has as many, and begins with the same two)
    run = _go([*INSTALL[:2], ('looking for iOS on it', choose)], command, total=total)
    steps, state = (UPDATE, UPDATE_STATE) if run.update else (INSTALL, STATE)
    _go(steps[2:], command, state, run, before=3, total=total)


# ---- restore ----

def find_backup(run):
    """The first good copy of this phone's boot partition from before iOS was on it. (A later one can be of a boot partition
    that was half written; a newer Android than the first copy's does not exist.)"""
    damaged = ''
    for table in sorted(BACKUP.glob('*/partition-table.bin'), key=lambda path: path.stat().st_mtime):
        image = table.with_name(f'boot_{run.slot}.img')
        if table.read_bytes() != run.table or not image.exists() or OURS in image.read_bytes()[:4096]:
            continue
        sums = table.with_name('SHA256SUMS')
        if not sums.exists() or f'{_digest(image)}  {image.name}' not in sums.read_text().splitlines():
            damaged += f'. {image} is not what its SHA256SUMS says: it is damaged'
            continue
        run.image = image
        print(f'  {image}')
        return
    raise ValueError(f'There is no backup of this phone\'s boot_{run.slot} in {BACKUP}{damaged}')


def ask_restore(run):
    print('\n  The boot partition gets back what was in it before iOS. The iOS on the phone does not start any more then.\n')
    _word('RESTORE')


def write_back(run):
    boot, size, digest = _by_name(f'boot_{run.slot}'), run.image.stat().st_size, _digest(run.image)
    kit_device.adb('push', run.image, '/tmp/boot-before.img', timeout=120)
    if kit_device.sha256('cat /tmp/boot-before.img') != digest or \
            int(kit_device.shell(f'dd if={boot} bs=4194304 2>/dev/null | wc -c')) != size:
        raise ValueError('The copy did not reach the phone whole, or is not as long as the partition')
    run.written = 'boot'
    kit_device.shell(f'blockdev --setrw {boot} 2>/dev/null; dd if=/tmp/boot-before.img of={boot} bs=4194304 conv=notrunc '
                     '2>/dev/null; sync; echo 3 > /proc/sys/vm/drop_caches 2>/dev/null || true', timeout=120)
    if kit_device.sha256(f'dd if={boot} bs=4194304 2>/dev/null') != digest:
        raise ValueError(f'boot_{run.slot} reads back differently')
    run.written = 'done'
    kit_device.adb('reboot')
    print("""
Done: the boot partition is as it was before iOS. Android itself was never touched, but its data is gone and iOS is where
they were, so Android has to begin anew: the phone starts its recovery, or shows an error. In the recovery choose
"Factory data reset". Where that does not help, Microsoft has the whole phone as a recovery image:
https://support.microsoft.com/en-us/surface/recover-surface-duo-if-it-won-t-start""")


RESTORE = [
    ('looking at the phone', identify), ('starting TWRP from RAM', start_twrp), ('reading its partition table', read_table),
    ('looking for the copy of its boot partition', find_backup), ('asking you', ask_restore),
    ('writing it back', write_back)]


def restore():
    _go(RESTORE, './duo restore', {**STATE, 'boot': HALF})


# ---- log and check ----

def make_log(run):
    run.usb, whose = kit_build.WORK / 'phone/usb/boot.img', kit_build.WORK / 'phone/whose'
    if not run.usb.exists() or not whose.exists() or whose.read_text() != _whose(run):
        raise ValueError('There is no start image for this phone here. ./duo install or ./duo update makes it')
    log = _start_usb(run)
    far = kit_log.reached(log)
    print(f'  iOS came as far as: {far}. Do now on the phone what goes wrong, if it is that far.')
    try:
        input('  Press Enter to save the log: ')
    except EOFError:
        pass
    loader = kit_device.one('xnuloader')
    try:
        if loader:
            log = kit_device.loader_log(loader, kit_build.WORK / 'last-log.bin')
    except ValueError:
        loader = None
    if not loader:
        print('  The phone does not answer any more: it restarted by itself, or the cable is out. This is the log from before that.')
    print(f'  The log is {save_log(log, run.serial)}. Network names, addresses, serial numbers and places are taken out by '
          'their shape: read it before you post it.')
    if loader:
        kit_device.fastboot(_again(run), 'reboot')


def log():
    _go([('looking at the phone', identify), ('starting iOS from RAM', make_log)], './duo log')


def look_only(command):
    """Whether the phone in fastboot can take iOS. Writes nothing, and restarts it."""
    _go([('looking at the phone', identify), ('starting TWRP from RAM', start_twrp), ('reading its partitions', read_phone)], command)
    kit_device.adb('reboot')
    print('This phone can take iOS. It restarts now.')


def check():
    problems = kit_build.check_computer()
    try:
        find_twrp()
    except ValueError as error:
        problems.append(f'{error}.')
    tools = [name for name in ('adb', 'fastboot') if not shutil.which(name)]
    if tools:
        problems.append(f'Missing: {" and ".join(tools)}. Install them with: {kit_device.PLATFORM_TOOLS}')
    print('\n'.join(problems) or 'This computer is ready.')
    if tools:
        pass                                    # (without them the phone cannot be asked)
    elif kit_device.one('surfaceduo'):
        look_only('./duo check')
    else:
        print(f'To have the phone looked at as well: {kit_device.FASTBOOT_KEYS}, connect it, and run ./duo check again.')
    if problems:
        raise ValueError('First put right what is said above.')
