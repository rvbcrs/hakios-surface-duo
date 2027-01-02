#!/usr/bin/env python3
"""The HakiOS checkout of the Duo 1 port.

  prepare [--reset]   build/hakios at the pinned commit of sources.json, branch duo1 with
                      vendor/patches/hakios applied in order, and the hakios/epsilon package
                      brought in with HakiOS's own tools/device.py once it exists
  export              our commits on duo1 (pin..duo1) written back as vendor/patches/hakios/NNNN-*.patch
  storage             the owner's own partition (storage { }) from the local inputs/hakios/epsilon-storage.dts into
                      the checkout's copy of the package (prepare does it too); rebuild the kernel after it

Only git and HakiOS's device tool run here: nothing talks to a phone.
"""
import argparse
import json
from pathlib import Path
import re
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
CHECKOUT = ROOT / 'build' / 'hakios'
PATCHES = ROOT / 'vendor' / 'patches' / 'hakios'
PACKAGE = ROOT / 'hakios' / 'epsilon'
BRANCH = 'duo1'
# This phone's partition for writes: its GUIDs are the phone's, so the section stays out of Git (inputs/ is ignored)
STORAGE = ROOT / 'inputs' / 'hakios' / 'epsilon-storage.dts'
NUMBERED = re.compile(r'^(\d{4})-.+\.patch$')


def read_pin(sources):
    entry = json.loads(Path(sources).read_text())['hakios']
    return entry['url'], entry['commit']


def ordered_patches(directory):
    directory = Path(directory)
    if not directory.is_dir():
        return []
    found = [p for p in directory.iterdir() if NUMBERED.match(p.name)]
    return sorted(found, key=lambda p: int(NUMBERED.match(p.name).group(1)))


def _git(checkout, *args):
    return subprocess.run(['git', '-C', str(checkout), *args], check=True, capture_output=True, text=True).stdout


def _ok(checkout, *args):
    return subprocess.run(['git', '-C', str(checkout), *args], capture_output=True).returncode == 0


def check_base(checkout, commit):
    if not _ok(checkout, 'rev-parse', '--verify', '--quiet', commit + '^{commit}'):
        raise ValueError(f'the pin {commit} is not in the checkout {checkout}')
    if not _ok(checkout, 'merge-base', '--is-ancestor', commit, BRANCH):
        raise ValueError(f'{BRANCH} does not descend from the pin {commit}')


def fetch_pin(checkout, url, commit):
    """COMMIT in CHECKOUT, asked for by its hash: upstream renames and rewrites its branches."""
    if not (checkout / '.git').exists():
        subprocess.run(['git', 'init', '-q', str(checkout)], check=True)
        _git(checkout, 'remote', 'add', 'origin', url)
    if not _ok(checkout, 'rev-parse', '--verify', '--quiet', commit + '^{commit}'):
        subprocess.run(['git', '-C', str(checkout), 'fetch', 'origin', commit], check=True)


def prepare(reset=False):
    url, commit = read_pin(ROOT / 'sources.json')
    fetch_pin(CHECKOUT, url, commit)
    if _git(CHECKOUT, 'status', '--porcelain').strip():
        raise SystemExit('build/hakios has uncommitted changes: commit and export them, or discard them, first')
    exists = _ok(CHECKOUT, 'rev-parse', '--verify', '--quiet', 'refs/heads/' + BRANCH)
    if exists and not reset:
        check_base(CHECKOUT, commit)
        _git(CHECKOUT, 'checkout', '-q', BRANCH)
        print(f'build/hakios: {BRANCH} already prepared on {commit[:12]} (--reset rebuilds it from the patches)')
    else:
        # ponytail: --reset drops duo1 commits that were never exported; export first
        _git(CHECKOUT, 'checkout', '-q', '-B', BRANCH, commit)
        for patch in ordered_patches(PATCHES):
            subprocess.run(['git', '-C', str(CHECKOUT), 'am', '-q', str(patch)], check=True)
        print(f'build/hakios: {BRANCH} = {commit[:12]} + {len(ordered_patches(PATCHES))} patches')
    check_base(CHECKOUT, commit)
    if (PACKAGE / 'board.dts').exists():
        subprocess.run([sys.executable, 'tools/device.py', 'add', '--from', str(PACKAGE)], cwd=CHECKOUT, check=True)
        add_storage()


def add_storage():
    """storage { } into the checkout's (git-ignored) board file, when the local file is there and it is not in yet."""
    board = CHECKOUT / 'arch/arm64/boot/dts/epsilon/board.dts'
    text = board.read_text()
    if not STORAGE.exists() or 'storage {' in text:
        return False
    head, end, _ = text.rpartition('};')
    if not end:
        raise ValueError(f'{board} does not end in a node')
    board.write_text(head + STORAGE.read_text().strip('\n') + '\n};\n')
    return True


def export():
    _, commit = read_pin(ROOT / 'sources.json')
    check_base(CHECKOUT, commit)
    PATCHES.mkdir(parents=True, exist_ok=True)
    for old in ordered_patches(PATCHES):
        old.unlink()
    _git(CHECKOUT, 'format-patch', '-q', '--zero-commit', '--no-signature', '-o', str(PATCHES), f'{commit}..{BRANCH}')
    for patch in ordered_patches(PATCHES):
        print(patch.relative_to(ROOT))


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest='command', required=True)
    sub.add_parser('prepare').add_argument('--reset', action='store_true')
    sub.add_parser('export')
    sub.add_parser('storage')
    args = parser.parse_args()
    try:
        if args.command == 'storage':
            print('storage { } added' if add_storage() else 'nothing to add (no local file, or already in)')
        else:
            prepare(args.reset) if args.command == 'prepare' else export()
    except (ValueError, subprocess.CalledProcessError) as error:
        raise SystemExit(str(error))


if __name__ == '__main__':
    main()
