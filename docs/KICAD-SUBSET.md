# KiCad `.kicad_sch` subset supported by SmokeCheck

SmokeCheck reads KiCad 6/7/8/9 schematic files directly with a small pure-Python
S-expression parser. It does **not** need KiCad, `kicad-cli`, or any third-party
Python package.

## What is extracted

| Object | Extracted fields |
|---|---|
| Symbol instance | `lib_id`, reference, value, footprint, position, rotation, mirror |
| Library symbol | pin numbers, pin names, electrical type, pin positions |
| Wire / junction | segment endpoints and junction points |
| Labels | local, global and hierarchical label text and position |
| Power symbols | net name and inferred rail voltage (`+3V3`, `+5V`, `VBUS`, `GND`, ...) |

Connectivity is rebuilt from geometry: wire endpoints, pin connection points,
junctions and labels are merged when they coincide (or when a label/pin sits on a
wire segment, including diagonal segments). Nets with the same power-symbol name
or label name are merged.

## What is inferred automatically

- **Rails** from power symbols and power-like net names (`+12V`, `3V3`, `VBUS`, ...).
- **LDO candidates** from common part names (`AMS1117`, `LM1117`, `AP2112`,
  `MIC5205`, `MCP1700`, `TLV7xxx`, `XC6206`, ...) or `Regulator_Linear` library
  symbols, with `IN`/`OUT`/`GND` pins resolved by pin name.
- **Capacitors** from `C*` references: capacitance and voltage rating parsed from
  values like `10uF 16V` or `22pF/50V`.
- **I2C pull-ups** from `SDA`/`SCL` label pairs and resistors to a rail.
- **USB-C sink CC pull-downs** from `CC1`/`CC2` pins and resistors to `GND`.

## What needs a params sidecar

A schematic does not carry operating conditions. Supply them in a JSON file and
pass `--params`:

```json
{
  "ambient_c": 25.0,
  "rails": {
    "VCC": 5.0
  },
  "ldo_params": {
    "U1": {
      "iout_a": 0.5,
      "v_do_v": 1.1,
      "theta_ja_c_per_w": 60.0,
      "esr_min_ohm": 0.3,
      "esr_max_ohm": 22.0,
      "cout_cap_id": "C_OUT"
    }
  },
  "capacitor_params": {
    "C_OUT": {"esr_ohm": 0.01}
  },
  "i2c_params": {
    "I2C_1": {"mode": "fast", "bus_cap_pf": 120.0}
  },
  "extra": {
    "io_links": [
      {"id": "IO1", "v_drv_v": 5.0, "v_io_max_v": 3.6, "series_resistor_ohm": 0}
    ]
  }
}
```

`extra` may contain any of `io_links`, `i2c_buses`, `usb_c_ports`,
`capacitors`, `ldos`; those entries are appended to the extracted design.

If the parser recognises an LDO but required operating fields (`iout_a`,
`v_do_v`, `theta_ja_c_per_w`, plus missing rail voltages) are absent, the audit
reports a `SMOKE` `EXTRACTION_INCOMPLETE` finding instead of silently passing.

## Deliberate limits

- Hierarchical sheets are not followed; each `.kicad_sch` is parsed standalone.
- Bus wires and bus entries are ignored.
- Library symbols using `extends` inheritance are not resolved.
- Transformations support rotation and `mirror x` / `mirror y`; unusual nested
  transforms are best treated as unverified.
- Names such as `VCC`, `VIN` or `+BATT` have no universal voltage; add an
  explicit rail or params entry when they matter.

Run `smokecheck audit board.kicad_sch --params board.params.json --json` to see
what was extracted. Any skipped item is listed under `notes`.
