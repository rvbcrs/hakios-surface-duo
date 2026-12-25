# HackiOS UEFI patches for the Surface Duo 1

Base: the release kit of `oosexgang/xnu-uefi` v0.8.1 (`sources.json` `hackios_uefi`), folder `Darwin-OpenCore/`.
`python3 tools/openduet.py` unpacks it into `build/xnu-uefi`, applies the patches here in order and builds OpenDuet.

Licences: OpenDuet is MIT, the letters in `Banner.h` and `Font.h` are Lato (OFL-1.1). `Mark.h` is made from the kit's own
`Darwin.png`.

With the unpacked IPSW in `inputs/`, `tools/openduet.py` replaces `Mark.h` in `build/` by the Apple logo from it. That file and
the images made with it stay out of Git.
