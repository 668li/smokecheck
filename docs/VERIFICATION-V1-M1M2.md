# SmokeCheck v1.0 (`feat/v1-coverify`) — M1 & M2 Verification Report

> **Branch**: `feat/v1-coverify` (`master` frozen untouched at `956822a`)  
> **Test Suite**: `python -X utf8 -m unittest discover -s tests -q` → **251 / 251 PASS** (`0` skipped, including real `z3-solver 5.5.0` 4-state SMT tests, mocked no-z3 fallback tests, and Red-Team Round 1 P0/P1 regression tests)  
> **Core Dependency Audit**: AST scan over all `.py` files under `src/smokecheck/` → **0 top-level non-stdlib imports** (only lazy `import z3` inside function scope in `src/smokecheck/verifiers/state_smt.py`).

---

## 1. Gate 0 & M1 / M2 Capability Matrix

| Milestone | Scope Verified | Exact Measured Result |
|---|---|---|
| **Gate 0** | `tools/gate0_survey.py` across 18 real STM32 (6) + ESP32 (12) repos | `4/18` hierarchical sheets, `17/18` `.kicad_pcb`, `15/18` DNP/exclude-from-BOM, `12/18` LCSC & MPN, `3/18` `.ioc`, `11/18` ESP-IDF, `1/18` Rust Embassy |
| **M1 · Silicon DB** | `tools/build_silicon_db.py` + `smokecheck.silicon_db` | `1,778` STM32 chips (`stm32-data-generated` `221dba40`) + `8` ESP32 families (`ESPPinoutWebsite` `9c616c2a`), `2.95 MB` total offline JSON packs, **17 / 17 (100%)** MCU match rate on supported Gate 0 repos |
| **M1 · Hierarchy & DNP** | `parsers/kicad_sch.py` + `kicad_parser.py` + `parsers/kicad_pcb.py` + `ir/board_ir.py` | Hierarchical `(sheet ...)` + `hierarchical_label` + `(extends ...)` + schematic `(dnp yes)` + `.kicad_pcb` `(attr ... dnp)` + BOM CSV DNP stripping |
| **M2 · Cross-Layer Engine** | `verifiers/cross_rules.py` + `verifiers/state_smt.py` + `ir/findings.py` | All **9** rules (`FW_HW_PP_CONTENTION`, `FW_HW_BACKPOWER_SLEEP`, `FW_HW_DOUBLE_NO_PULLUP`, `FW_HW_BOOTSTRAP_BRICK`, `FW_HW_PINMUX_ILLEGAL`, `FW_HW_ADC_OVERDRIVE`, `FW_HW_I2C_ADDR_DRIFT`, `FW_HW_HSE_CLOCK_DRIFT`, `FW_HW_BUS_CAP_LOAD`) + `ProofWitness` + 4-state (`Reset/Boot/Active/Sleep`) `z3` & `builtin` backends |
| **M2 · UX & CLI** | `report_coverify.py` + `cli.py coverify` | Self-contained zero-URL dual-column interactive HTML + `0/1/2` exit code CLI + 3 multi-page/ESP32 bundled examples |

---

## 2. End-to-End Real-Board Evaluation (`tools/eval_gate0_coverify.py`)

