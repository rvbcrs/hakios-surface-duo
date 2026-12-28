#!/usr/bin/env python3
"""Build a RAM-only epsilon payload for OpenDuet 0.8.0. No device commands."""
import argparse
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import runpy
import shutil
import subprocess
import sys
import time
import uuid

import kit_storage

ROOT = Path(__file__).resolve().parents[1]
HAKIOS = ROOT / 'build/hakios'
BOOT = HAKIOS / 'arch/arm64/boot'
OUT = ROOT / 'build/hackios-080'
IOS = ROOT / 'inputs/hakios/ios27'
KERNEL = ROOT / 'build/xnu-12377-hakios/BUILD/obj/mach.development.bcm2837'
LABEL = 'iOS 27.2 24B119 iPhone12,1 n104ap temporary bring-up identity'
# The project identity: Apple's iPhone Duo, from the pinned 27.1 device tree. The system files stay the 27.2 iPhone12,1 ones.
DUO_TREE = ROOT / 'build/ios27-inputs/ipsw/24A94425/DeviceTree.v68ap.im4p'
DUO_TREE_SHA256 = '68d93514dc7e46b12c9d4d863e126a9311c8fd3674dc63aff01327e9048859b4'
DUO_LABEL = 'identity iPhone19,4 V68AP (iOS 27.1 24A94425 device tree) on iOS 27.2 24B119 iPhone12,1 system files'
# The iPhone Duo's two screens in pixels at its own 3 pixels a point, as SpringBoard's table in the 27.2 cache has
# them: the cover display, screen type 31 (466 x 678 points: artwork-device-subtype 2034 is its height) and the
# unfolded inner display, type 32 (951 x 669 points). SpringBoard gives the Duo layout only on these two.
DUO_SCREENS = {'cover': (1398, 2034), 'inner': (2853, 2007)}
# The unfolded screen is shown on the two panels as one screen (the display pre-stage built with its span,
# build/hackios-080/duet-span): 2700x1800, the two 1350-pixel panels with nothing hidden behind the hinge, lines of
# 2816 pixels, in ordinary RAM at 0xF4000000 (DuetBds.c SPAN_BUFFER). Its picture is the 2556x1800 at x 144
# (SPAN_SHOWN_X: the seam between the panels in the gap between the two pages). The same again in the touch
# driver's units: a panel 32768 across, the picture in proportion, no gap.
SPAN_X = 144
SPAN_FB_BASE = 0xF4000000 + SPAN_X * 4
SPAN_TOUCH = {name: round(pixels * 32768 / 1350) for name, pixels in (('gap', 0), ('from', SPAN_X), ('to', SPAN_X + 2556))}
# --duo both: the cover display beside the inner one (MiniIOMobileFramebuffer's fbdual), on the right panel, which is
# the buffer's pixels 1350 to 2700: its 1398x2034 picture at the panel's 1800 height is 1238 wide (an even number, as the
# kernel wants it), in the middle of the panel's 1350; counted from the framebuffer's start at SPAN_X.
COVER_W = round(1800 * DUO_SCREENS['cover'][0] / DUO_SCREENS['cover'][1] / 2) * 2
COVER_X = 1350 - SPAN_X + (1350 - COVER_W) // 2
COVER_LEFT = COVER_X - 1350                      # the same on the left panel, which begins before the framebuffer does
COVER_TOUCH = {name: round((SPAN_X + COVER_X + pixels) * 32768 / 1350) for name, pixels in (('from', 0), ('to', COVER_W))}
# The Duo's ExclaveOS image (Ap,ExclaveOS of the same IPSW, 043-78364-490.dmg.aea, decrypted and mounted here), and
# what of it the system reads where a phone mounts it, /private/preboot/Cryptexes/ExclaveOS: the secure indicators'
# assets. Without them SpringBoard ends on CASecureIndicatorLayerInvalidName (19.12, physical; HakiOS's
# userland/build.sh copies the same from $DARWIN_FW/exclave/root).
EXCLAVE = ROOT / 'build/ios27-inputs/exclave/mnt'
# --duo-system: the iPhone Duo's own system files, iOS 27.2 24B91020, in place of the iPhone12,1 ones. The input is
# made like inputs/hakios/ios27 (docs/iphone-duo-layout.md): the decrypted images of the IPSW mounted under
# build/ios27-inputs/v68-272/mnt, linked into a case-sensitive volume with pacstrip's cache, inj26.sh's and
# root26-darwin.sh's output and mkimage26.py --prune's tree. Its device tree and ExclaveOS are the same IPSW's.
DUO_SYSTEM = dict(
    ios=ROOT / 'inputs/hakios/v68-272', out=ROOT / 'build/hackios-080/v68-272',
    tree=ROOT / 'inputs/hakios/v68-272/DeviceTree.im4p',
    tree_sha256='53fc93e6bf74d50338407e911d0f8db2dbfb6b21606c4cf334d2e6845e61c31d',
    exclave=ROOT / 'inputs/hakios/v68-272/exclave',
    label='identity iPhone19,4 V68AP on its own iOS 27.2 24B91020 system files (device tree of the same IPSW)')
EXCLAVE_READ = ('System/ExclaveKit/System/Library/Frameworks/SILManagerComponent.framework/secureindicatorassets',
                'System/ExclaveKit/System/Library/PrivateFrameworks/SILManagerAssets.framework')


