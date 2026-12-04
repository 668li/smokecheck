import json
import random
import unittest

import support
from smokecheck.ldo_spec import verify_ldo_spec
from smokecheck.physics import InputError

NL = support.NL

# (vin, vout, iout_ma, iq_ua) for a 2.0 V LDO
DC_ROWS = [(2.0, 1.80, 100, 300), (2.2, 1.97, 100, 80), (2.5, 1.99, 100, 60),
           (3.0, 2.00, 100, 50), (4.0, 2.01, 100, 52),
           (3.0, 2.003, 1, 40), (3.0, 2.002, 10, 41)]


def dc_text(col='iout_ma', scale=1.0, with_iq=True, rows=None):
    head = ['vin', 'vout', col] + (['iq_ua'] if with_iq else [])
    lines = [','.join(head)]
    for vin, vout, io, iq in (rows or DC_ROWS):
        cells = [repr(vin), repr(vout), repr(io * scale)]
        if with_iq:
            cells.append(repr(iq))
        lines.append(','.join(cells))
    return NL.join(lines) + NL


def ac_text(rows, with_psrr=True):
    lines = ['freq_hz,gain_db,phase_deg' + (',psrr_db' if with_psrr else '')]
    for row in rows:
        cells = [repr(x) for x in (row if with_psrr else row[:3])]
        lines.append(','.join(cells))
    return NL.join(lines) + NL


def by_name(res):
    return {m.name: m for m in res.metrics}


class LdoBase(support.TmpMixin, unittest.TestCase):
    def spec(self, **limits):
        d = {'vout_nom_v': 2.0}
        d.update(limits)
        return self.write_json('spec.json', d)

    def dc(self, **kw):
        return self.write('dc.csv', dc_text(**kw))

    def ac(self, rows, **kw):
        return self.write('ac.csv', ac_text(rows, **kw))