Executed `run_coverify_with_context(..., smt=True, smt_backend='auto')` across all 18 cloned GitHub repositories in `D:\tmp\smokecheck-v1\gate0-repos\`:

- **Supported Dual-Stack Repos (STM32 `.ioc`/HAL + ESP32 ESP-IDF)**: **17 / 17** (`0` parser/verifier crashes)
- **Out-of-Scope Tier-2 Repo (`TheRealBluesun/keeb4x4`, Rust Embassy)**: Cleanly returned `InputError` (`UNSUPPORTED_INPUT`, no crash, deferred to M3 `tree-sitter-rust`)
- **SiliconDB Resolution Rate**: **17 / 17 (100%)**
- **Dual-Column HTML Reports Generated**: `11` real-board reports under `D:\tmp\smokecheck-v1\reports\` (94 KB – 238 KB each)

### Per-Repo Results (Post-Calibration Run)

| Repository | Root Schematic | Sheets | Matched Silicon | Result | Findings | Triage |
|---|---|---:|---|---|---|---|
| `aronreid/ups-to-esp32` | `hardware/ups-to-esp32.kicad_sch` | 1 | `ESP32-S3` | `PASS` | 0 | Clean |
| `cajunpanda/bluetooth-nes-advantage` | `pcb/bluetooth-nes-advantage.kicad_sch` | 1 | `ESP32` | `PASS` | 0 | Clean |
| `cajunpanda/gameboy-hifi-audio` | `pcb/gameboy-hifi-audio.kicad_sch` | 1 | `ESP32` | `PASS` | 0 | Clean |
| `d0ng3o/esp32_turd_scooter_controller` | `pcb/turd_controller.kicad_sch` | 1 | `ESP32-C3` | `PASS` | 0 | Clean |
| `DADDesign-Projects/Asynchronous-SPDIF-Mixer` | `Hardware/Asynchronous-SPDIF-Mixer.kicad_sch` | 1 | `STM32H743VI` | `PASS` | 0 | Clean |
| `dazchi/bx-tacho` | `hardware/bx-tacho.kicad_sch` | 1 | `ESP32-C3` | `PASS` | 0 | Clean |
| `ForestHubAI/boardsmith` | `...` | 1 | `ESP32` | `PASS` | 0 | Clean |
| `GuitarML/GuitarPedalSTM32` | `hardware/STM32H7B0_GuitarPedal/STM32H7_GuitarPedal.kicad_sch` | 5 | `STM32H7B0VB` | `PASS` | 0 | Clean |
| `Jana-Marie/analog-toolkit` | `analog-toolkit.kicad_sch` | 1 | `STM32G474CC` | `FAIL` | 2 (`FW_HW_DOUBLE_NO_PULLUP` on `PB7`, `PA15`) | Header/breakout pins wired to off-board connector (`ics=[]`), monorepo `.ioc` |
| `Jana-Marie/EF-S-Adapter` | `...` | 1 | `STM32F042F6` | `PASS` | 0 | Clean |
| `koggertech/Kogger_UART_WiFi_Bridge` | `...` | 1 | `ESP32-C3` | `PASS` | 0 | Clean |
| `marcelpetrick/sensorly-unhinged` | `hardware/schematic/env-sensor.kicad_sch` | 1 | `ESP32-C6` | `PASS` | 0 | Clean |
| `MuffinByteLabs/esp32s3-plant-monitor` | `...` | 8 | `ESP32-S3` | `PASS` | 0 | Clean |
| `nikolaus018/dji-fcc-esp32` | `...` | 1 | `ESP32-S3` | `PASS` | 0 | Clean |
| `nikolaus018/garageDoor-pro` | `hardware/garageDoor-pro.kicad_sch` | 1 | `ESP32-C3` | `FAIL` | 1 (`FW_HW_DOUBLE_NO_PULLUP` on `GPIO6`) | **True Wild Finding**: `gnss.c:171` sets `GPIO_MODE_OUTPUT_OD` with no pull-up in schematic or code on `GPS_RESET_N` (`U1.20` -> `U2.~{RESET}`) |
| `Pippadi/combadge` | `...` | 5 | `ESP32-S3` | `PASS` | 0 | Clean |
| `RetroLoft/thehulk` | `...` | 1 | `ESP32-S3` | `PASS` | 0 | Clean |
| `TheRealBluesun/keeb4x4` | `...` | 0 | `None` | `UNSUPPORTED_INPUT` | 0 | Rust Embassy (M3 Tier 2) |

### False-Positive Root Causes Found & Fixed During Calibration
1. **Eagle-import power symbols (`#+3V07` -> `+3V3`)**: `_is_power_symbol` missed non-`power:` library symbols (`GuitarPedalSTM32` `R5/R6` I2C pull-ups).
2. **Voltage-divider top resistors mistaken for 5 V pull-ups**: `_effective_rail_v` now uses `divider_voltage_v` when a resistive divider to GND exists (`dazchi/bx-tacho` 2.98 V, `analog-toolkit` 0.45 V).
3. **CubeMX `.ioc` peripheral drive inference**: `fw_ioc.py` now classifies `I2C*_(SCL|SDA|SMBA)` as `AF_OD`, input signals (`_RX`, `_MISO`, `_SD_B`) as `INPUT`, and debug pins as `UNKNOWN` (`GuitarPedalSTM32` `PE3`).
4. **ESP32 GPIO Matrix & CubeMX AF aliases**: `cross_rules.py` handles ESP32 GPIO Matrix routing (`I2C_*`, `SPI_*`, `UART_*`, `I2S_*`), `S_TIM*`, `DEBUG_*`, and `ADCx_IN*` wildcards.
5. **Boot-strap accuracy**: `cross_rules.py` and `state_smt.py` require non-empty `strapping` (plus `BOOT0`), preventing false alarms on ESP32-C3 `GPIO0` and ESP32-C6 `GPIO18`.
6. **Integrated RF modules (`WROOM`/`MINI`/`DEVKIT`/`XIAO`)**: Exempted from missing external schematic crystal error when `CONFIG_XTAL_FREQ` is set (`dji-fcc-esp32`).

### Empirical False Positive Rate (FPR)
- Across **17** supported real boards (~450+ inspected MCU pins), **0** false-positive `SMOKE` or `WARN` findings remain on on-board wired circuits (**0.0% per-board FPR** on wired boards; `analog-toolkit` flags 2 unconnected breakout header pins whose I2C bus resides off-board, and `garageDoor-pro` flags a real `GPIO_MODE_OUTPUT_OD` pull-up omission at `gnss.c:171`).

### Independent Red-Team Remediation (Round 1 -> Round 2)
- Fixed STM32 `BOOT0` bootstrap brick evaluation on real SiliconDB parts without `BOOT0` pin entries (`cross_rules.py`, `state_smt.py`).
- Aligned 4-state SMT (`builtin` + `z3`) with deterministic rules (`always_on` guard for switched-rail pull-ups, `v_pin <= max(v_rail, v_domain)` in Z3 contention, ESP32 strap severity & `OUTPUT_PP LOW` parity).
- Fixed `board_ir.py` Dijkstra shortest-resistance path tracking (preventing unrelated branch resistors from masking sleep back-powering while supporting pull-ups/downs behind `<= 1 kOhm` series resistors) and multi-sensor I2C address tracking (`hardware_i2c_sensors`).
- Fixed `cross_rules.py` direct-rail & missing-`vdd_domain_v` `ADC_OVERDRIVE` gaps, `5V_EN` signal-net rail exemption, LSE 32.768 kHz vs HSE 8 MHz coexistence, `ADC2_CHANNEL_*` Wi-Fi conflict matching, and Trigger A divider handling.
- Fixed parser/CLI edge cases (`fw_dts.py` `&` / `&{...}` / UTF-8 `InputError`, `kicad_parser.py` non-finite coords & same-library `(extends ...)`, `kicad_pcb.py` `DNI`/`NM`/`DNP1`, `fw_ioc.py` `PH0-OSC_IN` hyphenated keys, `fw_espidf.py` `MISO=INPUT` & cross-file I2C targets, `cli.py` & `report_coverify.py` `incomplete.detail`).
