"""Validate and wrap the pinned Apple StaticTrustCache for DarwinBoot in RAM."""
import hashlib
import importlib
import json
from pathlib import Path
import struct
import subprocess
import sys
import uuid
import zlib

ROOT = Path(__file__).resolve().parents[1]
MAX_SIZE = 16 * 1024 * 1024


def inspect(data):
    """Check bounded original v1/v2 modules without changing their entry formats."""
    if not 8 <= len(data) <= MAX_SIZE:
        raise ValueError('Trust cache container must fit the DarwinBoot 16 MiB limit')
    count = struct.unpack_from('<I', data)[0]
    if not 0 < count <= 128 or count > (len(data) - 4) // 4:
        raise ValueError('Invalid trust cache module count')
    modules = []
    for index in range(count):
        start = struct.unpack_from('<I', data, 4 + 4 * index)[0]
        end = struct.unpack_from('<I', data, 8 + 4 * index)[0] if index + 1 < count else len(data)
        if (start < 4 + 4 * count or start & 3 or end > len(data) or end < start or end - start < 24):
            raise ValueError('Invalid trust cache module layout')
        version = struct.unpack_from('<I', data, start)[0]
        entry_bytes = {1: 22, 2: 24}.get(version)
        if entry_bytes is None:
            raise ValueError('Unsupported trust cache module version')
        entries = struct.unpack_from('<I', data, start + 20)[0]
        if end - start != 24 + entry_bytes * entries:
            raise ValueError('Invalid trust cache entry count')
        previous = None
        for entry in range(entries):
            offset = start + 24 + entry_bytes * entry
            cdhash = data[offset:offset + 20]
            if not 1 <= data[offset + 20] <= 4 or (previous is not None and previous >= cdhash):
                raise ValueError('Trust cache hashes must be strictly ordered with a supported hash type')
            previous = cdhash
        module = data[start:end]
        modules.append(dict(offset=start, bytes=len(module), entries=entries,
                            version=version, entry_bytes=entry_bytes,
                            uuid=str(uuid.UUID(bytes=bytes(module[4:20]))),
                            sha256=hashlib.sha256(module).hexdigest()))
    return dict(bytes=len(data), sha256=hashlib.sha256(data).hexdigest(),
                module_count=count, modules=modules)


def _apple_payload(data, pins, payload_type=b'trst'):
    if payload_type not in (b'trst', b'rtsc'):
        raise ValueError('Unsupported Apple trust-cache payload type')
    source = ROOT / '.cache/UniXNU-ios27'
    if subprocess.check_output(['git', '-C', str(source), 'rev-parse', 'HEAD'], text=True).strip() != pins['kernel']['commit']:
        raise ValueError('Trust cache parser source differs from sources.json')
    subprocess.run(['git', '-C', str(source), 'diff', '--exit-code', 'HEAD', '--', 'scripts'],
                   stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=True)
    scripts = source / 'scripts'
    sys.path.insert(0, str(scripts))
    try:
        parser = importlib.import_module('unixnu.ipsw')
    finally:
        sys.path.remove(str(scripts))
    if Path(parser.__file__).resolve() != (scripts / 'unixnu/ipsw.py').resolve():
        raise ValueError('Trust cache parser was imported from another source tree')
    try:
        tag, start, size = parser._der(data, 0)
        if (tag != 0x30 or start + size != len(data) or
                not data[start:].startswith(b'\x16\x04IM4P\x16\x04' + payload_type)):
            raise ValueError('Apple trust-cache IM4P type does not match its component')
        return parser.im4p_payload(data)
    except (IndexError, parser.Error) as error:
        raise ValueError('Malformed StaticTrustCache IM4P') from error