def loader_board(platform, fb_base, own=None):
    # Only loader fields. The pinned kernel has its own compiled epsilon table.
    if platform['psci'] != 'smc' or platform['cores'] != 8:
        raise ValueError('Unexpected Surface Duo platform')
    keys = ('io_base', 'io_size', 'gic_dist', 'gic_redist', 'cores', 'core_shift', 'small_cores')
    lines = ['darwin-board 1', 'loader.name epsilon']
    lines.extend(f'loader.{key} {platform[key]:#x}' for key in keys)
    # The loader takes this record only on the phone whose firmware reports this framebuffer.
    lines.extend(['loader.psci_hvc 0', f'loader.fb_base {fb_base:#x}'])
    if own:
        lines.extend(kit_storage.loader_lines(own))      # --keep-data
    return '\n'.join(lines) + '\n'


def kept_storage(board, options, kernel):
    """The storage { } the payload is made for, or None: without --keep-data, and with --storage-later, where the
    kernel's record has to be the empty one (tools/kit_storage.py fills in both later)."""
    own = None if options.storage_later else board.get('storage')
    if options.keep_data != bool(own or options.storage_later) or (options.keep_data and not options.flash):
        raise SystemExit('--keep-data goes with --flash and storage { } in the board file (tools/hakios.py storage, '
                         'kernel rebuilt) or --storage-later, and storage { } with --keep-data')
    if kernel.count(kit_storage.BLANK) != int(options.storage_later):
        raise SystemExit('--storage-later goes with a kernel whose storage record is empty, and such a kernel with it')
    return own


# RAM bring-up only. Preserve the full dyld cache, launch jobs and SpringBoard.
BOOT_APPS = ('InputUI.app', 'PosterBoard.app', 'GradientPoster.app', 'EmojiPoster.app', 'Preferences.app') + tuple(
    # ponytail: the light user apps that need nothing left out below, 19 MB compressed; the rest (Notes, Mail,
    # Weather, Messages, Wallet: 60 MB more) wants a bigger image than the loader's 3168 MiB
    f'{name}.app' for name in ('Calculator', 'MobileTimer', 'MobileCal', 'Contacts', 'MobileSafari', 'MobilePhone',
                               'Compass', 'Files', 'Photos', 'Tips'))
EXCLUDE = ('System/Library/PrivateFrameworks/Settings/',) + tuple(
    f'System/Library/{name}/' for name in (
        'Messages', 'Audio', 'Health', 'PreferenceBundles',
        'UnifiedAssetFramework', 'GeoServicesData', 'FlowTools')
) + tuple(
    f'System/Library/PrivateFrameworks/{name}.framework/' for name in (
        'WeatherUI', 'AvatarKit', 'PhotoAnalysis', 'TextRecognition',
        'AppleCVA', 'CoreMLOdie', 'PassKitUI', 'HealthUI')
) + ('Library/Audio/Tunings/',  # ponytail: 28 MB compressed, room for Metal's libraries; sound=0. Back with sound.
     'System/Library/CoreServices/BluetoothUIService.app/',  # ponytail: 49 MB, room for the wallpapers; bt=0. Back with bt.
     # hardware the Duo has not (Face ID's neural kernels, the True Tone sensor) and posters to download: 14 MB for apps
     'System/Library/Pearl/', 'System/Library/HIDPlugins/ColourSensorFilterPlugin.plugin/',
     'System/Library/Posters/DownloadablePosterAppMetadata/')
# On the flash only what the Duo has no hardware or setting for (sound=0, bt=0, Face ID, True Tone)
FLASH_EXCLUDE = ('Library/Audio/Tunings/', 'System/Library/CoreServices/BluetoothUIService.app/', 'System/Library/Pearl/',
                 'System/Library/HIDPlugins/ColourSensorFilterPlugin.plugin/')
# Of ExtensionKit's extensions only the wallpapers' (PosterBoard runs them: MercuryPoster is iOS 27's first wallpaper,
# CollectionsPoster the one poster_collections=1 asks for); the rest (110 MB) stays out.
EXTENSIONS = 'System/Library/ExtensionKit/Extensions/'
WALLPAPERS = ('Poster', 'Wallpaper', 'Collection')
FRAMEWORKS = ('System/Library/PrivateFrameworks/', 'System/Library/Frameworks/',
              'System/Library/SubFrameworks/')
KEEP = ('.plist', '.dylib', '.metallib', '.car', '.strings', '.loctable', '.sqlite')
MODELS = ('System/Library/PrivateFrameworks/ReminderKit.framework/',
          'System/Library/PrivateFrameworks/HomeKitDaemon.framework/')


ARCTURUS = OUT / 'arcturus-obj/ArcturusEngine'   # (OUT: build/hackios-080, set above)
# ponytail: upstream's darwin branch (d65e8486, 7ea1b30a) adds these to mkimage26's METAL_FILES, and every other
# shader library up to 1 MiB (metal_small); ours until the pin moves past them. iconservicesagent draws the icons with
# RenderBox, IconRendering and CoreImage, whose shaders were missing; NanoUniverse draws the astronomy poster.
# Some 12.6 MiB compressed.
METAL_EXTRA = tuple(f'System/Library/Frameworks/CoreImage.framework/{name}.metallib' for name in (
    'default', 'ci_stdlib', 'ci_stdlib_h', 'ci_stdlib_stitchable', 'ci_stdlib_stitchable_h', 'ci_filters',
    'ci_filters_stitchable', 'ci_raw', 'ci_raw_stitchable', 'ci_ubershader', 'ci_uberwrapper')) + \
    tuple(f'System/Library/PrivateFrameworks/NanoUniverse.framework/{name}.metallib' for name in (
        'default', 'NUNICalliopeShadersCompanion')) + \
    ('System/Library/Frameworks/ImageIO.framework/default.metallib',
     'System/Library/PrivateFrameworks/VectorKit.framework/default.metallib')
