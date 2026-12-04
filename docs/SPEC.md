# SmokeCheck Engineering Specification (`v0.1`)

> **"Catch the magic smoke before you order the PCB."**
> Zero-dependency deterministic hardware power/ERC physics linter + LDO SPICE/bench-test spec verifier.

## 1. Tech Stack & Packaging Constraints
- **Language / Runtime**: Python >= 3.10, **zero third-party runtime dependencies** (standard library only).
- **Packaging**: `src/` layout (`src/smokecheck/`), `pyproject.toml` exposing `smokecheck = "smokecheck.cli:main"` and `python -m smokecheck`.
- **Cross-platform**: UTF-8 encoding throughout (`encoding="utf-8"`), works cleanly on Windows (`win32`) and Linux/macOS.
- **Unified Exit Code Contract**:
  - `0`: `PASS` (no `CRITICAL`/`SMOKE` violations; all LDO specs passed)
  - `1`: `FAIL` (at least one `SMOKE`/`CRITICAL` hardware violation or failed LDO spec metric)
  - `2`: `USAGE / INPUT ERROR` (missing file, malformed JSON/CSV, invalid CLI flags)

---

## 2. Module 1 — Deterministic Anti-Smoke Physics Engine (`src/smokecheck/physics.py`)

Checks 6 deterministic hardware physics rules that standard KiCad ERC misses (each finding MUST print component/net ID, rule code, severity `SMOKE|WARN`, exact numeric substitution/formula, and actionable fix):

1. **`DROPOUT_VIOLATION` & `MAGIC_SMOKE_THERMAL` (LDO Dropout & Thermal Junction Limit)**
   - Dropout: if $V_{in} - V_{out} < V_{do}$ -> `SMOKE` (regulator drops out of regulation).
   - Power & Junction Temp: $P_D = (V_{in} - V_{out}) \times I_{out}$, $T_j = T_a + P_D \times \theta_{JA}$ (default $T_a = 25^\circ\text{C}$, $T_{j,\max} = 125^\circ\text{C}$ unless overridden).
   - If $T_j > T_{j,\max}$ -> `SMOKE`; if $T_j > 0.85 \times T_{j,\max}$ -> `WARN`.
   - Example output: `AMS1117-3.3 @ 12.0V->3.3V, 0.50A: P_D=4.35W, Tj=286.0°C >> 125.0°C [MAGIC_SMOKE_THERMAL]`.

2. **`LDO_ESR_UNSTABLE` (LDO Output Capacitor ESR Stability Tunnel)**
   - For LDOs specifying `[esr_min_ohm, esr_max_ohm]`, if effective output capacitor `esr_ohm < esr_min_ohm` (e.g. MLCC on classic 1117 without series resistance) or `esr_ohm > esr_max_ohm` -> `SMOKE`.

3. **`VOLTAGE_DOMAIN_CLASH` (Cross-Domain IO Overvoltage / Back-Powering)**
   - If a driver pin/rail at $V_{drv}$ connects to an input pin rated at $V_{io\_max}$ (with `tolerant_5v=false` or `v_io_max`) and $V_{drv} > V_{io\_max} + 0.3\text{V}$ without a series current-limiting resistor / level shifter -> `SMOKE`.

4. **`I2C_PULLUP_ERROR` (Missing I2C Pull-Up or RC Rise-Time Violation)**
   - For any bus flagged `protocol: "i2c"` (`"standard"` 100 kHz max $t_r = 1000\text{ ns}$, `"fast"` 400 kHz max $t_r = 300\text{ ns}$):
   - Missing pull-up resistor on `SDA` or `SCL` -> `SMOKE`.
   - Rise time check: $t_r \approx 0.8473 \times R_p \times C_{bus}$ (default $C_{bus} = 100\text{ pF}$ if omitted). If $t_r > t_{r,\max}$ -> `SMOKE`; also warn if sink current $V_{dd} / R_p > 3\text{ mA}$ (I2C standard sink limit).

