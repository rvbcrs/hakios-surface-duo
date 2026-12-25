#!/usr/bin/env python3
"""Generate the Duo 1 diagnostic firmware configuration; no device access."""
import argparse
import hashlib
import json
from pathlib import Path
import re
import shutil
import subprocess
import openduet
import ulog_ram

ROOT = Path(__file__).resolve().parents[1]
MU = ROOT / '.cache/mu-andromeda-2601'
PKG = MU / 'Platforms/Duo1RamPkg'
PACKAGES = [MU / p for p in ('Platforms', 'MU_BASECORE', 'Common/MU', 'Common/MU_OEM_SAMPLE',
                             'Binaries', 'Silicon/QC/Sm8150', 'Common/MU_TIANO', 'Silicon/Arm/MU_TIANO')]
LZMA_LIBRARY = 'MU_BASECORE/MdeModulePkg/Library/LzmaCustomDecompressLib'
LZMA_INPUTS = ('Sdk/C/LzmaDec.c', 'Sdk/C/LzmaDec.h', 'Sdk/C/7zTypes.h',
               'Sdk/C/Precomp.h', 'Sdk/C/Compiler.h', 'UefiLzma.h')
INSTALL_UFS = 'Epsilon/BOOT.XF.3.0-00527-SM8150LZB-1/QcomPkg/Drivers/UFSDxe/UFSDxe.inf'
# The native XNU console inherits clocks/PHY from WOA, not from fastboot.
# Retain WOA's power/config/function/host-emulation chain, without USB disks.
_EPSILON = 'Epsilon/BOOT.XF.3.0-00527-SM8150LZB-1/'
_CAMBRIA = 'Cambria/BOOT.XF.3.0.1-00243-SC8180XWZB-2/QcomPkg/Drivers/'
INSTALL_USB = (
    _CAMBRIA + 'CPRDxe/CPRDxe.inf',
    _EPSILON + 'Sm8150FamilyPkg/Drivers/ExtFgDxe/ExtFgDxe.inf',
    *(_EPSILON + 'QcomPkg/Drivers/' + path for path in (
        'AdcDxe/AdcDxe.inf', 'UsbPwrCtrlDxe/UsbPwrCtrlDxe.inf',
        'QcomChargerDxe/QcomChargerDxeLA.inf', 'ChargerExDxe/ChargerExDxe.inf',
        'UsbfnDwc3Dxe/UsbfnDwc3Dxe.inf')),
    _CAMBRIA + 'XhciPciEmulationDxe/XhciPciEmulationDxe.inf',
    'QcomPkg/PatchedBinaries/UsbConfigDxe.inf',
    _CAMBRIA + 'UsbInitDxe/UsbInitDxe.inf',
    _EPSILON + 'QcomPkg/Drivers/UsbDeviceDxe/UsbDeviceDxe.inf',
)
# UsbConfigDxe consumes ACPI SDT as well as Qualcomm protocols.
INSTALL_ACPI = ('MdeModulePkg/Universal/Acpi/AcpiTableDxe/AcpiTableDxe.inf',
                'MdeModulePkg/Universal/Acpi/AcpiPlatformDxe/AcpiPlatformDxe.inf')
INSTALL_ACPI_DATA = 'SurfaceDuo1Pkg/AcpiTables/AcpiTables.inf'
INSTALL_USB_START_GUID = '1c0cffce-fc8d-4e44-8c78-9c9e5b530d36'
# epsilonOS documents a Device-memory alignment panic in the 1350-pixel verbose console.
INSTALL_ARGS = ('cpus=1 serial=3 keepsyms=1 debug=0x14e duo1-epsilon=1 duo1-ufs-firmware=1 '
                'offline-mobile-graphics-load=1 offline-legacy-phase=4 offline-legacy-register=1 '
                'offline-legacy-gop=1 offline-legacy-validate=1')