METAL_LEFT_OUT = ('System/Library/PrivateFrameworks/GESS.framework/',
                  'System/Library/Frameworks/MetalPerformanceShaders.framework/Frameworks/MPSNDArray.framework/',
                  'System/Library/Frameworks/MetalPerformanceShaders.framework/Frameworks/MPSNeuralNetwork.framework/',
                  'System/Library/PrivateFrameworks/GPUToolsReplay.framework/')


def metal_small(rel, size):
    """Upstream's mkimage26.metal_small: a small shader library something on the screen may draw with (not an Apple
    GPU's machine code, nor the watch faces')."""
    return rel.endswith('.metallib') and size <= 1 << 20 and not rel.startswith(METAL_LEFT_OUT) and \
        '_bin' not in rel.rsplit('/', 1)[1] and 'binaryarchive' not in rel and 'FaceBundle' not in rel


def metal_libraries(rootfs, base):
    """The shader libraries the RAM image takes from the IPSW's rootfs: mkimage26's, METAL_EXTRA and the small ones."""
    found = []
    for top, dirs, files in os.walk(rootfs / 'System/Library'):
        for name in files:
            path = os.path.join(top, name)
            rel = os.path.relpath(path, rootfs)
            if name.endswith('.metallib') and not os.path.islink(path) and metal_small(rel, os.path.getsize(path)):
                found.append(rel)
    return list(dict.fromkeys(list(base) + list(METAL_EXTRA) + sorted(found)))


def small_image_with_gpu_firmware(probe=None, probe_target='SpringBoard', jobs=None):
    # The small image again, with the Duo's own GPU firmware (tools/prepare_gpu_firmware.py, pinned in
    # sources.json) in fw/, stored plain: board/adreno.c reads it where it lies. The input tree is read-only:
    # a copy in OUT. Not distributable (Qualcomm's firmware): it stays in build/.
    pinned = json.loads((ROOT / 'sources.json').read_text())['sm8150_gpu_reference']['firmware']['files']
    cache, tree, image = ROOT / '.cache/duo1-gpu-firmware', OUT / 'root26-darwin-tree', OUT / 'root26-darwin-fw.apfs'
    for name, f in pinned.items():
        if hashlib.sha256((cache / name).read_bytes()).hexdigest() != f['sha256']:
            raise SystemExit(f'{cache / name} is not the pinned file: run tools/prepare_gpu_firmware.py')
    # (the tree too: a library of ours rebuilt into it alone, as libhakios-sb.dylib by inj26.sh, is a new image)
    newest = max([(IOS / 'root26-darwin.apfs').stat().st_mtime] + [f.stat().st_mtime for f in (ARCTURUS, WIFI_BOARD, SENSOR_FILES / 'manifest') if f.exists()] +
                 [f.lstat().st_mtime for f in (IOS / 'root26-darwin-tree').rglob('*')])
    if probe or jobs:
        image = OUT / 'root26-darwin-fw-probe.apfs'     # (never the cached image without it)
    elif image.exists() and image.stat().st_mtime > newest:
        return image
    shutil.rmtree(tree, ignore_errors=True)
    shutil.copytree(IOS / 'root26-darwin-tree', tree, symlinks=True)
    (tree / 'fw').mkdir()
    for name in pinned:
        shutil.copyfile(cache / name, tree / 'fw' / name)
    if WIFI_BOARD.exists():
        # The WCN3990's board data, from this phone's own modem partition (image/bdwlan.bin of a backup): the loader's
        # pack does not have it although the partition does (2026-12-21, not understood yet). Local input, not in Git.
        shutil.copyfile(WIFI_BOARD, tree / 'fw' / WIFI_BOARD.name)
    if SENSOR_FILES.exists():
        # The sensor DSP's configuration (board/fastrpc.c serves it from fw/sensors). Local input, not in Git.
        shutil.copytree(SENSOR_FILES, tree / 'fw/sensors')
    if ARCTURUS.exists():
        # HakiOS's Metal plug-in, built for the A640 (graphics/arcturus CHIP=640, darwin/userland/arcturus.sh), where
        # root26-darwin.sh installs it; the system image links /System/Library/Extensions/ArcturusEngine.bundle here.
        # It does nothing without metal=1.
        bundle = tree / 'lib/ArcturusEngine.bundle'
        bundle.mkdir(parents=True)
        shutil.copyfile(ARCTURUS, bundle / 'ArcturusEngine')
        (bundle / 'ArcturusEngine').chmod(0o755)
        shutil.copyfile(HAKIOS / 'graphics/arcturus/runtime/ArcturusEngine.plist', bundle / 'Info.plist')
        (tree / 'lib/HakiosMetal.bundle').symlink_to('ArcturusEngine.bundle')
    if probe:
        # DIAGNOSTIC (--probe-sb): one more library in SpringBoard (or --probe-target), by the kernel's insertion
        # (etc/inject.conf)
        shutil.copyfile(probe, tree / 'lib/libduo-probe.dylib')
        with open(tree / 'etc/inject.conf', 'a') as conf:
            conf.write(f'/hakios/lib/libduo-probe.dylib {probe_target}\n')    # (the file ends in a newline)
    if jobs:
        # DIAGNOSTIC (--jobs): more lines for init's list of commands, after the usual ones
        with open(tree / 'etc/rc.jobs', 'a') as out:
            out.write(jobs.read_text())
    subprocess.run([sys.executable, HAKIOS / 'tools/apfs/mkapfs.py', '-z', '--plain', 'fw',
                    '-o', image, f'hakios={tree}'], check=True)
    return image


