"""duo install on a phone made of files (tests/fake_phone.py): what is written, when, and what is refused before that."""
import hashlib
import json
import os
from pathlib import Path
import re
import struct
import sys

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'tools'))
sys.path.insert(0, str(ROOT / 'tests'))
import duet_stage
import duo
import kit_build
import kit_device
import kit_install
import kit_storage
from test_kit_storage import GIB, table

SERIAL = '0123SERIAL9'
DATA_AT = kit_install.DATA_BLOCK * 4096
CMDLINE = 'loader_return_after=0 root_apfs=ufs_darwin ufs_write=1 var_apfs=1'
IOS = b'\0' * 32 + b'NXSB' + b'iOS' * 5000


def boot_partition(content, size=1 << 20, record=900000):
    """CONTENT with a verified-boot record behind it, as Microsoft's update leaves a boot partition."""
    footer = struct.pack('>4sIIQQQ', b'AVBf', 1, 0, len(content), record, 1000).ljust(64, b'\0')
    return (content.ljust(record, b'\0') + b'AVB0' + bytes(996)).ljust(size - 64, b'\0') + footer


class Phone:
    def __init__(self, home):
        self.home = home

    @property
    def state(self):
        return json.loads((self.home / 'phone.json').read_text())

    def set(self, **changes):
        state = self.state
        state['vars'].update(changes.pop('vars', {}))
        (self.home / 'phone.json').write_text(json.dumps({**state, **changes}))

    def part(self, name):
        return self.home / 'part' / name

    @property
    def writes(self):
        """The partitions that were written, each once, in order."""
        path = self.home / 'writes'
        return list(dict.fromkeys(path.read_text().split())) if path.exists() else []