class DcMetricTests(LdoBase):
    def test_dropout_line_reg_and_iq(self):
        res = verify_ldo_spec(self.spec(dropout_mv_max=300, line_reg_pct_per_v_max=2.0, iq_max_ua=100),
                              self.dc())
        m = by_name(res)
        self.assertAlmostEqual(m['dropout_mv'].value, 230.0, places=6)
        # regulated rows only: dVout=0.04 over dVin=1.8 -> 0.04/(1.8*2.0)*100
        self.assertAlmostEqual(m['line_reg_pct_per_v'].value, 0.04 / (1.8 * 2.0) * 100.0, places=6)
        self.assertAlmostEqual(m['iq_max_ua'].value, 80.0, places=6)
        self.assertTrue(res.passed)
        self.assertEqual(res.exit_code, 0)

    def test_line_reg_ignores_below_dropout_rows(self):
        res = verify_ldo_spec(self.spec(line_reg_pct_per_v_max=2.0), self.dc())
        contaminated = 0.21 / (2.0 * 2.0) * 100.0
        self.assertLess(by_name(res)['line_reg_pct_per_v'].value, contaminated / 2)

    def test_failing_limit_gives_exit_1(self):
        res = verify_ldo_spec(self.spec(dropout_mv_max=200), self.dc())
        self.assertFalse(res.passed)
        self.assertEqual(res.exit_code, 1)

    def test_load_regulation(self):
        res = verify_ldo_spec(self.spec(load_reg_mv_per_ma_max=0.05, load_reg_delta_mv_max=5.0), self.dc())
        m = by_name(res)
        self.assertAlmostEqual(m['load_reg_delta_mv'].value, 3.0, places=6)
        self.assertAlmostEqual(m['load_reg_mv_per_ma'].value, 3.0 / 99.0, places=6)
        self.assertTrue(res.passed)
        res = verify_ldo_spec(self.spec(load_reg_mv_per_ma_max=0.01), self.dc())
        self.assertFalse(res.passed)

    def test_iout_unit_handling(self):
        expected = 3.0 / 99.0
        cases = [
            ('iout_ma', 1.0, {}),
            ('iout_a', 0.001, {}),
            ('iout', 0.001, {}),                      # bare iout defaults to amps
            ('iout', 1.0, {'iout_unit': 'mA'}),       # bare iout declared as mA
        ]
        for col, scale, extra in cases:
            with self.subTest(col=col, scale=scale, extra=extra):
                spec = self.spec(load_reg_mv_per_ma_max=0.05, **extra)
                res = verify_ldo_spec(spec, self.dc(col=col, scale=scale))
                self.assertAlmostEqual(by_name(res)['load_reg_mv_per_ma'].value, expected, places=5)

    def test_vin_nom_and_rated_load_hints(self):
        spec = self.spec(dropout_mv_max=300, load_reg_mv_per_ma_max=0.05, vin_nom_v=3.0, iout_rated_ma=100)
        m = by_name(verify_ldo_spec(spec, self.dc()))
        self.assertAlmostEqual(m['dropout_mv'].value, 230.0, places=6)
        self.assertAlmostEqual(m['load_reg_mv_per_ma'].value, 3.0 / 99.0, places=6)

    def test_no_regulation_fails_cleanly(self):
        rows = [(2.0, 1.0, 100, 10), (3.0, 1.2, 100, 10), (4.0, 1.5, 100, 10)]
        res = verify_ldo_spec(self.spec(dropout_mv_max=300, iq_max_ua=100),
                              self.write('dc.csv', dc_text(rows=rows)))
        self.assertEqual(res.exit_code, 1)
        for m in res.metrics:
            self.assertIsNone(m.value)
            self.assertFalse(m.passed)

    def test_line_reg_needs_two_regulated_rows(self):
        rows = [(2.0, 1.0, 100, 10), (3.0, 2.0, 100, 10)]
        res = verify_ldo_spec(self.spec(line_reg_pct_per_v_max=5.0),
                              self.write('dc.csv', dc_text(rows=rows)))
        self.assertEqual(res.exit_code, 1)
        self.assertIsNone(by_name(res)['line_reg_pct_per_v'].value)

    def test_dead_ldo_load_reg_fails_without_vin_nom(self):
        # 0 V output at every load: must not be reported as a perfect 0.0 mV load regulation
        rows = [(3.3, 0.0, 1, 0), (3.3, 0.0, 100, 0)]
        res = verify_ldo_spec(self.spec(vout_nom_v=1.8, load_reg_delta_mv_max=3.0),
                              self.write('dc.csv', dc_text(rows=rows)))
        m = by_name(res)['load_reg_delta_mv']
        self.assertIsNone(m.value)
        self.assertFalse(m.passed)
        self.assertIn('NO_REGULATION', m.detail)
        self.assertFalse(res.passed)
        self.assertEqual(res.exit_code, 1)

    def test_dead_ldo_load_reg_fails_with_vin_nom(self):
        rows = [(3.3, 0.0, 1, 0), (3.3, 0.0, 100, 0)]
        res = verify_ldo_spec(self.spec(vout_nom_v=1.8, vin_nom_v=3.3, load_reg_delta_mv_max=3.0),
                              self.write('dc.csv', dc_text(rows=rows)))
        m = by_name(res)['load_reg_delta_mv']
        self.assertIsNone(m.value)
        self.assertFalse(m.passed)
        self.assertIn('NO_REGULATION', m.detail)
        self.assertEqual(res.exit_code, 1)

    def test_load_reg_ignores_unregulated_sweep_when_regulated_one_exists(self):
        # dead sweep at 5.0 V has the wider load span; only the regulated 3.0 V sweep may be used
        rows = [(5.0, 0.0, 1, 0), (5.0, 0.0, 100, 0),
                (3.0, 2.003, 1, 40), (3.0, 2.002, 10, 41)]
        res = verify_ldo_spec(self.spec(load_reg_delta_mv_max=5.0),
                              self.write('dc.csv', dc_text(rows=rows)))
        m = by_name(res)['load_reg_delta_mv']
        self.assertAlmostEqual(m.value, 1.0, places=6)
        self.assertIn('Vin=3V', m.detail)
        self.assertTrue(res.passed)

    def test_result_is_json_serialisable(self):
        res = verify_ldo_spec(self.spec(dropout_mv_max=300), self.dc())
        data = json.loads(json.dumps(res.to_dict()))
        self.assertEqual(data['status'], 'PASS')
        self.assertEqual(data['metrics'][0]['name'], 'dropout_mv')


