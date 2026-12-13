"""Tests for `.kicad_pcb` and BOM CSV metadata/DNP readers."""

from __future__ import annotations

import os
import sys
import unittest
from pathlib import Path

from tests.support import SRC, TmpMixin

if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from smokecheck.parsers.kicad_pcb import (
    find_sibling_bom,
    find_sibling_pcb,
    parse_bom_csv,
    parse_kicad_pcb,
)
from smokecheck.physics import InputError

GATE0 = Path(os.environ.get('SMOKECHECK_GATE0', r'D:\tmp\smokecheck-v1\gate0-repos'))


class KicadPcbTests(TmpMixin, unittest.TestCase):
    def test_kicad8_and_kicad6_footprints_dnp_and_props(self) -> None:
        pcb = self.write(
            'board.kicad_pcb',
            '''(kicad_pcb (version 20240108) (generator pcbnew)
  (footprint "Resistor_SMD:R_0603"
    (property "Reference" "R1")
    (property "Value" "4k7")
    (property "LCSC" "C23162")
    (property "MPN" "RC0603FR-074K7L")
    (property "Rating" "50V")
    (attr smd)
  )
  (footprint "Resistor_SMD:R_0603"
    (property "Reference" "R2")
    (property "Value" "4k7")
    (attr smd dnp)
  )
  (footprint "Capacitor_SMD:C_0603"
    (fp_text reference "C5" (at 0 0))
    (fp_text value "100nF_DNP" (at 0 0))
    (attr smd exclude_from_bom)
  )
)''',
        )
        meta = parse_kicad_pcb(pcb)
        self.assertIn('R1', meta)
        self.assertFalse(meta['R1'].is_dnp)
        self.assertEqual(meta['R1'].lcsc, 'C23162')
        self.assertEqual(meta['R1'].mpn, 'RC0603FR-074K7L')
        self.assertEqual(meta['R1'].rating, '50V')

        self.assertTrue(meta['R2'].is_dnp)
        self.assertEqual(meta['R2'].dnp_source, 'pcb_attr_dnp')

        self.assertTrue(meta['C5'].is_dnp)
        self.assertTrue(meta['C5'].exclude_from_bom)

    def test_bom_csv_multi_ref_and_dnp(self) -> None:
        bom = self.write(
            'board-bom.csv',
            'Designator,Comment,Footprint,LCSC Part,DNP\n'
            '"R1, R2",10k,0603,C25804,\n'
            'R3,4k7,0603,C23162,DNP\n',
        )
        meta = parse_bom_csv(bom)
        self.assertFalse(meta['R1'].is_dnp)
        self.assertFalse(meta['R2'].is_dnp)
        self.assertEqual(meta['R1'].lcsc, 'C25804')
        self.assertTrue(meta['R3'].is_dnp)

    def test_sibling_discovery_and_errors(self) -> None:
        sch = self.write('proj.kicad_sch', '(kicad_sch)')
        pcb = self.write('proj.kicad_pcb', '(kicad_pcb (version 20240108))')
        bom = self.write('proj-bom.csv', 'Designator,Value\nR1,1k\n')
        self.assertEqual(find_sibling_pcb(sch), pcb)
        self.assertEqual(find_sibling_bom(sch), bom)

        bad = self.write('bad.kicad_pcb', '(kicad_sch)')
        with self.assertRaises(InputError):
            parse_kicad_pcb(bad)
        with self.assertRaises(InputError):
            parse_kicad_pcb(self.tmp / 'missing.kicad_pcb')

    def test_gate0_real_pcbs_no_crash(self) -> None:
        if not GATE0.is_dir():
            self.skipTest('Gate 0 repos not present')
        pcbs = sorted(GATE0.rglob('*.kicad_pcb'))[:10]
        self.assertGreater(len(pcbs), 0)
        for p in pcbs:
            meta = parse_kicad_pcb(p)
            self.assertIsInstance(meta, dict)

    def test_bom_dni_nm_dnp1_and_board_ir_flag_strings(self) -> None:
        from smokecheck.ir.board_ir import _flag_true
        bom = self.write(
            'dni-bom.csv',
            'Designator,Value,DNP\n'
            'R1,10k DNI,\n'
            'R2,4k7,NM\n'
            'R3,DNP1,\n',
        )
        meta = parse_bom_csv(bom)
        self.assertTrue(meta['R1'].is_dnp)
        self.assertTrue(meta['R2'].is_dnp)
        self.assertFalse(meta['R3'].is_dnp)
        self.assertFalse(_flag_true('no'))
        self.assertFalse(_flag_true('false'))
        self.assertTrue(_flag_true('yes'))


if __name__ == '__main__':
    unittest.main()
