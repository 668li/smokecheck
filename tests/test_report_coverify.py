"""Tests for the dual-column interactive coverify HTML report."""

from __future__ import annotations

import ast
import re
import sys
import unittest

from tests.support import EXAMPLES, SRC, TmpMixin

if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from smokecheck.ir.findings import CoVerifyResult, CrossLayerFinding, ProofWitness
from smokecheck.report_coverify import render_coverify_report, write_coverify_report
from smokecheck.verifiers import run_coverify_with_context


class ReportCoverifyTests(TmpMixin, unittest.TestCase):
    def test_render_with_real_board_and_xss_escaping(self) -> None:
        ex = EXAMPLES / 'coverify-stm32-bad'
        res, board, fw = run_coverify_with_context(
            ex / 'root.kicad_sch',
            ex / 'firmware.ioc',
            smt=True,
            smt_backend='auto',
        )
        html_text = render_coverify_report(
            res,
            board=board,
            fw=fw,
            fw_path=ex / 'firmware.ioc',
            title='<script>alert(1)</script>',
        )
        self.assertIn('<!DOCTYPE html>', html_text)
        self.assertNotIn('<script>alert(1)</script>', html_text)
        self.assertIn('&lt;script&gt;alert(1)&lt;/script&gt;', html_text)
        self.assertIn('data-pin="PB6"', html_text)
        self.assertIn('data-loc="firmware.ioc:', html_text)
        self.assertIn('Proof Witness', html_text)
        self.assertIn('4-State Assignment', html_text)
        # Zero external network URLs allowed in offline report.
        self.assertIsNone(re.search(r'<(?:script|link)\b[^>]+https?://', html_text, re.I))

        out = write_coverify_report(self.tmp / 'out.html', html_text)
        self.assertTrue(out.is_file())
        self.assertGreater(out.stat().st_size, 2000)

    def test_render_without_board_or_fw_objects(self) -> None:
        finding = CrossLayerFinding(
            component_id='U1',
            pin_name='PB6',
            net_name='I2C1_SCL',
            rule='FW_HW_PP_CONTENTION',
            severity='SMOKE',
            hw_loc='root.kicad_sch:U1.PB6',
            fw_loc='firmware.ioc:3',
            silicon_fact='STM32F405RG PB6',
            formula='5.0V > 3.6V',
            message='Push-pull output against 5V pull-up',
            fix='Switch PB6 to OUTPUT_OD',
            witness=ProofWitness(
                hw_evidence='R1 4k7 to +5V',
                fw_evidence='OUTPUT_PP at firmware.ioc:3',
                silicon_evidence='VDD=3.3V',
                state_assignment={'Active': 'VDD=3.3V, V_pin=5.0V -> CONTENTION'},
                calculation='5.0V > 3.6V',
            ),
        )
        res = CoVerifyResult(
            findings=[finding],
            board_summary={'name': 'fallback-board', 'rails': {'+3V3': 3.3, '+5V': 5.0}},
            firmware_summary={'mcu_target': 'STM32F405RGT6'},
            smt_backend='builtin',
        )
        html_text = render_coverify_report(res)
        self.assertIn('fallback-board', html_text)
        self.assertIn('FW_HW_PP_CONTENTION', html_text)
        self.assertIn('Active', html_text)

    def test_inconclusive_empty_box_message(self) -> None:
        res = CoVerifyResult(matched_pin_count=0, inconclusive=True, smt_backend='none')
        html_text = render_coverify_report(res)
        self.assertIn('INCONCLUSIVE', html_text)
        self.assertIn('0 configured MCU/firmware pin pairs matched', html_text)
        self.assertNotIn('Board and firmware agree', html_text)

    def test_stdlib_only_imports(self) -> None:
        stdlib = sys.stdlib_module_names
        src = (SRC / 'smokecheck/report_coverify.py').read_text(encoding='utf-8')
        tree = ast.parse(src, filename='report_coverify.py')
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    self.assertIn(alias.name.split('.')[0], stdlib)
            elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
                top = node.module.split('.')[0]
                if top != 'smokecheck':
                    self.assertIn(top, stdlib)


if __name__ == '__main__':
    unittest.main()