@pytest.fixture
def phone(tmp_path, monkeypatch, capsys):
    home, programs, kit = tmp_path / 'phone', tmp_path / 'bin', tmp_path / 'kit'
    for folder in (home / 'part', home / 'tmp', programs, kit / 'build/kit', kit / 'out'):
        folder.mkdir(parents=True)
    for name in ('adb', 'fastboot'):
        (programs / name).write_text(f'#!{sys.executable}\n' + (ROOT / 'tests/fake_phone.py').read_text())
        (programs / name).chmod(0o755)
    monkeypatch.setenv('PATH', f'{programs}:/usr/bin:/bin:/usr/sbin:/sbin')
    monkeypatch.setenv('FAKE_PHONE', str(home))
    # the phone
    for name in kit_install.PARTITIONS:
        (home / 'part' / name).write_bytes((name.encode() * 5000)[:32768])
    for slot in 'ab':
        (home / f'part/boot_{slot}').write_bytes(boot_partition(b'ANDROID!stock ' + slot.encode()))
        (home / f'part/modem_{slot}').write_bytes(b'modem' * 1000)
    (home / 'part/sda').write_bytes(table())
    with (home / 'part/sda6').open('wb') as data:
        data.truncate(DATA_AT + (4 << 20))
        data.seek(DATA_AT)
        data.write(b'\0' * 32 + b'NXSB of an earlier installation')
    (home / 'part/userdata').symlink_to(home / 'part/sda6')
    (home / 'phone.json').write_text(json.dumps(dict(
        mode='abl', serial=SERIAL, devices=1, battery=80, twrp=True, lockscreen=True, read_back=True, zip_works=True,
        gone_in_flash=False, gone_in_zip=False, serial_after_flash=None, vars={'product': 'surfaceduo', 'unlocked': 'yes', 'current-slot': 'b', 'battery-soc-ok': 'yes'})))
    # the kit, built
    for module, names in ((kit_build, ('ROOT', 'WORK', 'OUT')), (kit_install, ('BACKUP', 'LOGS'))):
        for name in names:
            monkeypatch.setattr(module, name, kit / {'ROOT': '', 'WORK': 'build/kit'}.get(name, name.lower()))
    (kit / 'out/ios.img').write_bytes(IOS)
    (kit / 'twrp_duo_011.img').write_bytes(b'TWRP')
    (kit / 'build/kit/done').mkdir()
    monkeypatch.setattr(kit_build, 'INPUTS', {name: [lambda: phone.kit_version] for name, _ in kit_build.STEPS})
    kernel = b'kernel' * 100 + kit_storage.BLANK + b'end'
    (kit / 'build/kit/ios.payload').write_bytes(duet_stage.xnup(
        [('kernel', kernel), ('board', b'darwin-board 1\n'), ('cmdline', CMDLINE.encode() + b'\0')]))
    monkeypatch.setattr(kit_install, 'twrp_pin', lambda: {'file': 'twrp_duo_011.img', 'url': 'https://example.invalid/', 'bytes': 4,
                                                          'sha256': hashlib.sha256(b'TWRP').hexdigest()})
    monkeypatch.setattr(kit_install, 'KNOWN_MODEM', {hashlib.sha256((b'modem' * 1000)).hexdigest(): 5000})

    def pack(out, payload, *options):
        """In place of tools/duet_stage.py, which wants the real UEFI images."""
        image = b'ANDROID!' + kit_install.OURS + ' '.join(options).encode() + payload.read_bytes()
        out.mkdir(parents=True, exist_ok=True)
        (out / 'boot.img').write_bytes(image)
        (out / 'manifest.json').write_text(json.dumps({
            'kind': 'duo1-duet-prestage', 'image': 'boot.img', 'bytes': len(image), 'sha256': hashlib.sha256(image).hexdigest(),
            'full_payload': {'one_shot': '--one-shot' in options, 'cmdline': CMDLINE}}))

    monkeypatch.setattr(kit_install, '_pack', pack)
    monkeypatch.setattr(kit_device, 'PAUSE', 0)
    monkeypatch.setattr(kit_install, 'WAIT', {name: 2 for name in kit_install.WAIT})
    phone = Phone(home)

    def answer(prompt=''):
        """What is typed at PROMPT: the answer to a part of it, or else the word."""
        print(prompt)
        return next((said for part, said in phone.answers.items() if part in prompt), phone.word)

    monkeypatch.setattr('builtins.input', answer)
    phone.word, phone.answers, phone.kit, phone.said, phone.kit_version = 'ERASE', {}, kit, '', 1
    for name, key in kit_build.keys():
        (kit / 'build/kit/done' / name).write_text(key)

    def run(*argv):
        code = duo.main(list(argv))
        said = capsys.readouterr()
        phone.said = said.out + said.err
        assert SERIAL not in phone.said                     # (in every test here)
        return code

    phone.run = run
    return phone


def test_a_whole_install_writes_two_partitions_and_no_other(phone):
    before = {name: phone.part(name).read_bytes() for name in kit_install.PARTITIONS}
    assert phone.run('install') == 0, phone.said
    assert phone.writes == ['userdata', 'boot_b'] and phone.state['mode'] == 'ios'
    with phone.part('userdata').open('rb') as data:
        assert data.read(len(IOS)) == IOS
        data.seek(DATA_AT)
        assert data.read(1 << 20) == bytes(1 << 20)         # the earlier installation's data volume is no volume any more
    image = phone.part('boot_b').read_bytes()
    assert image.startswith(b'ANDROID!' + kit_install.OURS + b'--one-shot') and image[900000:900004] == b'AVB0'
    s = kit_storage.userdata_storage(table())
    assert kit_storage._record(s) in image and kit_storage.BLANK not in image
    # what the phone had is on the computer, with its checksums
    backup, = (phone.kit / 'backup').iterdir()
    sums = dict(reversed(line.split('  ')) for line in (backup / 'SHA256SUMS').read_text().splitlines())
    assert set(sums) == {f'{name}.img' for name in kit_install.PARTITIONS} | {'partition-table.bin'}
    for name, data in before.items():
        assert (backup / f'{name}.img').read_bytes() == data and sums[f'{name}.img'] == hashlib.sha256(data).hexdigest()
    assert 'not to be shared' in phone.said


