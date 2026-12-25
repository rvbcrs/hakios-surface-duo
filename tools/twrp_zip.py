#!/usr/bin/env python3
"""Make a ZIP that TWRP installs: it puts a one-shot image (tools/duet_stage.py --one-shot) into the Duo's boot_b.

    python3 tools/twrp_zip.py --image build/hackios-080/duet-081-standalone --out build/hackios-080/iOSDUO-boot_b.zip

The image holds the loader, the kernel, the RAM disk and our libraries. iOS itself is not in the ZIP: it has to be on
userdata already, and the ZIP refuses where it is not. This tool touches no device. In TWRP the ZIP writes boot_b and
nothing else, keeps a copy of what was there in /tmp, reads back what it wrote and puts the copy back on a difference.

With iOS on userdata TWRP has no storage of its own: "adb sideload", or "adb push" to /tmp and Install from there.
Never "Format Data" or "Wipe" there: that erases iOS.
"""
import argparse
import hashlib
import json
from pathlib import Path
import zipfile

PARTITION_BYTES = 100663296     # each boot partition of the Duo 1 (build/backups/2026-12-19-duo1-boot)
# Android's verified-boot record of the owner's boot_b lies here (tools/kit_storage.py record_at reads the place) and has
# to stay: without it the unlocked ABL has no size for the image and refuses the slot, with it a different hash is only a
# warning.
RECORD_AT = 51187712
SCRIPT = r'''#!/sbin/sh
# iOSDUO: puts boot.img of this ZIP into @BOOT@ of a Surface Duo 1. Run by TWRP as: update-binary API FD ZIP
fd=$2
zip=$3
want=@SHA256@
bytes=@BYTES@
work=/tmp/iosduo
copy=/tmp/@BOOT@-before.img
boot=/dev/block/by-name/@BOOT@
data=/dev/block/by-name/userdata

show() { printf 'ui_print %s\nui_print\n' "$1" >> "/proc/self/fd/$fd"; }
stop() { show "! $1"; show "! Nothing was written."; rm -rf "$work"; exit 1; }
sum() { sha256sum | cut -d ' ' -f 1; }
fresh() { sync; echo 3 > /proc/sys/vm/drop_caches; } 2> /dev/null

show "iOSDUO: iOS starts from @BOOT@"
[ "$(getprop ro.product.device)" = duo ] || stop "This is not a Surface Duo 1."
[ "$(getprop ro.boot.slot_suffix)" = _@SLOT@ ] || stop "The slot in use is not @SLOT@."
[ "$(blockdev --getsize64 "$boot")" = @PARTITION@ ] || stop "@BOOT@ does not have the size it should have."
[ "$(dd if="$data" bs=4096 count=1 2> /dev/null | dd bs=1 skip=32 count=4 2> /dev/null)" = NXSB ] ||
	stop "iOS is not on userdata."
@ENTRY@
rm -rf "$work"
mkdir -p "$work" && unzip -o "$zip" boot.img -d "$work" > /dev/null 2>&1 || stop "The ZIP did not unpack."
[ "$(sum < "$work/boot.img")" = "$want" ] || stop "boot.img in the ZIP is damaged."

show "Keeping a copy of @BOOT@ in $copy"
dd if="$boot" of="$copy" bs=4194304 2> /dev/null || stop "@BOOT@ could not be copied."
before=$(sum < "$copy")
[ "$(sum < "$boot")" = "$before" ] || stop "The copy of @BOOT@ differs from @BOOT@."

show "Writing @BOOT@"
blockdev --setrw "$boot" 2> /dev/null
dd if="$work/boot.img" of="$boot" bs=4194304 conv=notrunc 2> /dev/null
fresh
if [ "$(head -c "$bytes" "$boot" | sum)" = "$want" ]; then
	rm -rf "$work"
	show "Done: written and read back the same."
	show "Restart: iOS starts by itself."
	show "Volume down while switching on: fastboot."
	exit 0
fi

show "! @BOOT@ reads back differently: putting the copy back"
dd if="$copy" of="$boot" bs=4194304 conv=notrunc 2> /dev/null
fresh
rm -rf "$work"
if [ "$(sum < "$boot")" = "$before" ]; then
	show "! @BOOT@ is as it was."
else
	show "! @BOOT@ IS DAMAGED. Do not restart; the copy is $copy"
fi
exit 1
'''


