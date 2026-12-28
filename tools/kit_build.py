"""duo build: iOS from Apple and the maker's files from Microsoft and WOA-Project, made into what duo install writes.

Eight steps, each done once. build/kit/done/NAME has the hash of what went into a step and into those before it, so a
build that was interrupted goes on where it was, and another version of the kit does again only what it has to.

Out of it come out/ios.img (for userdata) and, in build/kit, the start's parts: ios.payload and flashboot.apfs, with no
phone's numbers in them yet, prestage.bin and UEFI-duo.img. Nothing here looks for a phone.
"""
import hashlib
import http.client
import json
import os
from pathlib import Path
import platform
import plistlib
import shutil
import struct
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
import zipfile

ROOT = Path(__file__).resolve().parents[1]
KIT = ROOT / 'kit'                              # ours, made by tools/kit_release.py
WORK = ROOT / 'build/kit'
OUT = ROOT / 'out'
DOWNLOADS = ROOT / '.cache/downloads'
HAKIOS = ROOT / 'build/hakios'
IOS = ROOT / 'inputs/hakios/v68-272'            # a volume of its own: iOS has names that differ only in their capitals
GPU_FIRMWARE, WIFI_BOARD = ROOT / '.cache/duo1-gpu-firmware', ROOT / '.cache/duo1-wifi/bdwlan.bin'    # (hakios_ram.py's)
BREW = Path('/opt/homebrew')
TOOLS = {                                       # Homebrew's name for it, and what has to be there
    'bash': BREW / 'bin/bash', 'coreutils': BREW / 'opt/coreutils/libexec/gnubin/stat',
    'gnu-sed': BREW / 'opt/gnu-sed/libexec/gnubin/sed', 'grep': BREW / 'opt/grep/libexec/gnubin/grep',
    'findutils': BREW / 'opt/findutils/libexec/gnubin/find', 'gnu-tar': BREW / 'opt/gnu-tar/libexec/gnubin/tar',
    'python@3.12': BREW / 'opt/python@3.12/libexec/bin/python3', 'sevenzip': BREW / 'bin/7zz',
    'blacktop/tap/ipsw': BREW / 'bin/ipsw', 'ldid': BREW / 'bin/ldid', 'e2fsprogs': BREW / 'opt/e2fsprogs/sbin/debugfs'}
TRIED_MACOS = '27.3'                            # the only one a whole build has run on
# What each step adds to the disk, in GB, at most.
ROOM = {'ipsw': 14, 'update': 4, 'drivers': 0, 'unpack': 40, 'cache': 0, 'small': 0, 'system': 7, 'prestage': 0}
# The checksum iOS's cryptography library has of itself, and the one it computes after pacstrip (docs/hakios-epsilon.md)
FIPS = ('E6A6DC54E9934AA7FC0170C88B1F1A51A1F30F0F5142C2D4A04506CC2A099CCE',
        'E7F1C94AC4B9EF8D0EAC125E5EBF8270BC569E4D741CF0F77FD2FDE5F7FADDF6')
PAYLOAD = ('--flash', '--duo', 'both', '--duo-system', '--gpu', '--metal', '--modem', '10', '--wifi', '--keep-data',
           '--sensors', '--audio', '--bluetooth', '--storage-later', '--boot-arg', 'metal_procs=InputUI', '--boot-arg', 'var_apfs=1')
TRIES, PAUSE = 6, 5                             # answers without a byte in them before giving up; seconds between two


class NoConnection(ValueError):
    """A download that stopped coming. The same again, later, may work."""


def pins():
    return json.loads((ROOT / 'sources.json').read_text())


def cut_images():
    """What tools/kit_release.py left out of the images, and where each file of it comes from."""
    return json.loads((KIT / 'images.json').read_text())


def digest(path):
    with path.open('rb') as f:
        return hashlib.file_digest(f, 'sha256').hexdigest()