def test_the_phone_is_tried_from_ram_with_a_way_back(phone):
    assert phone.run('install') == 0
    calls = (phone.home / 'calls').read_text().splitlines()
    flash, ram, zip_ = (next(i for i, call in enumerate(calls) if what in call) for what in (
        'flash userdata', 'usb/boot.img', 'twrp install'))
    assert flash < ram < zip_
    assert b'reboot_to=bootloader' in (phone.kit / 'build/kit/phone/usb/boot.img').read_bytes()


def test_nothing_is_written_before_the_word_is_typed(phone):
    phone.word = 'yes'
    assert phone.run('install') == 1
    assert phone.writes == [] and 'ERASE' in phone.said and 'Nothing was written' in phone.said


def test_no_lock_screen_from_ram_leaves_the_boot_partition(phone):
    phone.set(lockscreen=False)
    assert phone.run('install') == 1
    assert phone.writes == ['userdata']
    log, = (phone.kit / 'logs').iterdir()
    assert b'SpringBoard' in log.read_bytes() and b'MyOwnNetwork' not in log.read_bytes() and SERIAL.encode() not in log.read_bytes()
    assert log.name in phone.said and 'springboard' in phone.said
    assert phone.state['mode'] == 'abl'                     # and the phone is where the next try begins


def test_a_phone_that_cannot_find_its_way_back_is_asked_for_by_hand(phone, monkeypatch):
    phone.set(read_back=False)
    monkeypatch.setattr(kit_device, 'by_hand', lambda: phone.set(mode='abl') or print('Volume Down'))
    assert phone.run('install') == 0
    calls = (phone.home / 'calls').read_text()
    assert 'loader fastboot -s 0123SERIAL9 reboot' not in calls and 'Volume Down' in phone.said


def broken_table(phone):
    data = bytearray(table())
    data[8200] ^= 1
    phone.part('sda').write_bytes(data)


REFUSED = {
    'no phone': (lambda p: p.set(mode='gone'), 'Volume Down'),
    'two phones': (lambda p: p.set(devices=2), 'one phone'),
    'another phone': (lambda p: p.set(vars={'product': 'surfaceduo2'}), 'not a Surface Duo 1'),
    'locked': (lambda p: p.set(vars={'unlocked': 'no'}), 'locked'),
    'no slot': (lambda p: p.set(vars={'current-slot': ''}), 'slot'),
    'battery': (lambda p: p.set(vars={'battery-soc-ok': 'no'}), 'battery'),
    'battery in TWRP': (lambda p: p.set(battery=12), 'battery'),
    'no TWRP': (lambda p: (p.kit / 'twrp_duo_011.img').unlink(), 'example.invalid'),
    'another TWRP': (lambda p: (p.kit / 'twrp_duo_011.img').write_bytes(b'TWRP 4'), 'twrp_duo_011.img'),
    'TWRP does not start': (lambda p: p.set(twrp=False), 'TWRP'),
    'broken table': (broken_table, 'checksums'),
    'small phone': (lambda p: p.part('sda').write_bytes(table(20 * GIB)), 'too small'),
    'another modem': (lambda p: p.part('modem_b').write_bytes(b'other' * 1000), '--other-firmware'),
    'a payload that is not empty': (lambda p: (p.kit / 'build/kit/ios.payload').write_bytes(
        (p.kit / 'build/kit/ios.payload').read_bytes().replace(kit_storage.BLANK, bytes(24))), 'storage record'),
    'an image into the record': (lambda p: p.part('boot_b').write_bytes(boot_partition(b'ANDROID!', record=400)), 'verified-boot record'),
    'not built': (lambda p: (p.kit / 'build/kit/done/prestage').unlink(), './duo build'),
    'built by an older kit': (lambda p: setattr(p, 'kit_version', 2), './duo build'),
    'a partition that is not there': (lambda p: p.part('persist').unlink(), 'persist'),
    'an empty partition': (lambda p: p.part('modemst1').write_bytes(b''), 'modemst1'),
}