def build_system(flash=False):
    sys.path.insert(0, str(HAKIOS / 'tools/apfs'))
    import mkapfs
    root = str(IOS / 'image-tree-prune')
    # What mkimage26.py keeps with METAL=1 (MetalPerformanceShaders' and RenderBox's shaders): without them SpringBoard
    # aborts as soon as Metal has a device ("metallib not found: default.metallib", MPSImageGaussianBlur).
    spec = importlib.util.spec_from_file_location('mkimage26', HAKIOS / 'darwin/tools/mkimage26.py')
    mkimage26 = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mkimage26)
    # The tree is read-only and pruned without them: taken from the IPSW's rootfs into their directories' nodes.
    metal = {}
    for rel in metal_libraries(IOS / 'rootfs', mkimage26.METAL_FILES):
        if (IOS / 'rootfs' / rel).is_file():
            metal.setdefault(os.path.dirname(rel), []).append(rel)
    # flash: the image for the userdata partition (root_apfs=ufs_userdata), with room for every application and what
    # the RAM image leaves out for its 3168 MiB alone; the hardware the Duo has not stays out all the same
    image = OUT / ('flash27.pending.apfs' if flash else 'ram27.pending.apfs')
    exclude = FLASH_EXCLUDE if flash else EXCLUDE
    # A new identity for every image built here (mkimage26's IMAGE_ID, which var_store.c compares): the tree's own
    # stayed the same through every rebuild, so a kept LaunchServices database never saw what a new image changed.
    image_id = OUT / 'image-id'
    image_id.write_text(str(uuid.uuid4()).upper() + '\n')
    # Filter while walking the read-only IPSW tree. Avoid a second 10 GB staging tree.
    read_tree = mkapfs.read_tree

    def filtered(path, name=''):
        rel = path[len(root) + 1:]
        if not flash and rel.startswith('Applications/') and rel.split('/')[1] not in BOOT_APPS:
            return None
        if rel.startswith(exclude):
            return None
        # (Apple's links into the OS cryptex stay, WebKit's five: CFBundle opens a cryptex bundle by its path without
        # /System/Cryptexes/OS (_CFBundleNormalizedPath), and without the link installd could not make one of WebKit's
        # processes -- "Failed to create CFBundle", Safari's "appex record ... -10814", no page ever loaded. 21.12)
        if rel.startswith(EXTENSIONS) and not os.path.islink(path) and \
                not any(word in rel.split('/')[4] for word in WALLPAPERS):
            return None
        # (the RAM image's alone: the flash has room for the frameworks' big resources, and programs need them --
        # without TextInputUI's KBLayouts_*.dat the keyboard had no keys and no height, 21.12)
        if (not flash and rel.startswith(FRAMEWORKS) and '.' in name and not name.endswith(KEEP)
                and not (rel.startswith(MODELS) and name.endswith(('.mom', '.omo')))
                and not os.path.islink(path) and os.path.isfile(path)
                and not (os.stat(path).st_mode & 0o111) and os.stat(path).st_size > 65536):
            return None
        node = read_tree(path, name)
        if rel == 'System/Library/CoreServices':
            node.children['HakiosImageID'] = mkapfs.Node('HakiosImageID', os.stat(image_id).st_mode,
                                                         source=str(image_id))
        for extra in metal.get(rel, ()):
            source = str(IOS / 'rootfs' / extra)
            node.children[os.path.basename(extra)] = mkapfs.Node(os.path.basename(extra), os.stat(source).st_mode,
                                                                 source=source)
        return node

    original = sys.argv
    try:
        mkapfs.read_tree = filtered
        sys.argv = ['mkapfs', '-z', '-o', str(image), 'System=' + root]
        mkapfs.main()
    finally:
        mkapfs.read_tree = read_tree
        sys.argv = original
    if not flash and image.stat().st_size > 3168 * 1024**2:
        raise SystemExit('System exceeds the observed OpenDuet RAM limit of 3168 MiB')
    image.replace(OUT / ('flash27.apfs' if flash else 'ram27.apfs'))


def build_flashboot(duo=False):
    """The resident RAM disk of a boot whose system is on the flash (root26-darwin.sh's flashboot.apfs): stage0 as
    /sbin/launchd and the mount points it and init use; init switches the root to the flash (init.c flash_root)."""
    tree, image = OUT / 'flashboot-tree', OUT / 'flashboot.apfs'
    shutil.rmtree(tree, ignore_errors=True)
    for name in ('sbin', 'hakios', 'dev', 'flash'):
        (tree / name).mkdir(parents=True)
    shutil.copyfile(IOS / 'obj/stage0', tree / 'sbin/launchd')
    (tree / 'sbin/launchd').chmod(0o755)
    if duo:    # after the root is switched this disk is /private/preboot
        for rel in EXCLAVE_READ:
            if not (EXCLAVE / rel).is_dir():
                raise SystemExit(f'{EXCLAVE / rel} is missing: mount the decrypted ExclaveOS image at {EXCLAVE}')
            shutil.copytree(EXCLAVE / rel, tree / 'Cryptexes/ExclaveOS' / rel)
    subprocess.run([sys.executable, HAKIOS / 'tools/apfs/mkapfs.py', '-o', image, f'Boot={tree}'], check=True)
    return image


def duo_identity(out):
    """The iPhone Duo's identity for the payload, built by HakiOS's mkidentity.py."""
    raw = DUO_TREE.read_bytes()
    if hashlib.sha256(raw).hexdigest() != DUO_TREE_SHA256:
        raise SystemExit(f'{DUO_TREE} is not the pinned V68AP device tree')
    # ponytail: macOS's compression_tool unpacks the LZFSE payload; mkidentity.py itself wants a liblzfse to load
    tree = subprocess.run(['compression_tool', '-decode', '-a', 'lzfse'], input=raw[raw.index(b'bvx2'):],
                          stdout=subprocess.PIPE, check=True).stdout
    mk = runpy.run_path(str(BOOT / 'mkidentity.py'))
    mk['WIDTHS'][2034] = DUO_SCREENS['cover'][0]    # upstream's table has no foldable yet
    platform, screen, sections = mk['identity'](tree)
    # No exclaves here: with them SpringBoard has the camera's indicator drawn by one (CASecureIndicatorLayer) and
    # ends on 'Invalid indicator name Camera' (19.12, physical). As the iPhone12,1 tree says it: both 0.
    absent = ('has-exclaves', 'exclaves-enabled')
    sections = [(label, [(name, bytes(4) if name in absent else value) for name, value in props])
                for label, props in sections]
    out.write_bytes(mk['blob'](platform, screen, sections))


