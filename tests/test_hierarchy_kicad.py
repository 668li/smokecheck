"""Tests for multi-page KiCad hierarchy, extends inheritance, DNP, and BoardIR."""

from __future__ import annotations

import ast
import sys
import unittest

from tests.support import SRC, TmpMixin

if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from smokecheck.ir.board_ir import extract_board_ir
from smokecheck.kicad_parser import kicad_to_design, load_schematic


class HierarchyKicadTests(TmpMixin, unittest.TestCase):
    def test_hierarchical_sheets_scoping_and_dnp(self) -> None:
        root_sch = self.write(
            'root.kicad_sch',
            '''(kicad_sch (version 20240108) (generator eeschema)
  (lib_symbols
    (symbol "power:+3V3" (power)
      (pin_names (offset 0))
      (symbol "+3V3_0_1"
        (pin power_in line (at 0 0 90) (length 0) (name "+3V3" (effects (font (size 1 1)))) (number "1" (effects (font (size 1 1)))))
      )
    )
    (symbol "power:+5V" (power)
      (pin_names (offset 0))
      (symbol "+5V_0_1"
        (pin power_in line (at 0 0 90) (length 0) (name "+5V" (effects (font (size 1 1)))) (number "1" (effects (font (size 1 1)))))
      )
    )
    (symbol "power:GND" (power)
      (pin_names (offset 0))
      (symbol "GND_0_1"
        (pin power_in line (at 0 0 90) (length 0) (name "GND" (effects (font (size 1 1)))) (number "1" (effects (font (size 1 1)))))
      )
    )
    (symbol "Device:R"
      (symbol "R_0_1"
        (pin passive line (at 0 2.54 270) (length 1.27) (name "~" (effects (font (size 1 1)))) (number "1" (effects (font (size 1 1)))))
        (pin passive line (at 0 -2.54 90) (length 1.27) (name "~" (effects (font (size 1 1)))) (number "2" (effects (font (size 1 1)))))
      )
    )
    (symbol "Device:R_Small"
      (extends "Device:R")
    )
    (symbol "Device:C"
      (symbol "C_0_1"
        (pin passive line (at 0 2.54 270) (length 1.27) (name "~" (effects (font (size 1 1)))) (number "1" (effects (font (size 1 1)))))
        (pin passive line (at 0 -2.54 90) (length 1.27) (name "~" (effects (font (size 1 1)))) (number "2" (effects (font (size 1 1)))))
      )
    )
    (symbol "MCU_ST_STM32F4:STM32F405RGTx"
      (symbol "STM32F405RGTx_1_1"
        (pin power_in line (at 0 0 0) (length 2.54) (name "VDD" (effects (font (size 1 1)))) (number "1" (effects (font (size 1 1)))))
        (pin power_in line (at 0 -2.54 0) (length 2.54) (name "VSS" (effects (font (size 1 1)))) (number "2" (effects (font (size 1 1)))))
        (pin bidirectional line (at 0 -5.08 0) (length 2.54) (name "PB6" (effects (font (size 1 1)))) (number "58" (effects (font (size 1 1)))))
        (pin bidirectional line (at 0 -7.62 0) (length 2.54) (name "PB7" (effects (font (size 1 1)))) (number "59" (effects (font (size 1 1)))))
        (pin bidirectional line (at 0 -10.16 0) (length 2.54) (name "PA0" (effects (font (size 1 1)))) (number "14" (effects (font (size 1 1)))))
        (pin output line (at 0 -12.70 0) (length 2.54) (name "PA4" (effects (font (size 1 1)))) (number "20" (effects (font (size 1 1)))))
        (pin input line (at 0 -15.24 0) (length 2.54) (name "PH0" (effects (font (size 1 1)))) (number "5" (effects (font (size 1 1)))))
      )
    )
  )
  (symbol (lib_id "MCU_ST_STM32F4:STM32F405RGTx") (at 0 0 0) (unit 1)
    (property "Reference" "U1") (property "Value" "STM32F405RGT6") (property "Footprint" "Package_QFP:LQFP-64")
  )
  (symbol (lib_id "power:+3V3") (at 0 0 0) (unit 1) (property "Reference" "#PWR01") (property "Value" "+3V3"))
  (symbol (lib_id "power:GND") (at 0 2.54 0) (unit 1) (property "Reference" "#PWR02") (property "Value" "GND"))

  (wire (pts (xy 0 5.08) (xy 20 5.08)))
  (wire (pts (xy 0 7.62) (xy 20 7.62)))
  (label "LOCAL_SIG" (at 10 10.16 0))
  (wire (pts (xy 0 10.16) (xy 10 10.16)))
  (global_label "G_BUS" (at 10 12.70 0))
  (wire (pts (xy 0 12.70) (xy 10 12.70)))
  (wire (pts (xy 0 15.24) (xy 20 15.24)))

  (sheet (at 20 0) (size 20 20) (uuid "sub-uuid-1")
    (property "Sheetname" "Sensors")
    (property "Sheetfile" "sensors.kicad_sch")
    (pin "H_SCL" input (at 20 5.08 180))
    (pin "H_SDA" input (at 20 7.62 180))
    (pin "H_OSC" input (at 20 15.24 180))
  )
)''',
        )

        self.write(
            'sensors.kicad_sch',
            '''(kicad_sch (version 20240108) (generator eeschema)
  (lib_symbols
    (symbol "power:+5V" (power)
      (pin_names (offset 0))
      (symbol "+5V_0_1"
        (pin power_in line (at 0 0 90) (length 0) (name "+5V" (effects (font (size 1 1)))) (number "1" (effects (font (size 1 1)))))
      )
    )
    (symbol "power:GND" (power)
      (pin_names (offset 0))
      (symbol "GND_0_1"
        (pin power_in line (at 0 0 90) (length 0) (name "GND" (effects (font (size 1 1)))) (number "1" (effects (font (size 1 1)))))
      )
    )
    (symbol "Device:R"
      (symbol "R_0_1"
        (pin passive line (at 0 2.54 270) (length 1.27) (name "~" (effects (font (size 1 1)))) (number "1" (effects (font (size 1 1)))))
        (pin passive line (at 0 -2.54 90) (length 1.27) (name "~" (effects (font (size 1 1)))) (number "2" (effects (font (size 1 1)))))
      )
    )
    (symbol "Device:R_Small"
      (extends "Device:R")
    )
    (symbol "Device:C"
      (symbol "C_0_1"
        (pin passive line (at 0 2.54 270) (length 1.27) (name "~" (effects (font (size 1 1)))) (number "1" (effects (font (size 1 1)))))
        (pin passive line (at 0 -2.54 90) (length 1.27) (name "~" (effects (font (size 1 1)))) (number "2" (effects (font (size 1 1)))))
      )
    )
    (symbol "Device:Crystal"
      (symbol "Crystal_0_1"
        (pin passive line (at 0 0 0) (length 0) (name "1" (effects (font (size 1 1)))) (number "1" (effects (font (size 1 1)))))
        (pin passive line (at 2.54 0 0) (length 0) (name "2" (effects (font (size 1 1)))) (number "2" (effects (font (size 1 1)))))
      )
    )
    (symbol "Sensor:MPU6050"
      (symbol "MPU6050_0_1"
        (pin bidirectional line (at 0 0 0) (length 0) (name "SCL" (effects (font (size 1 1)))) (number "23" (effects (font (size 1 1)))))
        (pin bidirectional line (at 0 -2.54 0) (length 0) (name "SDA" (effects (font (size 1 1)))) (number "24" (effects (font (size 1 1)))))
        (pin input line (at 0 -5.08 0) (length 0) (name "AD0" (effects (font (size 1 1)))) (number "9" (effects (font (size 1 1)))))
      )
    )
  )
  (hierarchical_label "H_SCL" (at 0 0 0))
  (wire (pts (xy 0 0) (xy 20 0)))
  (hierarchical_label "H_SDA" (at 0 2.54 0))
  (wire (pts (xy 0 2.54) (xy 20 2.54)))
  (hierarchical_label "H_OSC" (at 0 5.08 0))
  (wire (pts (xy 0 5.08) (xy 10 5.08)))
  (symbol (lib_id "Device:Crystal") (at 10 5.08 0) (unit 1)
    (property "Reference" "Y1") (property "Value" "8MHz")
  )
  (symbol (lib_id "Sensor:MPU6050") (at 20 0 0) (unit 1)
    (property "Reference" "U2") (property "Value" "MPU6050")
  )
  (symbol (lib_id "power:GND") (at 20 5.08 0) (unit 1)
    (property "Reference" "#PWR10") (property "Value" "GND")
  )
  (symbol (lib_id "power:+5V") (at 10 -10.16 0) (unit 1)
    (property "Reference" "#PWR11") (property "Value" "+5V")
  )
  (wire (pts (xy 10 0) (xy 10 -2.54)))
  (wire (pts (xy 10 -7.62) (xy 10 -10.16)))
  (symbol (lib_id "Device:R_Small") (at 10 -5.08 0) (unit 1)
    (property "Reference" "R1") (property "Value" "4k7")
  )
  (wire (pts (xy 15 2.54) (xy 15 -2.54)))
  (wire (pts (xy 15 -7.62) (xy 15 -10.16)))
  (wire (pts (xy 10 -10.16) (xy 15 -10.16)))
  (symbol (lib_id "Device:R_Small") (at 15 -5.08 0) (unit 1)
    (dnp yes)
    (property "Reference" "R2") (property "Value" "4k7")
  )
  (wire (pts (xy 5 2.54) (xy 5 5.08)))
  (wire (pts (xy 5 10.16) (xy 20 10.16)))
  (wire (pts (xy 20 10.16) (xy 20 5.08)))
  (symbol (lib_id "Device:C") (at 5 7.62 0) (unit 1)
    (property "Reference" "C10") (property "Value" "100nF")
  )
  (label "LOCAL_SIG" (at 40 40 0))
  (wire (pts (xy 40 40) (xy 40 42.46)))
  (global_label "G_BUS" (at 40 50 0))
  (wire (pts (xy 40 47.54) (xy 40 50)))
  (symbol (lib_id "Device:R") (at 40 45 0) (unit 1)
    (property "Reference" "R99") (property "Value" "1k")
  )
)''',
        )

        sch = load_schematic(root_sch)
        self.assertEqual(sch.sheet_count, 2)

        board = extract_board_ir(root_sch)
        self.assertEqual(board.sheet_count, 2)
        self.assertEqual(len(board.mcus), 1)
        mcu = board.mcus[0]
        self.assertEqual(mcu.ref, 'U1')
        self.assertIsNotNone(mcu.silicon_spec)

        pb6 = mcu.pin_contexts['PB6']
        self.assertEqual(pb6.ext_pullup_ref, 'R1')
        self.assertAlmostEqual(pb6.ext_pullup_ohm or 0.0, 4700.0)
        self.assertAlmostEqual(pb6.ext_pullup_rail_v or 0.0, 5.0)
        self.assertEqual(pb6.hardware_i2c_addr_7bit, 0x68)

        # R2 on PB7 is marked (dnp yes), so PB7 must have NO pull-up!
        pb7 = mcu.pin_contexts['PB7']
        self.assertIsNone(pb7.ext_pullup_ref)
        self.assertAlmostEqual(pb7.shunt_cap_pf or 0.0, 100000.0)

        # Crystal on hierarchical sheet attached to PH0
        ph0 = mcu.pin_contexts['PH0']
        self.assertAlmostEqual(ph0.crystal_freq_hz or 0.0, 8_000_000.0)
        self.assertFalse(ph0.crystal_dnp)

        # Sheet-local label isolation: root PA0 and child R99 pin 2 share name LOCAL_SIG?
        # Root PA0 is on LOCAL_SIG, child R99 pin 1 is on child LOCAL_SIG; they must NOT share the same net!
        pa0 = mcu.pin_contexts['PA0']
        r99 = next(c for c in board.components if c.ref == 'R99')
        self.assertNotEqual(pa0.net_name, r99.pins[0].net)

        # Global label G_BUS connects across sheets: PA4 and R99 pin 2 share the same net!
        pa4 = mcu.pin_contexts['PA4']
        self.assertEqual(pa4.net_name, r99.pins[1].net)

        # kicad_to_design skips DNP R2 when collecting I2C buses
        design = kicad_to_design(sch)
        self.assertIn('+5V', design['rails'])

    def test_pcb_footprint_meta_dnp_overrides_schematic(self) -> None:
        from smokecheck.parsers.kicad_pcb import PcbFootprintMeta
        sch = self.write(
            'b.kicad_sch',
            '''(kicad_sch (version 20240108) (generator eeschema)
  (lib_symbols
    (symbol "power:+5V" (power) (symbol "+5V_0_1" (pin power_in line (at 0 0 90) (length 0) (name "+5V" (effects (font (size 1 1)))) (number "1" (effects (font (size 1 1)))))))
    (symbol "Device:R" (symbol "R_0_1" (pin passive line (at 0 2.54 270) (length 1.27) (name "~" (effects (font (size 1 1)))) (number "1" (effects (font (size 1 1))))) (pin passive line (at 0 -2.54 90) (length 1.27) (name "~" (effects (font (size 1 1)))) (number "2" (effects (font (size 1 1)))))))
    (symbol "MCU_ST_STM32F4:STM32F405RGTx" (symbol "STM32F405RGTx_1_1" (pin bidirectional line (at 0 0 0) (length 2.54) (name "PB6" (effects (font (size 1 1)))) (number "58" (effects (font (size 1 1)))))))
  )
  (symbol (lib_id "MCU_ST_STM32F4:STM32F405RGTx") (at 0 0 0) (unit 1) (property "Reference" "U1") (property "Value" "STM32F405RGT6"))
  (wire (pts (xy 0 0) (xy 10 0)))
  (symbol (lib_id "Device:R") (at 10 -2.54 0) (unit 1) (property "Reference" "R1") (property "Value" "4k7"))
  (symbol (lib_id "power:+5V") (at 10 -5.08 0) (unit 1) (property "Reference" "#PWR01") (property "Value" "+5V"))
)''',
        )
        pcb_meta = {
            'R1': PcbFootprintMeta(
                reference='R1', value='4k7', footprint='R_0603',
                is_dnp=True, dnp_source='pcb_attr_dnp', lcsc='C23162',
                mpn='RC0603', rating='50V', exclude_from_bom=True,
            )
        }
        board = extract_board_ir(sch, pcb_meta=pcb_meta)
        r1 = next(c for c in board.components if c.ref == 'R1')
        self.assertTrue(r1.is_dnp)
        self.assertEqual(r1.lcsc, 'C23162')
        self.assertIsNone(board.mcus[0].pin_contexts['PB6'].ext_pullup_ref)

    def test_eagle_hash_power_symbol_recognized(self) -> None:
        sch = self.write(
            'eagle.kicad_sch',
            '''(kicad_sch (version 20240108) (generator eeschema)
  (lib_symbols
    (symbol "elements:+3V3" (pin_names (offset 0))
      (symbol "+3V3_0_1" (pin power_in line (at 0 0 90) (length 0) (name "+3V3" (effects (font (size 1 1)))) (number "1" (effects (font (size 1 1))))))
    )
    (symbol "Device:R" (symbol "R_0_1" (pin passive line (at 0 2.54 270) (length 1.27) (name "~" (effects (font (size 1 1)))) (number "1" (effects (font (size 1 1))))) (pin passive line (at 0 -2.54 90) (length 1.27) (name "~" (effects (font (size 1 1)))) (number "2" (effects (font (size 1 1)))))))
    (symbol "MCU_ST_STM32F4:STM32F405RGTx" (symbol "STM32F405RGTx_1_1" (pin bidirectional line (at 0 0 0) (length 2.54) (name "PB6" (effects (font (size 1 1)))) (number "58" (effects (font (size 1 1)))))))
  )
  (symbol (lib_id "MCU_ST_STM32F4:STM32F405RGTx") (at 0 0 0) (unit 1) (property "Reference" "U1") (property "Value" "STM32F405RGT6"))
  (wire (pts (xy 0 0) (xy 10 0)))
  (symbol (lib_id "Device:R") (at 10 -2.54 0) (unit 1) (property "Reference" "R5") (property "Value" "2k2"))
  (symbol (lib_id "elements:+3V3") (at 10 -5.08 0) (unit 1) (property "Reference" "#+3V07") (property "Value" "+3V3"))
)''',
        )
        board = extract_board_ir(sch)
        self.assertIn('+3V3', board.rails)
        pb6 = board.mcus[0].pin_contexts['PB6']
        self.assertEqual(pb6.ext_pullup_ref, 'R5')
        self.assertAlmostEqual(pb6.ext_pullup_rail_v or 0.0, 3.3)

    def test_cycle_and_missing_sheet_guard(self) -> None:
        a = self.write(
            'a.kicad_sch',
            '''(kicad_sch (version 20240108) (generator eeschema)
  (sheet (at 0 0) (size 10 10) (property "Sheetname" "B") (property "Sheetfile" "b.kicad_sch"))
  (sheet (at 20 0) (size 10 10) (property "Sheetname" "Missing") (property "Sheetfile" "missing.kicad_sch"))
)''',
        )
        self.write(
            'b.kicad_sch',
            '''(kicad_sch (version 20240108) (generator eeschema)
  (sheet (at 0 0) (size 10 10) (property "Sheetname" "A") (property "Sheetfile" "a.kicad_sch"))
)''',
        )
        sch = load_schematic(a)
        self.assertGreaterEqual(len(sch.hierarchy_notes), 2)
        self.assertTrue(any('UNSUPPORTED_HIERARCHY' in n or 'cycle' in n.lower() for n in sch.hierarchy_notes))

    def test_stdlib_only_imports(self) -> None:
        stdlib = sys.stdlib_module_names
        for rel in (
            'smokecheck/kicad_parser.py',
            'smokecheck/parsers/__init__.py',
            'smokecheck/parsers/kicad_sch.py',
            'smokecheck/ir/board_ir.py',
        ):
            src = (SRC / rel).read_text(encoding='utf-8')
            tree = ast.parse(src, filename=rel)
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    for alias in node.names:
                        top = alias.name.split('.')[0]
                        self.assertIn(top, stdlib, f'{rel} imports {top}')
                elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
                    top = node.module.split('.')[0]
                    if top != 'smokecheck':
                        self.assertIn(top, stdlib, f'{rel} imports {top}')

    def test_multi_unit_mcu_merge_and_xiao_pin_aliases(self) -> None:
        multi = self.write(
            'multi_unit.kicad_sch',
            '''(kicad_sch (version 20240108) (generator eeschema)
  (lib_symbols
    (symbol "power:+3.3V" (pin_names (offset 0)) (property "Reference" "#PWR") (property "Value" "+3.3V")
      (symbol "+3.3V_0_1" (pin power_in line (at 0 0 90) (length 0) (name "+3.3V" (effects (font (size 1 1)))) (number "1" (effects (font (size 1 1))))))
    )
    (symbol "MCU:STM32H743"
      (symbol "STM32H743_1_1" (pin power_in line (at 0 0 0) (length 2.54) (name "VDD" (effects (font (size 1 1)))) (number "11" (effects (font (size 1 1))))))
      (symbol "STM32H743_2_1" (pin bidirectional line (at 0 0 0) (length 2.54) (name "PA1" (effects (font (size 1 1)))) (number "24" (effects (font (size 1 1))))))
    )
    (symbol "Seeed:XIAO_ESP32C3"
      (symbol "XIAO_ESP32C3_1_1"
        (pin power_in line (at 0 0 0) (length 2.54) (name "3V3" (effects (font (size 1 1)))) (number "12" (effects (font (size 1 1)))))
        (pin bidirectional line (at 0 -2.54 0) (length 2.54) (name "D4" (effects (font (size 1 1)))) (number "5" (effects (font (size 1 1)))))
        (pin bidirectional line (at 0 -5.08 0) (length 2.54) (name "D9" (effects (font (size 1 1)))) (number "10" (effects (font (size 1 1)))))
      )
    )
  )
  (symbol (lib_id "MCU:STM32H743") (at 0 0 0) (unit 1) (property "Reference" "U1") (property "Value" "STM32H743VIT6"))
  (symbol (lib_id "MCU:STM32H743") (at 30 0 0) (unit 2) (property "Reference" "U1") (property "Value" "STM32H743VIT6"))
  (symbol (lib_id "power:+3.3V") (at -2.54 0 0) (unit 1) (property "Reference" "#PWR1") (property "Value" "+3.3V"))
  (wire (pts (xy -2.54 0) (xy 0 0)))
  (symbol (lib_id "Seeed:XIAO_ESP32C3") (at 60 0 0) (unit 1) (property "Reference" "U2") (property "Value" "XIAO ESP32-C3"))
  (symbol (lib_id "power:+3.3V") (at 57.46 0 0) (unit 1) (property "Reference" "#PWR2") (property "Value" "+3.3V"))
  (wire (pts (xy 57.46 0) (xy 60 0)))
)''',
        )
        board = extract_board_ir(multi)
        u1 = next(m for m in board.mcus if m.ref == 'U1')
        self.assertIn('PA1', u1.pin_contexts)
        self.assertAlmostEqual(u1.pin_contexts['PA1'].vdd_domain_v or 0.0, 3.3)
        u2 = next(m for m in board.mcus if m.ref == 'U2')
        self.assertIn('GPIO6', u2.pin_contexts)
        self.assertIn('GPIO9', u2.pin_contexts)
        self.assertIn('D4', u2.pin_contexts)
        self.assertNotIn('3V3', u2.pin_contexts)
        self.assertNotIn('5V', u2.pin_contexts)

    def test_multi_unit_resistor_network_not_collapsed(self) -> None:
        from smokecheck.ir.board_ir import ComponentIR, PinIR, _merge_multi_unit_components
        r_units = [
            ComponentIR(ref='RN1', value='10k', pins=[PinIR('1', '~', 'passive', 'A'), PinIR('8', '~', 'passive', 'GND')]),
            ComponentIR(ref='RN1', value='10k', pins=[PinIR('2', '~', 'passive', 'B'), PinIR('7', '~', 'passive', 'GND')]),
        ]
        merged = _merge_multi_unit_components(r_units)
        self.assertEqual(len(merged), 2)


if __name__ == '__main__':
    unittest.main()