@pytest.mark.parametrize('why', REFUSED)
def test_each_refusal_comes_before_the_first_write(phone, why):
    damage, said = REFUSED[why]
    damage(phone)
    assert phone.run('install') == 1
    assert phone.writes == [] and said in phone.said and 'Nothing was written' in phone.said, phone.said


def test_another_modem_goes_on_only_when_told_to(phone):
    phone.part('modem_b').write_bytes(b'other' * 1000)
    assert phone.run('install', '--other-firmware') == 0
    assert phone.writes == ['userdata', 'boot_b']


def test_a_backup_that_reads_back_differently_stops(phone, monkeypatch):
    read = kit_device.read
    monkeypatch.setattr(kit_device, 'read', lambda name, to: read(name, to) and to.write_bytes(b'cable'))
    assert phone.run('install') == 1
    assert phone.writes == [] and 'copy' in phone.said


def test_a_copy_that_was_cut_short_on_both_sides_stops(phone, monkeypatch):
    """dd ends at a place it cannot read, over the cable and for the checksum alike."""
    monkeypatch.setattr(kit_device, 'sha256', lambda what, timeout=0, real=kit_device.sha256: real(what.replace('persist bs', 'fsc bs')))
    monkeypatch.setattr(kit_device, 'read', lambda name, to, real=kit_device.read: real({'persist': 'fsc'}.get(name, name), to))
    phone.part('fsc').write_bytes(b'short')
    assert phone.run('install') == 1
    assert phone.writes == [] and 'persist' in phone.said


def test_a_fault_of_the_kit_itself_is_said_with_the_state_of_the_phone(phone, monkeypatch):
    def fault(*_):
        raise TypeError('no such thing')
    monkeypatch.setattr(kit_install, 'make_images', fault)
    assert phone.run('install') == 1
    assert 'TypeError: no such thing' in phone.said and 'Nothing was written' in phone.said


def test_a_cable_out_while_the_boot_partition_is_written(phone):
    phone.set(gone_in_zip=True)
    assert phone.run('install') == 1
    assert phone.writes == ['userdata', 'boot_b']
    assert 'boot_b may be half written' in phone.said and 'Leave the phone on' in phone.said
    assert phone.said.index('Leave the phone on') < phone.said.index('./duo install') < phone.said.index('Volume Down')
    assert 'To try again, switch' not in phone.said
    phone.set(mode='twrp')                                  # the cable is back: the same command goes on by itself
    assert phone.run('install') == 0, phone.said


def test_a_whole_boot_partition_is_not_called_half(phone, monkeypatch):
    def adb(*args, real=kit_device.adb, **options):
        if args == ('reboot',):
            raise ValueError('TWRP does not answer any more')
        return real(*args, **options)
    monkeypatch.setattr(kit_device, 'adb', adb)
    assert phone.run('install') == 1
    assert 'half written' not in phone.said and 'written and checked' in phone.said


def test_another_phone_after_the_flash_is_not_started(phone):
    phone.set(serial_after_flash='OTHER567')
    assert phone.run('install') == 1
    assert 'another phone' in phone.said and 'usb/boot.img' not in (phone.home / 'calls').read_text()


def test_a_phone_that_goes_away_leaves_a_sentence_and_a_way_on(phone):
    phone.set(gone_in_flash=True)
    assert phone.run('install') == 1
    assert '8 of 10' in phone.said and './duo install' in phone.said and 'Volume Down' in phone.said
    assert phone.writes == ['userdata']
    phone.set(mode='abl')
    assert phone.run('install') == 0
    assert phone.writes == ['userdata', 'boot_b'] and len(list((phone.kit / 'backup').iterdir())) == 2