# The kernel in the image holds the bounds of one phone's userdata: on another phone it could write somewhere else.
ENTRY = r'''disk=$(readlink -f "$data" | sed 's/[0-9]*$//')
[ "$(dd if="$disk" bs=1 skip=@AT@ count=128 2> /dev/null | sum)" = @ENTRY_SHA256@ ] ||
	stop "This ZIP was made for another phone."
'''


def arguments(line):
    """The kernel's arguments as it reads them: the last one of a name counts."""
    return dict(word.partition('=')[::2] for word in line.split())


def check(manifest, image, record=RECORD_AT):
    if hashlib.sha256(image).hexdigest() != manifest['sha256'] or len(image) != manifest['bytes']:
        raise ValueError('boot.img is not the one its manifest describes')
    if len(image) > record:
        raise ValueError('boot.img would overwrite the verified-boot record of the boot partition')
    payload = manifest.get('full_payload')
    if manifest.get('kind') != 'duo1-duet-prestage' or not payload or not payload['one_shot']:
        raise ValueError('Not an image that starts by itself (tools/duet_stage.py --one-shot)')
    given = arguments(payload['cmdline'])
    if 'reboot_to' in given:
        raise ValueError('reboot_to is for test runs: from boot_b every restart of iOS would end in fastboot')
    if given.get('loader_return_after') != '0':
        raise ValueError('loader_return_after must be 0: the system would end by itself after that time')
    if given.get('root_apfs') != 'ufs_darwin' or given.get('var_apfs') != '1':
        raise ValueError('The image must start the system on userdata and keep its data there (var_apfs=1)')


def make(directory, out, slot='b', record=RECORD_AT, entry=None):
    """OUT for the image in DIRECTORY: into the boot partition of SLOT, whose verified-boot record begins at RECORD.
    ENTRY, (offset on its disk, SHA-256) of userdata's 128 bytes in the partition table, ties it to one phone."""
    if slot not in ('a', 'b'):
        raise ValueError(f'There is no slot {slot}')
    manifest = json.loads((directory / 'manifest.json').read_text())
    image = (directory / manifest['image']).read_bytes()
    check(manifest, image, record)
    ours = ENTRY.replace('@AT@', str(entry[0])).replace('@ENTRY_SHA256@', entry[1]) if entry else ''
    script = (SCRIPT.replace('@ENTRY@', ours).replace('@BOOT@', f'boot_{slot}').replace('@SLOT@', slot).replace('@SHA256@', manifest['sha256']).replace('@BYTES@', str(len(image)))
              .replace('@PARTITION@', str(PARTITION_BYTES)))
    where = 'META-INF/com/google/android/'
    with zipfile.ZipFile(out, 'w', zipfile.ZIP_DEFLATED) as archive:
        for name, data in ((where + 'update-binary', script), (where + 'updater-script', '# update-binary does it all\n'),
                           ('boot.img', image)):
            info = zipfile.ZipInfo(name, date_time=(2026, 1, 1, 0, 0, 0))
            info.compress_type = zipfile.ZIP_DEFLATED
            info.external_attr = (0o755 if name.endswith('binary') else 0o644) << 16
            archive.writestr(info, data)
    return manifest['sha256']


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--image', type=Path, required=True, help='directory of tools/duet_stage.py --one-shot')
    parser.add_argument('--out', type=Path, required=True)
    args = parser.parse_args()
    digest = make(args.image, args.out)
    print(f'{args.out}: boot.img {digest}')
    print(f'ZIP SHA256: {hashlib.sha256(args.out.read_bytes()).hexdigest()}')


if __name__ == '__main__':
    try:
        main()
    except (ValueError, OSError) as error:
        raise SystemExit(str(error))
