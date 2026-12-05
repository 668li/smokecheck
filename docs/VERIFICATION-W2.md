# W2 verification log (2026-12-04)

Environment: Windows 11, Python 3.12.

## 1. Full unittest suite

Command:

```text
python -X utf8 -m unittest discover -s tests -v
```

Result: **140 tests, OK** (latest run `Ran 140 tests in 8.967s`; timing varies with machine load). The 19 tests added after the first red-team round live in `tests/test_real_board_regressions.py`.

Coverage added in W2:

- `tests/test_kicad_parser.py`: S-expression parsing, malformed input, value parsers, demo board extraction, pin/net mapping, params handling, KiCad rotation matrix.
- `tests/test_report_html.py`: summary/finding rendering, HTML escaping, power tree, LDO table, notes, file writing.
- `tests/test_cli.py`: `.kicad_sch` audit, `report` command, report exit codes, exit-code cases.

## 2. Demo schematic (synthetic KiCad 9 fixture)

Command:

```text
python -X utf8 -m smokecheck audit examples/power-tree-demo.kicad_sch --params examples/power-tree-demo.params.json
```

Result: `rc=1`, six SMOKE findings:

- `MAGIC_SMOKE_THERMAL` @ U1 (AMS1117-3.3, 12 V -> 3.3 V, 0.5 A, Tj = 286 °C)
- `LDO_ESR_UNSTABLE` @ U1 (C_OUT ESR 0.01 Ω < 0.3 Ω)
- `VOLTAGE_DOMAIN_CLASH` @ IO_SENSOR_TX (5 V -> 3.6 V input)
- `I2C_PULLUP_ERROR` @ I2C_1.SCL (missing pull-up)
- `USBC_CC_MISSING` @ J1.CC2 (missing 5.1 kΩ pull-down)
- `CAP_DERATING_LOW` @ C_BULK (6.3 V rated on 12 V rail)

## 3. Real open-source board sample

Sample: `esp-rust-board.kicad_sch` from `https://github.com/esp-rs/esp-rust-board` (`hardware/esp-rust-board/esp-rust-board.kicad_sch`, commit `efe1e8ad5c6dbc23b4365fef35af27545bc1381d`, file size 366,745 bytes). The file was downloaded to a temporary directory and **not redistributed** (repository license is not declared as a standard SPDX license).

Measured on 2026-12-04:

- `load_kicad_design()` parse + convert: **0.070 s** (latest; earlier run 0.095 s)
- Extracted: 115 symbols, 55 components, 248 wires, 3 power rails (`+3V3`, `VBUS`, `+5V`), 11 capacitors, 1 USB-C port
- `audit_design()`: 0 findings (board has no LDO with recognised pins; buck converter SY8088 correctly not treated as an LDO)
- HTML report: `render_report()` **< 0.001 s**, 10,351 bytes, written to temp file successfully

Note: the board uses a buck converter rather than an LDO, so it validates parser/report robustness, not the LDO thermal path. The synthetic `power-tree-demo.kicad_sch` covers the LDO path.

## 4. Hardening found by independent probes

The independent review used malformed params, rotated 3-pin symbols, diagonal wires, deep nesting and large flat schematics. Fixed and re-tested in this worktree:

- KiCad rotation matrix corrected (90/270 degrees); a 3-pin LDO rotated 90 degrees now maps GND/OUT/IN to the same coordinates as KiCad's `TRANSFORM(0,1,-1,0)`.
- Point-on-segment now handles diagonal wires, not only horizontal/vertical ones.
- Malformed params shapes produce `InputError` / exit 2 instead of `TypeError`; null optional fields no longer crash.
- `report` returns 1 when an embedded LDO spec fails, and rejects `--dc-csv`/`--ac-csv` without `--spec`.
- Deeply nested malformed input no longer triggers `RecursionError` while formatting an error; 4,000-wire flat schematic parse dropped from 5.5 s to 0.35 s with a uniform-grid lookup.
- Wheel build + `pip install --target` into an empty directory: `smokecheck demo` ran all four steps and exited `0` (examples are now package data under `smokecheck/examples/`).
- A recognised LDO without required params now yields a `SMOKE` `EXTRACTION_INCOMPLETE` finding and exit `1` instead of a false PASS; `report`'s overall banner also turns FAIL when an embedded LDO spec fails.

## 5. Independent red-team review (parser changes)

Read-only review with no shared context, run on the 59-board corpus. Verdict: REVISE.

Blocking (P0), each reproduced by the author before fixing:

- `3V3_IO`-style rail names lost their voltage (suffix table dropped `IO`).
- A field carrying two different voltages (`4.7uF 2V5-25V`) was read as the first one — a false `CAP_DERATING_LOW` risk.
- `V24` / `V48` / `V00` were read as 2.4 V / 4.8 V / 0.0 V from the uppercase `V` + two digits.

Non-blocking (P1) also fixed: `104M` part codes read as 104000 uF; the three `PWR_FLAG` tests also passed on the pre-fix code; 21 provenance claims in test comments were not backed by the corpus.

All fixed items are pinned by tests in `tests/test_real_board_regressions.py`. A second review round was started, stopped when its session ended and produced no report; it was not restarted (one review round, then wrap up).

Still open (logged, not fixed): voltage ratings written with a unit suffix (`25VDC`, `1kV`, `275VAC`) are not read; 19 corpus capacitors carry a rating in a custom `Rating` property the parser does not read.