def test_a_zip_that_did_not_write_is_said(phone):
    phone.set(zip_works=False)
    assert phone.run('install') == 1
    assert 'boot_b is as it was' in phone.said and phone.state['mode'] == 'twrp'    # not restarted
    assert 'half written' not in phone.said


def test_slot_a_gets_its_own_partition(phone):
    phone.set(vars={'current-slot': 'a'})
    assert phone.run('install') == 0
    assert phone.writes == ['userdata', 'boot_a']


@pytest.fixture
def installed(phone):
    """A phone that runs iOS already, with data on it, back in fastboot."""
    assert phone.run('install') == 0
    phone.set(mode='abl')
    (phone.home / 'writes').unlink()
    with phone.part('userdata').open('r+b') as data:
        data.seek(DATA_AT)
        data.write(b'my photos')
    phone.word = 'UPDATE'
    return phone


def photos(phone):
    with phone.part('userdata').open('rb') as data:
        data.seek(DATA_AT)
        return data.read(9)


def test_an_update_never_touches_the_data_volume(installed):
    (installed.kit / 'out/ios.img').write_bytes(IOS + b'newer')
    installed.word = 'ERASE'
    assert installed.run('update') == 1 and 'UPDATE' in installed.said and installed.writes == []
    installed.word = 'UPDATE'
    installed.set(mode='abl')
    assert installed.run('update') == 0
    assert installed.writes == ['userdata', 'boot_b'] and photos(installed) == b'my photos'