class AcMetricTests(LdoBase):
    def test_phase_margin_and_exact_1khz_row(self):
        rows = [(10.0, 40.0, -90.0, 80.0), (1000.0, 10.0, -100.0, 70.0), (10000.0, -10.0, -140.0, 60.0)]
        res = verify_ldo_spec(self.spec(phase_margin_min_deg=45, psrr_1khz_min_db=65, psrr_min_db=50),
                              None, self.ac(rows))
        m = by_name(res)
        self.assertAlmostEqual(m['phase_margin_deg'].value, 60.0, places=6)   # phase -120 at 0 dB
        self.assertAlmostEqual(m['psrr_1khz_db'].value, 70.0, places=6)
        self.assertAlmostEqual(m['psrr_min_db'].value, 60.0, places=6)
        self.assertTrue(res.passed)

    def test_interpolation_and_unsorted_input(self):
        rows = [(100.0, 40.0, -90.0, 80.0), (10000.0, -20.0, -150.0, 60.0)]
        random.Random(1).shuffle(rows)
        res = verify_ldo_spec(self.spec(phase_margin_min_deg=45, psrr_1khz_min_db=65), None, self.ac(rows))
        m = by_name(res)
        self.assertAlmostEqual(m['phase_margin_deg'].value, 50.0, places=6)   # t=2/3, phase -130
        self.assertAlmostEqual(m['psrr_1khz_db'].value, 70.0, places=6)       # log-midpoint

    def test_worst_of_multiple_crossings(self):
        rows = [(10.0, -5.0, -100.0), (100.0, 5.0, -120.0), (1000.0, -5.0, -170.0), (10000.0, -20.0, -170.0)]
        res = verify_ldo_spec(self.spec(phase_margin_min_deg=30), None, self.ac(rows, with_psrr=False))
        self.assertAlmostEqual(by_name(res)['phase_margin_deg'].value, 35.0, places=6)
        self.assertTrue(res.passed)

    def test_exact_zero_db_row(self):
        rows = [(10.0, 10.0, -90.0), (100.0, 0.0, -120.0), (1000.0, -10.0, -150.0)]
        res = verify_ldo_spec(self.spec(phase_margin_min_deg=45), None, self.ac(rows, with_psrr=False))
        self.assertAlmostEqual(by_name(res)['phase_margin_deg'].value, 60.0, places=6)

    def test_missing_unity_gain_crossover_fails(self):
        rows = [(10.0, 40.0, -90.0), (100.0, 30.0, -100.0), (1000.0, 20.0, -110.0)]
        res = verify_ldo_spec(self.spec(phase_margin_min_deg=45), None, self.ac(rows, with_psrr=False))
        m = by_name(res)['phase_margin_deg']
        self.assertIsNone(m.value)
        self.assertFalse(m.passed)
        self.assertIn('NO_UNITY_GAIN_CROSSOVER', m.detail)
        self.assertEqual(res.exit_code, 1)

    def test_1khz_out_of_sweep_range_fails(self):
        rows = [(10.0, 5.0, -90.0, 70.0), (100.0, -5.0, -120.0, 60.0), (500.0, -9.0, -130.0, 55.0)]
        res = verify_ldo_spec(self.spec(psrr_1khz_min_db=40, psrr_min_db=40), None, self.ac(rows))
        m = by_name(res)
        self.assertIsNone(m['psrr_1khz_db'].value)
        self.assertFalse(m['psrr_1khz_db'].passed)
        self.assertAlmostEqual(m['psrr_min_db'].value, 55.0, places=6)
        self.assertEqual(res.exit_code, 1)


