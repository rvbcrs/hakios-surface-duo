"""duo build: downloads that go on, steps that are not done twice, and nothing that touches a phone (tools/kit_build.py)."""
import hashlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import io
import json
from pathlib import Path
import re
import shutil
import struct
import subprocess
import sys
import threading
import types
import zlib

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'tools'))
import duet_stage
import duo
import kit_build
import kit_fd
import kit_release
import openduet

FILE = bytes(range(256)) * 5000
SHA = hashlib.sha256(FILE).hexdigest()
built = pytest.mark.skipif(not (duet_stage.BUILD / 'FV/SM8150_EFI.fd').exists() or not openduet.LOGO.exists()
                           or not kit_release.OPENDUET.exists(), reason='needs the built UEFI images and the logo of the IPSW')


@pytest.fixture
def server():
    """A web server for FILES ({path: bytes}); it breaks off the first CUT answers after 1000 bytes, and like
    Microsoft's it sends /moved on to the file itself."""
    files, asked, state = {'/file': FILE}, [], types.SimpleNamespace(cut=0)

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            asked.append((self.path, self.headers.get('Range')))
            if self.path == '/moved':
                self.send_response(302)
                self.send_header('Location', '/file')
                self.end_headers()
                return
            if self.path not in files:
                self.send_error(404)
                return
            data = files[self.path]
            start = int(re.match(r'bytes=(\d+)-', self.headers.get('Range') or 'bytes=0-')[1])
            self.send_response(206 if start else 200)
            self.send_header('Content-Length', str(len(data) - start))
            self.end_headers()
            if state.cut:
                state.cut -= 1
                self.wfile.write(data[start:start + 1000])
                self.close_connection = True
                return
            self.wfile.write(data[start:])

        def log_message(self, *_):
            pass

    httpd = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    yield types.SimpleNamespace(url=f'http://127.0.0.1:{httpd.server_port}', files=files, asked=asked, state=state)
    httpd.shutdown()


@pytest.fixture
def kit(tmp_path, monkeypatch):
    """An empty kit folder."""
    for name in ('ROOT', 'KIT', 'WORK', 'OUT', 'DOWNLOADS'):
        monkeypatch.setattr(kit_build, name, tmp_path / {'ROOT': '', 'KIT': 'kit'}.get(name, name.lower()))
    monkeypatch.setattr(kit_build, 'check_computer', lambda: [])
    return tmp_path


def test_a_broken_download_goes_on_where_it_stopped(server, tmp_path):
    server.state.cut = 1
    kit_build.download(server.url + '/file', tmp_path / 'f', len(FILE), SHA)
    assert (tmp_path / 'f').read_bytes() == FILE
    assert server.asked == [('/file', None), ('/file', 'bytes=1000-')]
    kit_build.download(server.url + '/file', tmp_path / 'f', len(FILE), SHA)
    assert len(server.asked) == 2                            # there already
    (tmp_path / 'g.part').write_bytes(FILE[:500])            # what an earlier run of the program left
    kit_build.download(server.url + '/moved', tmp_path / 'g', len(FILE), SHA)
    assert (tmp_path / 'g').read_bytes() == FILE and server.asked[2:] == [('/moved', 'bytes=500-'), ('/file', 'bytes=500-')]


def test_a_file_with_the_wrong_hash_is_not_kept(server, tmp_path):
    server.files['/file'] = FILE[:-1] + b'x'
    for _ in range(2):
        with pytest.raises(ValueError, match='not the file'):
            kit_build.download(server.url + '/file', tmp_path / 'f', len(FILE), SHA)
        assert list(tmp_path.iterdir()) == []
    assert server.asked == [('/file', None)] * 2


def test_a_server_that_is_gone_is_said_in_words(tmp_path, monkeypatch):
    monkeypatch.setattr(kit_build, 'PAUSE', 0)
    with pytest.raises(kit_build.NoConnection, match='run the same command again'):
        kit_build.download('http://127.0.0.1:9/f', tmp_path / 'f', 10, SHA)


@pytest.fixture
def steps(kit, monkeypatch):
    """Three steps that count, each with an input file; a step named in FAILS fails once, halfway."""
    counts, fails = {'one': 0, 'two': 0, 'three': 0}, set()

    def step(name):
        def run():
            counts[name] += 1
            if name in fails:
                fails.discard(name)
                raise ValueError(f'{name} went wrong')
        return run

    for name in counts:
        (kit / name).write_text(name)
    monkeypatch.setattr(kit_build, 'STEPS', [(name, step(name)) for name in counts])
    monkeypatch.setattr(kit_build, 'INPUTS', {name: [name] for name in counts})
    return types.SimpleNamespace(counts=counts, fails=fails)


