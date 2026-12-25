# HakiOS patches for the Surface Duo 1

Base: `oosexgang/hakios-xnu-kernel`, branch `common`, commit
`f6255b626910bede2f147b91f763af359119fd9f` (`sources.json` `hakios`).

`python3 tools/hakios.py prepare` clones the base into `build/hakios`, makes branch `duo1` at the pin and
applies the numbered patches here in order with `git am`. Work is committed on `duo1` in `build/hakios`
(one topic a commit, the subject starting with what it touches, HakiOS's `make check` passing), then
`python3 tools/hakios.py export` writes `pin..duo1` back here as `NNNN-*.patch`, replacing the old files.
`prepare --reset` rebuilds `duo1` from these files and drops commits that were not exported.

Licences: HakiOS is MIT and APSL-2.0. No GPL code goes into these patches (our UniXNU A640 driver,
Linux msm, Linux pinctrl source); register values and pin assignments are facts and may be used. Code
ported from epsilonOS keeps its BSD-2-Clause-Patent notice.