def download(url, to, size, sha256):
    """URL into the file TO, going on where an earlier try stopped. TO is there only when it is the right file."""
    if to.exists():
        if to.stat().st_size == size and digest(to) == sha256:
            return
        to.unlink()
    to.parent.mkdir(parents=True, exist_ok=True)
    part, idle, said, error = to.with_name(to.name + '.part'), 0, 0, 'the connection was closed'
    part.touch()
    while (have := part.stat().st_size) < size:
        try:
            request = urllib.request.Request(url, headers={'Range': f'bytes={have}-'} if have else {})
            with urllib.request.urlopen(request, timeout=60) as answer, part.open('ab') as out:
                if have and answer.status != 206:
                    out.truncate(0)                         # it sends the whole file again
                while block := answer.read(1 << 20):
                    out.write(block)
                    if size > 100 << 20 and time.monotonic() - said > 5:
                        said = time.monotonic()
                        print(f'  {to.name}: {out.tell() / 1e9:.1f} of {size / 1e9:.1f} GB', flush=True)
        except (OSError, http.client.HTTPException) as failure:
            error = failure
        idle = 0 if part.stat().st_size > have else idle + 1
        if idle == TRIES:
            refused = isinstance(error, urllib.error.HTTPError) and error.code < 500
            raise (ValueError if refused else NoConnection)(
                f'{url} does not come ({error}). Is the computer online? Then run the same command again: it goes on from here')
        if idle:
            time.sleep(PAUSE)
    if part.stat().st_size != size or digest(part) != sha256:
        part.unlink()
        raise ValueError(f'{url} is not the file this kit was made for (its length or its SHA-256 differs); it was removed')
    part.rename(to)


def _links():
    """Whether the disk of the kit knows links, which the build makes many of."""
    with tempfile.TemporaryDirectory(dir=ROOT) as folder:
        try:
            Path(folder, 'file').touch()
            os.symlink('file', Path(folder, 'symbolic'))
            os.link(Path(folder, 'file'), Path(folder, 'hard'))
        except OSError:
            return False
    return True


def _there(step):
    """What a step that was cut off has on the disk already, in GB: it goes on with it, or writes over it."""
    paths = {'ipsw': DOWNLOADS.glob('*.ipsw*'), 'update': DOWNLOADS.glob('*.zip*'), 'unpack': _bundle().rglob('*')}.get(step, [])
    return sum(path.stat().st_size for path in paths if path.is_file()) >> 30


def missing():
    """The programs of TOOLS that are not here, by the names Homebrew has for them."""
    return [name for name, path in TOOLS.items() if not Path(path).exists()]


def check_computer():
    """What keeps this computer from building, in words; an empty list when nothing does."""
    problems = []
    if platform.system() != 'Darwin' or platform.machine() != 'arm64':
        problems.append('This kit needs a Mac with an Apple chip.')
    elif ' ' in str(ROOT):
        problems.append(f'The kit is in a folder with a space in its name ({ROOT}). Move it to one without.')
    # A program with this mark waits for a window of macOS that says it cannot be opened.
    elif subprocess.run(['/usr/bin/xattr', '-p', 'com.apple.quarantine', KIT / 'prebuilt/pacstrip'], capture_output=True).stdout:
        problems.append('macOS keeps the kit\'s two programs from running, because a browser fetched them. Allow them with: '
                        f'xattr -dr com.apple.quarantine {ROOT}')
    if int((platform.mac_ver()[0] or '99').split('.')[0]) < int(TRIED_MACOS.split('.')[0]):
        print(f'This kit was tried on macOS {TRIED_MACOS} alone, and this is {platform.mac_ver()[0]}. It may work; if "unpack" '
              'or "cache" fails, that is the likely reason.', flush=True)
    if not _links():
        problems.append(f'The disk {ROOT} is on knows no links (exFAT does not). Move the kit to one in macOS\'s own format, APFS.')
    if names := missing():
        problems.append(f'Programs are missing. Install them with: brew install {" ".join(names)}')
    needed = sum(max(0, gb - _there(name)) for name, gb in ROOM.items() if not (WORK / 'done' / name).exists())
    free = shutil.disk_usage(ROOT).free >> 30
    if free < needed:
        problems.append(f'The disk has {free} GB free, and the build needs {needed} GB.')
    return problems


