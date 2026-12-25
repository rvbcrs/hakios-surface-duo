# epsilon: where the hand values come from

Values that `tools/boards.py new --dts` could not take from the tree, or took wrong, and where each one comes from.
The Linux references are mainline files from git.kernel.org (`torvalds/linux.git`), used for the values only; no
code is copied from them.

## Input tree

`build/hakios-dt/epsilon-merged.dts` (local only, never committed): the SM8150 v2 base tree from this device's
saved boot image with the "Surface Duo DV" overlay of its saved `dtbo_b` applied
(`build/epsilon-reference/gpu-board/26-Surface_Duo_DV_A.dtb`, `dtc -I dtb -O dts`). The DV_A, DV_B, DV_C and
EV2.1 overlays give byte-identical trees (SHA-256 `13391e878cbf...`); the EV1, EV1.5 and EV2 ones give another.
ABL applies one overlay, chosen by board ID, not all of them.

Primary panel: `qcom,mdss_dsi_panel_lg_v2_amoled_cmd_c3_dv` ("dsi panel lg v2 amoled cmd C3 dv"), the panel of
`qcom,dsi-display@8` (DSI0, `qcom,display-type = "primary"`). The second panel (R2, DSI1) is a later milestone.

## Pins (`soc.dtsi` `pins { }`)

The vendor tree gives the pin controller as one block (`reg = <0x3000000 0xdc2000>`, `reg-names = "pinctrl",
"spi_cfg"`), so `new` would take GPIO 0 to be at `0x03000000`. (In this tree `new` matched the audio codec's
`qcom,msm-cdc-pinctrl` node first and wrote a meaningless 64-bit value; `pins { }` here is written by hand.) SM8150's pins are in four tiles:

| Tile | Base | Source |
| --- | --- | --- |
| west | `0x03100000` | Linux `arch/arm64/boot/dts/qcom/sm8150.dtsi`, `tlmm` `reg` / `reg-names` |
| east | `0x03500000` | same |
| north | `0x03900000` | same |
| south | `0x03d00000` | same |

`pin-tiles` (GPIO 0 to 174) is the tile of each `PINGROUP(n, TILE, ...)` in Linux
`drivers/pinctrl/qcom/pinctrl-sm8150.c` (SHA-256 `d8dc7713ea2c...`), with the indices west 0, east 1, north 2,
south 3. `tlmm` is GPIO 0's registers: `0x03d00000` (south). Duo evidence: GPIO 98 configured at `0x03d62000`
(`docs/epsilon-reference.md`).

## Touch (`board.dts` `touch { }`, feature `touch-spi-hid`)

The digitizer is Microsoft's HID-over-SPI controller "D5" (protocol v0.9), one for both panels. The driver
(`drivers/board/spihid.c`, HakiOS patch 0004) has not been seen to work on the phone. The values:

