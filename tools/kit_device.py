"""adb and fastboot for exactly one phone. Its serial number is never shown, also not in what the programs say."""
import hashlib
import subprocess
import time

import kit_log

PLATFORM_TOOLS = 'brew install --cask android-platform-tools'
PAUSE = 2                                       # seconds between two looks
FASTBOOT_KEYS = ('switch the phone off (hold the power button until the screen is black), then hold Volume Down and the '
                 'power button until it says fastboot')


def _run(program, *args, timeout=60, out=subprocess.PIPE):
    try:
        done = subprocess.run([program, *map(str, args)], stdin=subprocess.DEVNULL, stdout=out, stderr=subprocess.PIPE,
                              timeout=timeout)
    except FileNotFoundError:
        raise ValueError(f'{program} is missing. Install it with: {PLATFORM_TOOLS}') from None
    except subprocess.TimeoutExpired:
        raise ValueError('The phone does not answer any more') from None
    return done.returncode, done.stdout or b'', done.stderr


def _listed(program, state):
    lines = _run(program, 'devices')[1].decode(errors='replace').splitlines()
    serials = [line.split()[0] for line in lines if line.split()[1:2] == [state]]
    if len(serials) > 1:
        raise ValueError(f'There are {len(serials)} phones. Connect one phone')
    return serials[0] if serials else None


def _checked(serial, result):
    code, out, err = result
    said = (out + err).decode(errors='replace').replace(serial, '<phone>')
    if code:
        raise ValueError('The phone said: ' + ' '.join(said.split('\n')[-4:]).strip())
    return said


def wait(find, seconds):
    """What FIND gives as soon as it gives something, or None after SECONDS."""
    end = time.monotonic() + seconds
    while not (found := find()) and time.monotonic() < end:
        time.sleep(PAUSE)
    return found


# ---- fastboot: the phone's own (ABL) and our loader's ----

def fastboot(serial, *args, timeout=60):
    return _checked(serial, _run('fastboot', '-s', serial, *args, timeout=timeout))


def variable(serial, name):
    """A fastboot variable, or '' when the phone does not know it."""
    try:
        code, out, err = _run('fastboot', '-s', serial, 'getvar', name, timeout=15)
    except ValueError:
        return ''
    lines = (out + err).decode(errors='replace').splitlines()
    return next((line.partition(':')[2].strip() for line in lines if line.startswith(name + ':')), '') if code == 0 else ''


def one(product):
    """The serial number of the one phone in fastboot, which has to be PRODUCT; None when there is none."""
    serial = _listed('fastboot', 'fastboot')
    said = serial and variable(serial, 'product')
    if not said:                                # none, or one that is just starting
        return None
    if said not in ('surfaceduo', 'xnuloader'):
        raise ValueError(f'The phone in fastboot is not a Surface Duo 1: it calls itself "{said}"')
    return serial if said == product else None


def present():
    """Whether a Surface Duo 1 can be spoken to: in its own fastboot, in our loader or in TWRP."""
    return bool(one('surfaceduo') or twrp() or one('xnuloader'))


def by_hand():
    print(f'The phone does not get into fastboot by itself. Please {FASTBOOT_KEYS}. This goes on when it is there.', flush=True)


def loader_log(serial, to):
    """Our loader's log, the running system's with it, into the file TO."""
    fastboot(serial, 'oem', 'log', timeout=30)
    fastboot(serial, 'get_staged', to, timeout=60)
    return to.read_bytes()


def to_fastboot(work, seconds):
    """The phone in its own fastboot, from TWRP or our loader when it is there. Its serial number."""
    serial = one('surfaceduo')
    if serial:
        return serial
    if twrp():
        _run('adb', '-s', twrp(), 'reboot', 'bootloader')
    elif loader := one('xnuloader'):
        stopped = False
        for _ in range(3):                      # a stop can get lost
            _run('fastboot', '-s', loader, 'oem', 'stop', timeout=15)
            stopped = wait(lambda: 'returned' in variable(loader, 'result') or 'nothing' in variable(loader, 'result'), 30)
            if stopped:
                break
        # Without this line of the kernel's the phone would start its recovery, out of reach.
        log = loader_log(loader, work / 'last-log.bin') if stopped else b''
        if any(b'written 0x4, reads 0x4' in line and not line.startswith(kit_log.KEPT) for line in log.split(b'\n')):
            fastboot(loader, 'reboot', timeout=15)
        else:
            by_hand()
            seconds = max(seconds, 600)
    else:
        raise ValueError(f'No phone in fastboot. Connect it, and {FASTBOOT_KEYS}')
    serial = wait(lambda: one('surfaceduo'), seconds)
    if not serial:
        raise ValueError('The phone did not come back in fastboot')
    return serial


# ---- TWRP, started from RAM ----

def twrp():
    return _listed('adb', 'recovery')


def _adb(*args, timeout=60, out=subprocess.PIPE):
    serial = twrp()
    if not serial:
        raise ValueError('TWRP does not answer any more')
    return serial, _run('adb', '-s', serial, *args, timeout=timeout, out=out)


def adb(*args, **options):
    return _checked(*_adb(*args, **options))


def shell(command, timeout=60):
    """What COMMAND says in TWRP. (Its exit code is asked for in the text: not every adbd passes it on.)"""
    serial, (_, out, err) = _adb('shell', f'({command}); echo "exit=$?"', timeout=timeout)
    text, _, code = out.decode(errors='replace').replace('\r', '').rpartition('exit=')
    if code.strip() != '0':
        said = (text + err.decode(errors='replace')).replace(serial, '<phone>').strip()
        raise ValueError(f'TWRP could not do this: {command}: {said or "no answer"}')
    return text.strip()


def sha256(what, timeout=600):
    """The SHA-256 of what the command WHAT gives in TWRP."""
    return shell(f'{what} | sha256sum', timeout).split()[0]


def read(name, to):
    """The whole partition NAME into the file TO."""
    with to.open('wb') as out:
        adb('exec-out', f'dd if=/dev/block/by-name/{name} bs=4194304 2>/dev/null', timeout=600, out=out)
    return to


def copy(name, to):
    """The same, whole and compared with the partition; its SHA-256."""
    read(name, to)
    # (dd's own complaints do not come through exec-out, and a checksum over the same half would agree)
    size, got = shell(f'blockdev --getsize64 /dev/block/by-name/{name}'), to.stat().st_size
    if not got or size != str(got):
        raise ValueError(f'The copy of {name} is not whole: {got} bytes of {size}')
    with to.open('rb') as f:
        digest = hashlib.file_digest(f, 'sha256').hexdigest()
    if sha256(f'dd if=/dev/block/by-name/{name} bs=4194304 2>/dev/null') != digest:
        raise ValueError(f'The copy of {name} differs from what is on the phone')
    return digest
