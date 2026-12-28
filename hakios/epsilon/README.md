# Microsoft Surface Duo (`epsilon`)

| | |
| --- | --- |
| Device | Microsoft Surface Duo (first generation), fastboot product `surfaceduo` |
| SoC | Qualcomm Snapdragon 855 (`sm8150`, v2); `soc.dtsi` |
| State | Package only: passes `tools/boards.py check`. Not yet started on the phone. |

Darwin: iOS 27.2 `24B119` with `iPhone12,1` (n104ap) files, a **temporary bring-up identity**. The project's
identity is `iPhone19,4` / `V68AP`.

The loader is started with `fastboot boot` and runs from RAM. The milestone after it puts the system image on
one storage partition, written once after the owner names the partition; nothing in this package writes to
storage, and `boot { bootargs }` drives nothing on the phone.

## State

"Compiles", "passes the host tests" and "seen working on the phone" are different statements. The record with
dates is `docs/hakios-epsilon.md` of the iOSDUO repository.

| What | Feature / boot argument | State |
| --- | --- | --- |
| Loader on the phone | `loader { }` | not yet |
| Boot to the home screen | — | not yet |
| Touch (SPI-HID, both panels mirrored) | `touch-spi-hid` / `touchscreen=1` (default `touchscreen=0`) | HakiOS patch 0004; seen on the phone 2026-12-19: taps and swipes, both panels onto the one mirrored picture |
| Buttons | `buttons-pmic` / `buttons=1` | seen on the phone 2026-12-21: power, volume up and volume down |
| Lid | `buttons { lid, lid-closed }` / `buttons=1` (`lid=0`: off) | seen on the phone 2026-12-22: shut turns the display off, opened turns it on |
| Fold | `fbdual=1 fold_keys=1` (`--duo both`) | seen on the phone 2026-12-22: both volume keys move iOS between the inner display on both panels and the cover display on the right one |
| Folded back (360 degrees) | `slpi-sm8150`, `adsp { }` / `adsp=1 sensors=2` (`--sensors`) | seen on the phone 2026-12-22: the sensor DSP's posture moves iOS to the cover display and back |
| Brightness | `backlight { type = "soft" }` | soft until DCS is verified |
| Temperature | `thermal { }` | values from the tree; not tried |
| GPU (Adreno 640) | `gpu-a660`, `gpu { }` / `adreno=22 adreno_return=1` | uncommitted HakiOS A640 branches in `adreno.c`; seen on the phone 2026-12-19: all 22 steps, a GPU-filled picture on the panel. Not yet kept for iOS (`gpu=1 metal=1`), no Metal |
| Wi-Fi (WCN3998) | `modem-sm8150`, `wifi-wcn3990` / `--modem 10 --wifi` | seen on the phone 2026-12-21: joined from Settings, Safari loads pages |
| Bluetooth (WCN3998) | `bluetooth-wcn3990` / `bt=2` (`--bluetooth`) | seen on the phone 2026-12-27: firmware taken, `bluetoothd` connected, devices found from Settings; a connection to one not yet confirmed |
| Speaker | `speaker-wcd9340`, `slimbus { }` / `dsp_audio=1 sound=4` (`--audio`) | heard on the phone 2026-12-27, from RAM: what iOS plays; together with the sensor DSP not run on the phone yet |
| Second panel, microphones, camera, haptics | | later milestones |

## Where the values come from

`notes/sources.md`: the input tree (SM8150 v2 base with the Surface Duo DV overlay of the phone's saved
`dtbo_b`), the primary panel, the pin controller's tiles and the display clock offsets, each with its source.
`tools/boards.py compare epsilon --dts <tree>` reads every CPU, the small cores (0 to 3) and PSCI as in the
tree. It reads `pins { tlmm }` as differing on purpose: the vendor tree gives the pin controller as one block,
and `boards.py new` took an audio codec's pin controller node for it.

## What a boot needs besides this package

HakiOS at the pin in `sources.json` with the patches in `vendor/patches/hakios/` (the tiled pin controller is
patch 0001), the loader, and Darwin images built from the IPSW named in `sources.json`. No firmware of the
phone is needed for the first boots. The GPU (`gpu-a660`) needs the Duo's own `a640_gmu.bin`, `a630_sqe.fw` and
`a640_zap.*`, pinned in `sources.json` (`tools/prepare_gpu_firmware.py`); `tools/hakios_ram.py` puts them in
`fw/` of a copy of the small image under `build/`. Neither firmware nor device tree is ever committed.

## Notes

- Only the primary panel (DSI0, "lg v2 amoled cmd C3 dv") is described. The second (R2, DSI1) is a later
  milestone.
- `features` lists `touch-spi-hid` and `gpu-a660` (the GPU runs only with `adreno=N` or `gpu=1`; `tools/hakios_ram.py`
  passes `gpu=0` unless `--gpu`), and `boot { bootargs }` keeps `touchscreen=0`; `tools/hakios_ram.py`
  passes `touchscreen=1` unless `--no-touch`. The driver drives GPIO 0, 1 and 98 to 101 and serial engine 7,
  and reads GPIO 3 as a level. It switches no supply (the controller's, PM8150 L9, is also the storage's).
