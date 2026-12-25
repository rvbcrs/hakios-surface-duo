#!/usr/bin/env python3
"""Audit the built, uncompressed firmware volume against the selected modules."""
import argparse
import hashlib
import json
from pathlib import Path
import re
import shutil
import struct
import uuid
import ulog_ram

from prepare_uefi import (MU, PKG, PACKAGES, ROOT, LZMA_LIBRARY, LZMA_INPUTS, apriori_components,
                         module_guid, diagnostic_boot_arguments, INSTALL_UFS, INSTALL_ARGS, INSTALL_ROOT_ARGS, UI_BRINGUP_ARGS, EPSILON_REFERENCE_ARGS,
                         INSTALL_USB, INSTALL_ACPI, INSTALL_ACPI_DATA, INSTALL_USB_START_GUID,
                         selected_components)

DXE_APRIORI_GUID = 'fc510ee7-ffdc-11d4-bd41-0080c73c8881'


def verify_lrcpc2_flags(makefile, enabled):
    values = re.findall(r'(?:^|\s)-DIOSDUO_RESTORE_LRCPC2=(\S+)', makefile)
    if (enabled and (not values or any(value != '1' for value in values))) or (not enabled and values):
        raise ValueError('Compiled Restore LRCPC2 profile differs from the audited receipt')


def verify_services_flags(makefile, enabled):
    values = re.findall(r'(?:^|\s)-DIOSDUO_RESTORE_SERVICES=(\S+)', makefile)
    if (enabled and (not values or any(value != '1' for value in values))) or (not enabled and values):
        raise ValueError('Compiled Restore services capacity differs from its firmware profile')


def verify_compressed_provider(provider, enabled):
    if (b'DUOLZMA1' in provider) is not enabled:
        raise ValueError('Compiled RAM provider compression capability differs from its profile')


def verify_installation_data_flags(makefile, enabled):
    values = re.findall(r'(?:^|\s)-DIOSDUO_INSTALLATION_DATA=(\S+)', makefile)
    if (enabled and (not values or any(value != '1' for value in values))) or (not enabled and values):
        raise ValueError('Compiled packed Data handoff differs from its separate installation profile')


def audit_native_lzma_sources():
    hashes = {}
    for relative in LZMA_INPUTS:
        original = (MU / LZMA_LIBRARY / relative).read_bytes()
        staged = PKG / 'NativeLzma' / Path(relative).name
        if staged.read_bytes() != original:
            raise ValueError('Staged native LZMA SDK differs from its pinned input: ' + relative)
        hashes[relative] = hashlib.sha256(original).hexdigest()
    for name in ('RamPayloadLzma.c', 'RamPayloadLzma.h', 'RamPayloadCore.c', 'RamPayloadCore.h'):
        original = (ROOT / 'firmware/Duo1RamPkg' / name).read_bytes()
        if (PKG / name).read_bytes() != original:
            raise ValueError('Compiled RAM decoder adapter differs from its audited source: ' + name)
        hashes[name] = hashlib.sha256(original).hexdigest()
    return hashes


def audit_compressed_relocation(sec, provider, sec_makefile, provider_makefile):
    verify_compressed_provider(sec, True)
    verify_compressed_provider(provider, True)
    if (any(name not in sec_makefile for name in ('RamPayloadSec', 'RamPayloadCore')) or
            'RamPayloadLzma' in sec_makefile or 'RamPayloadLzma' not in provider_makefile):
        raise ValueError('Compressed relocation requires the shared SEC validator and a DXE-only decoder')
    hashes = {}
    for name in ('RamPayloadCore.c', 'RamPayloadCore.h', 'RamPayloadSec.c', 'RamPayload.h',
                 'RamPayloadMemoryMap.inf', 'RamPayloadDxe.c', 'RamPayloadDxe.inf'):
        source = (ROOT / 'firmware/Duo1RamPkg' / name).read_bytes()
        if (PKG / name).read_bytes() != source:
            raise ValueError('Compiled compressed relocation differs from its audited source: ' + name)
        hashes[name] = hashlib.sha256(source).hexdigest()
    return dict(source_sha256=hashes, sec_sha256=hashlib.sha256(sec).hexdigest(),
                provider_sha256=hashlib.sha256(provider).hexdigest(),
                phase='after_memory_peim_before_dxe', wrapper_crc_before_commit=True,
                compressed_crc_before_copy=True, decoded_validation_phase='DXE')