| Key | Value | Source |
| --- | --- | --- |
| `serial-engine` | `0x0089c000` | the phone's tree, `qupv3_se7_spi: spi@89c000` (its `d5_hid@0` child, `compatible = "hid-over-spi"`); Microsoft's `surface-duo-touch.dtsi` |
| `clocks` | `0x17004 0x17008 0x17994` | the Duo kernel's `drivers/clk/qcom/gcc-sm8150.c`: `.halt_reg` of `gcc_qupv3_wrap_0_m_ahb_clk`, `gcc_qupv3_wrap_0_s_ahb_clk`, `gcc_qupv3_wrap0_s7_clk` (its rate generator `gcc_qupv3_wrap0_s7_clk_src` at `0x17998`, the next register) |
| `vote-register`, `votes` | `0x5200c`; `6 7 17` | same file: their `.enable_reg` and `.enable_mask` (`BIT(6)`, `BIT(7)`, `BIT(17)`). That file has no `gcc_qupv3_wrap0_core_clk` or `..._core_2x_clk`, and `sm8150-qupv3.dtsi` gives the engine only `se-clk`, `m-ahb`, `s-ahb`: three votes, not five |
| `bus-pins` | `98 99 100 101` | Linux `sm8150.dtsi` `qup_spi7_default` (function `qup7`, 6 mA, no pull); epsilonOS `EpsilonTouchProbe.cpp` muxed these four to function 1 on the phone (GPIO 98 read back `0x84`, `docs/epsilon-reference.md`). Which of the four is which line is the QUP's usual order and is not checked: the driver configures all four alike |
| `interrupt` | `3` | `surface-duo-touch.dtsi` `interrupts = <3 4>`. Level high, pulled down (`ts_d5_int_bias`). The driver makes it an input and reads it as a level; an input is read only while it is high. epsilonOS's `EpsilonTouchProbe.cpp` did not map it (a read faulted there, at the pin controller's wrong base); in the south tile it reads without fault (2026-12-19) |
| `reset` | `0` | `surface-duo-touch.dtsi` `ts_d5_reset_assert` / `ts_d5_reset_deassert` (GPIO 0); driven as an output, low = reset, as the working run did (configuration read back `0x280`) |
| `analog-enable` | `1` | `surface-duo-touch.dtsi` `ts_d5_sleep` (GPIO 1 as a GPIO, 2 mA, pull-down) and `ts_d5_active` (8 mA, pull-up); `spi-hid-power.h` selects sleep, waits 5 ms, selects active, waits 2 ms ("let VDD_CORE stabilize"), then lets the reset go. HakiOS's key is named for a supply's enable pin; here it is this wake pin |
| `coordinates-min`, `coordinates` | `6311 73`, `26409 32695` | the part of a panel's range that iOS's picture covers. The range itself is from the controller's HID report descriptor, read on the phone: reports `0x40` (left panel) and `0x42` (right) carry X and Y with logical maximum `0x7fff`. The picture is the display pre-stage's window (`firmware/Duo1RamPkg/DuetHandoff.h` `duet_window`: 828x1792 at 260,4 of the 1350x1800 panel): 260 and 1088 of 1350, 4 and 1796 of 1800, times 32768. Assumes that 0 to 32767 spans the whole panel; not yet checked on the phone. A finger beside the picture is taken to its nearest edge. |
| no `io-supply` | | `surface-duo-touch.dtsi` `vdd-supply = <&pm8150_l9>`. The phone's storage is on the same regulator and the firmware leaves it on; the driver must not switch it, so it is not named and RPMh is not used |

All these pins are in the south tile (`pins { pin-tiles }` above). The bring-up order, the 8 MHz SPI rate (preset
32 MHz divided by 4), the handshake (reset response, device descriptor: vendor `0x045e`, product `0x0c01`, inputs
at the default register `0x1000`) and the report layout are those of the run recorded in
`docs/epsilon-reference.md`, where epsilonOS's kernel extension with our pin corrections
(`tools/prepare_epsilon.py` `curated_touch`) delivered touches from both panels. That run was another kernel
(iOS 26.5.2 control). This driver was seen on the phone on 2026-12-19 (`docs/hakios-epsilon.md`): the same
handshake, with inputs read only while GPIO 3 is high.

Microsoft's Linux driver (GPL-2.0) was read for protocol facts and the pin states only; no code of it is used.

## Display clocks (`soc.dtsi` `clocks { }`)

| Key | Value | Source |
| --- | --- | --- |
| `gcc-disp-ahb-cbcr` | `0xb00c` | Linux `drivers/clk/qcom/gcc-sm8150.c`, `gcc_disp_ahb_clk` `.halt_reg` (SHA-256 `6d1b2507258d...`) |
| `dispcc-mdss-gdscr` | `0x3000` | Linux `drivers/clk/qcom/dispcc-sm8250.c` (also `qcom,sm8150-dispcc`), `mdss_gdsc` `.gdscr` (SHA-256 `f71356fd12d8...`) |
| `dispcc-mdss-ahb-cbcr` | `0x2080` | same file, `disp_cc_mdss_ahb_clk` `.halt_reg` |
| `dispcc-mdss-pclk0-cbcr` | `0x2004` | same file, `disp_cc_mdss_pclk0_clk` |
| `dispcc-mdss-mdp-cbcr` | `0x200c` | same file, `disp_cc_mdss_mdp_clk` |

The SM8150 differences that `dispcc-sm8250.c` applies are PLL settings only; the register offsets above are
shared.
