"""CLI tests for `smokecheck coverify`."""

from __future__ import annotations

import importlib.util
import json
import unittest

from tests.support import EXAMPLES, TmpMixin, run_cli

HAVE_Z3 = importlib.util.find_spec('z3') is not None


class CoverifyCliTests(TmpMixin, unittest.TestCase):
    def test_help_and_missing_args(self) -> None:
        res_help = run_cli('coverify', '--help')
        self.assertEqual(res_help.returncode, 0)
        self.assertIn('--smt-backend', res_help.stdout)

        res_no_fw = run_cli('coverify', str(EXAMPLES / 'coverify-stm32-bad' / 'root.kicad_sch'))
        self.assertEqual(res_no_fw.returncode, 2)

        res_missing = run_cli(
            'coverify',
            str(self.tmp / 'nonexistent.kicad_sch'),
            '--fw',
            str(EXAMPLES / 'coverify-stm32-bad' / 'firmware.ioc'),
            '--json',
        )
        self.assertEqual(res_missing.returncode, 2)
        payload = json.loads(res_missing.stdout)
        self.assertEqual(payload['status'], 'ERROR')

    @unittest.skipUnless(HAVE_Z3, 'z3-solver not installed')
    def test_stm32_bad_example_with_z3_and_html(self) -> None:
        ex = EXAMPLES / 'coverify-stm32-bad'
        html_out = self.tmp / 'stm32-bad.html'
        res = run_cli(
            'coverify',
            str(ex / 'root.kicad_sch'),
            '--fw',
            str(ex / 'firmware.ioc'),
            '--smt',
            '--smt-backend',
            'z3',
            '--json',
            '--html',
            str(html_out),
        )
        self.assertEqual(res.returncode, 1, res.stderr)
        data = json.loads(res.stdout)
        self.assertEqual(data['status'], 'FAIL')
        self.assertEqual(data['smt_backend'], 'z3')
        rules = {f['rule'] for f in data['findings']}
        self.assertIn('FW_HW_PP_CONTENTION', rules)
        self.assertIn('FW_HW_DOUBLE_NO_PULLUP', rules)
        self.assertIn('FW_HW_HSE_CLOCK_DRIFT', rules)
        self.assertTrue(html_out.is_file())
        self.assertIn('FW_HW_PP_CONTENTION', html_out.read_text(encoding='utf-8'))

    def test_stm32_good_example_passes_strict(self) -> None:
        ex = EXAMPLES / 'coverify-stm32-good'
        res = run_cli(
            'coverify',
            str(ex / 'root.kicad_sch'),
            '--fw',
            str(ex / 'firmware.ioc'),
            '--smt',
            '--strict',
            '--json',
        )
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
        data = json.loads(res.stdout)
        self.assertEqual(data['status'], 'PASS')
        self.assertEqual(data['smoke_count'], 0)
        self.assertEqual(data['warn_count'], 0)

    def test_esp32_bad_example_catches_bootstrap_and_qspi_cap(self) -> None:
        ex = EXAMPLES / 'coverify-esp32-bad'
        res = run_cli(
            'coverify',
            str(ex / 'board.kicad_sch'),
            '--fw',
            str(ex),
            '--smt',
            '--json',
        )
        self.assertEqual(res.returncode, 1, res.stderr)
        data = json.loads(res.stdout)
        rules = {f['rule'] for f in data['findings']}
        self.assertIn('FW_HW_BOOTSTRAP_BRICK', rules)
        self.assertIn('FW_HW_BUS_CAP_LOAD', rules)


if __name__ == '__main__':
    unittest.main()