INSTALL_ROOT_ARGS = INSTALL_ARGS.replace('duo1-ufs-firmware=1', 'duo1-ufs-root=1')
UI_BRINGUP_ARGS = (INSTALL_ROOT_ARGS.removeprefix('cpus=1 ') +
                   ' sheng-smp=1 armcpu-self-ipi=1 dyld_flags=0x8'
                   ' offline-legacy-pm=1 offline-legacy-transfer=1 offline-legacy-cpu-present=1 sheng-vsync=60'
                   ' offline-key-events=1 sheng-aks=1')
EPSILON_REFERENCE_ARGS = (UI_BRINGUP_ARGS.replace('duo1-ufs-root=1', 'native-ufs-root=1') +
    ' armcpu-timer-ppi=19 epsilon-hid=1 epsilon-touch=5 epsilon-touch-pins=0 epsilon-touch-mux=2 duo1-right-dsc=1')


def prepare_native_lzma():
    destination = PKG / 'NativeLzma'
    destination.mkdir(exist_ok=True)
    for relative in LZMA_INPUTS:
        shutil.copyfile(MU / LZMA_LIBRARY / relative, destination / Path(relative).name)


def diagnostic_boot_arguments(first_exec=None, restore_loader=None, restore_services=None):
    if sum(value is not None for value in (first_exec, restore_loader, restore_services)) > 1:
        raise ValueError('Choose one diagnostic firmware profile')
    if restore_loader is not None or restore_services is not None:
        import restore_loader_receipt
        prepared = restore_loader_receipt.prepare(restore_services if restore_services is not None else restore_loader)
        capacity = prepared.get('receipt_manifest', {}).get('capacity_profile')
        if restore_services is not None and capacity != 'services':
            raise ValueError('Restore services firmware requires its explicit capacity receipt')
        if restore_loader is not None and capacity == 'services':
            raise ValueError('Use the separate Restore services firmware for this capacity receipt')
        arguments = prepared['boot_args']
        if arguments not in (restore_loader_receipt.FIXED_ARGS, restore_loader_receipt.LRCPC2_ARGS):
            raise ValueError('Audited Restore receipt has unsupported firmware arguments')
        return arguments
    if first_exec is not None:
        from first_exec_receipt import FIXED_ARGS
        return FIXED_ARGS
    return None


def selected_components(xnu=False, ramroot=False, installation=False, duet=False):
    components = [line.strip() for line in (ROOT / 'firmware/Duo1RamPkg/components.txt').read_text().splitlines()
                  if line.strip() and not line.lstrip().startswith('#')]
    if duet:
        # HackiOS pre-stage: the vendor display, ABL's tree and RAM disk kept, then OpenDuet; no XNU loader here.
        if xnu or ramroot or installation:
            raise ValueError('The OpenDuet pre-stage is its own profile')
        return [path.replace('AndromedaPkg/PrePi/PeiUniCore.inf', 'Duo1RamPkg/PrePi/PeiUniCore.inf')
                    .replace('Duo1RamPkg/Diagnostics.inf', 'Duo1RamPkg/DuetBds.inf') for path in components]
    if xnu or ramroot:
        components = [path.replace('AndromedaPkg/PrePi/PeiUniCore.inf', 'Duo1RamPkg/PrePi/PeiUniCore.inf')
                          .replace('Duo1RamPkg/Diagnostics.inf', 'Duo1RamPkg/XnuBds.inf') for path in components]
        components += ['Duo1RamPkg/RamPayloadDxe.inf', 'Duo1RamPkg/DarwinBoot.inf']
    if installation:
        if not xnu or ramroot:
            raise ValueError('Installation UFS handoff requires its separate kernel profile')
        components += [INSTALL_UFS, *INSTALL_USB, *INSTALL_ACPI]
    return components


