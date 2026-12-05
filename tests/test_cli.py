import contextlib
import io
import json
import unittest

import support
from smokecheck import cli
from support import EXAMPLES, run_cli

DEG = support.DEG
BAD = EXAMPLES / 'smoke-board-bad.json'
GOOD = EXAMPLES / 'clean-board-good.json'
SPEC = EXAMPLES / 'ldo_spec_target.json'


def call(*argv):
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        rc = cli.main([str(a) for a in argv])
    return rc, out.getvalue(), err.getvalue()


class SubprocessCliTests(support.TmpMixin, unittest.TestCase):
    def test_version(self):
        p = run_cli('--version')
        self.assertEqual(p.returncode, 0)
        self.assertEqual(p.stdout.strip(), 'smokecheck 0.2.0')

    def test_audit_bad_board(self):
        p = run_cli('audit', BAD)
        self.assertEqual(p.returncode, 1, p.stderr)
        for rule in ('DROPOUT_VIOLATION', 'MAGIC_SMOKE_THERMAL', 'LDO_ESR_UNSTABLE',
                     'VOLTAGE_DOMAIN_CLASH', 'I2C_PULLUP_ERROR', 'USBC_CC_MISSING', 'CAP_DERATING_LOW'):
            self.assertIn(rule, p.stdout)
        self.assertIn('AMS1117-3.3 @ 12.0V->3.3V, 0.50A: P_D=4.35W, Tj=286.0' + DEG +
                      'C >> 125.0' + DEG + 'C [MAGIC_SMOKE_THERMAL]', p.stdout)
        self.assertNotIn('Traceback', p.stderr)

    def test_audit_good_board(self):
        self.assertEqual(run_cli('audit', GOOD).returncode, 0)
        p = run_cli('audit', GOOD, '--strict', '--strict-derating')
        self.assertEqual(p.returncode, 0, p.stdout)

    def test_audit_json_output(self):
        p = run_cli('audit', BAD, '--json')
        self.assertEqual(p.returncode, 1)
        data = json.loads(p.stdout)
        self.assertEqual(data['status'], 'FAIL')
        self.assertGreater(data['summary']['smoke'], 0)
        first = data['findings'][0]
        for key in ('component_id', 'rule', 'severity', 'formula', 'message', 'fix'):
            self.assertIn(key, first)
        good = json.loads(run_cli('audit', GOOD, '--json').stdout)
        self.assertEqual(good['status'], 'PASS')
        self.assertEqual(good['findings'], [])

    def test_strict_flags_change_exit_code(self):
        warn_only = self.write_json('warn.json', {'capacitors': [{'id': 'C1', 'v_op_v': 10, 'v_rated_v': 12}]})
        self.assertEqual(run_cli('audit', warn_only).returncode, 0)
        self.assertEqual(run_cli('audit', warn_only, '--strict').returncode, 1)
        self.assertEqual(run_cli('audit', warn_only, '--strict-derating').returncode, 1)

    def test_ldo_pass_and_fail(self):
        ok = run_cli('ldo', '--spec', SPEC, '--dc-csv', EXAMPLES / 'ldo_dc_pass.csv',
                     '--ac-csv', EXAMPLES / 'ldo_ac_pass.csv')
        self.assertEqual(ok.returncode, 0, ok.stdout + ok.stderr)
        bad = run_cli('ldo', '--spec', SPEC, '--dc-csv', EXAMPLES / 'ldo_dc_fail.csv',
                      '--ac-csv', EXAMPLES / 'ldo_ac_fail.csv')
        self.assertEqual(bad.returncode, 1, bad.stdout + bad.stderr)
        self.assertIn('FAIL', bad.stdout)
        data = json.loads(run_cli('ldo', '--spec', SPEC, '--dc-csv', EXAMPLES / 'ldo_dc_pass.csv',
                                  '--ac-csv', EXAMPLES / 'ldo_ac_pass.csv', '--json').stdout)
        self.assertEqual(data['status'], 'PASS')
        self.assertEqual(data['summary']['failed'], 0)

    def test_demo_from_any_directory(self):
        p = run_cli('demo', cwd=self.tmp)
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertIn('Demo result: PASS', p.stdout)
        data = json.loads(run_cli('demo', '--json', cwd=self.tmp).stdout)
        self.assertEqual(data['status'], 'PASS')
        self.assertEqual(len(data['steps']), 4)

    def test_audit_kicad_schematic(self):
        demo = EXAMPLES / 'power-tree-demo.kicad_sch'
        params = EXAMPLES / 'power-tree-demo.params.json'
        p = run_cli('audit', demo, '--params', params)
        self.assertEqual(p.returncode, 1, p.stdout + p.stderr)
        for rule in ('MAGIC_SMOKE_THERMAL', 'LDO_ESR_UNSTABLE', 'VOLTAGE_DOMAIN_CLASH',
                     'I2C_PULLUP_ERROR', 'USBC_CC_MISSING', 'CAP_DERATING_LOW'):
            self.assertIn(rule, p.stdout)
        data = json.loads(run_cli('audit', demo, '--params', params, '--json').stdout)
        self.assertEqual(data['status'], 'FAIL')
        self.assertEqual(data['summary']['smoke'], 6)

    def test_audit_kicad_without_params_is_incomplete(self):
        demo = EXAMPLES / 'power-tree-demo.kicad_sch'
        p = run_cli('audit', demo)
        self.assertEqual(p.returncode, 1, p.stdout + p.stderr)
        self.assertIn('EXTRACTION_INCOMPLETE', p.stdout)
        data = json.loads(run_cli('audit', demo, '--json').stdout)
        self.assertEqual(data['status'], 'FAIL')
        self.assertTrue(any(f['rule'] == 'EXTRACTION_INCOMPLETE' for f in data['findings']))

    def test_report_command(self):
        out = self.tmp / 'report.html'
        p = run_cli('report', BAD, '--out', out)
        self.assertEqual(p.returncode, 1, p.stdout + p.stderr)
        self.assertTrue(out.is_file())
        text = out.read_text(encoding='utf-8')
        self.assertIn('<!doctype html>', text)
        self.assertIn('MAGIC_SMOKE_THERMAL', text)

        out2 = self.tmp / 'report-kicad.html'
        p = run_cli('report', EXAMPLES / 'power-tree-demo.kicad_sch',
                    '--params', EXAMPLES / 'power-tree-demo.params.json', '--out', out2)
        self.assertEqual(p.returncode, 1, p.stdout + p.stderr)
        self.assertTrue(out2.is_file())
        self.assertIn('Power tree', out2.read_text(encoding='utf-8'))

        out3 = self.tmp / 'report-good.html'
        p = run_cli('report', GOOD, '--out', out3)
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertTrue(out3.is_file())

        # A passing audit must not mask a failing embedded LDO spec.
        out4 = self.tmp / 'report-ldo-fail.html'
        p = run_cli('report', GOOD, '--spec', SPEC,
                    '--dc-csv', EXAMPLES / 'ldo_dc_fail.csv',
                    '--ac-csv', EXAMPLES / 'ldo_ac_fail.csv', '--out', out4)
        self.assertEqual(p.returncode, 1, p.stdout + p.stderr)
        self.assertTrue(out4.is_file())

    def test_params_only_for_kicad_schematic(self):
        p = run_cli('audit', GOOD, '--params', EXAMPLES / 'power-tree-demo.params.json')
        self.assertEqual(p.returncode, 2, p.stdout + p.stderr)
        self.assertIn('--params is only supported', p.stderr)

    def test_usage_and_input_errors_exit_2(self):
        bad_json = self.write('bad.json', '{broken')
        bad_csv = self.write('bad.csv', 'vin,vout' + chr(10) + '1,x' + chr(10))
        cases = [
            ('audit', self.tmp / 'missing.json'),
            ('audit', bad_json),
            ('audit', self.tmp),
            ('audit',),
            ('ldo', '--spec', SPEC),
            ('ldo', '--spec', self.tmp / 'missing.json', '--dc-csv', EXAMPLES / 'ldo_dc_pass.csv'),
            ('ldo', '--spec', SPEC, '--dc-csv', self.tmp / 'missing.csv'),
            ('ldo', '--spec', SPEC, '--dc-csv', bad_csv),
            ('ldo', '--spec', SPEC, '--ac-csv', EXAMPLES / 'ldo_ac_pass.csv'),
            ('ldo', '--dc-csv', EXAMPLES / 'ldo_dc_pass.csv'),
            ('audit', GOOD, '--no-such-flag'),
            ('report',),
            ('report', self.tmp / 'missing.json', '--out', self.tmp / 'x.html'),
            ('bogus',),
            (),
        ]
        for args in cases:
            with self.subTest(args=args):
                p = run_cli(*args)
                self.assertEqual(p.returncode, 2, p.stdout + p.stderr)
                self.assertNotIn('Traceback', p.stderr)

    def test_invalid_schema_exit_2(self):
        path = self.write_json('neg.json', {'ldos': [{'id': 'U1', 'vin_v': 5, 'vout_v': 3.3, 'iout_a': -1,
                                                      'v_do_v': 0.3, 'theta_ja_c_per_w': 50}]})
        p = run_cli('audit', path)
        self.assertEqual(p.returncode, 2)
        self.assertIn('error', p.stderr)
        p = run_cli('audit', path, '--json')
        self.assertEqual(p.returncode, 2)
        self.assertEqual(json.loads(p.stdout)['exit_code'], 2)

    def test_non_utf8_input_exit_2(self):
        p = run_cli('audit', self.write_bytes('bin.json', bytes([0xff, 0xfe, 0x80, 0x81])))
        self.assertEqual(p.returncode, 2)
        self.assertNotIn('Traceback', p.stderr)


