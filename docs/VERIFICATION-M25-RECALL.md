# SmokeCheck v1.0 M2.5 — Real-World Recall Sprint & Fault-Injection Benchmark

> **Branch**: `feat/v1-coverify` (`master` frozen untouched at `956822a`)  
> **Test Suite**: `python -X utf8 -m unittest discover -s tests -q` → **258 / 258 PASS** (`0` skipped)  
> **Core Dependency Audit**: AST scan over all `.py` files under `src/smokecheck/` → **0 top-level non-stdlib imports** (only lazy `import z3` at `src/smokecheck/verifiers/state_smt.py:367`)

---

## 1. Before-vs-After Telemetry Across 18 Gate 0 GitHub Repositories

Evaluated via `tools/eval_gate0_coverify.py` across `D:\tmp\smokecheck-v1\gate0-repos\` (`smt=True, smt_backend='auto'`).

| Metric | Before M2.5 (Post-R2) | After M2.5 | Delta / Outcome |
|---|---:|---:|---|
| Vacuous `PASS` (`0` matched configured pins) | `4 / 17` (23.5%) | **`0 / 15` (0.0%)** | Eliminated; 3 zero-API repos honestly flagged `INCONCLUSIVE` |
| Out-of-scope repos stopped (`UNSUPPORTED_INPUT`) | `1` (Rust Embassy) | **`3`** (+Arduino RP2040, bare STM32 C) | `_looks_like_espidf_sources` stops bogus non-ESP32 C pin extraction |
| Honest repo verdict breakdown (`18` total) | 12 PASS / 2 FAIL / 1 UNSUP / (3 vacuous) | **`9 PASS / 3 FAIL / 3 INCONCLUSIVE / 3 UNSUP`** | `cajunpanda/bluetooth-nes-advantage`, `esp32s3-plant-monitor`, `Pippadi/combadge` honestly reported `INCONCLUSIVE` |
| Configured FW <-> HW pin alignment (`matched_cfg / fw_pins`) | `189` (inflated by `UNKNOWN` `#define`s) | **`134 / 134` (100% of API-configured pins)** | Unconfigured `#define`/`enum` tokens kept in `defines` only; zero phantom `UNKNOWN` intents |
| MCU pin contexts with resolved `vdd_domain_v` | `641` | **`838`** | **+30.7%** (`DADDesign` `0->170`, `thehulk` `0->63`); `3V3`/`5V`/`VIN` excluded from GPIO contexts |
| Extracted external pull-ups / pull-downs | `88` / `41` | **`105` / `68`** | Multi-unit & suffixed rails enabled pull detection |
| Extracted 7-bit I2C targets (`i2c_targets_7bit`) | `0` | **`4`** | Enabled by ESP-IDF `enum` / symbolic constant & struct assignment parsing |
| Repos with active HSE clock verification | `1` (RF module exempt) | **`3`** (+`GuitarPedalSTM32` 16 MHz, `DADDesign` 25 MHz) | CubeMX `.Mode=HSE-External-Oscillator` & `PLLSourceVirtual=RCC_PLLSOURCE_HSE` |
| Parser / verifier crashes | `0 / 18` | **`0 / 18`** | `100%` crash-free |
| Real-world wild defects surfaced | `1` (`garageDoor-pro`) | **`2`** (+`esp32_turd_scooter_controller`) | Real ESP32-C3 `GPIO9 (BUZZER)` Download-mode strap pull-down via `R9/R10` |