def _hash(what):
    """The hash of one input: a path under ROOT (a file, or all in a folder), or a function that gives the value."""
    if callable(what):
        return hashlib.sha256(json.dumps(what(), sort_keys=True).encode()).hexdigest()
    path = ROOT / what
    if not path.exists():
        raise ValueError(f'{path} is missing: unpack the kit again')
    if path.is_file():
        return digest(path)
    files = sorted(f for f in path.rglob('*') if f.is_file() and '__pycache__' not in f.parts and f.name != '.DS_Store')
    return hashlib.sha256(''.join(f'{f.relative_to(path)} {digest(f)}\n' for f in files).encode()).hexdigest()


def keys():
    """(step, what it was made from): the inputs of the step and of all before it, as one hash."""
    key = ''
    for name, _ in STEPS:
        key = hashlib.sha256('\n'.join([key, name, *map(_hash, INPUTS[name])]).encode()).hexdigest()
        yield name, key


def build(after=' Next: ./duo install'):
    if not _bundle().exists() and not finished():
        (WORK / 'done/unpack').unlink(missing_ok=True)      # (its 34 GB were thrown away, and a step needs them)
    problems = check_computer()
    if problems:
        raise ValueError('\n'.join(problems))
    done = WORK / 'done'
    done.mkdir(parents=True, exist_ok=True)
    for number, ((name, step), (_, key)) in enumerate(zip(STEPS, keys()), 1):
        mark = done / name
        if mark.exists() and mark.read_text() == key:
            print(f'{number}/{len(STEPS)} {name}: done before', flush=True)
            continue
        print(f'{number}/{len(STEPS)} {name}: {(step.__doc__ or "").strip()}', flush=True)
        for later, _ in STEPS[number - 1:]:                 # (what they made is of another build from here on)
            (done / later).unlink(missing_ok=True)
        step()
        mark.write_text(key)
    print(f'Done: {OUT / "ios.img"}.{after}')


def finished():
    """Whether the images are there, and of this very kit."""
    def made(name, key):
        mark = WORK / 'done' / name
        return mark.exists() and mark.read_text() == key
    return (OUT / 'ios.img').exists() and all(made(*step) for step in keys())


def _run(name, command, **environment):
    """COMMAND with its output in build/kit/log/NAME.txt; what it said last, when it fails."""
    log = WORK / f'log/{name}.txt'
    log.parent.mkdir(parents=True, exist_ok=True)
    with log.open('w') as out:
        code = subprocess.run([str(word) for word in command], stdout=out, stderr=subprocess.STDOUT, cwd=ROOT,
                              env=dict(os.environ, **{key: str(value) for key, value in environment.items()})).returncode
    if code:
        last = '\n'.join(log.read_text(errors='replace').splitlines()[-8:])
        raise ValueError(f'{name} failed:\n{last}\nAll of it is in {log}')


def _script(name, script, *arguments, gnu_sed=True, **environment):
    """One of HakiOS's shell scripts, with the programs of Linux it is written for before the Mac's own."""
    before = '' if gnu_sed else 'PATH=$(echo "$PATH" | tr ":" "\\n" | grep -v gnu-sed | paste -sd: -); '
    _run(name, [TOOLS['bash'], '-c', f'source "$1/tools/hakios-macos-env.sh"; {before}export PATH; shift; exec "$BASH" "$@"',
                'duo', ROOT, HAKIOS / script, *arguments], HAKIOS_PREBUILT=KIT / 'prebuilt', **environment)


def _bundle():
    return IOS.with_name(IOS.name + '.sparsebundle')


