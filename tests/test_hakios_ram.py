import importlib.util
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import sys
import types

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'tools'))      # (what the tool imports)
spec = importlib.util.spec_from_file_location('hakios_ram', Path(__file__).resolve().parents[1] / 'tools/hakios_ram.py')
ram = importlib.util.module_from_spec(spec)
spec.loader.exec_module(ram)


checkout = unittest.skipUnless(ram.HAKIOS.exists(), 'needs build/hakios (tools/hakios.py prepare)')


class RamTests(unittest.TestCase):
    def test_board_describes_the_loader_only(self):
        board = ram.loader_board(dict(psci='smc', cores=8, core_shift=8, small_cores=15,
                                      io_base=0x100000, io_size=0x3ff00000, gic_dist=0x17a00000,
                                      gic_redist=0x17a60000, ufs=0x1d84000), 0x80600000)
        self.assertIn('loader.fb_base 0x80600000\n', board)
        self.assertTrue(board.startswith('darwin-board 1\nloader.name epsilon\n'))
        self.assertIn('loader.gic_redist 0x17a60000\n', board)
        self.assertNotIn('ufs', board)
        self.assertNotIn('own.', board)

    def test_small_shader_libraries_as_upstream_takes_them(self):
        fw = 'System/Library/PrivateFrameworks/'
        self.assertTrue(ram.metal_small(fw + 'IconRendering.framework/default.metallib', 95_000))
        self.assertFalse(ram.metal_small(fw + 'IconRendering.framework/default.metallib', 2 << 20))
        self.assertFalse(ram.metal_small(fw + 'CoreUI.framework/coreui_archive_bin.metallib', 1000))
        self.assertFalse(ram.metal_small(fw + 'GESS.framework/x.metallib', 1000))
        self.assertFalse(ram.metal_small(fw + 'IconRendering.framework/default.dylib', 1000))

    def test_flash_reads_the_system_from_userdata(self):
        self.assertIn(' ufs=2 root_apfs=ufs_userdata ', ram.boot_args(flash=True))
        self.assertIn(' ufs=0 ', ram.boot_args())
        self.assertNotIn('root_apfs', ram.boot_args())
        self.assertNotIn('ufs_write', ram.boot_args(flash=True))

    def test_keep_data_writes_only_when_asked(self):
        args = ram.boot_args(flash=True, keep_data=True)
        self.assertIn(' ufs=2 darwin_part=userdata root_apfs=ufs_darwin ufs_write=1 var_store=1 var_store_keychain=1 var_save_ms=300000 ', args)
        self.assertNotIn('ufs_userdata', args)
        platform = dict(psci='smc', cores=8, core_shift=8, small_cores=15, io_base=0x100000, io_size=0x3ff00000,
                        gic_dist=0x17a00000, gic_redist=0x17a60000)
        board = ram.loader_board(platform, 0x80600000, dict(
            type_guid='00112233-4455-6677-8899-aabbccddeeff', unique_guid='01020304-0506-0708-090a-0b0c0d0e0f10',
            first_lba=12680, last_lba=58516474, write_first=2042368))
        # (the kit's boarddata.py: a GUID as the partition table has it, the first three parts little-endian)
        self.assertIn('loader.own.type 33221100554477668899aabbccddeeff\n', board)
        self.assertIn('loader.own.unique 0403020106050807090a0b0c0d0e0f10\n', board)
        self.assertIn('loader.own.first_lba 12680\nloader.own.last_lba 58516474\nloader.own.write_first 2042368\n', board)

    def test_duo_reports_the_screens_springboard_knows(self):
        self.assertIn(' fbwidth=2853 fbheight=2007 fbscale=2', ram.boot_args(duo='inner'))    # 951 x 669 points
        # nothing behind the hinge, the picture from 144 to 2700 of 2700: in a panel's 32768 units
        self.assertIn(' touch_span=1 touch_span_gap=0 touch_span_from=3495 touch_span_to=65536',
                      ram.boot_args(duo='inner'))
        self.assertNotIn('touch_span', ram.boot_args(duo='cover'))
        self.assertEqual(ram.SPAN_FB_BASE, 0xf4000240)
        self.assertIn(' fbwidth=1398 fbheight=2034 fbscale=2', ram.boot_args(duo='cover'))    # 466 x 678 points
        self.assertNotIn('fbwidth', ram.boot_args())

    def test_duo_both_is_the_cover_display_on_the_right_panel_beside_the_inner_one(self):
        args = ram.boot_args(duo='both', duo_system=True)
        # the cover display first (iOS's main), 1238 of the right panel's 1350 pixels, 56 in from its left edge
        self.assertIn(' fbwidth=1398 fbheight=2034 fbscale=2 fold_keys=1 fbdual=1 fbcover_x=1262 fbcover_left=-88 fbcover_w=1238 fbinner_w=2853 '
                      'fbinner_h=2007 touch_cover_from=34127 touch_cover_to=64177 touch_span=1', args)
        self.assertEqual((ram.COVER_X + ram.SPAN_X - 1350) * 2 + ram.COVER_W, 1350)
        # folded the other way on the left panel, which begins SPAN_X before the framebuffer does
        self.assertEqual((ram.COVER_LEFT + ram.SPAN_X) * 2 + ram.COVER_W, 1350)
        self.assertIn(' touch_flip=6', args)    # (the inner display's; the kernel leaves the cover's as they are)
        self.assertNotIn('fbsurface', args)     # (both /product/displayN are fbdual's)
        self.assertNotIn('fbrotation', args)    # (/chosen's turn is the main display's: the cover's, none)

    def test_duo_system_inner_screen_is_the_iphone_duos_turned_inner_display(self):
        # surface type 2 in /product/display0 (SpringBoard turns the home screen), the picture turned for the panels
        self.assertIn(' fbrotation=90 fbsurface=2 touch_flip=6', ram.boot_args(duo='inner', duo_system=True))
        self.assertNotIn('touch_flip', ram.boot_args(duo='inner'))
        self.assertNotIn('fbsurface', ram.boot_args(duo='inner'))
        self.assertNotIn('fbsurface', ram.boot_args(duo='cover', duo_system=True))

    def test_battery_read_from_the_fuel_gauges(self):
        self.assertIn(' battery=1 ', ram.boot_args())

    def test_cores_at_speed_under_the_thermal_limiter(self):
        self.assertIn(' cpufreq=1 ', ram.boot_args())
        self.assertIn(' thermal=2 ', ram.boot_args())

    def test_the_speed_settings_measured_on_the_phone(self):
        # (2026-12-26: 38 frames a second while the interface moves without them, 50 with)
        for setting in (' ddr=2 ', ' fb_ram=1 ', ' th_trip=780 ', ' th_clear=720 '):
            self.assertIn(setting, ram.boot_args())
        self.assertIn('default-speed = <5>;', (ram.ROOT / 'hakios/epsilon/board.dts').read_text())

    def test_touch_is_on_unless_refused(self):
        self.assertIn(' touchscreen=1 ', ram.boot_args())
        self.assertIn(' touchscreen=0 ', ram.boot_args(touch=False))
        self.assertNotIn('touchscreen=1', ram.boot_args(touch=False))
        self.assertEqual(ram.boot_args().replace('touchscreen=1', 'touchscreen=0').split()[:-1],
                         ram.boot_args(touch=False).split()[:-1])    # nothing else changes (epoch aside)

    def test_gpu_is_off_unless_asked(self):
        self.assertIn(' gpu=0 metal=0 ', ram.boot_args())
        self.assertIn(' gpu=1 metal=0 ', ram.boot_args(gpu=True))
        self.assertIn(' gpu=1 metal=1 ', ram.boot_args(gpu=True, metal=True))

    def test_sensor_dsp_is_off_unless_asked_and_one_value_a_name(self):
        def words(**options):
            args = ram.boot_args(duo='both', duo_system=True, **options).split()
            names = [word.split('=')[0] for word in args]
            self.assertEqual(len(names), len(set(names)), 'a boot-arg given twice')
            return args
        self.assertTrue({'adsp=0', 'sensors=0', 'fold_keys=1'} <= set(words()))
        self.assertTrue({'adsp=1', 'sensors=2', 'fold_keys=1'} <= set(words(sensors=ram.SENSOR_STEPS)))
        # its first steps alone: not kept on, no sensor asked for
        self.assertTrue({'adsp=0', 'sensors=0', 'adsp_step=2'} <= set(words(sensors=2)))

    def test_bluetooth_is_off_unless_asked(self):
        self.assertEqual(['bt=0'], [word for word in ram.boot_args().split() if word.startswith('bt=')])
        self.assertEqual(['bt=2'], [word for word in ram.boot_args(bluetooth=2).split() if word.startswith('bt=')])

    def test_sound_is_off_unless_asked_and_goes_with_the_sensor_dsp(self):
        def words(**more):
            args = ram.boot_args(**more).split()
            names = [word.split('=')[0] for word in args]
            self.assertEqual(len(names), len(set(names)), 'a boot-arg given twice')
            return set(args)
        self.assertIn('sound=0', words())
        self.assertFalse([word for word in words() if word.startswith('dsp_audio')])
        self.assertTrue({'sound=4', 'sound_below=0', 'dsp_audio=1', 'adsp=1', 'sensors=2'} <= words(audio=4, sensors=ram.SENSOR_STEPS))
        # by itself: the sensor DSP stays off. A test tone: at its own level, 30 dB down
        self.assertTrue({'sound=3', 'dsp_audio=1', 'adsp=0'} <= words(audio=3))
        self.assertNotIn('sound_below=0', words(audio=3))

    def test_gpu_firmware_must_be_the_pinned_files(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / '.cache/duo1-gpu-firmware').mkdir(parents=True)
            (root / '.cache/duo1-gpu-firmware/a640_gmu.bin').write_bytes(b'not the pinned file')
            (root / 'sources.json').write_text('{"sm8150_gpu_reference": {"firmware": {"files": '
                                               '{"a640_gmu.bin": {"sha256": "' + '0' * 64 + '"}}}}}')
            with patch.object(ram, 'ROOT', root), patch.object(ram, 'OUT', root / 'out'):
                with self.assertRaisesRegex(SystemExit, 'not the pinned file'):
                    ram.small_image_with_gpu_firmware()
            self.assertFalse((root / 'out').exists())    # nothing built from a file that is not the pinned one

    def test_jobs_follow_the_usual_ones_and_never_reach_the_kept_image(self):
        with tempfile.TemporaryDirectory() as tmp:
            root, none = Path(tmp), Path(tmp) / 'none'
            (root / 'ios/root26-darwin-tree/etc').mkdir(parents=True)
            (root / 'ios/root26-darwin-tree/etc/rc.jobs').write_text('usual\n')
            (root / 'ios/root26-darwin.apfs').touch()
            (root / 'sources.json').write_text('{"sm8150_gpu_reference": {"firmware": {"files": {}}}}')
            (root / 'more.jobs').write_text('more\n')
            with patch.multiple(ram, ROOT=root, OUT=root / 'out', IOS=root / 'ios', ARCTURUS=none, WIFI_BOARD=none,
                                SENSOR_FILES=none), patch.object(ram.subprocess, 'run'):
                image = ram.small_image_with_gpu_firmware(jobs=root / 'more.jobs')
            self.assertEqual((root / 'out/root26-darwin-tree/etc/rc.jobs').read_text(), 'usual\nmore\n')
            self.assertNotEqual(image.name, 'root26-darwin-fw.apfs')     # (the one for daily use)

    @checkout
    def test_filter_preserves_boot_files_and_input(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / 'image-tree-prune'
            def read_tree(path, name=''):
                return path
            def pack():
                for path, keep in [('Applications/Example', False),
                                   ('Applications/InputUI.app/InputUI', True),
                                   ('Applications/PosterBoard.app/PosterBoard', True),
                                   ('System/Library/PrivateFrameworks/A.framework/com.apple.helper', True),
                                   ('System/Library/CoreServices/SpringBoard.app/SpringBoard', True),
                                   ('System/Library/Frameworks/F.framework/big.dat', False),
                                   ('System/Library/PrivateFrameworks/ReminderKit.framework/A.momd/A.mom', True),
                                   ('System/Library/Frameworks/F.framework/assets.car', True),
                                   ('System/Library/ExtensionKit/Extensions/MercuryPosterExtension.appex/M', True),
                                   ('System/Library/ExtensionKit/Extensions/Widgets.appex/W', False),
                                   ('sbin/launchd.darwin', True)]:
                    item = root / path
                    item.parent.mkdir(parents=True, exist_ok=True)
                    item.write_bytes(bytes(65537))
                    if item.name == 'com.apple.helper':
                        item.chmod(0o755)
                    self.assertEqual(module.read_tree(str(item), item.name) is not None, keep)
                    self.assertEqual(item.stat().st_size, 65537)
                (Path(tmp) / 'ram27.pending.apfs').touch()
            module = types.SimpleNamespace(read_tree=read_tree, main=pack)
            with patch.dict(sys.modules, mkapfs=module), patch.object(ram, 'IOS', Path(tmp)), \
                    patch.object(ram, 'OUT', Path(tmp)), patch.object(sys, 'path', sys.path.copy()):
                ram.build_system()
                self.assertIs(module.read_tree, read_tree)
                self.assertTrue((Path(tmp) / 'ram27.apfs').is_file())

    @checkout
    def test_system_takes_metals_libraries_from_the_rootfs(self):
        sys.path.insert(0, str(ram.HAKIOS / 'tools/apfs'))
        import mkapfs
        rel = 'System/Library/Frameworks/MetalPerformanceShaders.framework/Frameworks/MPSCore.framework/default.metallib'
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / 'rootfs' / rel).parent.mkdir(parents=True)
            (Path(tmp) / 'rootfs' / rel).write_bytes(b'air')
            (Path(tmp) / 'image-tree-prune' / rel).parent.mkdir(parents=True)
            seen = []

            def pack():
                node = mkapfs.read_tree(str(Path(tmp) / 'image-tree-prune'))
                for part in rel.split('/'):
                    node = node.children[part]
                seen.append(node.source)
                (Path(tmp) / 'ram27.pending.apfs').touch()

            with patch.object(mkapfs, 'main', pack), patch.object(ram, 'IOS', Path(tmp)), \
                    patch.object(ram, 'OUT', Path(tmp)), patch.object(sys, 'path', sys.path.copy()):
                ram.build_system()
            self.assertEqual(seen, [str(Path(tmp) / 'rootfs' / rel)])

    @checkout
    def test_oversized_build_preserves_previous_system(self):
        with tempfile.TemporaryDirectory() as tmp:
            image = Path(tmp) / 'ram27.apfs'
            image.write_bytes(b'previous')

            def pack():
                with image.with_suffix('.pending.apfs').open('wb') as f:
                    f.truncate(3168 * 1024**2 + 1)

            module = types.SimpleNamespace(read_tree=None, main=pack)
            with patch.dict(sys.modules, mkapfs=module), patch.object(ram, 'OUT', Path(tmp)), \
                    patch.object(sys, 'path', sys.path.copy()):
                with self.assertRaisesRegex(SystemExit, '3168 MiB'):
                    ram.build_system()
            self.assertEqual(image.read_bytes(), b'previous')
