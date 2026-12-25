"""kit/start.sh, the script behind the README's one line, on a Mac made of files."""
import hashlib
import io
import os
from pathlib import Path
import pty
import re
import shutil
import subprocess
import zipfile

import pytest

ROOT = Path(__file__).resolve().parents[1]
CURL = '''#!/bin/sh
echo "curl $*" >> "{home}/calls"
for url; do :; done
out=/dev/stdout
while [ $# -gt 0 ]; do [ "$1" = -o ] && out=$2; shift; done
case $url in *Homebrew/install*) cat "{home}/install-homebrew" ;; *) cat "{home}/served/${{url##*/}}" > "$out" ;; esac
'''
BREW = '''#!/bin/sh
echo "brew $*" >> "{home}/calls"
mkdir -p "{brew}/opt/python@3.12/bin" && printf '#!/bin/sh\\n' > "{python}" && chmod +x "{python}"
'''


class Mac:
    def __init__(self, home):
        self.top, self.home, self.served = home, home / 'home', home / 'served'
        self.brew, self.python = home / 'homebrew/bin/brew', home / 'homebrew/opt/python@3.12/bin/python3.12'
        for folder in (self.home, self.served, self.brew.parent, self.python.parent, home / 'bin'):
            folder.mkdir(parents=True)
        names = dict(home=home, brew=home / 'homebrew', python=self.python)
        self.program(home / 'bin/curl', CURL.format(**names))
        self.program(self.brew, BREW.format(**names))
        self.program(self.python, '#!/bin/sh\n')
        (home / 'install-homebrew').write_text(f'cp "{home}/brew-to-be" "{self.brew}"\n')
        shutil.copy(self.brew, home / 'brew-to-be')
        self.serve(b'echo THE KIT RUNS')

    @staticmethod
    def program(path, text):
        path.write_text(text)
        path.chmod(0o755)

    @property
    def called(self):
        calls = self.top / 'calls'
        return calls.read_text() if calls.exists() else ''

    @called.setter
    def called(self, text):
        (self.top / 'calls').write_text(text)

    @property
    def text(self):
        return (ROOT / 'kit/start.sh').read_text().replace('/opt/homebrew', str(self.top / 'homebrew'))

    def serve(self, duo):
        packed = io.BytesIO()
        with zipfile.ZipFile(packed, 'w') as kit:
            info = zipfile.ZipInfo('duo-kit/duo')
            info.create_system, info.external_attr = 3, 0o100755 << 16
            kit.writestr(info, b'#!/bin/sh\n' + duo + b'\n')
            kit.writestr('duo-kit/kit/images.json', '{}')
        (self.served / 'duo-kit.zip').write_bytes(packed.getvalue())
        (self.served / 'SHA256SUMS').write_text(f'{hashlib.sha256(packed.getvalue()).hexdigest()}  duo-kit.zip\n')

    def run(self, answers='', text=None, piped=False, chip='1', folder='.'):
        """The script as the README's line runs it, with ANSWERS typed in a terminal."""
        self.program(self.top / 'bin/sysctl', f'#!/bin/sh\necho {chip}\n')
        (self.home / folder).mkdir(exist_ok=True)
        options = dict(cwd=self.home / folder, capture_output=True, text=True, timeout=30,
                       env={'PATH': f'{self.top / "bin"}:/usr/bin:/bin:/usr/sbin:/sbin', 'HOME': str(self.home),
                            })
        text = self.text if text is None else text
        if piped:
            return subprocess.run(['/bin/bash'], input=text, **options)
        master, slave = pty.openpty()
        try:
            os.write(master, answers.encode())
            return subprocess.run(['/bin/bash', '-c', text], stdin=slave, **options)
        finally:
            os.close(master)
            os.close(slave)


@pytest.fixture
def mac(tmp_path):
    return Mac(tmp_path)


def test_a_first_run_fetches_checks_unpacks_and_starts(mac):
    done = mac.run()
    assert done.returncode == 0 and 'THE KIT RUNS' in done.stdout, done.stderr
    assert (mac.home / 'duo-kit/SHA256SUMS').read_bytes() == (mac.served / 'SHA256SUMS').read_bytes()
    assert [path.name for path in mac.home.iterdir()] == ['duo-kit']
    new = Path(re.search(r'-o (/\S+)/duo-kit.zip', mac.called)[1])      # (macOS's mktemp takes no notice of TMPDIR)
    assert not new.exists() and 'brew' not in mac.called