# The loader's firmware pack leaves a modem's image out unless the payload asks for it (fwread.c "unused"): the modem
# (some 72 MB on the Duo) and its Wi-Fi firmware, from the phone's modem partition, read only.
WIFI_BOARD = ROOT / '.cache/duo1-wifi/bdwlan.bin'
# What the sensor DSP reads through us (tools/prepare_sensor_files.py), and its image, in the same partition as the modem's.
SENSOR_FILES = ROOT / 'inputs/hakios/epsilon-sensors'
SENSOR_STEPS = 10                               # (board/adsp.c: the last of the SLPI's)
SENSOR_FIRMWARE = 'slpi.mdt\nslpi.b*\n'
AUDIO_FIRMWARE = 'adsp.mdt\nadsp.b*\n'         # the audio DSP's image, in the same partition too
# The Bluetooth controller's patches and configurations, from the phone's Bluetooth partition (the driver takes the pair
# of the ROM it finds: the Duo's WCN3998 says ROM 0x1001, "01").
BLUETOOTH_FIRMWARE = 'crbtfw*\ncrnv*\n'
MODEM_FIRMWARE = 'modem.mdt\nmodem.b*\nmodemr.jsn\nmodemuw.jsn\nwlanmdsp.mbn\nbdwlan*\n'