def verify_diagnostic_handoff(data, boot_args, restore_loader=False, restore_services=False):
    from first_exec_receipt import FIXED_ARGS
    from restore_loader_receipt import LRCPC2_ARGS
    if restore_services and not restore_loader:
        raise ValueError('Restore services handoff requires the Restore loader lineage')
    allowed = (FIXED_ARGS, LRCPC2_ARGS) if restore_loader else (FIXED_ARGS,)
    if boot_args not in allowed:
        raise ValueError('Unsupported diagnostic firmware handoff arguments')
    expected = (boot_args + '\0').encode('utf-16le')
    other = LRCPC2_ARGS if boot_args == FIXED_ARGS else FIXED_ARGS
    label = (b'RESTORE SERVICES DIAGNOSTIC' if restore_services else
             b'RESTORE LOADER DIAGNOSTIC' if restore_loader else b'FIRST-EXEC DIAGNOSTIC')
    if expected not in data or (other + '\0').encode('utf-16le') in data or label not in data:
        raise ValueError('Compiled diagnostic handoff differs from its exact audited arguments or label')


def verify_platform_flags(makefile):
    flags = re.findall(r'^CC_FLAGS\s*=\s*(.*)$', makefile, re.M)
    if len(flags) != 1:
        raise ValueError('Missing unambiguous compiled platform flags')
    for name, expected in (
        ('USE_MEMORY_FOR_SERIAL_OUTPUT', '0'), ('USE_SCREEN_FOR_SERIAL_OUTPUT', '0'),
        ('PLATFORM_HAS_ACTLR_EL1_UNIMPLEMENTED_ERRATA', '0'),
        ('PLATFORM_HAS_AMCNTENSET0_EL0_UNIMPLEMENTED_ERRATA', '0'),
        ('PLATFORM_HAS_GIC_V3_WITHOUT_IRM_FLAG_SUPPORT_ERRATA', '0'),
        ('PLATFORM_HAS_PSCI_MEMPROTECT_FAILING_ERRATA', '1'),
    ):
        values = re.findall(r'(?:^|\s)-D\s*' + name + r'=(\S+)', flags[0])
        if not values or any(value != expected for value in values):
            raise ValueError(f'Missing or conflicting compiled platform flag: {name}')


