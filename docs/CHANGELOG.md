# Changelog

All notable changes to SmokeCheck are recorded here.

## [Unreleased]

## [1.0.0] - 2026-12-14

### Added

- `smokecheck coverify`: cross-layer hardware × firmware co-verification across `.kicad_sch` schematics + `.kicad_pcb` / BOM `DNP` overrides and firmware intent sources (STM32CubeMX `.ioc`, Zephyr `.dts`/`.overlay`, ESP-IDF `sdkconfig` + C/C++, Arduino `.ino`, STM32 HAL C, and Rust `embassy-stm32` via optional Tree-sitter AST).
- Offline silicon specification database (`1,778` STM32 + `8` ESP32 targets).
- 9 cross-layer rule classes (`FW_HW_*`), hierarchical multi-page schematic parsing, optional Z3 4-state symbolic proving (`Reset -> Boot -> Active -> Sleep`), and Tree-sitter multi-language AST extraction.
- `269` unit & regression tests.
- LDO verification split into the standalone zero-dependency sibling package `ldo-verify` (backward compatibility in `smokecheck ldo` remains intact).
- `parse_voltage_rating()` now supports `DC`/`AC` suffixes and `kV` ratings (`25VDC`, `1kV`, `2.5kV`, `275VAC`), and `_collect_capacitors()` falls back to custom `Rating`/`Voltage`/`Voltage Rating`/`v_rated` symbol properties when `Value` carries no voltage rating.
- Self-contained demo visuals (`docs/assets/smokecheck-demo.gif`, `docs/assets/report-demo.png`) and updated `README.md` badges, HTML report walkthrough, and `v1.0` cross-layer roadmap.
- `.github/workflows/ci.yml` cross-platform CI matrix (`ubuntu-latest`, `windows-latest`; Python `3.10`, `3.12`) and 5 regression tests.

### Fixed

- `_collect_i2c()` now inspects `SDA` and `SCL` pull-ups independently so an `SCL`-only pull-up is preserved when `SDA` is floating.
- `kicad_to_design()` now validates and merges `params["rails"]` (and `params["extra"]["rails"]`) before component extraction.
- `_ldo_voltage_from_value()` now accepts explicit decimal/`V` voltage suffixes (`-3.3`, `-3V3`, `-5V`) and rejects part/package codes (`MCP1700-3302`, `HT7333-1`).
- `report_html.py` now adds `node-smoke` to SVG rail nodes associated with SMOKE capacitor findings.

## [0.2.0] - 2026-12-04

### Added

- `src/smokecheck/kicad_parser.py`: lightweight `.kicad_sch` S-expression parser
  (KiCad 6/7/8/9 subset), geometric net reconstruction, and conversion into the
  SmokeCheck design model.
- `src/smokecheck/report_html.py`: single-file, zero-dependency interactive HTML
  report with inline CSS/SVG/JavaScript, dark mode, severity filters, a power
  tree diagram, extraction notes and optional LDO spec tables.
- `smokecheck report <design.json|design.kicad_sch> [--out report.html]` CLI.
- `--params` sidecar support for operating conditions that a schematic cannot
  express (LDO load current, thermal resistance, ESR, IO voltage domains).
- `examples/power-tree-demo.kicad_sch` and `examples/power-tree-demo.params.json`.
- Bundled examples are also shipped as package data under `smokecheck/examples/`, so `smokecheck demo` works after a wheel install.
- Tests for the KiCad parser, HTML rendering/escaping and the new CLI commands.

### Changed

- `smokecheck audit` now accepts `.kicad_sch` files in addition to design JSON.
- Version bumped to `0.2.0`.

### Fixed

- KiCad 90/270-degree symbol rotation now matches KiCad's screen transform; diagonal wires participate in net reconstruction.
- Malformed params sidecars and deeply nested invalid schematics now fail with `InputError` instead of leaking `TypeError`/`RecursionError`; an LDO recognised without required operating params produces `EXTRACTION_INCOMPLETE` instead of a false PASS.
- `smokecheck report` now exits `1` when an embedded LDO spec fails, rejects sweep CSV flags without `--spec`, and its HTML overall status reflects LDO failures.

### Verified

- Full unittest suite: 140 tests at v0.2.0 release (145 passing after post-audit fixes).
- Real open-source board sample (`esp-rust-board.kicad_sch`, 366,745 bytes):
  parse + convert 0.070 s, report generated successfully.

## [0.1.0] - 2026-12-04

### Added

- Deterministic anti-smoke physics engine with six rule classes:
  `DROPOUT_VIOLATION`, `MAGIC_SMOKE_THERMAL`, `LDO_ESR_UNSTABLE`,
  `VOLTAGE_DOMAIN_CLASH`, `I2C_PULLUP_ERROR`, `USBC_CC_MISSING`,
  `CAP_DERATING_LOW`.
- LDO DC/AC CSV spec verifier (`smokecheck ldo`).
- CLI (`audit`, `ldo`, `demo`) and 92 tests.
