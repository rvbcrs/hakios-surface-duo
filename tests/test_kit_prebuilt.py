"""HakiOS's image scripts with our programs built before, on a computer without a compiler (patch 0042)."""
import hashlib
import os
from pathlib import Path
import plistlib
import shutil
import subprocess
import sys
import zipfile

import pytest

ROOT = Path(__file__).resolve().parents[1]
HAKIOS = ROOT / 'build/hakios'
INPUT = ROOT / 'inputs/hakios/v68-272'
BASH = '/opt/homebrew/bin/bash'
ENV = 'source "$1/tools/hakios-macos-env.sh"; '
NO_GNU_SED = 'PATH=$(echo "$PATH" | tr ":" "\\n" | grep -v gnu-sed | paste -sd: -); '

pytestmark = pytest.mark.skipif(sys.platform != 'darwin' or not (HAKIOS / 'darwin').is_dir() or not Path(BASH).exists(),
                                reason='needs the HakiOS checkout and Homebrew\'s bash')


def tree(root):
    found = {}
    for folder, folders, files in os.walk(root):
        for name in folders + files:
            path = Path(folder, name)
            what = (os.readlink(path) if path.is_symlink() else
                    hashlib.sha256(path.read_bytes()).hexdigest() if path.is_file() else 'folder')
            found[str(path.relative_to(root))] = oct(path.lstat().st_mode), what
    return found


@pytest.fixture(scope='module')
def prebuilt(tmp_path_factory):
    """What the kit brings: our programs, the two tools HakiOS compiles on the way, an empty data volume."""
    folder = tmp_path_factory.mktemp('prebuilt')
    source = HAKIOS / 'kernel/deps/build/lzbitmap'
    subprocess.run(['cc', '-O2', '-w', '-o', folder / 'unzbm', source / 'unzbm.c', source / 'libzbitmap.c'], check=True)
    if INPUT.joinpath('obj').is_dir():
        shutil.copytree(INPUT / 'obj', folder / 'obj')
        shutil.copy2(HAKIOS / 'arch/arm64/tools/pacstrip', folder / 'pacstrip')
        shutil.copy2(INPUT / 'root26-darwin-tree/etc/var-apfs.tmpl', folder / 'var-apfs.tmpl')
    return folder


def run(script, *arguments, before='', **environment):
    return subprocess.run([BASH, '-c', ENV + before + 'shift; PATH=${BROKEN:+$BROKEN:}$PATH; export PATH; exec "$BASH" "$@"',
                           'x', str(ROOT), str(HAKIOS / script), *map(str, arguments)],
                          env=dict(os.environ, **{key: str(value) for key, value in environment.items()}),
                          capture_output=True, text=True, timeout=110)


@pytest.fixture(scope='module')
def broken(tmp_path_factory):
    """Compilers that fail, first on the PATH."""
    folder = tmp_path_factory.mktemp('broken')
    for name in ('cc', 'clang', 'gcc', 'xnu-clang'):
        (folder / name).write_text(f'#!/bin/sh\necho "{name} was called" >&2\nexit 99\n')
        (folder / name).chmod(0o755)
    return folder


def input_copy(folder):
    folder.mkdir()
    for name in ('cryptex', 'dyld', 'rootfs', 'BuildManifest.plist', 'DeviceTree.bin', 'var.skel'):
        (folder / name).symlink_to(INPUT / name)
    return folder


@pytest.mark.skipif(not (INPUT / 'rootfs/System').is_dir() or not (INPUT / 'obj').is_dir(),
                    reason='needs the unpacked IPSW and our programs')
def test_the_small_image_is_the_same_without_a_compiler(prebuilt, broken, tmp_path):
    common = dict(BUILD='24B91020', BOARD='', SHARE='1')
    theos = ROOT / 'build/theos'
    here, there = input_copy(tmp_path / 'here'), input_copy(tmp_path / 'prebuilt')
    shutil.copytree(INPUT / 'obj', here / 'obj')
    before = tree(prebuilt)
    script = 'darwin/userland/root26-darwin.sh'
    linker = subprocess.run(['xcrun', '-f', 'ld'], capture_output=True, text=True, check=True).stdout.strip()
    done = run(script, before=NO_GNU_SED, IOS=here, THEOS=theos, DARWIN_SDK=theos / 'sdks/iPhoneOS16.5.sdk',
               DARWIN_LD=linker, **common)
    assert done.returncode == 0, done.stdout + done.stderr
    done = run(script, before=NO_GNU_SED, IOS=there, HAKIOS_PREBUILT=prebuilt, BROKEN=broken, **common)
    assert done.returncode == 0, done.stdout + done.stderr
    made = tree(there / 'root26-darwin-tree')
    assert made.pop('etc/var-apfs.tmpl')[1] == before['var-apfs.tmpl'][1]
    assert made == tree(here / 'root26-darwin-tree')
    assert tree(there / 'jobs26') == tree(here / 'jobs26')
    assert tree(there / 'flashboot-tree') == tree(here / 'flashboot-tree')
    assert tree(prebuilt) == before                 # the kit's own files stay as they came