def firmware_files(data):
    if len(data) < 56 or data[40:44] != b'_FVH': raise ValueError('Missing firmware volume header')
    length = struct.unpack_from('<Q', data, 32)[0]
    header = struct.unpack_from('<H', data, 48)[0]
    if length != len(data) or not 56 <= header <= length or header % 2: raise ValueError('Invalid FV size')
    if sum(struct.unpack('<' + 'H' * (header // 2), data[:header])) & 0xffff: raise ValueError('Bad FV checksum')
    offset = (header + 7) & ~7
    found = {}
    while offset + 24 <= length:
        if data[offset:offset + 24] == b'\xff' * 24:
            if any(b != 255 for b in data[offset:]): raise ValueError('Unexpected bytes after erased FV space')
            break
        size = int.from_bytes(data[offset + 20:offset + 23], 'little')
        if size == 0xffffff: raise ValueError('Extended FFS files are not expected in this small firmware')
        if size < 24 or offset + size > length: raise ValueError('Invalid FFS length')
        kind = data[offset + 18]
        guid = str(uuid.UUID(bytes_le=bytes(data[offset:offset + 16])))
        if kind != 0xf0:
            if guid in found: raise ValueError('Duplicate FFS GUID')
            found[guid] = kind
        offset = (offset + size + 7) & ~7
    return found


def firmware_sections(data, guid, section_type):
    firmware_files(data)
    offset = (struct.unpack_from('<H', data, 48)[0] + 7) & ~7
    while offset + 24 <= len(data) and data[offset:offset + 24] != b'\xff' * 24:
        size = int.from_bytes(data[offset + 20:offset + 23], 'little')
        if str(uuid.UUID(bytes_le=bytes(data[offset:offset + 16]))) == guid:
            position, end, found = offset + 24, offset + size, []
            while position + 4 <= end:
                length = int.from_bytes(data[position:position + 3], 'little')
                if length < 4 or position + length > end:
                    raise ValueError('Invalid firmware section length')
                if data[position + 3] == section_type:
                    found.append(data[position + 4:position + length])
                position = (position + length + 3) & ~3
            return found
        offset = (offset + size + 7) & ~7
    raise ValueError('Missing firmware file')


def firmware_section(data, guid, section_type):
    found = firmware_sections(data, guid, section_type)
    if len(found) != 1:
        raise ValueError('Missing or ambiguous firmware section')
    return found[0]


def verify_apriori(data, expected):
    wanted = b''.join(uuid.UUID(guid).bytes_le for guid in expected)
    if firmware_section(data, DXE_APRIORI_GUID, 0x19) != wanted:
        raise ValueError('Compiled APRIORI order differs from upstream selected modules')


def main(xnu=False, ramroot=False, first_exec=None, restore_loader=None, restore_services=None, storage_inspect=False, storage_read=False, installation=False, installation_root=False, installation_data=False, epsilon_ui_bringup=False, epsilon_reference=False):
    if epsilon_reference:
        if any((xnu, ramroot, first_exec is not None, restore_loader is not None, restore_services is not None,
                storage_inspect, storage_read, installation, installation_root, installation_data, epsilon_ui_bringup)):
            raise ValueError('Choose the epsilonOS reference separately')
        installation_data = epsilon_ui_bringup = True
    if epsilon_ui_bringup and not installation_data:
        raise ValueError('epsilon UI bring-up requires the separate installation Data firmware')
    if sum((xnu, ramroot, first_exec is not None, restore_loader is not None, restore_services is not None, storage_inspect, storage_read, installation, installation_root, installation_data)) > 1:
        raise ValueError('Choose one firmware profile')
    installation_root = installation_root or installation_data
    installation = installation or installation_root
    boot_args = diagnostic_boot_arguments(first_exec, restore_loader, restore_services)
    if storage_inspect:
        boot_args = '-v cpus=1 duo1-ufs-inspect=1'
    if storage_read:
        boot_args = '-v cpus=1 duo1-ufs-readonly=1'
    if installation:
        boot_args = EPSILON_REFERENCE_ARGS if epsilon_reference else UI_BRINGUP_ARGS if epsilon_ui_bringup else INSTALL_ROOT_ARGS if installation_root else INSTALL_ARGS
    restore = restore_loader is not None or restore_services is not None
    diagnostic = first_exec is not None or restore
    ramroot = ramroot or diagnostic
    xnu = xnu or ramroot or storage_inspect or storage_read or installation
    selection_name = ('uefi-ui-bringup-components.json' if epsilon_ui_bringup else 'uefi-installation-data-components.json' if installation_data else 'uefi-installation-root-components.json' if installation_root else 'uefi-installation-components.json' if installation else 'uefi-storage-read-components.json' if storage_read else 'uefi-storage-inspect-components.json' if storage_inspect else 'uefi-restore-services-components.json' if restore_services else
                      'uefi-restore-loader-components.json' if restore_loader else 'uefi-first-exec-components.json' if first_exec else
                      'uefi-ramroot-components.json' if ramroot else 'uefi-xnu-components.json' if xnu else 'uefi-components.json')
    if epsilon_reference:
        selection_name = 'uefi-epsilon-reference-components.json'
    selection = json.loads((ROOT / 'build' / selection_name).read_text())
    if selection.get('epsilon_reference', False) is not epsilon_reference or (epsilon_reference and
            (selection.get('reference_ios_build') != '23F84' or selection.get('reference_identity') != 'iPhone18,2')):
        raise ValueError('Firmware selection belongs to another iOS reference')
    if selection.get('epsilon_ui_bringup', False) is not epsilon_ui_bringup:
        raise ValueError('Firmware selection belongs to another UI profile')
    if (selection.get('installation_data', False) is not installation_data or selection.get('installation_root', False) is not installation_root or selection.get('installation', False) is not installation or
            selection['components'] != selected_components(xnu=xnu, installation=installation)):
        raise ValueError('Firmware component set differs from the selected installation/diagnostic profile')
    if (selection.get('ramroot', False) is not ramroot or selection.get('first_exec', False) is not (first_exec is not None) or
            selection.get('restore_loader', False) is not restore or
            selection.get('restore_services', False) is not (restore_services is not None) or
            selection.get('compressed_ram_payload_supported', False) is not restore or
            selection.get('compressed_ram_payload_relocation_supported', False) is not restore):
        raise ValueError('Firmware selection belongs to a different RAM profile')
    if restore_services is not None and (selection.get('capacity_profile') != 'services' or
            selection.get('max_apple_adt_bytes') != 64 * 1024 * 1024):
        raise ValueError('Restore services selection lacks its explicit ADT capacity')
    if restore:
        from first_exec_receipt import FIXED_ARGS
        if selection.get('kernel_boot_args', FIXED_ARGS) != boot_args:
            raise ValueError('Restore firmware selection arguments differ from the audited receipt')
    expected = {}
    for relative in selection['components']:
        if relative.endswith('PrePi/PeiUniCore.inf'): continue
        source = next(base / relative for base in PACKAGES if (base / relative).is_file())
        guid = re.search(r'^\s*FILE_GUID\s*=\s*([\da-fA-F-]+)', source.read_text(), re.M)
        if guid is None: raise ValueError(f'Missing module GUID: {relative}')
        expected[guid[1].lower()] = relative
    if selection.get('storage_inspect', False) is not storage_inspect:
        raise ValueError('Storage inspection selection mismatch')
    if selection.get('storage_read', False) is not storage_read:
        raise ValueError('Storage read-test selection mismatch')
    build_name = ('Build/Duo1RamPkg-UiBringup' if epsilon_ui_bringup else 'Build/Duo1RamPkg-InstallationData' if installation_data else 'Build/Duo1RamPkg-InstallationRoot' if installation_root else 'Build/Duo1RamPkg-Installation' if installation else 'Build/Duo1RamPkg-StorageRead' if storage_read else 'Build/Duo1RamPkg-StorageInspect' if storage_inspect else 'Build/Duo1RamPkg-RestoreServices' if restore_services else
                  'Build/Duo1RamPkg-RestoreLoader' if restore_loader else 'Build/Duo1RamPkg-FirstExec' if first_exec else
                  'Build/Duo1RamPkg-Ramroot' if ramroot else 'Build/Duo1RamPkg-Xnu' if xnu else 'Build/Duo1RamPkg')
    if epsilon_reference:
        build_name = 'Build/Duo1RamPkg-EpsilonReference'
    fv_dir = MU / build_name / 'DEBUG_CLANGPDB/FV'
    for library in (
        'QcomPkg/Library/PlatformPrePiLib/PlatformPrePiLib',
        'Duo1RamPkg/ArmPlatformLib/ArmPlatformLib' if xnu else 'AndromedaPkg/Library/ArmPlatformLib/ArmPlatformLib',
        'Duo1RamPkg/RamPayloadMemoryMap' if xnu else 'QcomPkg/Library/PlatformMemoryMapLib/PlatformMemoryMapLib',
    ):
        verify_platform_flags((fv_dir.parent / 'AARCH64' / library / 'GNUmakefile').read_text())
    sec = 'Duo1RamPkg/PrePi/PeiUniCore' if xnu else 'AndromedaPkg/PrePi/PeiUniCore'
    sec_libs = (fv_dir.parent / 'AARCH64' / sec / 'OUTPUT/static_library_files.lst').read_text()
    verify_services_flags((fv_dir.parent / 'AARCH64' / sec / 'GNUmakefile').read_text(), restore_services is not None)
    if ('PlatformPrePiLib/OUTPUT/PlatformPrePiLib.lib' not in sec_libs or
            'BaseSerialPortLibNull/OUTPUT/BaseSerialPortLibNull.lib' not in sec_libs or
            'EarlyBootPlatform' in sec_libs or 'InMemorySerialPortLib' in sec_libs):
        raise ValueError('Release control must use native platform entry and NULL serial')
    variable_header = (fv_dir.parent / 'AARCH64/MdeModulePkg/Universal/Variable/RuntimeDxe/VariableRuntimeDxe/DEBUG/AutoGen.h').read_text()
    if not re.search(r'^#define _PCD_VALUE_PcdEmuVariableNvModeEnable\s+1U\s*$', variable_header, re.M):
        raise ValueError('Compiled UEFI variables are not configured as RAM-only')
    capsule = fv_dir.parent / 'AARCH64/MdeModulePkg/Universal/CapsuleRuntimeDxe/CapsuleRuntimeDxe'
    header = (capsule / 'DEBUG/AutoGen.h').read_text()
    for pcd in ('PcdCapsuleInRamSupport', 'PcdSupportUpdateCapsuleReset', 'PcdSupportProcessCapsuleAtRuntime'):
        if not re.search(r'^#define _PCD_VALUE_' + pcd + r'\s+(?:0U|\(\(BOOLEAN\)0U\))\s*$', header, re.M):
            raise ValueError(f'Capsule updates are not disabled: {pcd}')
    if 'DxeCapsuleLibNull/OUTPUT/DxeCapsuleLibNull.lib' not in (capsule / 'OUTPUT/static_library_files.lst').read_text():
        raise ValueError('Capsule service must use the null capsule implementation')
    fv = (fv_dir / 'FVMAIN.Fv').read_bytes()
    order = apriori_components((MU / 'Silicon/QC/Sm8150/QcomPkg/Include/APRIORI.inc').read_text(), selection['components'])
    verify_apriori(fv, [module_guid(path) for path in order])
    ulog = ulog_ram.ram_only((MU / ulog_ram.SOURCE_RELATIVE / 'ULogDxe.efi').read_bytes())
    if firmware_section(fv, module_guid('Duo1RamPkg/ULogRam.inf'), 0x10) != ulog:
        raise ValueError('Firmware does not contain the audited RAM-only ULog binary')
    if xnu:
        prepi = (MU / 'Platforms/Duo1RamPkg/PrePi/PrePi.c').read_text()
        memory_hook = ('  Duo1RamPayloadPrepare ();\n'
                       '  Status = MemoryPeim (UefiMemoryBase, UefiMemorySize);\n'
                       '  ASSERT_EFI_ERROR (Status);\n'
                       '  if (!EFI_ERROR (Status)) Duo1RamPayloadPublish ();')
        if (memory_hook not in prepi or prepi.count('Duo1RamPayloadPrepare (') != 1 or
                prepi.count('Duo1RamPayloadPublish (') != 1):
            raise ValueError('RAM reservations and publication must bracket native MemoryPeim exactly once')
        loader_output = ROOT / ('build/darwinboot-restore-services' if restore_services else 'build/darwinboot')
        loader_manifest = json.loads((loader_output / 'manifest.json').read_text())
        trust_validation = loader_manifest.get('trust_cache_validation', {})
        overlay = 'iosduo-darwinboot-services-src' if restore_services else 'iosduo-darwinboot-src'
        prepared_loader = ROOT / '.cache/UniXNU-ios27/build' / overlay / 'DarwinBootPkg/Driver/DarwinBoot.c'
        if (trust_validation.get('module_versions') != [1, 2] or
                trust_validation.get('entry_bytes') != {'1': 22, '2': 24} or
                trust_validation.get('host_tests_passed') is not True or
                trust_validation.get('original_policy_preserved') is not True or
                not prepared_loader.is_file() or hashlib.sha256(prepared_loader.read_bytes()).hexdigest() !=
                trust_validation.get('prepared_driver_sha256')):
            raise ValueError('DarwinBoot lacks the audited original v1/v2 trust-cache validator')
        panic_ram = loader_manifest.get('panic_ram_handoff', {})
        if restore and (panic_ram.get('bytes') != 524288 or
                any(panic_ram.get(key) is not True for key in
                    ('optional_adt_pair', 'within_owned_window', 'zero_initialized', 'host_tests_passed')) or
                panic_ram.get('prepared_driver_sha256') != trust_validation.get('prepared_driver_sha256')):
            raise ValueError('Restore loader lacks the audited owned-window panic-RAM handoff')
        if restore_services is not None and (loader_manifest.get('capacity_profile') != 'services' or
                loader_manifest.get('max_apple_adt_bytes') != 64 * 1024 * 1024 or
                prepared_loader.read_text().count('ReadFile (Root, TreePath, SIZE_64MB, &Tree, &TreeSize)') != 1 or
                'ReadFile (Root, TreePath, SIZE_16MB, &Tree, &TreeSize)' in prepared_loader.read_text()):
            raise ValueError('Restore services lacks its separately audited DarwinBoot ADT bound')
        if restore_services is None and loader_manifest.get('capacity_profile', 'default') != 'default':
            raise ValueError('Legacy firmware contains a different DarwinBoot capacity profile')
        for module in ('RamPayloadMemoryMap', 'RamPayloadDxe', 'XnuBds'):
            flags = (fv_dir.parent / 'AARCH64/Duo1RamPkg' / module / 'GNUmakefile').read_text()
            values = re.findall(r'(?:^|\s)-DIOSDUO_RAMROOT=(\S+)', flags)
            if (ramroot and (not values or any(value != '1' for value in values))) or (not ramroot and values):
                raise ValueError('Compiled RAM payload profile mismatch: ' + module)
            values = re.findall(r'(?:^|\s)-DIOSDUO_FIRST_EXEC=(\S+)', flags)
            if (diagnostic and (not values or any(value != '1' for value in values))) or (not diagnostic and values):
                raise ValueError('Compiled first-exec profile mismatch: ' + module)
            values = re.findall(r'(?:^|\s)-DIOSDUO_RESTORE_LOADER=(\S+)', flags)
            if (restore and (not values or any(value != '1' for value in values))) or (not restore and values):
                raise ValueError('Compiled Restore loader profile mismatch: ' + module)
            verify_services_flags(flags, restore_services is not None)
            verify_lrcpc2_flags(flags, bool(restore and 'duo-lrcpc2=2' in boot_args.split()))
            verify_installation_data_flags(flags, installation_data)
            values = re.findall(r'(?:^|\s)-DIOSDUO_EPSILON_UI=(\S+)', flags)
            if (epsilon_ui_bringup and (not values or any(value != '1' for value in values))) or (not epsilon_ui_bringup and values):
                raise ValueError('Compiled UI modifier differs from the selected firmware profile')
        loader = (loader_output / 'DarwinBoot.efi').read_bytes()
        if firmware_section(fv, module_guid('Duo1RamPkg/DarwinBoot.inf'), 0x10) != loader:
            raise ValueError('Firmware does not contain the audited DarwinBoot binary')
        if 'RamPayloadMemoryMap/OUTPUT/Duo1RamPayloadMemoryMap.lib' not in sec_libs:
            raise ValueError('Kernel payload memory reservations missing from SEC')
        if ramroot:
            provider = firmware_section(fv, module_guid('Duo1RamPkg/RamPayloadDxe.inf'), 0x10)
            if 'kernel.macho.trustcache'.encode('utf-16le') not in provider:
                raise ValueError('Built RAM-root provider lacks the explicit V3 TrustCache file')
            verify_compressed_provider(provider, restore)
            compact = (fv_dir / 'FVMAIN_COMPACT.Fv').read_bytes()
            sec_binary = firmware_section(compact, module_guid('Duo1RamPkg/PrePi/PeiUniCore.inf'), 0x12)
            verify_compressed_provider(sec_binary, restore)
            if restore:
                provider_makefile = (fv_dir.parent / 'AARCH64/Duo1RamPkg/RamPayloadDxe/GNUmakefile').read_text()
                sec_makefile = (fv_dir.parent / 'AARCH64/Duo1RamPkg/RamPayloadMemoryMap/GNUmakefile').read_text()
                compressed_relocation = audit_compressed_relocation(sec_binary, provider, sec_makefile, provider_makefile)
                lzma_sources = audit_native_lzma_sources()
        if diagnostic:
            bds = firmware_section(fv, module_guid('Duo1RamPkg/XnuBds.inf'), 0x10)
            verify_diagnostic_handoff(bds, boot_args, restore, restore_services is not None)
    files = firmware_files(fv)
    executable = {guid for guid, kind in files.items() if kind not in (1, 2)}
    if executable != set(expected):
        raise ValueError(f'Firmware module mismatch: missing {set(expected) - executable}; extra {executable - set(expected)}')
    if storage_inspect or storage_read:
        flags = (fv_dir.parent / 'AARCH64/Duo1RamPkg/XnuBds/GNUmakefile').read_text()
        bds = firmware_section(fv, module_guid('Duo1RamPkg/XnuBds.inf'), 0x10)
        define = '-DIOSDUO_STORAGE_READ=1' if storage_read else '-DIOSDUO_STORAGE_INSPECT=1'
        label = b'DUO1 UFS READ ONLY TEST' if storage_read else b'DUO1 UFS REGISTER INSPECTION'
        if define not in flags or boot_args.encode('utf-16le') not in bds or label not in bds:
            raise ValueError('Storage inspection handoff is not present in the actual BDS')
    output = ROOT / ('build/uefi-ui-bringup' if epsilon_ui_bringup else 'build/uefi-installation-data' if installation_data else 'build/uefi-installation-root' if installation_root else 'build/uefi-installation' if installation else 'build/uefi-storage-read' if storage_read else 'build/uefi-storage-inspect' if storage_inspect else 'build/uefi-restore-services' if restore_services else
                     'build/uefi-restore-loader' if restore_loader else 'build/uefi-first-exec' if first_exec else
                     'build/uefi-ramroot' if ramroot else 'build/uefi-xnu' if xnu else 'build/uefi')
    if epsilon_reference:
        output = ROOT / 'build/epsilon-reference/uefi'
    output.mkdir(exist_ok=True)
    fd = fv_dir / 'SM8150_EFI.fd'
    data = fd.read_bytes()
    if len(data) != 0x300000: raise ValueError('Unexpected Duo 1 firmware size')
    if ramroot and data != compact:
        raise ValueError('Output firmware differs from the audited SEC-containing volume')
    filename = 'duo1-installation.fd' if installation else 'duo1-diagnostics.fd'
    if installation:
        provider = firmware_section(fv, module_guid('Duo1RamPkg/XnuBds.inf'), 0x10)
        other_args = INSTALL_ROOT_ARGS if epsilon_ui_bringup else INSTALL_ARGS if installation_root else INSTALL_ROOT_ARGS
        if ((boot_args + '\0').encode('utf-16le') not in provider or
                (other_args + '\0').encode('utf-16le') in provider or
                b'DUO1 INSTALLATION HANDOFF' not in provider):
            raise ValueError('Installation firmware arguments/entry label differ')
        vendor_hashes = {}
        for relative in (INSTALL_UFS, *INSTALL_USB):
            inf = next(base / relative for base in PACKAGES if (base / relative).is_file())
            binary_name = re.search(r'^\s*PE32\|([^|]+)\|', inf.read_text(), re.M)[1]
            original = inf.parent / binary_name
            if firmware_section(fv, module_guid(relative), 0x10) != original.read_bytes():
                raise ValueError('Installation binary differs from the pinned WOA driver: ' + relative)
            vendor_hashes[relative] = hashlib.sha256(original.read_bytes()).hexdigest()
        if (selection.get('usb_start_event_guid') != INSTALL_USB_START_GUID or
                uuid.UUID(INSTALL_USB_START_GUID).bytes_le not in provider or
                b'USB START EVENT FAILED' not in provider):
            raise ValueError('Installation BDS lacks the WOA USB start event')
        acpi_header = (fv_dir.parent / 'AARCH64/MdeModulePkg/Universal/Acpi/AcpiTableDxe/AcpiTableDxe/DEBUG/AutoGen.h').read_text()
        if not re.search(r'^#define _PCD_VALUE_PcdInstallAcpiSdtProtocol\s+\(\(BOOLEAN\)1U\)', acpi_header, re.M):
            raise ValueError('USB configuration requires the real ACPI SDT protocol')
        if selection.get('data_components') != [INSTALL_ACPI_DATA]:
            raise ValueError('Installation firmware requires pinned Duo ACPI data')
        tables = firmware_sections(fv, module_guid(INSTALL_ACPI_DATA), 0x19)
        if (len(tables) != 12 or {t[:4] for t in tables} !=
                {b'FACP', b'APIC', b'CSRT', b'DBG2', b'DSDT', b'GTDT', b'IORT',
                 b'MCFG', b'PPTT', b'SSDT', b'TPM2'}):
            raise ValueError('Installation ACPI data is missing')
        acpi_hashes = {str(i) + ':' + t[:4].decode(): hashlib.sha256(t).hexdigest()
                       for i, t in enumerate(tables)}
        inf = (MU / 'Platforms' / INSTALL_ACPI_DATA).read_text()
        for relative in re.findall(r'^\s*ASL\|([^\s]+)', inf, re.M):
            if (MU / 'Platforms' / relative).read_bytes() not in tables:
                raise ValueError('Installation ACPI table differs from its pinned source: ' + relative)
        decoder = firmware_section(fv, module_guid('Duo1RamPkg/RamPayloadDxe.inf'), 0x10)
        if installation_data and (b'PACKED DATA BUFFER' not in provider or 'data.dbr'.encode('utf-16le') not in decoder or
                'kernel.macho.trustcache'.encode('utf-16le') not in decoder):
            raise ValueError('Installation Data BDS/provider lacks its seed buffer or immutable trust file')
        verify_compressed_provider(decoder, True)
        lzma_sources = audit_native_lzma_sources()
    shutil.copyfile(fd, output / filename)
    report = {'kind':'duo1-restore-services' if restore_services else 'duo1-restore-loader' if restore_loader else 'duo1-first-exec' if first_exec else 'duo1-ramroot' if ramroot else 'duo1-xnu-stage5' if xnu else 'duo1-uefi-diagnostics', 'source_commit':selection['source_commit'],
              'bytes':len(data), 'sha256':hashlib.sha256(data).hexdigest(),
              'verified_main_volume_modules':sorted(expected.values()),
              'physical_storage_drivers_included':installation, 'contains_xnu':False, 'contains_ios':False,
              'variables_in_ram':True,
              'capsule_updates_enabled':False,
              'platform_build_options_verified':True,
              'verified_apriori_modules':order,
              'upstream_dispatch_order_verified':True,
              'ulog_file_code_removed':True,
              'ulog_ram_sha256':hashlib.sha256(ulog).hexdigest(),
              'early_display_checkpoint':False, 'native_platform_entry':not xnu, 'serial_output':'null',
              'ram_payload_reservations':xnu, 'darwinboot_included':xnu,
              'ramroot_profile':ramroot, 'ram_payload_version':2 if ramroot else 1 if xnu else None,
              'supported_ram_payload_versions':[2, 3] if ramroot else [1] if xnu else [],
              'ram_root_buffer_protocol':ramroot,
              'first_exec_profile':first_exec is not None,
              'restore_loader_profile':restore,
              'restore_services_profile':restore_services is not None,
              'capacity_profile':'services' if restore_services else 'default',
              'max_apple_adt_bytes':64 * 1024 * 1024 if restore_services else 8 * 1024 * 1024,
              'compressed_ram_payload_supported':restore,
              'compressed_ram_payload_relocation_supported':restore,
              'physical_boot_qualified':False}
    if restore:
        report['compressed_ram_payload_relocation'] = compressed_relocation
        report['ram_payload_decompression'] = dict(kind='DUOLZMA1', algorithm='native-edk2-lzma-sdk',
            header_bytes=4096, dictionary_bytes=16777216, scratch_bytes=65536,
            exact_input_output_eos_required=True, crc_before_publication=True,
            allocation_memory_type='EfiLoaderData', phase='DXE after source ownership validation',
            source_sha256=lzma_sources, physical_execution_qualified=False)
    if xnu:
        report['trust_cache_validation'] = trust_validation
        report['panic_ram_handoff'] = panic_ram
    if diagnostic:
        report['kernel_boot_args'] = boot_args
    if ramroot:
        report['early_ram_payload_relocation'] = {
            'source_arena_base': '0x80000000', 'source_arena_end': '0x85700000',
            'source_payload_limit': 0x517d000, 'destination_fdt': '0x100000000',
            'destination_payload': '0x100200000', 'runtime_memory_and_reservations_required': True,
            'source_and_copied_crc_required': True, 'persistent_storage_access': False,
            'reservation_phase': 'after_platform_init_before_memory_peim',
            'copy_phase': 'after_memory_peim_before_dxe',
            'mmu_and_data_cache_required': True, 'ram_timing_hob': True,
            'physical_execution_qualified': False,
        }
    if storage_inspect:
        report.update(kind='duo1-storage-inspect-firmware', storage_inspect=True, kernel_boot_args=boot_args)
    if storage_read:
        report.update(kind='duo1-storage-read-firmware', storage_read=True, kernel_boot_args=boot_args)
    if installation:
        report.update(kind='duo1-ui-bringup-firmware' if epsilon_ui_bringup else 'duo1-installation-data-firmware' if installation_data else 'duo1-installation-root-firmware' if installation_root else 'duo1-installation-firmware',
                      installation=True, installation_root=installation_root, firmware_file=filename,
                      installation_data=installation_data, packed_data_seed_handoff=installation_data,
                      kernel_boot_args=boot_args, firmware_read_write_capable=True,
                      compressed_ram_payload_supported=True, compressed_ram_payload_version=1,
                      compressed_ram_payload_relocation_supported=False, decoder_source_sha256=lzma_sources,
                      automatic_device_operations=False, ufs_binary_sha256=vendor_hashes[INSTALL_UFS],
                      usb_vendor_binary_sha256={p: vendor_hashes[p] for p in INSTALL_USB},
                      usb_start_event_guid=INSTALL_USB_START_GUID, usb_start_before_connect=True,
                      acpi_sdt_protocol_enabled=True, acpi_tables_included=True,
                      acpi_table_sha256=acpi_hashes,
                      usb_hardware_execution_verified=False)
    if epsilon_ui_bringup:
        report['epsilon_ui_bringup'] = True
    if epsilon_reference:
        report.update(kind='epsilon-ios26-reference-firmware', epsilon_reference=True,
                      reference_ios_build='23F84', reference_identity='iPhone18,2')
    (output / 'firmware-audit.json').write_text(json.dumps(report,indent=2)+'\n')
    print(f"PASS: firmware has exactly {len(expected)} selected DXE modules; {len(data)} bytes")
    print('Build-only artifact:', output / filename)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    profiles = parser.add_mutually_exclusive_group()
    profiles.add_argument('--xnu', action='store_true')
    profiles.add_argument('--storage-inspect', action='store_true')
    profiles.add_argument('--storage-read', action='store_true')
    profiles.add_argument('--installation', action='store_true')
    profiles.add_argument('--installation-root', action='store_true')
    profiles.add_argument('--installation-data', action='store_true')
    profiles.add_argument('--epsilon-reference', action='store_true')
    parser.add_argument('--epsilon-ui-bringup', action='store_true')
    profiles.add_argument('--ramroot', action='store_true')
    profiles.add_argument('--first-exec', type=Path)
    profiles.add_argument('--restore-loader', type=Path)
    profiles.add_argument('--restore-services', type=Path)
    args = parser.parse_args()
    main(xnu=args.xnu, ramroot=args.ramroot, first_exec=args.first_exec, restore_loader=args.restore_loader,
         restore_services=args.restore_services, storage_inspect=args.storage_inspect, storage_read=args.storage_read,
         installation=args.installation, installation_root=args.installation_root, installation_data=args.installation_data,
         epsilon_ui_bringup=args.epsilon_ui_bringup, epsilon_reference=args.epsilon_reference)