def test_the_same_release_again_is_not_fetched_again(mac):
    mac.run()
    mac.called = ''
    assert 'THE KIT RUNS' in mac.run().stdout and 'duo-kit.zip' not in mac.called


def test_a_newer_kit_leaves_what_was_downloaded(mac):
    mac.run()
    (mac.home / 'duo-kit/.cache').mkdir()
    (mac.home / 'duo-kit/.cache/ios.ipsw').write_text('16 GB')
    mac.serve(b'echo THE NEWER KIT RUNS')
    assert 'THE NEWER KIT RUNS' in mac.run().stdout and (mac.home / 'duo-kit/.cache/ios.ipsw').exists()


def test_in_the_kit_s_own_folder_it_goes_on_with_that_kit(mac):
    mac.run()
    (mac.home / 'duo-kit/.cache').mkdir()
    mac.called = ''
    assert 'THE KIT RUNS' in mac.run(folder='duo-kit').stdout
    assert 'duo-kit.zip' not in mac.called and not (mac.home / 'duo-kit/duo-kit').exists()


def test_in_a_kit_with_another_name_it_does_not_put_a_second_one(mac):
    mac.run()
    (mac.home / 'duo-kit').rename(mac.home / 'mine')
    done = mac.run(folder='mine')
    assert done.returncode == 1 and './duo' in done.stderr and not (mac.home / 'mine/duo-kit').exists()


def test_a_damaged_kit_is_never_started(mac):
    (mac.served / 'duo-kit.zip').write_bytes(b'half of it')
    done = mac.run()
    assert done.returncode == 1 and 'checksum' in done.stderr and not (mac.home / 'duo-kit').exists()


def test_a_damaged_newer_kit_leaves_the_one_that_is_there(mac):
    mac.run()
    mac.serve(b'echo THE NEWER KIT RUNS')
    (mac.served / 'duo-kit.zip').write_bytes(b'half of it')
    done = mac.run()
    assert done.returncode == 1 and 'RUNS' not in done.stdout and 'THE KIT RUNS' in (mac.home / 'duo-kit/duo').read_text()


def test_unpacking_that_was_cut_off_is_done_again(mac):
    mac.run()
    (mac.home / 'duo-kit/SHA256SUMS').unlink()
    (mac.home / 'duo-kit/duo').write_text('half')
    assert 'THE KIT RUNS' in mac.run().stdout


@pytest.mark.parametrize('what', ['SHA256SUMS', 'duo-kit.zip'])
def test_a_release_that_does_not_come_is_said(mac, what):
    (mac.served / what).unlink()
    done = mac.run()
    assert done.returncode == 1 and 'online' in done.stderr and not (mac.home / 'duo-kit').exists()


@pytest.mark.parametrize('part', [0.3, 0.6, 0.95])
def test_a_script_that_was_cut_off_does_nothing(mac, part):
    mac.run(text=mac.text[:int(len(mac.text) * part)])
    assert not mac.called and not (mac.home / 'duo-kit').exists()


def test_in_a_pipe_it_says_how_to_run_it(mac):
    done = mac.run(piped=True)
    assert done.returncode == 1 and '/bin/bash -c "$(curl' in done.stderr and not mac.called


def test_homebrew_is_installed_only_after_a_yes(mac):
    mac.brew.unlink()
    done = mac.run(answers='n\n')
    assert done.returncode == 1 and 'https://brew.sh' in done.stderr and not mac.called
    assert mac.run(answers='\n').returncode == 1 and not mac.called
    assert 'THE KIT RUNS' in mac.run(answers='y\n').stdout and 'Homebrew/install' in mac.called


def test_python_is_installed_only_after_a_yes(mac):
    mac.python.unlink()
    assert mac.run(answers='no\n').returncode == 1 and not mac.called
    assert 'THE KIT RUNS' in mac.run(answers='yes\n').stdout and 'brew install python@3.12' in mac.called


def test_another_computer_and_a_folder_with_a_space_are_refused(mac):
    assert 'Apple chip' in mac.run(chip='0').stderr
    assert 'space' in mac.run(folder='my files').stderr and not mac.called