def test_a_system_that_reaches_the_data_is_never_written(installed, monkeypatch):
    monkeypatch.setattr(kit_storage, 'WRITE_FIRST', len(IOS) // 4096)
    assert installed.run('update') == 1
    assert installed.writes == [] and 'too large' in installed.said


def test_an_update_with_the_same_system_writes_the_boot_partition_alone(installed):
    assert installed.run('update') == 0
    assert installed.writes == ['boot_b'] and photos(installed) == b'my photos'


def test_an_update_that_does_not_start_says_what_is_on_the_phone(installed):
    (installed.kit / 'out/ios.img').write_bytes(IOS + b'newer')
    installed.set(lockscreen=False)
    assert installed.run('update') == 1
    assert installed.writes == ['userdata'] and 'half written' not in installed.said
    assert 'The new iOS is on the phone' in installed.said and 'cannot be put back' in installed.said


def test_an_update_whose_zip_did_not_write_changed_nothing(installed):
    installed.set(zip_works=False)
    assert installed.run('update') == 1
    assert 'Nothing was written to the phone' in installed.said


def test_an_update_goes_on_with_the_modem_that_ios_was_installed_with(installed):
    installed.part('modem_b').write_bytes(b'other' * 1000)
    assert installed.run('update') == 0, installed.said


def test_an_update_copies_the_partitions_as_well(installed):
    assert installed.run('update') == 0
    first, second = sorted((installed.kit / 'backup').iterdir())
    assert (second / 'persist.img').read_bytes() == installed.part('persist').read_bytes()


def test_an_update_refuses_a_phone_without_our_system(phone):
    phone.word = 'UPDATE'
    assert phone.run('update') == 1
    assert phone.writes == [] and './duo install' in phone.said


# ---- the guide's way: installing or updating, by what is on the phone ----

def guided(phone, capsys):
    code = 0
    try:
        kit_install.guided('./duo')
    except ValueError as error:
        code = 1
        print(error)
    phone.said = capsys.readouterr().out
    assert SERIAL not in phone.said
    return code


def numbers(phone):
    said = re.findall(r'^(\d+) of (\d+):', phone.said, re.M)
    return said == [(str(n), str(len(said))) for n in range(1, len(said) + 1)] and len(said)


def test_guided_installs_on_a_phone_without_ios(phone, capsys):
    assert guided(phone, capsys) == 0, phone.said
    assert phone.writes == ['userdata', 'boot_b'] and '1 or 2' not in phone.said and numbers(phone) == 11


def test_guided_keeps_the_data_when_told_to(installed, capsys):
    (installed.kit / 'out/ios.img').write_bytes(IOS + b'newer')
    installed.answers = {'1 or 2': '1'}
    assert guided(installed, capsys) == 0, installed.said
    assert photos(installed) == b'my photos' and installed.writes == ['userdata', 'boot_b'] and numbers(installed) == 11


def test_guided_updates_with_the_modem_that_ios_was_installed_with(installed, capsys, monkeypatch):
    monkeypatch.setattr(kit_install, 'KNOWN_MODEM', {})
    installed.answers = {'1 or 2': '1'}
    assert guided(installed, capsys) == 0, installed.said


def test_guided_refuses_another_modem_for_a_new_installation(installed, capsys, monkeypatch):
    monkeypatch.setattr(kit_install, 'KNOWN_MODEM', {})
    installed.answers, installed.word = {'1 or 2': '2'}, 'ERASE'
    assert guided(installed, capsys) == 1 and '2022.902.48' in installed.said and installed.writes == []


def test_guided_installs_anew_only_with_the_other_word(installed, capsys):
    installed.answers = {'1 or 2': '2'}
    assert guided(installed, capsys) == 1 and installed.writes == [] and photos(installed) == b'my photos'
    installed.word = 'ERASE'
    assert guided(installed, capsys) == 0, installed.said
    assert photos(installed) == bytes(9)


@pytest.mark.parametrize('answer', ['', 'yes', '3'])
def test_guided_assumes_nothing(installed, capsys, answer):
    installed.answers = {'1 or 2': answer}
    assert guided(installed, capsys) == 1 and installed.writes == [] and 'run: ./duo\n' in installed.said


def test_guided_says_its_own_command_when_it_stops(phone, capsys):
    phone.word = 'no'
    assert guided(phone, capsys) == 1 and phone.writes == []
    assert 'run: ./duo\n' in phone.said and 'Nothing was written' in phone.said


@pytest.mark.parametrize('mode, there', [('abl', True), ('loader', True), ('twrp', True), ('gone', False), ('ios', False)])
def test_a_phone_that_can_be_spoken_to_is_present(phone, mode, there):
    phone.set(mode=mode, result='nothing runs')
    assert kit_device.present() is there


def test_restore_writes_back_what_was_there_before_the_first_install(installed):
    installed.word = 'ERASE'
    assert installed.run('install') == 0                    # a second one: its backup has our own image in it
    installed.set(mode='abl')
    (installed.home / 'writes').unlink()
    installed.word = 'RESTORE'
    assert installed.run('restore') == 0, installed.said
    assert installed.writes == ['boot_b']
    assert installed.part('boot_b').read_bytes() == boot_partition(b'ANDROID!stock b')
    assert 'recovery' in installed.said and 'Factory data reset' in installed.said


def another_backup(phone, name, boot, whole=True):
    """One more folder in backup/, later than the others unless its times are changed."""
    first, folder = next((phone.kit / 'backup').iterdir()), phone.kit / 'backup' / name
    folder.mkdir()
    (folder / 'partition-table.bin').write_bytes((first / 'partition-table.bin').read_bytes())
    (folder / 'boot_b.img').write_bytes(boot)
    if whole:
        (folder / 'SHA256SUMS').write_text(f'{hashlib.sha256(boot).hexdigest()}  boot_b.img\n')
    return folder


def test_restore_takes_the_first_good_copy(installed):
    """Not one made after a write that was cut off, and not one whose own making was cut off."""
    another_backup(installed, 'later', boot_partition(b'ANDROID!half of one, half of another'))
    os.utime(another_backup(installed, 'cut-off', boot_partition(b'ANDROID!sto'), whole=False) / 'partition-table.bin', (1, 1))
    installed.word = 'RESTORE'
    assert installed.run('restore') == 0, installed.said
    assert installed.part('boot_b').read_bytes() == boot_partition(b'ANDROID!stock b')


def test_restore_without_a_backup_of_this_phone_is_refused(installed):
    installed.word = 'RESTORE'
    for table_ in (installed.kit / 'backup').glob('*/partition-table.bin'):
        table_.write_bytes(table(99 * GIB))
    assert installed.run('restore') == 1
    assert installed.writes == [] and 'no backup of this phone' in installed.said


def test_restore_refuses_a_backup_that_is_damaged(installed):
    installed.word = 'RESTORE'
    copy, = (installed.kit / 'backup').glob('*/boot_b.img')
    copy.write_bytes(copy.read_bytes()[:-1] + b'x')
    assert installed.run('restore') == 1
    assert installed.writes == [] and 'SHA256SUMS' in installed.said


def test_check_and_log_write_no_partition(installed, monkeypatch):
    monkeypatch.setattr(kit_build, 'check_computer', lambda: [])
    assert installed.run('check') == 0, installed.said
    assert 'can take iOS' in installed.said and installed.state['mode'] == 'ios'
    assert installed.run('check') == 0 and 'Volume Down' in installed.said      # no phone in fastboot: only the computer
    installed.set(mode='abl')
    assert installed.run('log') == 0, installed.said
    log, = (installed.kit / 'logs').iterdir()
    assert log.name in installed.said and b'MyOwnNetwork' not in log.read_bytes()
    assert installed.writes == [] and installed.state['mode'] == 'ios'


def test_a_phone_that_restarts_by_itself_leaves_its_log(installed, monkeypatch):
    monkeypatch.setattr('builtins.input', lambda prompt='': installed.set(mode='gone'))
    assert installed.run('log') == 0, installed.said
    log, = (installed.kit / 'logs').iterdir()
    assert log.name in installed.said and b'SpringBoard' in log.read_bytes()
    assert 'before' in installed.said and 'Traceback' not in installed.said


def test_the_log_is_named_also_when_the_phone_does_not_come_back(phone, monkeypatch):
    phone.set(lockscreen=False, read_back=False)
    monkeypatch.setattr(kit_device, 'by_hand', lambda: phone.set(mode='gone'))
    monkeypatch.setattr(kit_device, 'wait', lambda find, seconds, real=kit_device.wait: real(find, min(seconds, 1)))
    assert phone.run('install') == 1
    log, = (phone.kit / 'logs').iterdir()
    assert log.name in phone.said


def test_a_log_is_not_made_with_another_phones_image(installed):
    (installed.kit / 'build/kit/phone/whose').write_text('0' * 64)
    assert installed.run('log') == 1
    assert installed.state['mode'] == 'abl' and './duo update' in installed.said


def test_check_misses_the_phones_programs_before_it_calls_the_computer_ready(phone, monkeypatch):
    monkeypatch.setattr(kit_build, 'check_computer', lambda: [])
    monkeypatch.setenv('PATH', '/usr/bin:/bin')
    assert phone.run('check') == 1
    assert 'android-platform-tools' in phone.said and 'is ready' not in phone.said


def test_check_says_all_that_is_wrong_at_once(phone, monkeypatch):
    monkeypatch.setattr(kit_build, 'check_computer', lambda: ['The disk has 1 GB free'])
    phone.set(vars={'unlocked': 'no'})
    assert phone.run('check') == 1
    assert '1 GB free' in phone.said and 'locked' in phone.said and phone.writes == []
    (phone.kit / 'twrp_duo_011.img').unlink()
    phone.set(mode='ios')
    assert phone.run('check') == 1
    assert '1 GB free' in phone.said and 'example.invalid' in phone.said