### Key Architectural Fixes Implemented in M2.5
1. **Honest `INCONCLUSIVE` verdict** (`ir/findings.py`, `verifiers/cross_rules.py`, `verifiers/__init__.py`, `report_coverify.py`): zero matched configured pins without clock verification emits `INCONCLUSIVE` (non-passing under `--strict`, never vacuous `PASS`), with matching HTML empty-box messaging.
2. **Multi-unit KiCad component merging** (`ir/board_ir.py` `_merge_multi_unit_components`) & hierarchical root selection (`tools/eval_gate0_coverify.py` `(sheet\s` detection): merges split IC/MCU power/GPIO units (e.g. `DADDesign` `STM32H743VIT6` 16+84=170 contexts) while leaving discrete 2-pin passives/resistor networks (`RN*`) unmerged, and excludes `3V3`/`5V`/`VIN` from MCU GPIO contexts.
3. **Suffixed supply rails + word-bounded signal filter** (`kicad_parser.py`): recognizes `+3V3_ESP`, `+3V3_LOGIC`, `+5V_SYS`, `+5V_CART`, `3V3_SENSOR`, `3V3IO`, `+3.0VA` while rejecting `5V_EN`, `3V3_EN`, `SDA_3V3`, `5V_SENSE`, `5V_PG`, `5V_DIN`, `3V3_AOUT`, `5V_SDIN`.
4. **CubeMX & ESP-IDF v5 precision + XIAO aliases**:
   - `fw_ioc.py`: detects `HSE-External-Oscillator` / `RCC_PLLSOURCE_HSE`, `SPDIFRX*_IN*`, and `SAI*_A_AsyncSlave` (`DMA_PERIPH_TO_MEMORY`) as `INPUT`.
   - `fw_loader.py`: filters out `managed_components` / STM32 / CMSIS files before checking `_looks_like_espidf_sources` (`[:60]`).
   - `fw_espidf.py`: parses `enum` & `static const` GPIO constants safely (invalidating `next_val` on non-literal RHS; keeping constants out of `fw.pins` unless explicitly configured by an API), symbolic I2C addresses, `gpio_set_level`, per-file struct-member `.sda_io_num`, and handle-scoped `ADC_UNIT_2` + `adc_oneshot_config_channel`.
   - `board_ir.py`: Seeed `XIAO ESP32-C3` / `S3` / `C6` `D0..D10` / `A0..A2` pin mapping.
   - `cross_rules.py`: active-low LED cathode (`D*` pin `K`) `OUTPUT_OD` exemption so valid status-LED sinks do not false-alarm while IC-connected OD omissions (`garageDoor-pro`) still fire.

---

## 2. Real-Board Fault-Injection Recall Benchmark (`tools/bench_gate0_recall.py`)

Injected **27 concrete cross-layer faults** (3 real STM32/ESP32 board cases per rule across all 9 rules) strictly in-memory onto extracted Gate 0 boards:

- **Deterministic Cross-Layer Recall**: **27 / 27 (100.0%)**
- **4-State SMT (`auto` / `z3`) Recall**: **9 / 9 (100.0%)**

| Rule | Deterministic Recall | 4-State SMT Recall | Real Boards Exercised |
|---|---:|---:|---|
| `FW_HW_PP_CONTENTION` | `3 / 3` | `3 / 3` | `GuitarPedalSTM32`, `bx-tacho`, `dji-fcc-esp32` |
| `FW_HW_BACKPOWER_SLEEP` | `3 / 3` | `3 / 3` | `GuitarPedalSTM32`, `DADDesign`, `esp32_turd_scooter_controller` |
| `FW_HW_DOUBLE_NO_PULLUP` | `3 / 3` | — | `GuitarPedalSTM32`, `bx-tacho`, `dji-fcc-esp32` |
| `FW_HW_BOOTSTRAP_BRICK` | `3 / 3` | `3 / 3` | `GuitarPedalSTM32`, `bx-tacho`, `dji-fcc-esp32` |
| `FW_HW_PINMUX_ILLEGAL` | `3 / 3` | — | `GuitarPedalSTM32`, `dji-fcc-esp32`, `bx-tacho` |
| `FW_HW_ADC_OVERDRIVE` | `3 / 3` | — | `GuitarPedalSTM32`, `bx-tacho`, `esp32_turd_scooter_controller` |
| `FW_HW_I2C_ADDR_DRIFT` | `3 / 3` | — | `esp32_turd_scooter_controller`, `analog-toolkit`, `GuitarPedalSTM32` |
| `FW_HW_HSE_CLOCK_DRIFT` | `3 / 3` | — | `GuitarPedalSTM32`, `DADDesign`, `analog-toolkit` |
| `FW_HW_BUS_CAP_LOAD` | `3 / 3` | — | `GuitarPedalSTM32`, `dji-fcc-esp32`, `bx-tacho` |