def prepare_static(path=None):
    """Return the original Apple module in its offset container and its receipt."""
    pins = json.loads((ROOT / 'sources.json').read_text())
    pin = pins['ios_restore']
    directory = ROOT / 'build/ios27-inputs'
    path = Path(path) if path is not None else directory / 'ipsw' / pin['build'] / Path(pin['static_trust_cache_member']).name
    source_size = path.stat().st_size
    if source_size != pin['static_trust_cache_bytes'] or not 1 <= source_size <= MAX_SIZE:
        raise ValueError('StaticTrustCache source size differs from its pinned input')
    data = path.read_bytes()
    digest = hashlib.sha256(data).hexdigest()
    crc = f'{zlib.crc32(data):08x}'
    sidecar = json.loads(path.with_suffix(path.suffix + '.json').read_text())
    inventory = json.loads((directory / 'root-inventory.json').read_text())
    reference = inventory.get('components', {}).get('StaticTrustCache', {})
    if (pin.get('version') != '27.1' or pin.get('build') != '24A94425' or
            digest != pin['static_trust_cache_sha256'] or len(data) != pin['static_trust_cache_bytes'] or
            crc != pin['static_trust_cache_crc32'] or
            sidecar.get('component') != 'StaticTrustCache' or sidecar.get('member') != pin['static_trust_cache_member'] or
            sidecar.get('size') != len(data) or sidecar.get('sha256') != digest or
            inventory.get('version') != pin['version'] or inventory.get('build') != pin['build'] or
            inventory.get('device_class') != pin['device_class'] or
            reference.get('member') != pin['static_trust_cache_member'] or reference.get('bytes') != len(data) or
            reference.get('zip_crc32') != crc):
        raise ValueError('StaticTrustCache differs from the pinned Apple component or input receipts')
    module = _apple_payload(data, pins)
    bundle = struct.pack('<II', 1, 8) + module
    result = inspect(bundle)
    entry = result['modules'][0]
    if entry['version'] != 2:
        raise ValueError('Pinned StaticTrustCache must retain its original v2 format')
    manifest = dict(kind='apple-static-trust-cache', component='StaticTrustCache',
                    ios_version=pin['version'], ios_build=pin['build'], source_member=pin['static_trust_cache_member'],
                    source_sha256=digest, source_bytes=len(data), source_zip_crc32=crc,
                    module_sha256=entry['sha256'], module_bytes=entry['bytes'],
                    sha256=result['sha256'], bytes=result['bytes'], entries=entry['entries'],
                    module_uuid=entry['uuid'], module_bytes_preserved=True,
                    policy_modified=False, runtime_qualified=False)
    return bundle, manifest


def prepare_restore(path=None):
    """Wrap the original RestoreTrustCache v1 and preserve its 22-byte entries."""
    pins = json.loads((ROOT / 'sources.json').read_text())
    ios = pins['ios_restore']
    pin = ios['restore_trust_cache']
    path = Path(path) if path is not None else ROOT / 'build/ios27-inputs/ipsw' / ios['build'] / Path(pin['member']).name
    if path.stat().st_size != pin['bytes'] or not 1 <= pin['bytes'] <= MAX_SIZE:
        raise ValueError('RestoreTrustCache source size differs from its pinned input')
    data = path.read_bytes()
    receipt = json.loads(path.with_suffix(path.suffix + '.json').read_text())
    hashes = dict(sha256=hashlib.sha256(data).hexdigest(), sha384=hashlib.sha384(data).hexdigest(),
                  zip_crc32=f'{zlib.crc32(data):08x}')
    if (any(hashes[key] != pin[key] or receipt.get(key) != pin[key] for key in hashes) or
            receipt.get('component') != 'RestoreTrustCache' or receipt.get('member') != pin['member'] or
            receipt.get('bytes') != len(data) or receipt.get('build_manifest_sha256') != pin['build_manifest_sha256'] or
            receipt.get('version') != ios['version'] or receipt.get('build') != ios['build'] or
            receipt.get('device_class') != ios['device_class']):
        raise ValueError('RestoreTrustCache differs from the pinned Apple component and download receipt')
    module = _apple_payload(data, pins, b'rtsc')
    bundle = struct.pack('<II', 1, 8) + module
    inspected = inspect(bundle)
    entry = inspected['modules'][0]
    if entry['version'] != 1 or entry['entry_bytes'] != 22:
        raise ValueError('RestoreTrustCache must retain its original v1 entry format')
    return bundle, dict(kind='apple-restore-trust-cache', component='RestoreTrustCache',
                        ios_version=ios['version'], ios_build=ios['build'], source_member=pin['member'],
                        source_sha256=hashes['sha256'], source_sha384=hashes['sha384'], source_zip_crc32=hashes['zip_crc32'],
                        source_bytes=len(data), sha256=inspected['sha256'], bytes=len(bundle),
                        module_sha256=entry['sha256'], module_bytes=entry['bytes'], module_uuid=entry['uuid'],
                        module_version=1, entry_bytes=22, entries=entry['entries'], module_bytes_preserved=True,
                        policy_modified=False, runtime_qualified=False)