def test_a_finished_step_is_not_done_again(steps, capsys):
    steps.fails.add('three')
    assert duo.main(['build']) == 1
    assert 'three went wrong' in capsys.readouterr().err
    assert duo.main(['build']) == 0
    assert list(steps.counts.values()) == [1, 1, 2]


def test_a_step_is_done_again_when_its_input_changed(kit, steps):
    assert duo.main(['build']) == 0
    (kit / 'two').write_text('another kit version')
    assert duo.main(['build']) == 0
    assert list(steps.counts.values()) == [1, 2, 2]


def test_a_step_that_was_cut_off_does_not_count_for_an_older_kit(kit, steps):
    assert duo.main(['build']) == 0
    (kit / 'two').write_text('another kit version')
    steps.fails.add('two')
    assert duo.main(['build']) == 1
    (kit / 'two').write_text('two')                          # the first version again: its result is half overwritten
    assert duo.main(['build']) == 0
    assert list(steps.counts.values()) == [1, 3, 2]


def test_what_is_wrong_is_said_before_the_first_download(server, tmp_path, monkeypatch, capsys):
    folder = tmp_path / 'my kit'
    folder.mkdir()
    monkeypatch.setattr(kit_build, 'ROOT', folder)
    monkeypatch.setattr(kit_build, 'WORK', folder / 'build/kit')
    monkeypatch.setattr(kit_build, 'TOOLS', {**kit_build.TOOLS, 'sevenzip': str(tmp_path / 'no/7zz')})
    monkeypatch.setattr(kit_build.shutil, 'disk_usage', lambda path: shutil._ntuple_diskusage(500 << 30, 460 << 30, 40 << 30))
    monkeypatch.setattr(kit_build, 'STEPS', [('ipsw', lambda: kit_build.download(server.url + '/file', folder / 'f', len(FILE), SHA))]
                        + kit_build.STEPS[1:])
    problems = kit_build.check_computer()
    assert len(problems) == 3
    assert any('40 GB' in p for p in problems) and any('brew install sevenzip' in p for p in problems)
    assert any('space' in p for p in problems)
    assert duo.main(['build']) == 1 and server.asked == []
    said = capsys.readouterr().err
    assert all(problem in said for problem in problems)


def test_a_file_the_server_does_not_have_is_no_lost_connection(server, tmp_path, monkeypatch):
    monkeypatch.setattr(kit_build, 'PAUSE', 0)
    with pytest.raises(ValueError) as error:
        kit_build.download(server.url + '/nothing', tmp_path / 'f', len(FILE), SHA)
    assert not isinstance(error.value, kit_build.NoConnection) and '404' in str(error.value)


def test_the_missing_programs_are_named_as_homebrew_calls_them(tmp_path, monkeypatch):
    (tmp_path / '7zz').touch()
    monkeypatch.setattr(kit_build, 'TOOLS', {'sevenzip': tmp_path / '7zz', 'blacktop/tap/ipsw': tmp_path / 'ipsw'})
    assert kit_build.missing() == ['blacktop/tap/ipsw']


def test_the_guide_s_build_does_not_send_the_user_elsewhere(kit, monkeypatch, capsys):
    monkeypatch.setattr(kit_build, 'STEPS', [('small', lambda: None)])
    monkeypatch.setattr(kit_build, 'INPUTS', {'small': []})
    kit_build.build()
    assert 'Next: ./duo install' in capsys.readouterr().out
    kit_build.build(after='')
    assert './duo' not in capsys.readouterr().out


def test_every_tool_and_script_of_the_kit_counts_as_an_input():
    """A newer kit over an older one: what a changed file makes is made again."""
    counted = [what for whats in kit_build.INPUTS.values() for what in whats if isinstance(what, str)]
    assert {'tools', 'kit', 'build/hakios'} <= set(counted)


def test_a_result_of_an_older_kit_is_not_finished(kit, steps):
    assert duo.main(['build']) == 0
    (kit / 'out').mkdir()
    (kit / 'out/ios.img').touch()
    assert kit_build.finished()
    (kit / 'three').write_text('another kit version')
    assert not kit_build.finished()


def test_a_disk_without_links_is_said_before_the_first_download(tmp_path, monkeypatch):
    def none(*_, **__):
        raise OSError(45, 'Operation not supported')
    monkeypatch.setattr(kit_build, 'ROOT', tmp_path)
    monkeypatch.setattr(kit_build, 'WORK', tmp_path / 'work')
    assert 'APFS' not in ' '.join(kit_build.check_computer())
    for name in ('link', 'symlink'):
        with monkeypatch.context() as exfat:
            exfat.setattr(kit_build.os, name, none)
            assert 'APFS' in ' '.join(kit_build.check_computer())
    assert not [path for path in tmp_path.iterdir() if path.name != 'work']