5. **`USBC_CC_MISSING` (USB-C Sink Missing Independent 5.1 kOhm CC Pull-Downs)**
   - For any USB-C sink port (`role: "sink"`), `CC1` and `CC2` MUST each have an independent pull-down resistor within `[4.59 kOhm, 5.61 kOhm]` (5.1 kOhm ±10%) to GND (sharing one resistor across CC1+CC2 or leaving either floating fails C-to-C power negotiation) -> `SMOKE`.

6. **`CAP_DERATING_LOW` (Capacitor Voltage Rating Derating)**
   - For any capacitor on a rail with operating voltage $V_{op}$: if $V_{rated} < 1.5 \times V_{op}$ -> `SMOKE` (if $V_{rated} < V_{op}$) or `WARN`/`SMOKE` configurable (treat $V_{rated} \le V_{op}$ as `SMOKE`, $V_{op} < V_{rated} < 1.5 \times V_{op}$ as `WARN`, or strict flag `--strict-derating`).

### Input Schema (W1 JSON Power/Interface Netlist)
Clean, human-readable JSON schema representing `ambient_c`, `rails`, `ldos`, `io_links`, `i2c_buses`, `usb_c_ports`, `capacitors`. (W2 adds `kicad_parser.py` to auto-extract this model from `.kicad_sch`.)

---

## 3. Module 2 — LDO SPICE & Bench-Test Spec Verifier (`src/smokecheck/ldo_spec.py`)

Designed for direct reuse in the **2027 CIC / Zengyi Huichuang LDO Track**:
- Accepts `--dc-csv <path>` (columns e.g. `vin,vout,iout,iq_ua`), optional `--ac-csv <path>` (columns `freq_hz,gain_db,phase_deg,psrr_db`), and `--spec <json_path>`.
- Computes deterministically:
  - `dropout_mv`: measured $(V_{in} - V_{out}) \times 1000$ at the rated dropout point (or minimum $V_{in}$ before $V_{out}$ drops >2% below nominal);
  - `line_reg_pct_per_v`: $\frac{\max(V_{out}) - \min(V_{out})}{(\max(V_{in}) - \min(V_{in})) \cdot V_{nom}} \times 100$ at constant rated load;
  - `load_reg_mv_per_ma` (or total $\Delta V_{out}$ in mV across load step);
  - `iq_max_ua`: max quiescent current in active region;
  - `phase_margin_deg` (from AC Bode CSV: `180 + phase_deg` interpolated at 0 dB unity-gain crossover) & `psrr_1khz_db` / `psrr_min_db`.
- Compares every computed metric against `spec.json` thresholds, prints structured PASS/FAIL table, exits `0` if all pass else `1`.

---

## 4. CLI Commands (W1 Scope)
- `smokecheck audit <design.json> [--strict] [--json]`
- `smokecheck ldo --spec <spec.json> [--dc-csv <dc.csv>] [--ac-csv <ac.csv>] [--json]`
- `smokecheck demo` (runs bundled examples showing smoke detection & LDO verification cleanly in <2s)
- `smokecheck --version`

---

## 5. W1 Acceptance Gate
1. `python -X utf8 -m pip install -e D:\smokecheck --no-build-isolation --no-deps` succeeds cleanly.
2. `smokecheck --version` works.
3. `python -X utf8 -m unittest discover -s D:\smokecheck\tests -v` 100% PASS.
4. Real CLI verification on bundled `examples/`:
   - `smokecheck audit examples/smoke-board-bad.json` -> exits `1`, prints exact physics formulas catching all 6 rule classes;
   - `smokecheck audit examples/clean-board-good.json` -> exits `0`;
   - `smokecheck ldo --spec examples/ldo_spec_target.json --dc-csv examples/ldo_dc_pass.csv --ac-csv examples/ldo_ac_pass.csv` -> exits `0`;
   - `smokecheck ldo` with failing LDO CSV -> exits `1`.
5. Independent read-only red-team review clears all P0 defects.