def _volume(empty=False):
    """The volume at IOS, made the first time and attached after a restart of the Mac."""
    bundle = _bundle()
    if empty and bundle.exists():
        if os.path.ismount(IOS):
            _run('volume', ['hdiutil', 'detach', '-force', IOS])
        shutil.rmtree(bundle)
    if os.path.ismount(IOS):
        return
    IOS.mkdir(parents=True, exist_ok=True)
    if not bundle.exists():
        _run('volume', ['hdiutil', 'create', '-type', 'SPARSEBUNDLE', '-size', '100g', '-fs', 'Case-sensitive APFS',
                        '-volname', 'iOSDUO', bundle])
    _run('volume', ['hdiutil', 'attach', '-nobrowse', '-mountpoint', IOS, bundle])


def _ipsw():
    return DOWNLOADS / pins()['kit_ipsw']['url'].rsplit('/', 1)[1]


def ipsw():
    """iOS 27.2 from Apple, 13.4 GB"""
    pin = pins()['kit_ipsw']
    download(pin['url'], _ipsw(), pin['bytes'], pin['sha256'])


def update():
    """the maker's firmware from Microsoft, 2.6 GB"""
    import duet_stage
    import prepare_gpu_firmware
    import prepare_sensor_files
    pin, images = prepare_gpu_firmware.pins(), WORK / 'update'
    ota = DOWNLOADS / f'{pin["android_build"]}.zip'
    download(pin['ota_url'], ota, pin['ota_bytes'], pin['ota_sha256'])
    shutil.rmtree(images, ignore_errors=True)
    images.mkdir(parents=True)
    for name in ('vendor', 'modem', 'boot'):
        prepare_gpu_firmware.extract_partition(ota, name, images / name)
    shutil.rmtree(GPU_FIRMWARE, ignore_errors=True)
    prepare_gpu_firmware.extract_firmware(images / 'vendor', GPU_FIRMWARE)
    prepare_gpu_firmware.extract_wifi_board(images / 'modem', WIFI_BOARD)
    prepare_sensor_files.make(images / 'vendor')
    trees = duet_stage.dtb((images / 'boot').read_bytes())
    shutil.rmtree(images)
    (WORK / 'phone.dtb').write_bytes(trees)


def _part(name):
    return WORK / 'parts' / name.replace(':', '-')


def drivers():
    """the closed drivers of the phone's UEFI, from WOA-Project"""
    for name, source in cut_images()['sources'].items():
        download(source['url'], _part(name), source['bytes'], source['sha256'])


def unpack():
    """iOS's files out of Apple's archive"""
    _volume(empty=True)
    _script('unpack', 'darwin/tools/unpack.sh', _ipsw(), IOS)
    with zipfile.ZipFile(_ipsw()) as archive:          # (the script keeps it unpacked only; hakios_ram.py checks this one)
        manifest = plistlib.loads(archive.read('BuildManifest.plist'))
        tree = manifest['BuildIdentities'][0]['Manifest']['DeviceTree']['Info']['Path']
        (IOS / 'DeviceTree.im4p').write_bytes(archive.read(tree))


def cache():
    """Apple's libraries, made to run on the Duo's processor"""
    _volume()
    shutil.rmtree(IOS / 'dyld-strip', ignore_errors=True)
    (IOS / 'dyld-strip').mkdir()
    _run('cache', [KIT / 'prebuilt/pacstrip', 'cache', IOS / 'dyld-strip', *sorted((IOS / 'dyld').glob('dyld_shared_cache_arm64e*'))])
    _run('cache-fips', [sys.executable, HAKIOS / 'darwin/tools/fips26.py', IOS / 'dyld-strip', *FIPS],
         PACSTRIP=KIT / 'prebuilt/pacstrip')


def small():
    """HakiOS's own programs and the list of iOS's services"""
    _volume()
    if not (IOS / 'obj').exists():
        (IOS / 'obj').symlink_to(os.path.relpath(KIT / 'prebuilt/obj', IOS))
    _script('small', 'darwin/userland/root26-darwin.sh', gnu_sed=False, IOS=IOS, BUILD='24B91020', BOARD='', SHARE=1)


def _payload(name, *more):
    _run(name, [sys.executable, ROOT / 'tools/hakios_ram.py', *PAYLOAD, *more])
    return ROOT / 'build/hackios-080/v68-272'