def boot_args(touch=True, trace_display=False, gpu=False, metal=False, flash=False, duo=None, fbscale=2, duo_system=False,
              modem=0, wifi=False, keep_data=False, sensors=0, bluetooth=0, audio=0):
    # The verbose console traps in gc_enable on the Duo (5400 byte stride).
    # Every core but the loader's (0): the loader lists them by distance from the boot core, 4: 4, 5, 3, 6, 2, 7, 1,
    # and cpumask=0x7f takes all seven. The A76s go first: the loader's device tree makes the board's small cores
    # (soc.dtsi small-cores, the A55s 1 to 3) cluster E and the rest P, which the kernel's Edge scheduler fills first,
    # and cpufreq parks the A55s while the A76s have room (park_small=1; 0 keeps them in). (Was 0x2b, the A76s
    # alone, from before the kernel told the two kinds apart.)
    # cpufreq=1 thermal=2: the bootloader leaves the cores at their lowest frequency; the limiter holds them under
    # 78 C (hakios/epsilon's cpufreq and thermal nodes; the vendor's own device tree slows the GPU at 85, HakiOS's default
    # of 70 had the A76s at 1.7 to 2.0 of 2.4 GHz while the interface moved, 2026-12-26).
    # ddr=2: the most memory bandwidth asked of RPMh; fb_ram=1: the screen's memory mapped as ordinary RAM (the copy to
    # it 13 ms a frame without, 3 with).
    # battery=1: the two packs' fuel gauges and the charger's USB input, read only (hakios/epsilon's gauge node).
    # flash: the system on userdata, read through the loader (ufs=2: Qualcomm's UFS driver in the UEFI), read only
    storage = 'ufs=2 root_apfs=ufs_userdata' if flash else 'ufs=0'
    if keep_data:
        # The owner's exception of 2026-12-21 (AGENTS.md): /private/var kept between boots. darwin_part=userdata: the
        # loader hands userdata on as "darwin", the one name it and the kernel write into (ufs_write=1, from the board's
        # write-first on); var_store=1 unpacks the store at boot and packs it when the run ends ("oem stop"), the
        # keychain with it (var_store_keychain=1: Wi-Fi's passphrase is in it, and nothing encrypts the store).
        # var_save_ms: the kernel's default 20 s on the way out was 364 MB of a larger volume (18 MB/s through the
        # loader, 2026-12-21), and a save cut short is no save.
        storage = ('ufs=2 darwin_part=userdata root_apfs=ufs_darwin ufs_write=1 var_store=1 var_store_keychain=1 '
                   'var_save_ms=300000')
    # epoch= is the host's time; with it init measures the PMIC's clock (rtc, read only) and keeps the difference in
    # /private/var, for a start without the host (tools/duet_stage.py --one-shot).
    # buttons=1: the side button and the volume keys; backlight=2 bl_backend=dark: the side button turns the panel black
    # (the display alone: the system sleeps only with syssleep=1, which is not given).
    # arcturus_hud=0: without upstream's "Arcturus Shader Cache" sheet, which lay over the screen until its Start was
    # touched (1.5 ms of every frame, its timer 60 times a second); the shaders are read into memory at once instead.
    args = (f'cpumask=0x7f bootcpu=7 armcpu-timer-ppi=19 {storage} gpu={int(gpu)} metal={int(metal)} wifi=0 bt=0 '
            'cpufreq=1 ddr=2 adsp=0 sound=0 cam=0 haptic=0 sensors=0 backlight=2 bl_backend=dark '
            f'touchscreen={int(touch)} buttons=1 battery=1 thermal=2 th_trip=780 th_clear=720 fb_ram=1 systrace=1 launchd_unsecure_cache=1 '
            f'console_scale=2 arcturus_hud=0 loader_return_after=3600 epoch={int(time.time())}')
    if duo:
        # The screen iOS is told about, by default at 2 pixels a point (the Duo's own 3 is 5.7 million pixels a frame
        # unfolded); the presenter scales it to the framebuffer it is given. SpringBoard's own type-31/32 layouts want
        # the Duo's exact screen, scale 3 included (SpringBoardHome's SBHGetScreenSpecification, iOS 27.2).
        # both: the cover display is the first, the one iOS takes for its main; the inner one is the kernel's second
        args += ' fbwidth={} fbheight={} fbscale={}'.format(*DUO_SCREENS['cover' if duo == 'both' else duo], fbscale)
        if duo == 'both':
            # Both volume keys held turn the fold over (fold_keys=1), whatever the sensor DSP says of it (--sensors)
            args += ' fold_keys=1 fbdual=1 fbcover_x={} fbcover_left={} fbcover_w={} fbinner_w={} fbinner_h={}'.format(
                COVER_X, COVER_LEFT, COVER_W, *DUO_SCREENS['inner'])
            args += ''.join(f' touch_cover_{name}={value}' for name, value in COVER_TOUCH.items())
        if duo in ('inner', 'both'):
            args += ' touch_span=1' + ''.join(f' touch_span_{name}={value}' for name, value in SPAN_TOUCH.items())
        if duo == 'inner' and duo_system:
            # The iPhone Duo's inner display as 24B91020 knows it: /product/display0 of surface type 2, turned 270
            # (MiniIOMobileFramebuffer publishProductDisplay), so MobileGestalt's DisplayExtendedProperties give
            # backboardd surface type 2 and SpringBoard turns the home screen into the Duo layout (device portrait:
            # interface landscape right). fbrotation=90 is the panels': QuartzCore turns the picture by it, upright
            # there (270, the V68AP's own, is upside down on the Surface Duo). docs/iphone-duo-layout.md
            args += ' fbrotation=90 fbsurface=2'
        if duo in ('inner', 'both') and duo_system:
            # backboardd turns the touches by the iPhone Duo's display, a quarter away from the picture: the touch
            # driver swaps across and down and mirrors down (touch_flip bit 2 and bit 1; physical, 2026-12-20)
            if touch:
                args += ' touch_flip=6'
    if modem:
        # The modem up to step N (build/hakios/drivers/board/mpss.c: 1 looks at the shared memory, 2 finds the image in
        # the loader's pack; from 3 on it talks to the AOP and TrustZone), with the board's "modem-sm8150" numbers.
        # modem_listen=60: step 10 hears the services for a minute, the Wi-Fi firmware's (WLFW, 0x45) among them.
        args += f' modem_step={modem} modem_listen=60'
    if wifi:
        # The WCN3990 (board feature "wifi-wcn3990"): ath10k started once the modem's link is up, the modem kept on
        # under it (its firmware is the modem's); wifi_loud=1: the radio's whole account in the log.
        # modem_gnss=1: the modem's GNSS receiver for gpsd, the modem in low power mode (airplane mode).
        args = args.replace(' wifi=0 ', ' ') + ' modem_keep=1 modem_gnss=1 wifi=1 wifi_loud=1'
    if sensors >= SENSOR_STEPS:
        # The sensor DSP (board feature "slpi-sm8150") brought up beside the system's start and left on, and its hub asked
        # for the phone's posture alone (sensors=2; 1 would hand every sensor to iOS as well): the display folds by itself.
        args = args.replace(' adsp=0 ', ' adsp=1 ').replace(' sensors=0 ', ' sensors=2 ')
    elif sensors:
        # ... or its first steps alone, said in the log, and the DSP shut down after them
        args += f' adsp_step={sensors}'
    if audio:
        # The audio DSP beside the sensor DSP (dsp_audio=1), and what iOS plays to the speaker (sound=4), as loud as iOS asks
        args = args.replace(' sound=0 ', f' sound={audio} ') + ' dsp_audio=1' + (' sound_below=0' if audio == 4 else '')
    if bluetooth:
        # The Bluetooth controller (board feature "bluetooth-wcn3990"): -1 looks, 1 identifies it, 2 hands it to bluetoothd
        args = args.replace(' bt=0 ', f' bt={bluetooth} ')
    if trace_display:
        return args + (' fb_hz=15 fb_threads=1 fb_diff=1 ustacks=SpringBoard'
                       ' ustacks_at=140 ustacks_ms=30000 ustacks_count=5')
    # fb_hz=10 was for one CPU scaling every frame (33 to 65 ms each): at 60 Hz that starved SpringBoard.
    # With four A76 cores and the unscaled 828x1792 window the presenter's default 60 Hz is used.
    return args


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--system', action='store_true', help='also rebuild the reduced APFS image')
    parser.add_argument('--flash', action='store_true',
                        help='the system on the userdata partition: with --system build flash27.apfs (every application) '
                             'instead of ram27.apfs; flashboot.apfs (push it instead of ram27.apfs) and epsilon-flash.payload')
    parser.add_argument('--trace-display', action='store_true',
                        help='measure pixel changes and sample SpringBoard on the single CPU')
    parser.add_argument('--metal', action='store_true',
                        help='metal=1: draw with the GPU through Arcturus (needs --gpu and the A640 build of ArcturusEngine)')
    parser.add_argument('--gpu', action='store_true',
                        help='gpu=1: bring the Adreno 640 up at boot and keep it (needs gpu-a660 in the board file). The first run '
                             'since the phone started: adb shell start adreno_zap_unload=0 (TrustZone hangs on the '
                             'unload when it has never loaded a zap shader)')
    parser.add_argument('--modem', type=int, default=0, metavar='STEP',
                        help='modem_step=STEP, and the loader reads the modem\'s image from the phone\'s modem partition into '
                             'its firmware pack (MODEM_FIRMWARE): the way to the Wi-Fi firmware (needs modem-sm8150)')
    parser.add_argument('--wifi', action='store_true',
                        help='wifi=1: the WCN3990 radio through ath10k once the modem is up, the modem kept on (needs --modem 10 '
                             'and wifi-wcn3990 in the board file)')
    parser.add_argument('--sensors', type=int, nargs='?', const=SENSOR_STEPS, default=0, metavar='STEP',
                        help='the sensor DSP (SLPI): the phone folds and unfolds the display by itself. Its image comes from '
                             'the phone\'s modem partition, its configuration from tools/prepare_sensor_files.py. With '
                             f'STEP below {SENSOR_STEPS}: its first steps alone (adsp_step=STEP; 1 and 2 only look)')
    parser.add_argument('--audio', type=int, nargs='?', const=4, default=0, choices=(1, 2, 3, 4), metavar='LEVEL',
                        help='the speaker for iOS (sound=4), over the audio DSP, whose image comes from the phone\'s modem partition. '
                             'LEVEL 3: a test tone 30 dB under the loudest; 2: the tone with the amplifier off; 1: the port alone '
                             '(needs speaker-wcd9340 in the board file)')
    parser.add_argument('--bluetooth', type=int, nargs='?', const=2, default=0, choices=(-1, 1, 2), metavar='LEVEL',
                        help='the Bluetooth controller for iOS (bt=2). LEVEL 1: only identified; -1: only looked at. Its firmware '
                             'comes from the phone\'s Bluetooth partition (needs bluetooth-wcn3990 in the board file)')
    parser.add_argument('--keep-data', action='store_true',
                        help='with --flash: keep /private/var between boots (var_store) in userdata past the system '
                             'image. WRITES TO THE PHONE\'S FLASH while iOS runs; needs storage { } in the checkout\'s '
                             'board file (tools/hakios.py storage) and the kernel rebuilt with it')
    parser.add_argument('--boot-arg', action='append', default=[], metavar='NAME=VALUE',
                        help='one more kernel boot-arg, after the rest (repeatable): for a one-off test such as wifi_scan=1')
    parser.add_argument('--no-touch', action='store_true',
                        help='touchscreen=0: leave the digitizer alone. By default the HID-over-SPI touch driver '
                             '(patch 0004) starts: it resets the digitizer and drives its pins')
    parser.add_argument('--fb-base', type=lambda v: int(v, 0),
                        help='framebuffer the firmware reports: by default 0x80605870 behind the display pre-stage '
                             '(its 828x1792 window at 260,4 of the 1350x1800 panel at 0x80600000; '
                             'tools/duet_stage.py), with --duo inner 0xf4000240 (the span pre-stage, its 2556x1800 '
                             'at 144,0 of the two panels); 0x9c000000 for OpenDuet started by ABL')
    parser.add_argument('--storage-later', action='store_true',
                        help='with --keep-data, for the kit: a kernel with an empty storage record and no record for the '
                             'loader; nothing is written until tools/kit_storage.py fill_payload has filled in both')
    parser.add_argument('--duo', choices=sorted([*DUO_SCREENS, 'both']),
                        help='the iPhone Duo identity (iPhone19,4 / V68AP) instead of the temporary iPhone12,1, with the '
                             'screen iOS is told about: cover (466x678 points, SpringBoard screen type 31) or inner '
                             '(unfolded, 951x669 points, type 32), or both: two displays, the cover one on the '
                             'right panel and the inner one on the two (needs --duo-system). The framebuffer stays what the firmware reports: '
                             'identity alone is no combined display and no fold-posture service')
    parser.add_argument('--fbscale', type=int, choices=(2, 3), default=2,
                        help='with --duo: pixels a point iOS draws at (default 2; 3 is the Duo\'s own)')
    parser.add_argument('--duo-system', action='store_true',
                        help='with --duo: the iPhone Duo\'s own iOS 27.2 24B91020 system files (inputs/hakios/v68-272) '
                             'instead of the iPhone12,1 ones; output in build/hackios-080/v68-272')
    parser.add_argument('--probe-sb', type=Path, metavar='DYLIB',
                        help='DIAGNOSTIC: a library of ours put in SpringBoard too (hakios/epsilon/probe)')
    parser.add_argument('--jobs', type=Path, metavar='FILE',
                        help='DIAGNOSTIC: more commands run after the start (etc/rc.jobs): tools/duo-fps.jobs, the frame rate test')
    parser.add_argument('--probe-target', default='SpringBoard', metavar='PROCESS',
                        help='DIAGNOSTIC: the process --probe-sb goes into instead of SpringBoard')
    options = parser.parse_args()
    if options.duo_system:
        if not options.duo:
            raise SystemExit('--duo-system needs --duo')
        global IOS, OUT, DUO_TREE, DUO_TREE_SHA256, DUO_LABEL, EXCLAVE
        IOS, OUT, DUO_TREE, DUO_TREE_SHA256, EXCLAVE, DUO_LABEL = (DUO_SYSTEM[k] for k in (
            'ios', 'out', 'tree', 'tree_sha256', 'exclave', 'label'))
    label = DUO_LABEL if options.duo else LABEL
    if options.fb_base is None:
        options.fb_base = SPAN_FB_BASE if options.duo in ('inner', 'both') else 0x80605870
    if options.duo and not options.flash:
        # ponytail: the ExclaveOS assets go on the flash boot's RAM disk only; the RAM image has no place for them yet
        raise SystemExit('--duo needs --flash')
    print(label, flush=True)
    sys.path.insert(0, str(HAKIOS / 'tools'))
    import boards
    socs, devices = boards.usable('epsilon')
    board = devices['epsilon']
    if board['soc'] != 'sm8150' or not set(board['features']) <= {'touch-spi-hid', 'gpu-a660', 'cpufreq-epss', 'battery-bq27742', 'modem-sm8150', 'wifi-wcn3990', 'buttons-pmic', 'slpi-sm8150', 'ddr-rpmh', 'bluetooth-wcn3990', 'speaker-wcd9340'}:
        raise SystemExit('Expected the epsilon first-boot profile')
    kernel = KERNEL.read_bytes()
    own = kept_storage(board, options, kernel)
    if not all(token in kernel for token in (b'\0epsilon\0', b'armcpu-timer-ppi\0')):
        raise SystemExit('Rebuild XNU with epsilon and timer patch 0003')
    touch = not options.no_touch
    if touch and ('touch-spi-hid' not in board['features'] or b'spihid_trace\0' not in kernel):
        raise SystemExit('Touch needs touch-spi-hid in the epsilon board file and XNU rebuilt with patch 0004')
    if options.duo == 'inner' and options.duo_system and b'fbsurface\0' not in kernel:
        raise SystemExit('The Duo layout needs XNU rebuilt with MiniIOMobileFramebuffer\'s fbsurface')
    if options.duo == 'both' and not (options.duo_system and b'fbdual\0' in kernel):
        raise SystemExit('--duo both needs --duo-system and XNU rebuilt with MiniIOMobileFramebuffer\'s fbdual')
    if options.duo in ('inner', 'both') and touch and b'touch_span\0' not in kernel:
        raise SystemExit('The unfolded screen needs XNU rebuilt with the touch driver\'s touch_span')
    OUT.mkdir(parents=True, exist_ok=True)
    if options.system:
        build_system(options.flash)
    if options.keep_data and (OUT / 'flash27.apfs').stat().st_size > (own or {}).get('write_first', kit_storage.WRITE_FIRST) * 4096:
        raise SystemExit('flash27.apfs reaches past write-first: the kept data would be overwritten by the next flash')
    if options.flash:
        build_flashboot(bool(options.duo))
    small = small_image_with_gpu_firmware(options.probe_sb, options.probe_target, options.jobs) if 'gpu-a660' in board['features'] else IOS / 'root26-darwin.apfs'
    data = OUT / 'epsilon.board'
    data.write_text(loader_board(socs['epsilon']['platform'], options.fb_base, own))
    identity = OUT / 'identity.bin'
    if options.duo:
        duo_identity(identity)
    else:
        subprocess.run([sys.executable, BOOT / 'mkidentity.py', '--blob', identity, IOS / 'DeviceTree.bin'], check=True)
    model = b'iPhone19,4' if options.duo else b'iPhone12,1'
    if not 0 < identity.stat().st_size <= 32768 or model not in identity.read_bytes():
        raise SystemExit('Wrong loader identity blob')
    if options.gpu and 'gpu-a660' not in board['features']:
        raise SystemExit('--gpu needs gpu-a660 in the epsilon board file')
    if options.metal and not (options.gpu and ARCTURUS.exists()):
        raise SystemExit(f'--metal needs --gpu and {ARCTURUS} (graphics/arcturus CHIP=640, darwin/userland/arcturus.sh)')
    args = boot_args(touch, options.trace_display, options.gpu, options.metal, options.flash, options.duo, options.fbscale,
                     options.duo_system, options.modem, options.wifi, options.keep_data, options.sensors, options.bluetooth, options.audio)
    for extra in options.boot_arg:
        # (XNU takes a name's first value: one the rest already gives would not count)
        if f' {extra.split("=")[0]}=' in f' {args} ':
            raise SystemExit(f'--boot-arg {extra}: the boot-args already give {extra.split("=")[0]}')
        args = args.rstrip() + ' ' + extra
    if options.modem and 'modem-sm8150' not in board['features']:
        raise SystemExit('--modem needs modem-sm8150 in the board file')
    if options.audio and 'speaker-wcd9340' not in board['features']:
        raise SystemExit('--audio needs speaker-wcd9340 in the board file')
    if options.sensors and ('slpi-sm8150' not in board['features'] or not (SENSOR_FILES / 'manifest').exists()):
        raise SystemExit(f'--sensors needs slpi-sm8150 in the board file, and {SENSOR_FILES} (tools/prepare_sensor_files.py)')
    if options.bluetooth and 'bluetooth-wcn3990' not in board['features']:
        raise SystemExit('--bluetooth needs bluetooth-wcn3990 in the board file')
    firmware = []
    if options.modem or options.sensors or options.bluetooth or options.audio:
        wanted = OUT / 'modem-firmware.txt'
        wanted.write_text((MODEM_FIRMWARE if options.modem else '') + (SENSOR_FIRMWARE if options.sensors else '') +
                          (BLUETOOTH_FIRMWARE if options.bluetooth else '') + (AUDIO_FIRMWARE if options.audio else ''))
        firmware = [f'firmware={wanted}']
    if options.wifi and (options.modem < 10 or 'wifi-wcn3990' not in board['features']):
        raise SystemExit('--wifi needs --modem 10 and wifi-wcn3990 in the board file')
    payload = OUT / ('epsilon-flash.payload' if options.flash else 'epsilon.payload')
    subprocess.run([sys.executable, BOOT / 'mkpayload.py', '-o', payload, f'kernel={KERNEL}',
                    f'ramdisk={small}', f'identity={identity}',
                    f'board={data}', *firmware, '--cmdline', args], check=True)
    digest = hashlib.sha256(payload.read_bytes()).hexdigest()
    payload.with_suffix('.record').write_text(f'{label}\n{args}\n{digest}  {payload.name}\n')


if __name__ == '__main__':
    main()
