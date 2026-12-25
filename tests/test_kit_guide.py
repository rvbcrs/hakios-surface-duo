"""./duo without a command: the whole way, on the phone made of files of tests/test_kit_install.py."""
import builtins
import os
from pathlib import Path
import shutil
import subprocess
import sys
import types

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'tools'))
sys.path.insert(0, str(ROOT / 'tests'))
import kit_build
import kit_guide
import kit_install
from test_kit_install import phone            # noqa: F401 (the fixture)

TWRP = 'twrp_duo_011.img'


@pytest.fixture
def new(phone, tmp_path, monkeypatch):                                # noqa: F811
    """A Mac with nothing on it but the kit, and a phone in fastboot. DONE is what was done, in order."""
    phone.done, phone.downloads, phone.opened = [], tmp_path / 'home/Downloads', None
    phone.comes_with_the_build, phone.cut_off = True, []
    phone.answers = {'Enter': '', 'Install them': 'y'}
    phone.downloads.mkdir(parents=True)
    monkeypatch.setenv('HOME', str(phone.downloads.parent))
    monkeypatch.setattr('sys.stdin', types.SimpleNamespace(isatty=lambda: True))
    (phone.kit / TWRP).unlink()
    # the programs, and what brings them
    programs, later = tmp_path / 'bin', tmp_path / 'later'
    later.mkdir()
    for name in ('adb', 'fastboot'):
        shutil.move(programs / name, later / name)
    monkeypatch.setattr(kit_build, 'TOOLS', {'sevenzip': tmp_path / '7zz'})
    monkeypatch.setattr(kit_build, 'check_computer', lambda: ['missing: ' + name for name in kit_build.missing()])

    def outside(command, **_):
        """In place of the programs the guide starts on the Mac."""
        if command[:2] == ['brew', 'install']:
            phone.done.append('cask' if '--cask' in command else 'brew')
            if '--cask' in command:
                for name in ('adb', 'fastboot'):
                    shutil.copy(later / name, programs / name)
            else:
                assert command[2:] == ['sevenzip']
                (tmp_path / '7zz').touch()
        elif command[0] == 'open':
            phone.done.append('open')
            (phone.opened or (lambda: (phone.downloads / TWRP).write_bytes(b'TWRP')))()
        else:
            raise AssertionError(command)
        return types.SimpleNamespace(returncode=0)

    monkeypatch.setattr(kit_guide, 'subprocess', types.SimpleNamespace(
        run=outside, Popen=lambda command: phone.done.append(command[0]), CalledProcessError=subprocess.CalledProcessError))
    # the images, which are there only after the build
    shutil.move(phone.kit / 'out/ios.img', later / 'ios.img')
    shutil.move(phone.kit / 'build/kit/done', later / 'done')

    def build(after):
        assert after == ''
        phone.done.append('build')
        (phone.kit / 'build/kit/done').mkdir(exist_ok=True)
        if phone.cut_off:
            raise phone.cut_off.pop()
        shutil.copy(later / 'ios.img', phone.kit / 'out/ios.img')
        shutil.copytree(later / 'done', phone.kit / 'build/kit/done', dirs_exist_ok=True)
        if phone.comes_with_the_build:
            phone.set(mode='abl')

    monkeypatch.setattr(kit_build, 'build', build)
    for name, short in (('look_only', 'look'), ('guided', 'install')):
        def spy(command, real=getattr(kit_install, name), short=short):
            assert command == str(phone.kit / 'duo')
            phone.done.append(short)
            real(command)
        monkeypatch.setattr(kit_install, name, spy)
    return phone


def goes_on(phone):
    """Whether the last thing said is how to go on, also for who pasted the line and is not in the kit's folder."""
    return phone.said.rstrip().endswith(f'cd {phone.kit} && ./duo')


def test_the_whole_way(new):
    assert new.run() == 0, new.said
    assert new.done == ['caffeinate', 'brew', 'cask', 'open', 'look', 'build', 'install'] and new.writes == ['userdata', 'boot_b']
    assert '2022.902.48' in new.said and 'erased' in new.said.split('Enter')[0]
    assert (new.kit / TWRP).read_bytes() == b'TWRP'


def test_what_is_there_is_not_done_again(new):
    assert new.run() == 0, new.said
    new.set(mode='abl')
    new.done.clear()
    new.answers['1 or 2'], new.word = '1', 'UPDATE'
    assert new.run() == 0, new.said
    assert new.done == ['caffeinate', 'install'] and '2022.902.48' not in new.said


def test_a_no_installs_nothing_on_the_mac(new):
    for answer in ('', 'n', 'sevenzip'):
        new.answers['Install them'] = answer
        assert new.run() == 1 and new.done == ['caffeinate'] and 'sevenzip' in new.said and goes_on(new)
        new.done.clear()
    assert new.writes == []


