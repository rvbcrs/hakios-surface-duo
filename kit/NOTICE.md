# What is in this kit, whose it is, and what is not in it

The licence texts are in `LICENSES/`. The source of every program here is public: in the repository this kit was released
from (`vendor/patches/` and `hakios/epsilon/` hold our changes, `sources.json` there the exact commits they apply to) and
in the projects named below.

## In the kit

| Part | From | Licence |
| --- | --- | --- |
| `duo`, `tools/`, this text | the repository of this kit | MIT |
| `build/hakios/` | [HakiOS](https://github.com/oosexgang/hakios-xnu-kernel), with our patches | MIT and APSL-2.0; its own `NOTICE.md` says which part is which |
| `mach.development.bcm2837`, the kernel | Apple's open source XNU, with HakiOS's and our changes | APSL-2.0 |
| in that kernel, the Wi-Fi driver | Linux's `ath10k` (Atheros Communications, Qualcomm Atheros, Qualcomm Innovation Center, The Linux Foundation, Erik Stromdahl, Neratec Solutions, Bruno Randolf) | ISC, one file BSD-3-Clause-Clear |
| in that kernel, what the driver stands on | FreeBSD's LinuxKPI headers | BSD-2-Clause |
| in that kernel, decompression | libdeflate (Eric Biggers, Google) and libzbitmap (Corellium, Ernesto A. Fernández) | MIT |
| in that kernel, `libfirehose_kernel` | Apple's libdispatch | Apache-2.0 |
| `ArcturusEngine`, the Metal driver | HakiOS's `graphics/arcturus`, which has parts of [Mesa](https://mesa3d.org) in it (Rob Clark and the Mesa contributors) | MIT |
| `kit/prebuilt/obj/` | HakiOS's user space, with our patches | APSL-2.0 and MIT, as in `build/hakios/NOTICE.md` |
| `kit/prebuilt/pacstrip`, `unzbm` | HakiOS; `unzbm` has libzbitmap in it | APSL-2.0, MIT |
| `kit/openduet.img`, the loader | HackiOS UEFI (Darwin-OpenCore), with our patches; the letters on its screen are Lato's (Łukasz Dziedzic) | APSL-2.0, MIT, OFL-1.1 |
| `kit/prestage.bin`, the UEFI before it | [mu_andromeda_platforms](https://github.com/WOA-Project/mu_andromeda_platforms) (its authors are named in `LICENSES/BSD-2-Clause`), Microsoft's Project Mu and TianoCore's EDK II, with our changes | BSD-2-Clause, BSD-2-Clause-Patent |
| `mk-splashfont.py` | HackiOS UEFI | MIT |
| `mkbootimg.py` | The Android Open Source Project | Apache-2.0 |

## Not in the kit

`kit/openduet.img` and `kit/prestage.bin` have zeros where something is not ours to give. `kit/images.json` lists each of
those places with its length and SHA-256. Your computer fetches these itself, from where their owners or the projects that
publish them have them:

- iOS 27.2 and the Apple logo: from Apple. Apple's licence for iOS allows it on Apple's devices only.
- The graphics, sensor and Wi-Fi files and the device trees: from Microsoft's own update for the Surface Duo.
- Qualcomm's and Microsoft's UEFI drivers: from the WOA project's public repositories.
- The modem's firmware and everything about your own phone: from your phone.

Apple, iPhone and iOS are trademarks of Apple Inc. Surface Duo is a trademark of Microsoft. Neither has anything to do with
this kit.