class InputErrorTests(LdoBase):
    def test_no_csv_at_all(self):
        with self.assertRaises(InputError):
            verify_ldo_spec(self.spec(dropout_mv_max=200))

    def test_limit_without_its_csv(self):
        ac_rows = [(100.0, 5.0, -90.0, 70.0), (1000.0, -5.0, -120.0, 60.0)]
        with self.assertRaises(InputError):
            verify_ldo_spec(self.spec(dropout_mv_max=200), None, self.ac(ac_rows))
        with self.assertRaises(InputError):
            verify_ldo_spec(self.spec(phase_margin_min_deg=45), self.dc(), None)

    def test_spec_validation(self):
        for body in ({'dropout_mv_max': 200}, {'vout_nom_v': 0, 'dropout_mv_max': 200},
                     {'vout_nom_v': -1.0}, {'vout_nom_v': True}, {'vout_nom_v': 2.0},
                     {'vout_nom_v': 2.0, 'dropout_mv_max': 'x'},
                     {'vout_nom_v': 2.0, 'dropout_mv_max': -5},
                     {'vout_nom_v': 2.0, 'dropout_mv_max': 200, 'iout_unit': 'kA'}):
            with self.subTest(body=body):
                with self.assertRaises(InputError):
                    verify_ldo_spec(self.write_json('s.json', body), self.dc())
        with self.assertRaises(InputError):
            verify_ldo_spec(self.write('s.json', '[1]'), self.dc())
        with self.assertRaises(InputError):
            verify_ldo_spec(self.write('s.json', '{oops'), self.dc())
        with self.assertRaises(FileNotFoundError):
            verify_ldo_spec(self.tmp / 'nope.json', self.dc())

    def test_dc_csv_validation(self):
        spec = self.spec(dropout_mv_max=300)
        bad_texts = [
            '',
            'vin,vout,iout_ma' + NL,
            'vin,vout' + NL + '3.0,2.0' + NL,
            'vin,vout,iout_ma' + NL + '3.0,abc,100' + NL,
            'vin,vout,iout_ma' + NL + '3.0,nan,100' + NL,
            'vin,vout,iout_ma' + NL + '3.0,inf,100' + NL,
            'vin,vout,iout_ma' + NL + '3.0,,100' + NL,
            'vin,vout,iout_ma' + NL + '3.0,2.0,100,999' + NL,
            'vin,vin,iout_ma' + NL + '3.0,2.0,100' + NL,
        ]
        for text in bad_texts:
            with self.subTest(text=text):
                with self.assertRaises(InputError):
                    verify_ldo_spec(spec, self.write('bad.csv', text))
        with self.assertRaises(InputError):
            verify_ldo_spec(spec, self.write_bytes('bin.csv', bytes([0xff, 0xfe, 0x80])))

    def test_iq_limit_needs_iq_column(self):
        with self.assertRaises(InputError):
            verify_ldo_spec(self.spec(iq_max_ua=100), self.dc(with_iq=False))

    def test_ac_csv_validation(self):
        spec = self.spec(phase_margin_min_deg=45)
        bad_texts = [
            'freq_hz,gain_db' + NL + '10,1' + NL,
            'freq_hz,gain_db,phase_deg' + NL + '0,1,-90' + NL + '10,-1,-100' + NL,
            'freq_hz,gain_db,phase_deg' + NL + '10,x,-90' + NL + '100,-1,-100' + NL,
            'freq_hz,gain_db,phase_deg' + NL + '10,1,-90' + NL,
            'freq_hz,gain_db,phase_deg' + NL + '10,1,-90' + NL + '10,-1,-100' + NL,
        ]
        for text in bad_texts:
            with self.subTest(text=text):
                with self.assertRaises(InputError):
                    verify_ldo_spec(spec, None, self.write('bad.csv', text))
        rows = [(100.0, 5.0, -90.0), (1000.0, -5.0, -120.0)]
        with self.assertRaises(InputError):
            verify_ldo_spec(self.spec(psrr_min_db=40), None, self.ac(rows, with_psrr=False))


class ExampleFixtureTests(unittest.TestCase):
    ex = support.EXAMPLES

    def test_passing_sweeps(self):
        res = verify_ldo_spec(self.ex / 'ldo_spec_target.json', self.ex / 'ldo_dc_pass.csv',
                              self.ex / 'ldo_ac_pass.csv')
        self.assertEqual(res.exit_code, 0, [m.to_dict() for m in res.metrics if not m.passed])
        self.assertEqual(len(res.metrics), 8)

    def test_failing_sweeps(self):
        res = verify_ldo_spec(self.ex / 'ldo_spec_target.json', self.ex / 'ldo_dc_fail.csv',
                              self.ex / 'ldo_ac_fail.csv')
        self.assertEqual(res.exit_code, 1)
        self.assertEqual([m.name for m in res.metrics if m.passed], [])


if __name__ == '__main__':
    unittest.main()
