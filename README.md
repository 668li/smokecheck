# SmokeCheck

[![CI](https://github.com/668li/smokecheck/actions/workflows/ci.yml/badge.svg)](https://github.com/668li/smokecheck/actions/workflows/ci.yml)
![Python 3.10+](https://img.shields.io/badge/python-3.10%2B-blue.svg)
![Zero Dependencies](https://img.shields.io/badge/dependencies-0%20stdlib%20only-brightgreen.svg)
![License: MIT](https://img.shields.io/badge/license-MIT-green.svg)

**Catch the magic smoke before you order the PCB.**

SmokeCheck is a zero-dependency Python linter for KiCad `.kicad_sch` schematics. It computes the power-physics numbers that KiCad ERC does not: LDO junction temperature and dropout headroom, output-capacitor ESR stability, capacitor voltage derating, I2C pull-up rise time, and USB-C CC termination. Every finding carries the formula, the substituted values, and a concrete fix; every run returns a CI-readable exit code. A second mode verifies LDO SPICE or bench-test CSV sweeps against a spec.

![SmokeCheck CLI and HTML Report Demo](docs/assets/smokecheck-demo.gif)

## Why

KiCad ERC checks pin types, connectivity, and electrical rules. It does not compute power dissipation or passive-component physics. It will not tell you that an AMS1117-3.3 dropping 12 V to 3.3 V at 0.5 A dissipates 4.35 W and reaches a 286 °C junction, or that a 10 kΩ I2C pull-up with 100 pF bus capacitance produces an 847 ns rise time against a 300 ns fast-mode limit. SmokeCheck does that arithmetic, prints every substitution, and returns an exit code CI can gate on.

## Install

Python 3.10 or newer. Zero third-party runtime dependencies; KiCad itself is not required.

From the repository root:

```bash
python -m pip install -e .
```

This installs the `smokecheck` command; `python -m smokecheck` is equivalent.

## 30-second quickstart

```bash
smokecheck --version
```

Expected output: `smokecheck 0.2.0` — exit code `0`.

```bash
smokecheck demo
```

Expected output:

```text
SmokeCheck demo
  [ok ] audit smoke-board-bad.json: exit 1 (expected 1) - 9 SMOKE, 1 WARN
  [ok ] audit clean-board-good.json --strict: exit 0 (expected 0) - 0 findings
  [ok ] ldo pass sweeps: exit 0 (expected 0) - 8/8 metrics passed
  [ok ] ldo fail sweeps: exit 1 (expected 1) - 0/8 metrics passed
  rules caught on bad board: CAP_DERATING_LOW, DROPOUT_VIOLATION, I2C_PULLUP_ERROR, LDO_ESR_UNSTABLE, MAGIC_SMOKE_THERMAL, USBC_CC_MISSING, VOLTAGE_DOMAIN_CLASH
  e.g. AMS1117-3.3 @ 12.0V->3.3V, 0.50A: P_D=4.35W, Tj=286.0°C >> 125.0°C [MAGIC_SMOKE_THERMAL]
Demo result: PASS
```

Exit code: `0`. The four demo steps are a bad board that must fail, a good board that must pass, an LDO pass sweep, and an LDO fail sweep.

### Audit a board

```bash
smokecheck audit examples/smoke-board-bad.json
```

The output starts with the worst finding:

```text
[SMOKE] MAGIC_SMOKE_THERMAL @ U1
    AMS1117-3.3 @ 12.0V->3.3V, 0.50A: P_D=4.35W, Tj=286.0°C >> 125.0°C [MAGIC_SMOKE_THERMAL]
    calc: P_D=(12-3.3)x0.5=4.35W; Tj=25+4.35x60=286.0°C > Tj_max=125°C
    fix:  Keep P_D <= 1.67W for Tj <= 125.0°C (max Iout 0.192A at this Vin, or max Vin 6.63V at this Iout). Use a buck pre-regulator, a lower theta_JA package with more copper, or a heatsink.
...
Result: FAIL (9 SMOKE, 1 WARN)
```

Exit code: `1`.

The same command accepts a KiCad schematic directly. Operating conditions that a drawing cannot express (load current, dropout voltage, thermal resistance) go in a params sidecar:

```bash
smokecheck audit examples/power-tree-demo.kicad_sch --params examples/power-tree-demo.params.json
```

Result: `FAIL (6 SMOKE, 0 WARN)` — exit code `1`. The six findings cover `MAGIC_SMOKE_THERMAL`, `LDO_ESR_UNSTABLE`, `VOLTAGE_DOMAIN_CLASH`, `I2C_PULLUP_ERROR`, `USBC_CC_MISSING`, and `CAP_DERATING_LOW`.

### Commands

| Command | What it does |
|---|---|
| `smokecheck audit <design>` | Runs the physics rules on a design JSON or `.kicad_sch` file. |
| `smokecheck ldo --spec <spec.json> [--dc-csv <dc.csv>] [--ac-csv <ac.csv>]` | Computes LDO metrics and checks them against a spec. |
| `smokecheck report <design> [--out report.html]` | Writes a single-file HTML report with the power tree, findings, and optional LDO tables. |
| `smokecheck demo` | Runs the bundled examples end to end. |

`audit` and `ldo` accept `--json` for machine-readable output.

## Single-file HTML report

Generate a self-contained HTML report with no external CSS, JS, or CDN dependencies (optional `--spec` / `--dc-csv` / `--ac-csv` embeds an LDO compliance table):

```bash
smokecheck report examples/power-tree-demo.kicad_sch --params examples/power-tree-demo.params.json --spec examples/ldo_spec_target.json --dc-csv examples/ldo_dc_pass.csv --ac-csv examples/ldo_ac_pass.csv --out report.html
```

![SmokeCheck HTML Report](docs/assets/report-demo.png)

## Rules

`smokecheck audit` emits findings with a rule code, severity (`SMOKE` or `WARN`), component or net ID, the exact formula with substituted values, and a fix.

| Rule code | Severity | What it computes |
|---|---|---|
| `DROPOUT_VIOLATION` | SMOKE | If `Vin - Vout < Vdo`, the regulator is out of regulation. |
| `MAGIC_SMOKE_THERMAL` | SMOKE / WARN | `P_D = (Vin - Vout) x Iout` and `Tj = Ta + P_D x theta_JA` (defaults `Ta = 25 °C`, `Tj,max = 125 °C`). SMOKE above `Tj,max`; WARN above 85% of `Tj,max`. |
| `LDO_ESR_UNSTABLE` | SMOKE | Output-capacitor ESR outside the LDO's stable window `[ESR_min, ESR_max]`. |
| `VOLTAGE_DOMAIN_CLASH` | SMOKE | A driver at `Vdrv` feeds an input rated `Vio_max` with `Vdrv > Vio_max + 0.3 V`, with no level shifter and no series resistor limiting clamp current to 5 mA or less. |
| `I2C_PULLUP_ERROR` | SMOKE / WARN | Missing SDA/SCL pull-up. Rise time `tr ≈ 0.8473 x Rp x Cbus` against 1000 ns (standard mode, 100 kHz) or 300 ns (fast mode, 400 kHz); sink current above 3 mA is a WARN. |
| `USBC_CC_MISSING` | SMOKE | A USB-C sink without independent 5.1 kΩ ±10% (4.59–5.61 kΩ) pull-downs on both CC1 and CC2. |
| `CAP_DERATING_LOW` | SMOKE / WARN | `Vrated < 1.5 x Vop` is a WARN; `Vrated <= Vop` is a SMOKE. `--strict` or `--strict-derating` promotes the WARN. |
| `EXTRACTION_INCOMPLETE` | SMOKE | An LDO was recognised but required operating parameters are missing from the schematic and the `--params` sidecar, so the physics audit cannot run. Fails instead of passing silently. |

### LDO spec metrics

`smokecheck ldo` computes these metrics from DC and AC sweep CSVs and compares each one with the matching limit in `spec.json`:

| Metric | Unit | What it computes |
|---|---|---|
| `dropout_mv` | mV | `(Vin - Vout) x 1000` at the rated load, at the minimum `Vin` where `Vout` stays within 2% of nominal. |
| `line_reg_pct_per_v` | %/V | `(max Vout - min Vout) / (max Vin - min Vin) / Vnom x 100` at constant rated load. |
| `load_reg_mv_per_ma` | mV/mA | `delta Vout / delta Iout` across a load step. |
| `load_reg_delta_mv` | mV | Total `delta Vout` in mV across the same load step. |
| `iq_max_ua` | uA | Maximum quiescent current over rows in active regulation (`Vout >= 98% of Vnom`). |
| `phase_margin_deg` | deg | `180 + phase` at the 0 dB unity-gain crossover, linearly interpolated in the AC Bode CSV. |
| `psrr_1khz_db` | dB | PSRR at 1 kHz, exact row or log-frequency interpolation. |
| `psrr_min_db` | dB | Minimum PSRR over the AC sweep. |

## Evidence

These numbers were measured on `2026-12-05` across a corpus of 59 real open-source boards — 90 KiCad schematics, 3,350 components — with the same measurement script before and after the parser hardening. Environment: Windows 11, Python 3.12.

| Metric | Before | After |
|---|---:|---:|
| Findings reported | 41 | 35 |
| Rails with a known voltage | 85 | 103 |
| Capacitors with a readable capacitance | 490 / 741 | 724 / 741 |
| Crashes | 0 / 90 files | 0 / 90 files |
| Automated tests | 121 passing | 140 passing |
| Median parse time per schematic | 0.0295 s | 0.0282 s |

The lower finding count reflects six verified false-positive fixes; no check was removed. Four I2C and two USB-C findings were manually verified as false positives (the pull-ups existed on a rail named `v33`; CC1 and CC2 each had a 5.1 kΩ pull-down). Four LDO missing-parameter findings did not disappear; their wording changed, and the same four LDOs produced four new findings with one more missing parameter after the real input-net name was recovered.

The 35 findings after the change are 21 `EXTRACTION_INCOMPLETE` findings for LDOs that lack datasheet parameters, 12 `I2C_PULLUP_ERROR` findings, and 2 `USBC_CC_MISSING` findings. The full verification log is in [docs/VERIFICATION-W2.md](docs/VERIFICATION-W2.md). Since that W2 corpus benchmark, additional regression and unit tests have brought the automated test suite to 147 passing tests (`unittest`).

## Honest limitations

- **LDO audits need datasheet parameters.** In the 59-board corpus, 0 of 21 LDOs can be audited from the schematic alone: load current, dropout voltage, and thermal resistance are not in the drawing. Until they are supplied through `--params`, each such LDO produces `EXTRACTION_INCOMPLETE` and the audit exits `1` instead of passing silently.
- **Capacitor derating needs a written voltage rating.** On the `2026-12-05` corpus run, 0 of 741 capacitors had a rating that could be checked (299 reached the derating step and stopped because the schematic did not state a rating). The parser reads ratings in values such as `10uF 16V`, `22pF/50V`, `25VDC`, `1kV`, and `275VAC`, and also falls back to custom symbol properties (`Rating`, `Voltage`, `Voltage Rating`, `v_rated`). Re-measuring the 59-board corpus after adding `DC`/`AC`/`kV` suffixes and `Rating` property support has not been run yet.
- **The KiCad parser is a deliberate subset.** It reads KiCad 6/7/8/9 `.kicad_sch` files but does not follow hierarchical sheets, bus wires, or `extends` library inheritance; unusual nested symbol transforms are unverified. Each schematic is parsed standalone. See [docs/KICAD-SUBSET.md](docs/KICAD-SUBSET.md) for the supported subset and params schema.
- **Some rail names carry no universal voltage.** `VCC`, `VIN`, `+BATT` and similar names need an explicit rail or params entry.
- **The LDO verifier expects fixed CSV columns.** `smokecheck ldo` reads `vin`, `vout`, `iout_ma`/`iout_a`/`iout`, and optional `iq_ua` in DC files, and `freq_hz`, `gain_db`, `phase_deg`, and optional `psrr_db` in AC files. Native SPICE formats need conversion first.

## CI usage

One command gates a board:

```bash
smokecheck audit hardware.kicad_sch --params hardware.params.json
```

| Exit code | Meaning |
|---:|---|
| `0` | PASS — no SMOKE findings, and every requested LDO spec metric passed. |
| `1` | FAIL — at least one SMOKE finding, or at least one failed LDO spec metric. |
| `2` | USAGE / INPUT ERROR — missing file, malformed JSON/CSV, or invalid CLI flags. |

`WARN` findings do not fail by default. Add `--strict` to fail on any `WARN`, or `--strict-derating` to promote only capacitor-derating warnings to `SMOKE`.

## Roadmap

- **v1.0 Cross-layer Hardware–Firmware Electrical Contract Verification.** Co-verify `.kicad_sch` netlists against firmware configurations (STM32CubeMX `.ioc`, Zephyr `.dts`, ESP-IDF, and HAL AST) and open silicon data (such as `embassy-rs/stm32-data`), catching push-pull vs. 5 V pull-up contention, sleep back-powering, double-missing I2C pull-ups, and boot-strap pin conflicts with deterministic proof witnesses.
- **Built-in common LDO/part parameter table & `.kicad_pcb`/BOM DNP support.** Built-in reference parameters for common LDOs plus `.kicad_pcb`/BOM `LCSC`/`MPN`/`DNP` ingestion so real boards need less hand-written `--params`.
- **GitHub Action.** A first-party action that runs `smokecheck audit` on changed `.kicad_sch` files and annotates pull requests.
- **2027 CIC / Zengyi Huichuang LDO spec-verification reuse.** `ldo_spec.py` is built for the 2027 CIC / Zengyi Huichuang LDO track, where SPICE and bench-test CSV exports are verified against a spec JSON.

## License

MIT. See [LICENSE](LICENSE).
