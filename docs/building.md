# Building the kit's programs from source

Nobody who only wants to install needs this: the kit has these programs ready. Everything here runs on a Mac with an Apple
chip, and nothing here talks to a phone. The steps are the ones the release was made with. They were not tried on a second
computer.

## Where the sources are

| Program in the kit | Source |
| --- | --- |
| kernel, `kit/prebuilt/obj/`, `ArcturusEngine`, `pacstrip`, `unzbm` | HakiOS at the commit in `sources.json` (`hakios`), with `vendor/patches/hakios/` and the device package `hakios/epsilon/` |
| `kit/openduet.img` | HackiOS UEFI's release kit (`sources.json` `hackios_uefi`), with `vendor/patches/xnu-uefi/` |
| `kit/prestage.bin` | `firmware/Duo1RamPkg/` and `src/`, on WOA-Project's `mu_andromeda_platforms` at the commit in `sources.json` (`duo_firmware_reference`) |

## Steps

```sh
python3 tools/hakios.py prepare                  # build/hakios: the pinned commit, our patches, the device package
source tools/hakios-macos-env.sh                 # GNU tools, LLVM and Python 3.12 of Homebrew first in PATH
build/hakios/scripts/setup-macos.sh --check      # says what else is missing
```

**The kernel.** HakiOS's `kernel/env.sh` explains where XNU's source and the build tools go.

```sh
cd build/hakios
export LX_DRIVER=ath10k                          # the Duo's Wi-Fi, a WCN3990
/opt/homebrew/bin/bash kernel/lx/build.sh        # first: kernel/build.sh links the driver and does not make it
/opt/homebrew/bin/bash kernel/build.sh -j6
```

A kernel writes to the phone's storage only inside the bounds in its storage record. `./duo install` fills those in, so the
kit's kernel has the empty record (`tools/kit_storage.py`, `BLANK`). A kernel built for one phone has that phone's numbers,
from a `storage { }` section in the board file (`python3 tools/hakios.py storage`).

**HakiOS's programs for iOS.** `darwin/tools/unpack.sh`, `darwin/userland/inj26.sh` and `darwin/userland/root26-darwin.sh`
of HakiOS, in that order; its `Documentation/darwin26-boot.md` describes them. They need theos and its `iPhoneOS16.5.sdk`. The two
in `userland/` want the Mac's own `sed`, `unpack.sh` wants GNU's.

**The Metal driver.** `graphics/arcturus/tools/mk-mesa.sh`, then `darwin/userland/arcturus.sh`.

**The UEFI images.**

```sh
python3 tools/openduet.py                        # the loader
bash tools/build_uefi.sh --duet                  # the UEFI before it, in a Docker container
```

**The kit.** `python3 tools/kit_release.py` puts it all together in `build/release/duo-kit.zip`. It cuts out what is not
ours to give, lists it in `kit/images.json`, and looks through every file before it packs anything.

**A release.** `RELEASE` in `kit/start.sh` is the tag of the release that the line in the README fetches. For a new tag, first
make the release with `duo-kit.zip` and `SHA256SUMS` in it, and only then put the `start.sh` that names it on the main branch.
New files under the same tag need nothing: `start.sh` sees that the checksum is another one.

## Tests

```sh
python3 -m pytest -q tests
```

Tests that need iOS, the firmware or a built image are skipped without them. No test talks to a phone: `tests/fake_phone.py`
stands in for `adb` and `fastboot`.