PARTS = {'OS': 'system.dmg', 'Cryptex1,SystemOS': 'os.dmg', 'Cryptex1,AppOS': 'app.dmg', 'Ap,ExclaveOS': 'exclave.dmg'}
LINKS = {'link': 'which', 'absolute': '/usr//bin/which'}
# An image as macOS makes it, with the file that nobody may read in the root of every iOS
MAC_IMAGE = '''hdiutil create -size 5m -fs APFS -layout NONE "$2"
mkdir "$1.mount"
hdiutil attach -nobrowse -mountpoint "$1.mount" "$2"
trap 'hdiutil detach -force "$1.mount"' EXIT
cp -R "$1/" "$1.mount/"
chmod 4775 "$1.mount/which"
touch "$1.mount/.file"
chmod 0 "$1.mount/.file"
'''


def program(folder, name, text):
    folder.mkdir(exist_ok=True)
    (folder / name).write_text('#!/bin/sh\n' + text)
    (folder / name).chmod(0o755)
    return folder


def an_ipsw(tmp_path, make):
    """An IPSW of four small images, each made of a folder by the command that make gives."""
    manifest = {'ProductVersion': '27.2', 'ProductBuildVersion': 'TEST', 'BuildIdentities': [
        {'Manifest': {key: {'Info': {'Path': path}} for key, path in PARTS.items()}}]}
    with zipfile.ZipFile(tmp_path / 'x.ipsw', 'w') as ipsw:
        ipsw.writestr('BuildManifest.plist', plistlib.dumps(manifest))
        for key, path in PARTS.items():
            source = tmp_path / path.split('.')[0]
            (source / 'private/var/mobile').mkdir(parents=True)
            (source / 'which').write_text(key)
            for name, target in LINKS.items():
                (source / name).symlink_to(target)
            subprocess.run(make(source, tmp_path / path), check=True, capture_output=True)
            ipsw.write(tmp_path / path, path)
    return tmp_path / 'x.ipsw'


def unpacked(done, out):
    assert done.returncode == 0, done.stdout + done.stderr
    folders = dict(zip(PARTS, ('rootfs', 'cryptex/os', 'cryptex/app', 'exclave')))
    for key, folder in folders.items():
        assert (out / folder / 'which').read_text() == key
        assert os.readlink(out / folder / 'link') == 'which'
    return [out / folder for folder in folders.values()]


def test_an_ipsw_is_unpacked_without_a_compiler_and_with_exclaveos(prebuilt, broken, tmp_path):
    """As on Linux, with 7-Zip."""
    ipsw = an_ipsw(tmp_path, lambda source, image: [sys.executable, HAKIOS / 'tools/apfs/mkapfs.py', '-o', image, f'x={source}'])
    linux = program(tmp_path / 'linux', 'uname', 'echo Linux\n')
    done = run('darwin/tools/unpack.sh', ipsw, tmp_path / 'out', HAKIOS_PREBUILT=prebuilt, BROKEN=f'{linux}:{broken}')
    unpacked(done, tmp_path / 'out')


def test_a_mac_reads_the_images_itself(prebuilt, broken, tmp_path):
    """7-Zip 26.02 opens no sealed volume (iOS 27.2's cryptexes), and changes links and rights where it does open one."""
    ipsw = an_ipsw(tmp_path, lambda source, image: ['sh', '-ec', MAC_IMAGE, 'x', source, image])
    lists = program(tmp_path / 'lists', '7z', '[ "$1" = l ] && exec 7zz "$@"\necho "7z $1 was called" >&2\nexit 99\n')
    volume = tmp_path / 'volume'                       # the kit unpacks into a disk image, where macOS mounts nothing else
    for command in (['create', '-size', '100m', '-fs', 'Case-sensitive APFS', '-type', 'SPARSE', volume],
                    ['attach', '-nobrowse', '-mountpoint', volume, f'{volume}.sparseimage']):
        subprocess.run(['hdiutil', *command], check=True, capture_output=True)
    try:
        done = run('darwin/tools/unpack.sh', ipsw, volume, HAKIOS_PREBUILT=prebuilt, BROKEN=f'{lists}:{broken}')
        for folder in unpacked(done, volume):
            assert os.readlink(folder / 'absolute') == LINKS['absolute']
            assert (folder / 'which').stat().st_mode & 0o7777 == 0o4775
        assert not (volume / 'unpack.tmp').exists()
    finally:
        subprocess.run(['hdiutil', 'detach', '-force', volume], check=True, capture_output=True)
    assert tmp_path.name not in subprocess.run(['hdiutil', 'info'], capture_output=True, text=True).stdout