class InProcessCliTests(support.TmpMixin, unittest.TestCase):
    def test_version(self):
        rc, out, _ = call('--version')
        self.assertEqual(rc, 0)
        self.assertIn('smokecheck 0.2.0', out)

    def test_audit_exit_codes(self):
        self.assertEqual(call('audit', BAD)[0], 1)
        self.assertEqual(call('audit', GOOD, '--strict')[0], 0)
        rc, _, err = call('audit', self.tmp / 'nope.json')
        self.assertEqual(rc, 2)
        self.assertIn('smokecheck: error:', err)

    def test_ldo_exit_codes(self):
        self.assertEqual(call('ldo', '--spec', SPEC, '--dc-csv', EXAMPLES / 'ldo_dc_pass.csv',
                              '--ac-csv', EXAMPLES / 'ldo_ac_pass.csv')[0], 0)
        self.assertEqual(call('ldo', '--spec', SPEC, '--dc-csv', EXAMPLES / 'ldo_dc_fail.csv',
                              '--ac-csv', EXAMPLES / 'ldo_ac_fail.csv')[0], 1)
        self.assertEqual(call('ldo', '--spec', SPEC)[0], 2)

    def test_demo(self):
        rc, out, _ = call('demo')
        self.assertEqual(rc, 0)
        self.assertIn('Demo result: PASS', out)


if __name__ == '__main__':
    unittest.main()
