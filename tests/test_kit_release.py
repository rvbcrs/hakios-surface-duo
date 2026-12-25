"""What the release's check finds before anything goes to other people (tools/kit_release.py)."""
import ast
import hashlib
from pathlib import Path
import random
import re
import shutil
import struct
import subprocess
import sys
import uuid
import zipfile

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'tools'))
import duo
import kit_build
import kit_release
import kit_storage

DRIVER, LOGO, FIRMWARE = (random.Random(i).randbytes(9000) for i in range(3))
PICTURE = b'BM' + struct.pack('<IIIIii', 0x228e2, 0, 54, 40, 236, 118) + bytes(4000) + b'\xff\xff\xff' * 2000 + bytes(4000)         # as those of the charging screen: hardly a pattern
PANELS = {f'file:panel{i}.xml': DRIVER[:1500] + bytes([i]) * 9 for i in range(3)}
HOMES, ADDRESS = '/Us' 'ers/', 'someone@' 'mail.net'            # (in two parts: this file is looked through as well)
UNIQUE = '01234567-89ab-cdef-0123-456789abcdef'
here = pytest.mark.skipif(not kit_release.HAKIOS.exists() or not (ROOT / '.cache').exists(), reason='needs the checkouts')
PHONE = kit_storage.Storage(12000, 50000000, 2042368, str(uuid.UUID(int=5)), UNIQUE)
KERNEL = b'\xcf\xfa\xed\xfe' + bytes(5000) + kit_storage.BLANK + bytes(5000)
SOMETHING = random.Random(9).randbytes(3001)


@pytest.fixture
def kit_with(tmp_path, monkeypatch):
    storage = tmp_path / 'epsilon-storage.dts'
    storage.write_text(f'storage {{ type-guid = "{PHONE.type_guid}"; unique-guid = "{UNIQUE.upper()}"; first-lba = <12000>;\n'
                       'last-lba = <50000000>; write-first = <2042368>; };\n')
    monkeypatch.setattr(kit_release, 'STORAGE', storage)
    monkeypatch.setattr(kit_release, 'closed', lambda: {'logo': LOGO, 'file:low.bmp': PICTURE, **PANELS, 'driver:x.efi': LOGO[:4000] + DRIVER})
    monkeypatch.setattr(kit_release, 'pinned', lambda: {hashlib.sha256(FIRMWARE).hexdigest()})

    def make(bad):
        kit = tmp_path / 'duo-kit'
        files = {'duo': b'#!/bin/bash\n', 'tools/duo.py': b'print("AppIcon60x60@2x.png", "python@3.12", "/home/.../ios27", "BOOT@-b.img")\n',
                 kit_release.KERNEL: KERNEL, 'kit/openduet.img': SOMETHING}
        image, program = 'kit/openduet.img', 'kit/prebuilt/obj/init'
        files.update({
            None: {},
            'a file not in files.txt': {'tools/notes.txt': b'x'},
            'a link': {},
            'the hash of a pinned firmware file': {program: FIRMWARE},
            'a closed driver in a bigger file': {image: SOMETHING + DRIVER[1600:] + SOMETHING},
            'a part of a closed driver': {image: SOMETHING + DRIVER[1601:3200] + SOMETHING},
            'text of the open EDK2 that a closed driver has too': {image: SOMETHING + DRIVER[1601:2300] + SOMETHING},
            'the logo in a bigger file': {image: SOMETHING + LOGO[4000:]},
            'a picture in a bigger file': {image: SOMETHING + PICTURE},
            '/Users/ in a program': {program: f'\0{HOMES}someone/src/x.c\0'.encode()},
            'an e-mail address': {'tools/duo.py': f'# {ADDRESS}\n'.encode()},
            'the GUID as text': {'tools/duo.py': f'# {UNIQUE}\n'.encode()},
            'the GUID as the table has it': {image: SOMETHING + uuid.UUID(UNIQUE).bytes_le},
            'the GUID as a loader line': {image: SOMETHING + uuid.UUID(UNIQUE).bytes_le.hex().encode()},
            'a kernel for one phone': {kit_release.KERNEL: kit_storage.fill_kernel(KERNEL, PHONE)},
            'a kernel for another phone': {kit_release.KERNEL: KERNEL.replace(kit_storage.BLANK, SOMETHING[:24])},
        }[bad])
        for name, data in files.items():
            (kit / name).parent.mkdir(parents=True, exist_ok=True)
            (kit / name).write_bytes(data)
        if bad == 'a link':
            (kit / 'tools/duo.py').unlink()
            (kit / 'tools/duo.py').symlink_to('/etc/hosts')
        return kit

    return make