def test_an_older_macos_is_named_and_not_refused(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(kit_build, 'ROOT', tmp_path)
    monkeypatch.setattr(kit_build, 'WORK', tmp_path / 'work')
    said = []
    for version in ('27.3', '28.0', '26.7'):
        monkeypatch.setattr(kit_build.platform, 'mac_ver', lambda: (version, ('', '', ''), 'arm64'))
        said.append((kit_build.check_computer(), capsys.readouterr().out))
    assert said[0] == said[1] and said[0][0] == said[2][0]
    assert '26.7' in said[2][1] and '27.3' in said[2][1] and '27.3' not in said[0][1]


def test_the_room_that_a_cut_off_build_took_counts_as_room(tmp_path, monkeypatch):
    for name in ('ROOT', 'WORK', 'DOWNLOADS', 'IOS'):
        monkeypatch.setattr(kit_build, name, tmp_path / name)
    kit_build.ROOT.mkdir()
    kit_build.DOWNLOADS.mkdir()

    def says(free):
        monkeypatch.setattr(kit_build.shutil, 'disk_usage', lambda path: shutil._ntuple_diskusage(0, 0, free << 30))
        return [p for p in kit_build.check_computer() if 'GB free' in p]
    every = sum(kit_build.ROOM.values())
    assert says(every - 1) and not says(every)
    for path, gb in (('DOWNLOADS/x.ipsw.part', 10), ('DOWNLOADS/2022.zip.part', 1), ('IOS.sparsebundle/bands/0', 25)):
        (tmp_path / path).parent.mkdir(parents=True, exist_ok=True)
        with (tmp_path / path).open('wb') as file:           # (all hole: it takes no room here)
            file.truncate(gb << 30)
        every -= gb
        assert says(every - 1) and not says(every)
    (kit_build.WORK / 'done').mkdir(parents=True)
    (kit_build.WORK / 'done/ipsw').touch()                   # what a finished step left is no room for the others
    every -= kit_build.ROOM['ipsw'] - 10
    assert says(every - 1) and not says(every)


def test_ios_is_unpacked_into_an_empty_volume(kit, monkeypatch):
    """What an older kit or a build that was cut off left in it is not taken for this one's."""
    monkeypatch.setattr(kit_build, 'IOS', kit / 'v')
    old = kit / 'v.sparsebundle/bands/0'
    old.parent.mkdir(parents=True)
    old.write_bytes(b'x')
    ran = []
    monkeypatch.setattr(kit_build, '_run', lambda name, command, **_: ran.append(command[1]))

    def script(*_):
        assert not old.exists() and ran == ['create', 'attach']
        raise ValueError('far enough')
    monkeypatch.setattr(kit_build, '_script', script)
    monkeypatch.setattr(kit_build, '_ipsw', lambda: kit / 'x.ipsw')
    with pytest.raises(ValueError, match='far enough'):
        kit_build.unpack()


def test_the_unpacked_ios_may_be_thrown_away(kit, monkeypatch):
    """34 GB nobody needs once the images are there; the next kit's build unpacks it again."""
    monkeypatch.setattr(kit_build, 'IOS', kit / 'v')
    ran = []

    def unpack():
        ran.append('unpack')
        (kit / 'v.sparsebundle').mkdir()

    def system():
        ran.append('system')
        (kit / 'out').mkdir(exist_ok=True)
        (kit / 'out/ios.img').touch()
    monkeypatch.setattr(kit_build, 'STEPS', [('unpack', unpack), ('system', system)])
    monkeypatch.setattr(kit_build, 'INPUTS', {'unpack': [], 'system': ['tools']})
    (kit / 'tools').write_text('one kit')
    assert duo.main(['build']) == 0
    (kit / 'v.sparsebundle').rmdir()
    assert duo.main(['build']) == 0 and ran == ['unpack', 'system']
    (kit / 'tools').write_text('the next')
    assert duo.main(['build']) == 0 and ran == ['unpack', 'system'] * 2


def test_no_device_command_is_ever_run():
    """Nothing the build runs names adb or fastboot as a program, or loads what does (the kit's proof runs a whole build
    with stand-ins for both)."""
    for name in ('kit_build', 'kit_fd', 'kit_fill', 'hakios_ram', 'duet_stage', 'openduet', 'ram_payload', 'bootimage',
                 'prepare_gpu_firmware', 'prepare_sensor_files', 'ulog_ram', 'kit_storage'):
        assert not re.search(r'''['"](\S*/)?(adb|fastboot)['" ]|kit_device|kit_install''', (ROOT / f'tools/{name}.py').read_text()), name


def apples(png):
    """PNG as Apple's tools leave it in iOS: a CgBI chunk, and the picture's data without zlib's frame."""
    out, at = png[:8] + struct.pack('>I4sI', 4, b'CgBI', 0x50002002) + bytes(4), 8
    while at < len(png):
        size, kind = struct.unpack_from('>I4s', png, at)
        body = png[at + 8:at + 8 + size]
        if kind == b'IDAT':
            packer = zlib.compressobj(wbits=-15)
            body = packer.compress(zlib.decompress(body)) + packer.flush()
        out += struct.pack('>I', len(body)) + kind + body + struct.pack('>I', zlib.crc32(kind + body))
        at += 12 + size
    return out


@pytest.mark.skipif(not (openduet.KIT / 'tools/mk-splashfont.py').exists(), reason='needs HackiOS\'s UEFI kit unpacked')
def test_the_logo_is_read_without_a_program_of_the_mac(tmp_path, monkeypatch):
    from PIL import Image, ImageDraw
    picture = Image.new('RGBA', (40, 50), (0, 0, 0, 0))
    ImageDraw.Draw(picture).ellipse((5, 5, 34, 44), fill=(255, 255, 255, 255))
    plain = io.BytesIO()
    picture.save(plain, 'PNG')
    logo = tmp_path / 'logo.png'
    logo.write_bytes(apples(plain.getvalue()))
    monkeypatch.setattr(openduet.subprocess, 'run', None)
    width, height, values = openduet.logo_values(logo)
    assert (width, height) == (38, 48) and len(values) == 38 * 48    # 30 x 40, and 4 on each side
    assert values[24 * 38 + 19] > 200 and values[0] < 50             # inside, and outside


@built
def test_what_was_cut_out_comes_back(server, kit, monkeypatch):
    """Our images without what is not ours, and from the user's own copies the ones we built."""
    kit_release.images(kit / 'kit')
    cut = json.loads((kit / 'kit/images.json').read_text())
    parts = kit_fd.closed_parts()
    for name in ('prestage.bin', 'openduet.img'):
        data = (kit / 'kit' / name).read_bytes()
        assert not any(part in data for part in parts.values()), name
    assert not any(part in kit_fd.inner((kit / 'kit/prestage.bin').read_bytes()[-kit_fd.FD_BYTES:]) for part in parts.values())
    # the files as their public repositories have them, from the server here
    for name, path in kit_fd.closed_files().items():
        assert cut['sources'][name]['url'].startswith('https://raw.githubusercontent.com/WOA-Project/')
        assert Path(cut['sources'][name]['url']).name == Path(path).name
        server.files['/' + name] = (kit_fd.MU / path).read_bytes()
        cut['sources'][name]['url'] = server.url + '/' + name
    (kit / 'kit/images.json').write_text(json.dumps(cut))
    kit_build.drivers()
    source = kit_release.OPENDUET.read_bytes()
    kit_build.WORK.mkdir(exist_ok=True)
    trees = duet_stage.dtb(source)
    kit_build.uefi(trees)
    whole = duet_stage.firmware(kit_build.WORK / 'prestage.bin')
    assert kit_fd.inner(whole[-kit_fd.FD_BYTES:]) == kit_fd.inner((duet_stage.BUILD / 'FV/SM8150_EFI.fd').read_bytes())
    image = (kit_build.WORK / 'UEFI-duo.img').read_bytes()
    assert duet_stage.duet_image(image) == duet_stage.duet_image(source) and duet_stage.dtb(image) == trees
    ours, theirs = duet_stage.header(image), duet_stage.header(source)
    assert [ours[i] for i in (1, 3, 6, 9)] == [theirs[i] for i in (1, 3, 6, 9)]     # what duet_stage.py takes from it
    with pytest.raises(ValueError, match='device trees'):
        kit_build.uefi(trees[:-1] + b'x')


@pytest.mark.skipif(sys.platform != 'darwin', reason='macOS marks what a browser fetched')
def test_a_kit_that_macos_would_block_is_named_before_anything_runs(tmp_path, monkeypatch):
    program = tmp_path / 'kit/prebuilt/pacstrip'
    program.parent.mkdir(parents=True)
    program.write_bytes(b'x')
    monkeypatch.setattr(kit_build, 'ROOT', tmp_path)
    monkeypatch.setattr(kit_build, 'KIT', tmp_path / 'kit')
    monkeypatch.setattr(kit_build, 'WORK', tmp_path / 'work')
    assert 'quarantine' not in ' '.join(kit_build.check_computer())
    subprocess.run(['xattr', '-w', 'com.apple.quarantine', '0083;676a0000;Safari;1', program], check=True)
    assert f'xattr -dr com.apple.quarantine {tmp_path}' in ' '.join(kit_build.check_computer())