def system():
    """the image of iOS for the phone, 5 GB"""
    _volume()
    _run('system-tree', [sys.executable, HAKIOS / 'darwin/tools/mkimage26.py', '--prune', '--tree'], IOS=IOS,
         WORK=IOS / 'image-tree-prune', LAUNCHDAEMONS=IOS / 'jobs26', PACSTRIP=KIT / 'prebuilt/pacstrip')
    made = _payload('system', '--system') / 'flash27.apfs'
    OUT.mkdir(exist_ok=True)
    (OUT / 'ios.img').unlink(missing_ok=True)
    os.link(made, OUT / 'ios.img')                     # (hakios_ram.py looks at its own again, for the payload)


def uefi(trees):
    """prestage.bin and UEFI-duo.img with everything in them again; TREES are the phone's device trees."""
    import kit_fd
    import kit_fill
    import openduet
    import ulog_ram
    cut = cut_images()
    if hashlib.sha256(trees).hexdigest() != cut['trees']:
        raise ValueError('The device trees are not those of the update this kit was made with')
    parts = {name: _part(name).read_bytes() for name in cut['sources']}
    parts['driver:ULogRam.efi'] = ulog_ram.ram_only(parts['driver:ULogRam.efi'])
    parts['logo'] = openduet.logo_values(openduet.LOGO)[2]

    def holes(rows):
        return [kit_fill.Hole(*row) for row in rows]

    image = (KIT / 'prestage.bin').read_bytes()
    shim, fd = image[:-kit_fd.FD_BYTES], image[-kit_fd.FD_BYTES:]
    fd = kit_fd.whole(fd, {name: holes(cut['prestage'][name]) for name in ('volume', 'outside')}, parts)
    image = bytearray((KIT / 'openduet.img').read_bytes())
    image[4096:] = kit_fill.fill(bytes(image[4096:]), holes(cut['openduet']['holes']), parts)
    for name, whole, sha256 in (('pre-stage', kit_fd.inner(fd), cut['prestage']['sha256']),
                                ('OpenDuet', image[4096:], cut['openduet']['sha256'])):
        if hashlib.sha256(whole).hexdigest() != sha256:
            raise ValueError(f'The {name} is not the one this kit was tested with')
    struct.pack_into('<I', image, 1648, len(trees))
    (WORK / 'prestage.bin').write_bytes(shim + fd)
    (WORK / 'UEFI-duo.img').write_bytes(image + trees)


def prestage():
    """the parts of the phone's start"""
    _volume()
    uefi((WORK / 'phone.dtb').read_bytes())
    made = _payload('payload')
    shutil.copyfile(made / 'epsilon-flash.payload', WORK / 'ios.payload')
    shutil.copyfile(made / 'flashboot.apfs', WORK / 'flashboot.apfs')


STEPS = [(step.__name__, step) for step in (ipsw, update, drivers, unpack, cache, small, system, prestage)]
INPUTS = {
    'ipsw': [lambda: pins()['kit_ipsw']['sha256']],
    'update': [lambda: pins()['sm8150_gpu_reference']['firmware'], 'tools/prepare_gpu_firmware.py', 'tools/prepare_sensor_files.py'],
    'drivers': [lambda: cut_images()['sources']],
    'unpack': ['build/hakios/darwin/tools/unpack.sh', 'build/hakios/darwin/tools/mkvarskel.py', 'kit/prebuilt/unzbm'],
    'cache': ['build/hakios/darwin/tools/fips26.py', 'kit/prebuilt/pacstrip', lambda: FIPS],
    # (from here on whole folders: a step takes a minute or six, and a list of files would miss one some day)
    'small': ['build/hakios', 'kit'],
    'system': ['tools', lambda: PAYLOAD],
    'prestage': ['build/hackios-080/arcturus-obj/ArcturusEngine', 'build/xnu-12377-hakios/BUILD/obj/mach.development.bcm2837'],
}