def reserve_epsilon_cdsp(native):
    # epsilonOS's measured SM8150 carve-out: never allocate UEFI/XNU DMA buffers here.
    old = '{"Kernel",            0xA0000000, 0x05700000, AddMem, SYS_MEM, SYS_MEM_CAP, BsData, WRITE_BACK_XN},'
    new = ('{"Kernel",            0xA0000000, 0x04C00000, AddMem, SYS_MEM, SYS_MEM_CAP, BsData, WRITE_BACK_XN},\n'
           '    {"CDSP Secure",       0xA4C00000, 0x03C00000, AddMem, SYS_MEM, SYS_MEM_CAP, Reserv, UNCACHED_UNBUFFERED_XN},')
    if native.count(old) != 1 or native.count('0xA5700000, 0x17500000') != 1:
        raise ValueError('Unexpected WOA map at the epsilon CDSP carve-out')
    return native.replace(old, new).replace('0xA5700000, 0x17500000', '0xA8800000, 0x14400000')


def prepare_xnu(restore_services=False):
    source = ROOT / '.cache/UniXNU-ios27'
    loader = ROOT / ('build/darwinboot-restore-services' if restore_services else 'build/darwinboot')
    manifest = json.loads((loader / 'manifest.json').read_text())
    pin = json.loads((ROOT / 'sources.json').read_text())['kernel']['commit']
    binary = (loader / 'DarwinBoot.efi').read_bytes()
    trust = manifest.get('trust_cache_validation', {})
    overlay = 'iosduo-darwinboot-services-src' if restore_services else 'iosduo-darwinboot-src'
    prepared = source / 'build' / overlay / 'DarwinBootPkg/Driver/DarwinBoot.c'
    if (manifest['unixnu_commit'] != pin or manifest['host_parser_tests_passed'] is not True or
            hashlib.sha256(binary).hexdigest() != manifest['artifacts']['DarwinBoot.efi']['sha256'] or
            trust.get('module_versions') != [1, 2] or trust.get('entry_bytes') != {'1': 22, '2': 24} or
            trust.get('host_tests_passed') is not True or trust.get('original_policy_preserved') is not True or
            not prepared.is_file() or hashlib.sha256(prepared.read_bytes()).hexdigest() != trust.get('prepared_driver_sha256')):
        raise ValueError('Rebuild the pinned DarwinBoot before integrating XNU')
    if restore_services and (manifest.get('capacity_profile') != 'services' or
            manifest.get('max_apple_adt_bytes') != 64 * 1024 * 1024 or
            prepared.read_text().count('ReadFile (Root, TreePath, SIZE_64MB, &Tree, &TreeSize)') != 1 or
            'ReadFile (Root, TreePath, SIZE_16MB, &Tree, &TreeSize)' in prepared.read_text()):
        raise ValueError('Restore services requires the separately bounded DarwinBoot ADT provider')
    if not restore_services and manifest.get('capacity_profile', 'default') != 'default':
        raise ValueError('Legacy firmware requires the original DarwinBoot capacity profile')
    shutil.copytree(source / 'package/UniXNUPkg', MU / 'Platforms/UniXNUPkg', dirs_exist_ok=True)
    (PKG / 'DarwinBoot.efi').write_bytes(binary)
    prepare_ram_handoff()


def prepare_ram_handoff():
    """SEC keeps ABL's device tree (x0) and RAM disk out of the UEFI's allocations and publishes both as a HOB."""
    for name in ('fdt.c', 'fdt.h'):
        shutil.copyfile(ROOT / 'src' / name, PKG / name)
    native = (MU / 'Silicon/QC/Sm8150/QcomPkg/Library/PlatformMemoryMapLib/PlatformMemoryMapLib.c').read_text()
    native = reserve_epsilon_cdsp(native)
    if native.count('GetPlatformMemoryMap()') != 1: raise ValueError('Unexpected native memory-map source')
    (PKG / 'RamPayloadNativeMap.c').write_text(native.replace('GetPlatformMemoryMap()', 'Duo1OriginalMemoryMap()'))
    shutil.copytree(MU / 'Platforms/AndromedaPkg/Library/ArmPlatformLib', PKG / 'ArmPlatformLib', dirs_exist_ok=True)
    helper = PKG / 'ArmPlatformLib/AArch64/ArmPlatformHelper.S'
    text = helper.read_text()
    old = 'ASM_FUNC(ArmPlatformPeiBootAction)\n  ret'
    if text.count(old) != 1: raise ValueError('Unexpected native early entry hook')
    helper.write_text(text.replace(old, 'ASM_FUNC(ArmPlatformPeiBootAction)\n  adrp x2, gDuo1BootFdt\n  add x2, x2, :lo12:gDuo1BootFdt\n  str x0, [x2]\n  dc cvac, x2\n  dsb sy\n  ret'))
    shutil.copytree(MU / 'Platforms/AndromedaPkg/PrePi', PKG / 'PrePi', dirs_exist_ok=True)
    prepi = PKG / 'PrePi/PrePi.c'
    text = prepi.read_text()
    old = '  Status = MemoryPeim (UefiMemoryBase, UefiMemorySize);\n  ASSERT_EFI_ERROR (Status);'
    if text.count(old) != 1: raise ValueError('Unexpected native memory initialization hook')
    replacement = '  Duo1RamPayloadPrepare ();\n' + old + '\n  if (!EFI_ERROR (Status)) Duo1RamPayloadPublish ();'
    prepi.write_text('#include "../RamPayload.h"\n' + text.replace(old, replacement))


