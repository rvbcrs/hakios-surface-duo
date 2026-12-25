#!/usr/bin/env python3
"""Check Git publication candidates for private firmware/build artifacts."""
import json
from pathlib import Path
import subprocess

ROOT = Path(__file__).resolve().parents[1]
PRIVATE_SUFFIXES = {'.ipsw', '.ipa', '.img', '.dmg', '.cdr', '.im4p', '.im4m', '.im4r',
                    '.fw', '.mdt', '.mbn', '.bin', '.macho', '.o', '.a', '.dylib', '.key', '.p12', '.pfx'}
PRIVATE_MAGIC = (b'\xcf\xfa\xed\xfe', b'\xfe\xed\xfa\xcf', b'\xca\xfe\xba\xbe', b'!<arch>\n',
                 b'ANDROID!', b'Version: 1\nSystem-', b'SHNGROOT', b'SHNGDATA', b'-----BEGIN PRIVATE KEY')


def problem(path):
    path = Path(path)
    if path.suffix.lower() in PRIVATE_SUFFIXES or path.suffix.lower().lstrip('.').startswith('b0'):
        return 'firmware, build output or private-key filename'
    if path.is_symlink():
        return 'publication symlink requires explicit source review'
    if path.is_file():
        with path.open('rb') as stream:
            header = stream.read(128)
        if any(header.startswith(magic) for magic in PRIVATE_MAGIC):
            return 'firmware, executable, archive or private-key content'
    return None


def audit(root=ROOT):
    raw = subprocess.check_output(['git', '-C', str(root), 'ls-files', '--cached', '--others', '--exclude-standard', '-z'])
    names = sorted(set(name.decode() for name in raw.split(b'\0') if name))
    failures = {}
    for name in names:
        error = problem(root / name)
        if error:
            failures[name] = error
    return dict(checked=len(names), failures=failures, passed=not failures)


if __name__ == '__main__':
    result = audit()
    print(json.dumps(result, indent=2))
    raise SystemExit(0 if result['passed'] else 1)