@pytest.mark.parametrize('kit', [None, 'text of the open EDK2 that a closed driver has too'])
def test_a_clean_kit_passes(kit_with, kit):
    assert kit_release.audit(kit_with(kit)) == []


@pytest.mark.parametrize('bad, says', [
    ('a file not in files.txt', 'files.txt'), ('a link', 'link'), ('the hash of a pinned firmware file', 'sources.json'),
    ('a closed driver in a bigger file', 'driver:x.efi'), ('a part of a closed driver', 'driver:x.efi'),
    ('the logo in a bigger file', 'logo'), ('a picture in a bigger file', 'file:low.bmp'), ('/Users/ in a program', HOMES + 'someone'),
    ('an e-mail address', ADDRESS), ('the GUID as text', 'one phone'),
    ('the GUID as the table has it', 'one phone'), ('the GUID as a loader line', 'one phone'),
    ('a kernel for one phone', 'record'), ('a kernel for another phone', 'record')])
def test_the_audit_finds(kit_with, bad, says):
    found = kit_release.audit(kit_with(bad))
    assert len(found) == 1 and says in found[0], found
    assert UNIQUE not in found[0].lower()                    # what it prints can be shown


def test_files_that_begin_alike_are_each_found(kit_with):
    kit = kit_with(None)
    (kit / 'kit/openduet.img').write_bytes(b''.join(PANELS.values()))
    found = '\n'.join(kit_release.audit(kit))
    assert all(name in found for name in PANELS)


@here
def test_every_file_in_the_list_is_there():
    files = kit_release.files()
    assert {'duo', 'README.md', 'NOTICE.md', 'sources.json', 'tools/duo.py', kit_release.KERNEL} <= set(files)
    assert not [name for name, source in files.items() if source and not source.is_file()]
    # The kit's board file is the repository's: the checkout's has this phone's partition in it.
    board = files['build/hakios/arch/arm64/boot/dts/epsilon/board.dts']
    assert board == ROOT / 'hakios/epsilon/board.dts' and b'first-lba' not in board.read_bytes()


def test_the_kit_brings_all_its_tools_import():
    kit = {Path(name).name for name in kit_release.files() if name.startswith('tools/')}
    here = {path.stem for path in (ROOT / 'tools').glob('*.py')}
    for name in kit:
        if name.endswith('.py'):
            for node in ast.walk(ast.parse((ROOT / 'tools' / name).read_text())):
                names = ([alias.name for alias in node.names] if isinstance(node, ast.Import) else
                         [node.module] if isinstance(node, ast.ImportFrom) else [])
                missing = [x for x in names if x in here and x + '.py' not in kit]
                # (for other images than the kit's, which has that file for its two paths alone)
                assert name == 'prepare_uefi.py' or not missing, (name, missing)