def module_guid(relative, packages=PACKAGES):
    source = next(base / relative for base in packages if (base / relative).is_file())
    match = re.search(r'^\s*FILE_GUID\s*=\s*([\da-fA-F-]+)', source.read_text(), re.M)
    if match is None:
        raise ValueError(f'Missing module GUID: {relative}')
    return match[1].lower()


def apriori_components(source, components, packages=PACKAGES):
    selected = {module_guid(path, packages): path for path in components}
    if len(selected) != len(components):
        raise ValueError('Duplicate selected module GUID')
    result = []
    # Patched vendor modules retain their GUID but use different INF paths.
    for path in re.findall(r'^\s*INF\s+(\S+\.inf)\s*$', source, re.M):
        guid = module_guid(path, packages)
        if guid in selected:
            if selected[guid] in result:
                raise ValueError('Duplicate upstream APRIORI module')
            result.append(selected[guid])
    return result


def inherited(source, needed):
    lines = []
    keep = True
    for line in source.read_text().splitlines():
        if line.startswith('['):
            keep = not line.startswith('[Components')
        if not keep or 'AndromedaPkg/SecureBootKeys.dsc.inc' in line:
            continue
        # Retain platform/compiler/linker settings; this image has no LinuxLoader.
        if 'ENABLE_UPDATE_PARTITIONS_CMDS' in line:
            continue
        if '|' in line and '.inf' in line and not line.lstrip().startswith('#'):
            name = line.split('|', 1)[0].strip()
            if name not in needed or name in {'AuthVariableLib', 'PlatformBootManagerLib'}:
                continue
            path = line.split('|', 1)[1].split('#', 1)[0].strip()
            if not any((p / path).is_file() for p in PACKAGES):
                continue  # Unused DFCI/UI library paths are absent from this diagnostic checkout.
        if re.search(r'\.Pcd(SupportUpdateCapsuleReset|SupportProcessCapsuleAtRuntime|CapsuleInRamSupport)\|', line):
            continue
        lines.append(line)
    return '\n'.join(lines) + '\n'


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    profiles = parser.add_mutually_exclusive_group()
    profiles.add_argument('--xnu', action='store_true', help='Build the separate kernel-only RAM handoff profile')
    profiles.add_argument('--duet', action='store_true', help='Build the HackiOS pre-stage: lit display, then OpenDuet')
    profiles.add_argument('--storage-inspect', action='store_true', help='Build the separate UFS register-inspection handoff')
    profiles.add_argument('--storage-read', action='store_true', help='Build the separate UFS read-only command test handoff')
    profiles.add_argument('--installation', action='store_true', help='Build the separate epsilon storage-capable installation firmware')
    profiles.add_argument('--installation-root', action='store_true', help='Build the separate owner-verified disk-root firmware')
    profiles.add_argument('--installation-data', action='store_true', help='Build the separate disk-root firmware with encoded Data seed handoff')
    profiles.add_argument('--epsilon-reference', action='store_true', help='Build the separate epsilonOS iOS 26 control firmware')
    parser.add_argument('--epsilon-ui-bringup', action='store_true', help='Use epsilon UI runtime settings, only with --installation-data')
    profiles.add_argument('--ramroot', action='store_true', help='Build the separate APFS RAM-root handoff profile')
    profiles.add_argument('--first-exec', type=Path, help='Build the separate FIRST-EXEC DIAGNOSTIC firmware for this receipt')
    profiles.add_argument('--restore-loader', type=Path, help='Build the separate compact Restore loader diagnostic firmware')
    profiles.add_argument('--restore-services', type=Path, help='Build the separate Restore services diagnostic firmware')
    args = parser.parse_args()
    if args.epsilon_reference:
        args.installation_data = args.epsilon_ui_bringup = True
    if args.epsilon_ui_bringup and not args.installation_data:
        parser.error('epsilon UI bring-up requires --installation-data')
    args.installation_root = args.installation_root or args.installation_data
    args.installation = args.installation or args.installation_root
    boot_args = diagnostic_boot_arguments(args.first_exec, args.restore_loader, args.restore_services)
    if args.storage_inspect:
        boot_args = '-v cpus=1 duo1-ufs-inspect=1'
    if args.storage_read:
        boot_args = '-v cpus=1 duo1-ufs-readonly=1'
    if args.installation:
        boot_args = EPSILON_REFERENCE_ARGS if args.epsilon_reference else UI_BRINGUP_ARGS if args.epsilon_ui_bringup else INSTALL_ROOT_ARGS if args.installation_root else INSTALL_ARGS
    restore = args.restore_loader is not None or args.restore_services is not None
    diagnostic = args.first_exec is not None or restore
    args.ramroot = args.ramroot or diagnostic
    args.xnu = args.xnu or args.ramroot or args.storage_inspect or args.storage_read or args.installation
    pin = json.loads((ROOT / 'sources.json').read_text())['duo_firmware_reference']
    wanted = pin['commit']
    if not MU.exists():
        MU.parent.mkdir(parents=True, exist_ok=True)
        subprocess.run(['git', 'clone', '--no-checkout', pin['url'], str(MU)], check=True)
        subprocess.run(['git', '-C', str(MU), 'fetch', '--depth', '1', 'origin', wanted], check=True)
        subprocess.run(['git', '-C', str(MU), 'checkout', '--detach', wanted], check=True)
    actual = subprocess.check_output(['git', '-C', str(MU), 'rev-parse', 'HEAD'], text=True).strip()
    if actual != wanted: raise SystemExit('WOA source revision differs from sources.json')
    subprocess.run(['git', '-C', str(MU), 'submodule', 'update', '--init', '--depth', '1',
                    'MU_BASECORE', 'Common/MU', 'Common/MU_OEM_SAMPLE', 'Common/MU_TIANO', 'Silicon/Arm/MU_TIANO', 'Binaries'], check=True)
    subprocess.run(['git', '-C', str(MU / 'MU_BASECORE'), 'submodule', 'update', '--init', '--depth', '1'], check=True)
    subprocess.run(['git', '-C', str(MU / 'Common/MU_TIANO'), 'submodule', 'update', '--init', '--depth', '1'], check=True)
    if args.installation:
        subprocess.run(['git', '-C', str(MU), 'submodule', 'update', '--init', '--recursive', '--depth', '1',
                        'Platforms/SurfaceDuoACPI'], check=True)
    (ROOT / 'build').mkdir(exist_ok=True)
    shutil.copytree(ROOT / 'firmware/Duo1RamPkg', PKG, dirs_exist_ok=True)
    if args.epsilon_ui_bringup:
        (PKG / 'InstallationUiArgs.h').write_text('#define IOSDUO_UI_BOOT_ARGS L"' + boot_args + '"\n')
    if restore or args.installation or args.duet:    # the pre-stage unpacks a packed OpenDuet payload
        prepare_native_lzma()
    ulog_ram.prepare(MU, PKG)
    if args.xnu: prepare_xnu(restore_services=args.restore_services is not None)
    if args.duet:
        prepare_ram_handoff()
        openduet.splash_headers(PKG / 'Splash')
    handoff = args.xnu or args.duet
    components = selected_components(args.xnu, installation=args.installation, duet=args.duet)
    forbidden = ('ufs', 'sdcc', 'disk', 'partition', 'fat.inf', 'nvmexpress', 'linuxloader', 'filelogger', 'capsule', 'provision', 'usbmsd')
    for component in components:
        if (component != 'MdeModulePkg/Universal/CapsuleRuntimeDxe/CapsuleRuntimeDxe.inf'
                and not (args.installation and component == INSTALL_UFS)
                and any(term in component.lower() for term in forbidden)):
            raise SystemExit(f'Forbidden component: {component}')
        if not any((base / component).is_file() for base in PACKAGES): raise SystemExit(f'Missing component: {component}')
    data_components = [INSTALL_ACPI_DATA] if args.installation else []
    include_files = ['Platforms/AndromedaPkg/Andromeda.dsc.inc',
                     'Silicon/QC/Sm8150/QcomPkg/QcomPkg.dsc.inc']
    mappings = {}
    for relative in include_files:
        for name, path in re.findall(r'^\s*(\w+)\s*\|([^#\n]+\.inf)', (MU / relative).read_text(), re.M):
            mappings.setdefault(name, set()).add(path.strip())
    mappings['AuthVariableLib'] = {'MdeModulePkg/Library/AuthVariableLibNull/AuthVariableLibNull.inf'}
    mappings['DeviceStateLib'] = {'MdeModulePkg/Library/DeviceStateLib/DeviceStateLib.inf'}
    mappings['PlatformBootManagerLib'] = {'MdeModulePkg/Library/PlatformBootManagerLibNull/PlatformBootManagerLibNull.inf'}
    if handoff:
        mappings['PlatformMemoryMapLib'] = {'Duo1RamPkg/RamPayloadMemoryMap.inf'}
    pending = set(components) | {'MdeModulePkg/Library/DxeCrc32GuidedSectionExtractLib/DxeCrc32GuidedSectionExtractLib.inf',
                                 'MdeModulePkg/Library/LzmaCustomDecompressLib/LzmaCustomDecompressLib.inf'}
    visited, needed = set(), set()
    while pending:
        relative = pending.pop()
        if relative in visited: continue
        visited.add(relative)
        path = next((base / relative for base in PACKAGES if (base / relative).is_file()), None)
        if path is None: continue
        in_libraries = False
        for line in path.read_text().splitlines():
            if line.startswith('['): in_libraries = line.startswith('[LibraryClasses')
            elif in_libraries and re.match(r'^\s*\w+', line) and not line.lstrip().startswith('#'):
                name = line.strip().split()[0].split('|')[0]
                needed.add(name)
                pending.update(mappings.get(name, set()) - visited)
    includes = ''
    for index, relative in enumerate(include_files):
        name = f'Inherited{index}.dsc.inc'
        contents = inherited(MU / relative, needed)
        if handoff:
            contents = contents.replace('QcomPkg/Library/PlatformMemoryMapLib/PlatformMemoryMapLib.inf', 'Duo1RamPkg/RamPayloadMemoryMap.inf')
            contents = contents.replace('AndromedaPkg/Library/ArmPlatformLib/ArmPlatformLib.inf', 'Duo1RamPkg/ArmPlatformLib/ArmPlatformLib.inf')
        (PKG / name).write_text(contents)
        includes += f'!include Duo1RamPkg/{name}\n'
    dsc = (MU / 'Platforms/SurfaceDuo1Pkg/SurfaceDuo1.dsc').read_text().split('!include QcomPkg')[0]
    dsc = dsc.replace('SurfaceDuo1Pkg/SurfaceDuo1.fdf', 'Duo1RamPkg/Duo1Ram.fdf')
    output_name = ('Build/Duo1RamPkg-UiBringup' if args.epsilon_ui_bringup else 'Build/Duo1RamPkg-InstallationData' if args.installation_data else 'Build/Duo1RamPkg-InstallationRoot' if args.installation_root else 'Build/Duo1RamPkg-Installation' if args.installation else 'Build/Duo1RamPkg-StorageRead' if args.storage_read else 'Build/Duo1RamPkg-StorageInspect' if args.storage_inspect else 'Build/Duo1RamPkg-RestoreServices' if args.restore_services else
                   'Build/Duo1RamPkg-RestoreLoader' if args.restore_loader else 'Build/Duo1RamPkg-FirstExec' if args.first_exec else
                   'Build/Duo1RamPkg-Ramroot' if args.ramroot else 'Build/Duo1RamPkg-Xnu' if args.xnu else
                   'Build/Duo1RamPkg-Duet' if args.duet else 'Build/Duo1RamPkg')
    dsc = dsc.replace('Build/SurfaceDuo1Pkg', output_name)
    if args.epsilon_reference:
        dsc = dsc.replace(output_name, 'Build/Duo1RamPkg-EpsilonReference')
    dsc = dsc.replace('SECURE_BOOT                    = 1', 'SECURE_BOOT                    = 0')
    dsc += includes + '''
[PcdsFeatureFlag.common]
  gEfiMdeModulePkgTokenSpaceGuid.PcdSupportUpdateCapsuleReset|FALSE
  gEfiMdeModulePkgTokenSpaceGuid.PcdSupportProcessCapsuleAtRuntime|FALSE
[PcdsFixedAtBuild.common]
  gEfiMdeModulePkgTokenSpaceGuid.PcdCapsuleInRamSupport|FALSE
[LibraryClasses.common]
  AuthVariableLib|MdeModulePkg/Library/AuthVariableLibNull/AuthVariableLibNull.inf
  DeviceStateLib|MdeModulePkg/Library/DeviceStateLib/DeviceStateLib.inf
  PlatformBootManagerLib|MdeModulePkg/Library/PlatformBootManagerLibNull/PlatformBootManagerLibNull.inf
[LibraryClasses.common.DXE_RUNTIME_DRIVER]
  AuthVariableLib|MdeModulePkg/Library/AuthVariableLibNull/AuthVariableLibNull.inf
[Components.common]
'''
    for component in components + data_components:
        if component == 'MdeModulePkg/Core/Dxe/DxeMain.inf':
            dsc += '  ' + component + ' {\n    <LibraryClasses>\n      NULL|MdeModulePkg/Library/DxeCrc32GuidedSectionExtractLib/DxeCrc32GuidedSectionExtractLib.inf\n      NULL|MdeModulePkg/Library/LzmaCustomDecompressLib/LzmaCustomDecompressLib.inf\n  }\n'
        elif component == 'MdeModulePkg/Universal/PCD/Dxe/Pcd.inf':
            dsc += '  ' + component + ' {\n    <LibraryClasses>\n      PcdLib|MdePkg/Library/BasePcdLibNull/BasePcdLibNull.inf\n  }\n'
        else: dsc += '  ' + component + '\n'
    if args.ramroot:
        flags = '-DIOSDUO_RAMROOT=1' + (' -DIOSDUO_FIRST_EXEC=1' if diagnostic else '')
        if restore:
            flags += ' -DIOSDUO_RESTORE_LOADER=1'
            if args.restore_services is not None:
                flags += ' -DIOSDUO_RESTORE_SERVICES=1'
            if 'duo-lrcpc2=2' in boot_args.split():
                flags += ' -DIOSDUO_RESTORE_LRCPC2=1'
        dsc += '\n[BuildOptions.common]\n  *_*_*_CC_FLAGS = ' + flags + '\n'
    if args.storage_inspect:
        dsc += '\n[BuildOptions.common]\n  *_*_*_CC_FLAGS = -DIOSDUO_STORAGE_INSPECT=1\n'
    if args.storage_read:
        dsc += '\n[BuildOptions.common]\n  *_*_*_CC_FLAGS = -DIOSDUO_STORAGE_READ=1\n'
    if args.installation:
        flags = '-DIOSDUO_INSTALLATION=1' + (' -DIOSDUO_INSTALLATION_ROOT=1' if args.installation_root else '')
        if args.installation_data:
            flags += ' -DIOSDUO_INSTALLATION_DATA=1'
        if args.epsilon_ui_bringup:
            flags += ' -DIOSDUO_EPSILON_UI=1'
        dsc += '\n[BuildOptions.common]\n  *_*_*_CC_FLAGS = ' + flags + '\n'
    (PKG / 'Duo1Ram.dsc').write_text(dsc)
    original = (MU / 'Platforms/SurfaceDuo1Pkg/SurfaceDuo1.fdf').read_text()
    fdf = original.split('  !include QcomPkg/Include/APRIORI.inc')[0]
    fdf += 'APRIORI DXE {\n'
    apriori = apriori_components((MU / 'Silicon/QC/Sm8150/QcomPkg/Include/APRIORI.inc').read_text(), components)
    for component in apriori: fdf += '  INF ' + component + '\n'
    fdf += '}\n'
    for component in components[1:]: fdf += 'INF ' + component + '\n'
    for component in data_components: fdf += 'INF RuleOverride=ACPITABLE ' + component + '\n'
    # Panel descriptions are firmware-volume data, not executable drivers.
    raw = (MU / 'Silicon/QC/Sm8150/QcomPkg/Include/DXE.inc').read_text()
    for block in re.findall(r'FILE FREEFORM\s*=.*?\n\s*}', raw, re.S): fdf += block + '\n'
    fdf += '[FV.FVMAIN_COMPACT]' + original.split('[FV.FVMAIN_COMPACT]', 1)[1]
    if handoff: fdf = fdf.replace('AndromedaPkg/PrePi/PeiUniCore.inf', 'Duo1RamPkg/PrePi/PeiUniCore.inf')
    (PKG / 'Duo1Ram.fdf').write_text(fdf)
    print(f'Prepared {len(components)} explicitly selected modules in {PKG}')
    selection = ('uefi-ui-bringup-components.json' if args.epsilon_ui_bringup else 'uefi-installation-data-components.json' if args.installation_data else 'uefi-installation-root-components.json' if args.installation_root else 'uefi-installation-components.json' if args.installation else 'uefi-storage-read-components.json' if args.storage_read else 'uefi-storage-inspect-components.json' if args.storage_inspect else 'uefi-restore-services-components.json' if args.restore_services else
                 'uefi-restore-loader-components.json' if args.restore_loader else 'uefi-first-exec-components.json' if args.first_exec else
                 'uefi-ramroot-components.json' if args.ramroot else 'uefi-xnu-components.json' if args.xnu else
                 'uefi-duet-components.json' if args.duet else 'uefi-components.json')
    selected = {'source_commit':actual,'components':components,'apriori':apriori,'xnu':args.xnu,'duet':args.duet,'ramroot':args.ramroot,'first_exec':args.first_exec is not None,'restore_loader':restore,'compressed_ram_payload_supported':restore,'compressed_ram_payload_relocation_supported':restore,'kernel_boot_args':boot_args,'physical_boot_qualified':False}
    if args.storage_inspect:
        selected['storage_inspect'] = True
    if args.storage_read:
        selected['storage_read'] = True
    if args.installation:
        selected.update(installation=True, physical_storage_drivers_included=True,
                        installation_root=args.installation_root,
                        installation_data=args.installation_data,
                        firmware_read_write_capable=True, automatic_device_operations=False,
                        data_components=data_components, usb_start_event_guid=INSTALL_USB_START_GUID)
    if args.epsilon_ui_bringup:
        selected['epsilon_ui_bringup'] = True
    if args.epsilon_reference:
        selection = 'uefi-epsilon-reference-components.json'
        selected.update(epsilon_reference=True, reference_ios_build='23F84', reference_identity='iPhone18,2')
    if args.restore_services is not None:
        selected.update(restore_services=True, capacity_profile='services', max_apple_adt_bytes=64 * 1024 * 1024)
    (ROOT / 'build' / selection).write_text(json.dumps(selected,indent=2)+'\n')


if __name__ == '__main__': main()