def test_a_mac_that_is_not_fit_stops_it(new, monkeypatch):
    monkeypatch.setattr(kit_build, 'check_computer', lambda: ['The disk has 1 GB free'])
    assert new.run() == 1 and '1 GB free' in new.said and 'open' not in new.done and goes_on(new)


def test_a_phone_that_cannot_take_ios_stops_it_before_the_download(new):
    new.set(vars={'unlocked': 'no'})
    assert new.run() == 1 and 'locked' in new.said and 'build' not in new.done and new.writes == []


def test_the_first_look_can_be_skipped_and_is_asked_again_without_a_phone(new):
    new.set(mode='gone')
    said = iter(['', '', 'skip'])
    new.answers = {'type skip': types.SimpleNamespace(strip=lambda: next(said)), **new.answers}
    assert new.run() == 0, new.said
    assert new.said.count('No phone') == 2 and new.done[-3:] == ['open', 'build', 'install']
    assert '[skip]  a first look' in new.said


@pytest.mark.parametrize('wrong, says', [(dict(vars={'product': 'pixel'}), 'pixel'), (dict(devices=2), '2 phones')])
def test_another_phone_or_two_are_said_with_the_way_on(new, wrong, says):
    new.set(**wrong)
    assert new.run() == 1 and says in new.said and goes_on(new) and new.writes == []


def test_a_lost_connection_does_not_end_the_night_s_work(new, monkeypatch):
    slept = []
    monkeypatch.setattr(kit_guide, 'time', types.SimpleNamespace(sleep=slept.append))
    new.cut_off = [kit_build.NoConnection('it does not come'), kit_build.NoConnection('it does not come')]
    assert new.run() == 0, new.said
    assert new.done[-4:] == ['build', 'build', 'build', 'install'] and slept.count(60) == 2 and 'it does not come' in new.said


def test_a_build_that_stopped_goes_on_without_the_first_look(new):
    new.cut_off = [ValueError('unpack failed')]
    assert new.run() == 1 and 'unpack failed' in new.said and goes_on(new)
    new.done.clear()
    assert new.run() == 0, new.said
    assert new.done == ['caffeinate', 'build', 'install']


def test_another_twrp_in_downloads_is_named(new, monkeypatch):
    looks = []

    def pause(seconds):
        looks.append(seconds)
        if len(looks) == 4:
            (new.downloads / TWRP).write_bytes(b'TWRP')
    monkeypatch.setattr(kit_guide, 'time', types.SimpleNamespace(sleep=pause))
    new.opened = lambda: (new.downloads / 'twrp_duo_012.img').write_bytes(b'newer TWRP')
    assert new.run() == 0, new.said
    assert new.said.count('twrp_duo_012.img is not') == 1


@pytest.mark.parametrize('bad', [b'TWR', b'TWRQ'])                    # half of it; another one of the same length
def test_a_wrong_twrp_in_downloads_is_not_taken(new, bad):
    (new.downloads / TWRP).write_bytes(bad)
    new.opened = lambda: (new.downloads / 'twrp_duo_011 (1).img').write_bytes(b'TWRP')
    assert new.run() == 0, new.said
    assert 'open' in new.done and (new.kit / TWRP).read_bytes() == b'TWRP'


def test_a_twrp_that_is_in_downloads_already_is_taken(new):
    (new.downloads / 'some name.img').write_bytes(b'TWRP')
    assert new.run() == 0, new.said
    assert 'open' not in new.done


@pytest.mark.skipif(os.geteuid() == 0, reason='root reads everything')
def test_downloads_that_cannot_be_read(new):
    new.downloads.chmod(0)
    try:
        new.opened = lambda: (new.kit / TWRP).write_bytes(b'TWRP')
        assert new.run() == 0, new.said
        assert new.said.count('beside duo') == 1 and 'Traceback' not in new.said
    finally:
        new.downloads.chmod(0o755)


def test_without_a_terminal_nothing_is_asked(new, monkeypatch):
    monkeypatch.setattr('sys.stdin', types.SimpleNamespace(isatty=lambda: False))
    assert new.run() == 1 and new.done == [] and new.writes == [] and 'Terminal' in new.said


@pytest.mark.parametrize('at', ['Enter to go on', 'Install them', 'type skip', 'ERASE'])
def test_a_stop_says_how_to_go_on(new, monkeypatch, at):
    def answer(prompt, real=builtins.input):
        if at in prompt:
            raise KeyboardInterrupt
        return real(prompt)
    monkeypatch.setattr('builtins.input', answer)
    assert new.run() == 1 and goes_on(new) and 'Traceback' not in new.said and new.writes == []


def test_a_closed_terminal_does_not_ask_for_ever(new, monkeypatch):
    def gone(prompt):
        raise EOFError
    monkeypatch.setattr('builtins.input', gone)
    assert new.run() == 1 and new.writes == []


def test_the_commands_stay_as_they_were(new):
    with pytest.raises(SystemExit) as stop:
        new.run('--help')
    assert stop.value.code == 0