@here
def test_hakios_reads_the_board_from_the_kit_alone(tmp_path):
    for name, source in kit_release.files().items():
        if name.startswith('build/hakios/') and source:
            (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(source, tmp_path / name)
    read = 'import sys; sys.path.insert(0, "build/hakios/tools"); import boards; print(boards.usable("epsilon")[1]["epsilon"]["soc"])'
    done = subprocess.run([sys.executable, '-c', read], cwd=tmp_path, capture_output=True, text=True)
    assert done.stdout == 'sm8150\n', done.stderr


@here
def test_the_two_programs_for_the_mac_run_on_an_older_macos(tmp_path):
    kit_release.mac_programs(tmp_path)
    for name in ('unzbm', 'pacstrip'):
        said = subprocess.run(['otool', '-l', tmp_path / name], capture_output=True, text=True, check=True).stdout
        assert re.search(r'minos (\d+)', said)[1] == '14', name


def test_the_kernel_loses_the_folder_and_the_name_it_was_built_with():
    folder = HOMES + 'anna/code/build'
    built = f'\0{folder}/xnu/a.c\0Dec 11 2026; anna:xnu/OBJ\0{folder}/hakios/b.c\0anna\0annals\0'.encode()
    clean = kit_release.neutral(built, folder, 'anna')
    assert len(clean) == len(built) and b'anna\0' not in clean and b'/Users' not in clean and b'annals' in clean
    assert clean.count(b'/a.c\0') == 1 and b'/xnu/a.c\0' in clean and clean.index(b'\0Dec 11') == built.index(b'\0Dec 11')


def test_the_zip_has_the_same_bytes_every_time_and_keeps_what_runs(tmp_path):
    kit = tmp_path / 'duo-kit'
    (kit / 'tools').mkdir(parents=True)
    (kit / 'duo').write_text('#!/bin/bash\n')
    (kit / 'duo').chmod(0o755)
    (kit / 'tools/a.py').write_text('1\n')
    first = kit_release.pack(kit, tmp_path / 'one.zip').read_bytes()
    (kit / 'duo').touch()
    assert kit_release.pack(kit, tmp_path / 'two.zip').read_bytes() == first
    with zipfile.ZipFile(tmp_path / 'one.zip') as packed:
        modes = {info.filename: info.external_attr >> 16 & 0o777 for info in packed.infolist()}
    assert modes == {'duo-kit/duo': 0o755, 'duo-kit/tools/a.py': 0o644}


@pytest.mark.parametrize('listing', ['kit/files.txt', 'kit/repository.txt'])
def test_the_files_the_readme_leads_to_go_out_with_it(listing):
    led_to = set(re.findall(r'\[[^]]+\]\((?!https:)([^)]+)\)', (ROOT / 'kit/README.md').read_text()))
    assert led_to == {'screenshots.jpg', 'start.sh'} and led_to <= set(kit_release.files(listing))


LINE = '/bin/bash -c "$(curl -fsSL https://raw.githubusercontent.com/rvbcrs/hakios-surface-duo/main/start.sh)"'


def test_the_line_s_script_is_where_the_line_looks_for_it():
    script = kit_release.files('kit/repository.txt')['start.sh']
    assert script == ROOT / 'kit/start.sh' and script.stat().st_mode & 0o100
    assert LINE in script.read_text()


def test_the_readme_begins_the_installation_with_the_line():
    text = (ROOT / 'kit/README.md').read_text()
    assert text.count(LINE) == 1 and text.index(LINE) < text.index('./duo check') and '](start.sh)' in text


def test_the_readme_says_where_the_commands_are_run():
    trouble = (ROOT / 'kit/README.md').read_text().split('## When it goes wrong')[1]
    assert trouble.index('cd duo-kit') < trouble.index('./duo log')


def test_the_readme_says_how_fast_it_is_and_that_it_is_a_first_version():
    text = ' '.join((ROOT / 'kit/README.md').read_text().split('## Before you begin')[0].split())
    assert re.search(r'\d+ frames a second on average', text) and 'first raw version' in text


def test_the_readme_names_what_the_kit_asks_for():
    text = (ROOT / 'kit/README.md').read_text()
    asked = re.search(r'brew install (bash .+)', text)[1].split()
    assert set(asked) == set(kit_build.TOOLS)
    assert kit_build.pins()['kit_twrp']['url'] in text and kit_build.pins()['kit_twrp']['file'] in text
    assert kit_build.pins()['sm8150_gpu_reference']['firmware']['android_build'] in text
    assert f'{sum(kit_build.ROOM.values())} GB' in text
    assert set(re.findall(r'\./duo (\w+)', text)) == set(duo.COMMANDS)


@here
def test_the_public_repository_has_the_kit_s_sources_and_nobody_s_address():
    public = kit_release.files('kit/repository.txt')
    ours = {source for source in kit_release.files().values() if source and 'build/hakios' not in str(source)
            and '.cache' not in str(source) and 'build/xnu-uefi' not in str(source)}
    assert ours <= set(public.values())
    assert any(name.startswith('vendor/patches/hakios/0001-') for name in public)
    assert not [name for name in public if name.startswith(('AGENTS', '.vscode', 'vendor/UniXNU', 'docs/superpowers'))]
    assert not [name for name, source in public.items() if source and not source.is_file()]


def test_a_later_commit_in_the_public_repository_has_nobody_s_address_either(tmp_path):
    (tmp_path / 'file').write_text('one')
    kit_release.commit(tmp_path)
    (tmp_path / 'file').write_text('two')
    subprocess.run(['git', 'commit', '--quiet', '--all', '-m', 'by hand'], cwd=tmp_path, check=True)
    said = subprocess.run(['git', 'log', '--format=%an <%ae>%n%cn <%ce>'], cwd=tmp_path, check=True, capture_output=True, text=True)
    assert said.stdout.splitlines() == [kit_release.AUTHOR] * 4


def test_a_patch_loses_its_author_s_address():
    patch = (b'From 0123 Mon Sep 17 00:00:00 2001\nFrom: Some One <someone@example.com>\nDate: x\nSubject: [PATCH] y\n\n'
             b' From: inside <a@example.com>\n+int x;\n')
    clean = kit_release.no_address(patch)
    assert clean == patch.replace(b'Some One <someone@example.com>', kit_release.AUTHOR.encode())


def test_a_no_reply_address_is_no_finding(kit_with):
    kit = kit_with(None)
    (kit / 'tools/duo.py').write_text(f'# {kit_release.AUTHOR}\n')
    assert kit_release.audit(kit) == []
