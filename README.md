# SmokeCheck

[![CI](https://github.com/668li/smokecheck/actions/workflows/ci.yml/badge.svg)](https://github.com/668li/smokecheck/actions/workflows/ci.yml)
![Python 3.10+](https://img.shields.io/badge/python-3.10%2B-blue.svg)
![Core Dependencies](https://img.shields.io/badge/core%20dependencies-0%20stdlib%20only-brightgreen.svg)
![License: MIT](https://img.shields.io/badge/license-MIT-green.svg)
[![Demo Video](https://img.shields.io/badge/Demo%20Video-YouTube-red)](https://youtu.be/sFBt0O_xRmk)
[![Devpost](https://img.shields.io/badge/Devpost-GenHacks%202026-003E54)](https://devpost.com/software/smokecheck)

**Deterministic physics & cross-layer hardware–firmware guardrail for KiCad boards and AI coding agents.**

**Catch the magic smoke before you order the PCB.**

> Watch the 86-second demo: https://youtu.be/sFBt0O_xRmk · Devpost submission (GenHacks 2026): https://devpost.com/software/smokecheck

KiCad ERC verifies pin-type compatibility and net connectivity. Coding agents can write firmware or generate schematics in seconds, **but neither computes circuit physics or catches cross-layer contradictions between the PCB netlist, MCU silicon datasheet limits, and firmware pin initialization**.

SmokeCheck bridges all three layers deterministically:
1. **Cross-Layer Co-Verification (`smokecheck coverify`)**: Assembles multi-page hierarchical KiCad schematics + `.kicad_pcb` / BOM `DNP` overrides, extracts firmware pin/bus/clock intents across STM32CubeMX `.ioc`, Zephyr `.dts`/`.overlay`, ESP-IDF (`sdkconfig` + C/C++), Arduino `.ino`, STM32 HAL C, and Rust `embassy-stm32` (via optional lazy-loaded `tree-sitter`), checks against an offline silicon spec database (`embassy-rs/stm32-data` + Espressif ESP32 family constraints), and formally proves 4-state (`Reset -> Boot -> Active -> Sleep`) hazards using optional symbolic **Z3** contracts.
2. **Board Power Physics (`smokecheck audit` / `report`)**: Computes LDO junction temperature and dropout headroom, capacitor ESR stability, capacitor voltage derating, USB-C CC termination, and I2C pull-up RC rise time with substituted formulas.
3. **LDO Spec Verification (`smokecheck ldo`)**: Verifies LDO SPICE / bench-test DC & AC sweep CSVs against specification targets.

> **Why it works as an AI Agent Guardrail**: Coding agents run `smokecheck coverify ... --json` or `audit ... --json` as a deterministic compiler-style oracle in CI or edit-verify loops, receive a structured `hw_loc <-> fw_loc <-> silicon_fact` witness with substituted math (`exit 1`), and iterate until `PASS (exit 0)` with zero LLM physics hallucination.

![SmokeCheck CLI and HTML Report Demo](docs/assets/smokecheck-demo.gif)

---

## Install

Core installation is **pure Python 3.10+ stdlib only** (`dependencies = []`; KiCad is not required):

```bash
git clone https://github.com/668li/smokecheck.git
cd smokecheck
python -m pip install -e .
```

Enable optional **Z3 symbolic 4-state proving** and **Tree-sitter multi-language AST extraction** (`C`, `C++`, `.ino`, `Rust`):

```bash
python -m pip install -e ".[smt,ast]"
```

*(Note: Without `[smt,ast]`, `smokecheck` automatically falls back to its built-in deterministic 4-state solver and Tier-1 `.ioc`/`.dts`/`sdkconfig` parsers with zero import errors.)*

---

## 30-second Quickstart

```bash
smokecheck --version
# smokecheck 1.0.0

smokecheck demo
# Demo result: PASS  (exit 0)
```

Run cross-layer HW × FW co-verification with Z3 + dual-column HTML proof report on the bundled hierarchical STM32 example:

```bash
smokecheck coverify examples/coverify-stm32-bad/root.kicad_sch \
  --fw examples/coverify-stm32-bad/firmware.ioc \
  --pcb examples/coverify-stm32-bad/root.kicad_pcb \
  --smt --smt-backend z3 \
  --html coverify-report.html
```

Actual output (`exit 1`):

```text
SmokeCheck coverify: examples/coverify-stm32-bad/root.kicad_sch (smt=z3)
[SMOKE] FW_HW_PP_CONTENTION @ U1.PB6 (H_SCL)
    hw:  U1.58 (H_SCL) @ /  <->  fw: firmware.ioc:3
    sil: STM32F405RG PB6: no electrical constraints recorded
    calc: V_pull > V_domain + 0.3 V  =>  PP contention / over-voltage
    fix:  Do not drive this pin push-pull against a higher pull-up rail...
[SMOKE] FW_HW_DOUBLE_NO_PULLUP @ U1.PB7 (H_SDA)
    hw:  U1.59 (H_SDA) @ /  <->  fw: firmware.ioc:6
    calc: R_pullup = none  =>  open-drain bus floats
[SMOKE] FW_HW_HSE_CLOCK_DRIFT @ U1.PH0 (H_OSC)
    hw:  U1.5 (H_OSC) @ /  <->  fw: firmware: pin not mentioned (no explicit intent)
    calc: |f_fw - f_hw| / f_hw <= 0.005 (0.5%)
notes:
  - 4-state solver backend: z3
Result: FAIL (3 SMOKE, 0 WARN, matched_pins=2)
```

Verify the fixed board with `--strict` (`exit 0`):

```bash
smokecheck coverify examples/coverify-stm32-good/root.kicad_sch \
  --fw examples/coverify-stm32-good/firmware.ioc \
  --smt --strict
# Result: PASS (0 SMOKE, 0 WARN, matched_pins=2, strict)
```

Run single-board power-physics audit or generate a zero-CDN interactive HTML report:

```bash
smokecheck audit examples/power-tree-demo.kicad_sch --params examples/power-tree-demo.params.json
smokecheck report examples/power-tree-demo.kicad_sch --params examples/power-tree-demo.params.json \
  --spec examples/ldo_spec_target.json --dc-csv examples/ldo_dc_pass.csv --ac-csv examples/ldo_ac_pass.csv \
  --out report.html
```

![SmokeCheck HTML Report](docs/assets/report-demo.png)

---

## Agentic Guardrail Loop (`--json`)

Both `smokecheck coverify --json` and `smokecheck audit --json` emit machine-readable findings (`exit 0` = PASS, `1` = SMOKE/FAIL, `2` = input error) tailored for automated repair loops:

```text
  [Coding Agent edits firmware / KiCad]
                  |
                  v
    smokecheck coverify <sch> --fw <fw> --pcb <pcb> --smt --json
                  |
      +-----------+-----------+
      | exit 1 (SMOKE)        | exit 0 (PASS)
      v                       v
  Read proof witness:     Safe to tape-out / PR merge
  - hw_loc / fw_loc
  - silicon_fact & Z3 sleep/reset trace
  - formula + fix patch -> agent repairs & re-runs
```

---

## Rules Covered

### 1. Cross-Layer HW × FW Contract Rules (`smokecheck coverify`)

| Rule ID | Severity | What it verifies across Schematic × Firmware × Silicon DB |
|---|---|---|
| `FW_HW_PP_CONTENTION` | SMOKE | Push-pull MCU output driving against a higher pull-up rail (`V_pull > VDD + 0.3 V`), non-5V-tolerant overvoltage, or external push-pull IC contention. |
| `FW_HW_BACKPOWER_SLEEP` | SMOKE | MCU pin (or always-on pull-up) feeding clamp current `(V_pin - 0.3 V) / R_series > 5 mA` into a powered-down load IC during `Sleep` (formally modeled across `Reset/Boot/Active/Sleep` in Z3). |
| `FW_HW_DOUBLE_NO_PULLUP` | SMOKE / WARN | Open-drain / I2C pin with no fitted external pull-up (after stripping `DNP` parts) and `NONE`/`UNKNOWN`/`DOWN` internal pull — or internal ~40 kΩ pull-up violating I2C rise-time budgets. |
| `FW_HW_BOOTSTRAP_BRICK` | SMOKE / WARN | Hardware pull resistor or firmware initial drive contradicting reset strapping constraints (e.g., hard-tied STM32 `BOOT0`, ESP32 `GPIO0`/`GPIO9` download mode strap, or `GPIO12`/`MTDI` 1.8V flash brick). |
| `FW_HW_PINMUX_ILLEGAL` | SMOKE | Unsupported peripheral AF on pin in silicon spec, driving input-only / flash-reserved pins, `ADC2` conflict while Wi-Fi enabled, or driving a pin hard-tied to `GND`/rail. |
| `FW_HW_ADC_OVERDRIVE` | SMOKE | Unscaled divider/direct rail voltage exceeding ADC pin `max_v`, or driving a divider node as an output. |
| `FW_HW_I2C_ADDR_DRIFT` | SMOKE | Hardware `AD0`/`ADDR`/`SDO` strap address differs from firmware probed 7-bit I2C addresses (catches classic 7-bit vs. 8-bit `<< 1` HAL shift mistakes). |
| `FW_HW_HSE_CLOCK_DRIFT` | SMOKE | Firmware `HSE_VALUE` mismatches populated crystal frequency (> 0.5%) or enables HSE with only a `DNP`/missing crystal. |
| `FW_HW_BUS_CAP_LOAD` | SMOKE / WARN | Bus pull-up + parasitic/shunt capacitance `0.8473 x R_pu x C_bus` exceeds 300 ns (Fast Mode) or 1000 ns (Standard Mode), or `I_ol > 3 mA`. |

### 2. Single-Board Power Physics (`smokecheck audit`) & LDO Spec (`smokecheck ldo`)

| Engine | Rules / Metrics |
|---|---|
| `audit` | `DROPOUT_VIOLATION`, `MAGIC_SMOKE_THERMAL` (`Tj = Ta + (Vin-Vout)*Iout*theta_JA`), `LDO_ESR_UNSTABLE`, `VOLTAGE_DOMAIN_CLASH`, `I2C_PULLUP_ERROR`, `USBC_CC_MISSING` (5.1 kΩ CC1/CC2), `CAP_DERATING_LOW`, `EXTRACTION_INCOMPLETE`. |
| `ldo` | `dropout_mv`, `line_reg_pct_per_v`, `load_reg_mv_per_ma`, `load_reg_delta_mv`, `iq_max_ua`, `phase_margin_deg` (0 dB crossover), `psrr_1khz_db`, `psrr_min_db`. |

---

## Empirical Evidence (`HW-FW-SmokeBench` & Real Repositories)

Full benchmark methodology and manifest are in [docs/SMOKEBENCH-REPORT.md](docs/SMOKEBENCH-REPORT.md) and [docs/smokebench-manifest.json](docs/smokebench-manifest.json).

This section reports two distinct layers of measurement: 50 real open-source repositories parsed and triaged (Section 1), and a separate in-memory IR fault-injection regression benchmark (Section 2). The Precision / Recall / F1 / FPR figures in Section 2 are not end-to-end results on real board files.

### 1. Real-World 50-Repository Dual-Stack Corpus (`crashes = 0`)

Evaluated across **50 real open-source KiCad + firmware GitHub repositories** (`11` hierarchical multi-sheet boards, `43` `.kicad_pcb` DNP-enriched boards, `25` ESP32-family + `15` STM32-family matched silicon targets, `26` repos parsed via Tree-sitter AST + `18` via Tier-1 configs):

- **Verdict distribution**: `28 PASS`, `7 FAIL`, `9 INCONCLUSIVE` (no matched pins or 0-MCU drawings, never vacuous `PASS`), `6 UNSUPPORTED_INPUT`.
- **Single-board False-Positive Rate**: **`0 / 33 = 0.0%`** across the 33 single-board conclusive repos of this real-repo corpus only (it does not cover the in-memory injection benchmark in Section 2; overall conclusive FPR including 2 multi-board/multi-revision monorepo cross-pairings: `2 / 35 = 5.71%`; Tier-2 AST FPR: `1 / 22 = 4.55%`).
- **Real cross-layer bugs caught in the wild**:
  - `emertcakir/OpenAirScope`: **`PA0` (`UART4_TX`) wired to MAX3485 `RO` output** and **`PB9` (`FDCAN1_TX`) wired to SN65HVD230 `R` output** (two swapped TX/RX push-pull driver contentions!) plus 3 I2C buses missing board pull-ups.
  - Real I2C missing pull-up / open-drain findings confirmed in `aarushhi07-X/esp32c3-sensor-board`, `ForestHubAI/boardsmith`, `Jana-Marie/analog-toolkit`, and `nikolaus018/garageDoor-pro`.

### 2. In-Memory IR Fault-Injection Regression Benchmark (150 Injected Faults + 50 Constructed Clean Controls)

`200` total cases across all 9 rules, constructed from `35` usable real open-source base boards. The test harness clones each parsed board / firmware IR in memory and injects synthetic faults; it never writes out or re-parses real `.kicad_sch` files or firmware sources. Clean controls are built from the same batch of board IRs by stripping the tool's own pre-existing findings, so the `0.0%` FPR below is a regression-consistency metric, not an independent estimate of the real-world false-positive rate.

| Configuration | Precision | Recall | F1 | FPR | Median (ms) | Notes |
|---|---:|---:|---:|---:|---:|---|
| `hw_only` | 100.0% | 16.7% | 28.6% | 0.0% | 0.32 | Schematic only (`FirmwareIR` empty) |
| `tier1_no_dnp_no_ast` | 100.0% | 40.7% | 57.8% | 0.0% | 0.33 | Drops `.kicad_pcb` DNP stripping & Tree-sitter AST |
| `no_smt` | 100.0% | 97.3% | 98.7% | 0.0% | 0.36 | Full 9-rule engine without Z3 |
| **`full_v1`** | **100.0%** | **97.3%** | **98.7%** | **0.0%** | **0.52** | **Full v1.0 + Z3 (`200/200` runs; `48` counterexamples re-derived for consistency)** |

`no_smt` and `full_v1` report identical TP / FP / FN / TN: Z3 adds no detections on this benchmark, and the 48 formal counterexamples re-derive violations already flagged by the Python rule engine rather than add new findings.

### 3. Automated Test Suite Verification

- **269 / 269 unit & regression tests passing** (`unittest` with `[smt,ast]` installed; pure-stdlib path verified via `AST` zero-dependency scan and optional-import skip guards).

---

## CI Usage & Exit Codes

| Exit code | Meaning |
|---:|---|
| `0` | `PASS` (or `INCONCLUSIVE` unless `--strict` is set). |
| `1` | `FAIL` — at least one `SMOKE` finding, failed LDO spec metric, or `WARN`/`INCONCLUSIVE` under `--strict`. |
| `2` | Usage / input error — missing file, malformed JSON/CSV, or explicit `--smt-backend z3` without `z3-solver` installed. |

---

## Honest Limitations

- **Zero-match boards return `INCONCLUSIVE`, not silent `PASS`**: When schematic pins and firmware pin configs share 0 matched pairs (or no MCU is recognized), SmokeCheck explicitly emits `INCONCLUSIVE` (exit `1` with `--strict`) rather than claiming safety.
- **LDO thermal/dropout audits still need operating current**: Schematic drawings alone do not specify load current (`Iout`) or thermal resistance (`theta_JA`); missing LDO parameters trigger `EXTRACTION_INCOMPLETE` until supplied via `--params`.
- **Standalone LDO tool**: For lightweight LDO-only CSV verification without KiCad/coverify features, see the standalone zero-dependency sibling package `ldo-verify` (backward compatibility in `smokecheck ldo` remains intact).
- **Monorepo multi-board pairings**: Repositories containing multiple unrelated boards and firmwares in the same tree can mix targets unless explicitly scoped with `--fw <subproject>`.

## Documentation

- [`docs/SMOKEBENCH-REPORT.md`](docs/SMOKEBENCH-REPORT.md) — 50-repo real-world triage + 150-fault 4-way ablation benchmark
- [`docs/GATE0-EMPIRICAL-REPORT.md`](docs/GATE0-EMPIRICAL-REPORT.md) & [`docs/VERIFICATION-M25-RECALL.md`](docs/VERIFICATION-M25-RECALL.md) — empirical calibration & recall sprint
- [`docs/SPEC.md`](docs/SPEC.md) & [`docs/KICAD-SUBSET.md`](docs/KICAD-SUBSET.md) — schematic/physics specification & KiCad parser scope
- [`docs/CHANGELOG.md`](docs/CHANGELOG.md) — release history

## License

MIT. See [LICENSE](LICENSE).
