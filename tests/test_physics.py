import unittest

import support
from smokecheck.physics import AuditResult, InputError, audit_design, load_and_audit

DEG = support.DEG


def ldo(**kw):
    base = {'id': 'U1', 'part': 'X-3.3', 'vin_v': 5.0, 'vout_v': 3.3, 'iout_a': 0.1,
            'v_do_v': 0.3, 'theta_ja_c_per_w': 50.0}
    base.update(kw)
    return base


def pick(res, rule=None, sev=None):
    return [f for f in res.findings
            if (rule is None or f.rule == rule) and (sev is None or f.severity == sev)]


def thermal(theta, **kw):
    return audit_design({'ldos': [ldo(vin_v=4.3, vout_v=3.3, iout_a=1.0,
                                      theta_ja_c_per_w=theta, **kw)]})


def link(**kw):
    d = {'id': 'L1', 'v_drv_v': 5.0, 'v_io_max_v': 3.6}
    d.update(kw)
    return {'io_links': [d]}


def bus(**kw):
    d = {'id': 'I2C1', 'mode': 'fast', 'vdd_v': 3.3,
         'sda_pullup_ohm': 2200.0, 'scl_pullup_ohm': 2200.0}
    d.update(kw)
    return {'i2c_buses': [d]}


def port(**kw):
    d = {'id': 'J1', 'role': 'sink', 'cc1_pulldown_ohm': 5100.0, 'cc2_pulldown_ohm': 5100.0}
    d.update(kw)
    return {'usb_c_ports': [d]}


def cap(vop, vr, **kw):
    d = {'id': 'C1', 'v_op_v': vop, 'v_rated_v': vr}
    d.update(kw)
    return {'capacitors': [d]}


class ThermalAndDropoutTests(unittest.TestCase):
    def test_ams1117_example_message(self):
        res = audit_design({'ldos': [ldo(part='AMS1117-3.3', vin_v=12.0, vout_v=3.3, iout_a=0.5,
                                         v_do_v=1.1, theta_ja_c_per_w=60.0)]})
        found = pick(res, 'MAGIC_SMOKE_THERMAL')
        self.assertEqual(len(found), 1)
        f = found[0]
        self.assertEqual(f.severity, 'SMOKE')
        self.assertEqual(f.component_id, 'U1')
        expected = ('AMS1117-3.3 @ 12.0V->3.3V, 0.50A: P_D=4.35W, Tj=286.0' + DEG +
                    'C >> 125.0' + DEG + 'C [MAGIC_SMOKE_THERMAL]')
        self.assertEqual(f.message, expected)
        self.assertIn('4.35W', f.formula)
        self.assertIn('286.0', f.formula)
        self.assertEqual(f.calculation, f.formula)
        self.assertTrue(f.fix)
        self.assertEqual(res.exit_code, 1)

    def test_thermal_boundaries(self):
        self.assertEqual(pick(thermal(80.0)), [])          # Tj = 105.00 -> pass
        self.assertEqual(pick(thermal(81.25)), [])         # Tj = 106.25 == 0.85*Tjmax -> pass
        warn = pick(thermal(90.0))                         # Tj = 115
        self.assertEqual([(f.rule, f.severity) for f in warn], [('MAGIC_SMOKE_THERMAL', 'WARN')])
        at_limit = pick(thermal(100.0))                    # Tj = 125 == Tjmax -> WARN, not SMOKE
        self.assertEqual([(f.rule, f.severity) for f in at_limit], [('MAGIC_SMOKE_THERMAL', 'WARN')])
        over = pick(thermal(101.0))                        # Tj = 126
        self.assertEqual([(f.rule, f.severity) for f in over], [('MAGIC_SMOKE_THERMAL', 'SMOKE')])

    def test_dropout_violation(self):
        res = audit_design({'ldos': [ldo(vin_v=3.5, vout_v=3.3, iout_a=0.1, v_do_v=0.35)]})
        found = pick(res, 'DROPOUT_VIOLATION')
        self.assertEqual(len(found), 1)
        self.assertEqual(found[0].severity, 'SMOKE')
        self.assertEqual(res.exit_code, 1)

    def test_dropout_exactly_at_limit_is_not_a_violation(self):
        res = audit_design({'ldos': [ldo(vin_v=3.6, vout_v=3.3, iout_a=0.01, v_do_v=0.3)]})
        self.assertEqual(pick(res, 'DROPOUT_VIOLATION'), [])

    def test_negative_headroom_has_no_bogus_thermal(self):
        res = audit_design({'ldos': [ldo(vin_v=2.0, vout_v=3.3, iout_a=0.5, v_do_v=0.3)]})
        self.assertEqual(len(pick(res, 'DROPOUT_VIOLATION')), 1)
        self.assertEqual(pick(res, 'MAGIC_SMOKE_THERMAL'), [])
        for f in res.findings:
            self.assertNotIn('P_D', f.formula)

    def test_ambient_and_per_ldo_overrides(self):
        base = ldo(vin_v=4.3, vout_v=3.3, iout_a=1.0, theta_ja_c_per_w=50.0)
        res = audit_design({'ambient_c': 100.0, 'ldos': [base]})   # Tj = 150
        self.assertEqual(pick(res, 'MAGIC_SMOKE_THERMAL')[0].severity, 'SMOKE')
        res = audit_design({'ambient_c': 100.0, 'ldos': [dict(base, ta_c=25.0)]})  # Tj = 75
        self.assertEqual(pick(res), [])

    def test_tj_max_override(self):
        self.assertEqual(pick(thermal(101.0, tj_max_c=150.0)), [])       # 126 < 127.5
        res = thermal(110.0, tj_max_c=150.0)                              # 135
        self.assertEqual([f.severity for f in pick(res)], ['WARN'])

    def test_ldo_validation(self):
        bad = [ldo(iout_a=-0.1), ldo(v_do_v=-0.1), ldo(theta_ja_c_per_w=0.0),
               ldo(vin_v=True), ldo(vout_v=float('nan')), ldo(iout_a=float('inf')),
               ldo(vin_v='5')]
        for item in bad:
            with self.subTest(item=item):
                with self.assertRaises(InputError):
                    audit_design({'ldos': [item]})
        missing = ldo()
        del missing['vin_v']
        with self.assertRaises(InputError):
            audit_design({'ldos': [missing]})


class EsrTests(unittest.TestCase):
    def esr(self, esr, **kw):
        d = ldo(esr_min_ohm=0.3, esr_max_ohm=22.0, cout_esr_ohm=esr)
        d.update(kw)
        return audit_design({'ldos': [d]})

    def test_below_min_is_unstable(self):
        found = pick(self.esr(0.01), 'LDO_ESR_UNSTABLE')
        self.assertEqual(len(found), 1)
        self.assertEqual(found[0].severity, 'SMOKE')
        self.assertIn('0.01', found[0].formula)
        self.assertIn('0.3', found[0].formula)

    def test_above_max_is_unstable(self):
        self.assertEqual(len(pick(self.esr(30.0), 'LDO_ESR_UNSTABLE')), 1)

    def test_inside_window_and_edges_pass(self):
        for value in (0.3, 1.0, 22.0):
            with self.subTest(esr=value):
                self.assertEqual(pick(self.esr(value), 'LDO_ESR_UNSTABLE'), [])

    def test_single_bound(self):
        only_min = ldo(esr_min_ohm=0.3, cout_esr_ohm=0.01)
        self.assertEqual(len(pick(audit_design({'ldos': [only_min]}), 'LDO_ESR_UNSTABLE')), 1)
        only_max = ldo(esr_max_ohm=5.0, cout_esr_ohm=9.0)
        self.assertEqual(len(pick(audit_design({'ldos': [only_max]}), 'LDO_ESR_UNSTABLE')), 1)
        ok_max = ldo(esr_max_ohm=5.0, cout_esr_ohm=0.001)
        self.assertEqual(pick(audit_design({'ldos': [ok_max]}), 'LDO_ESR_UNSTABLE'), [])

    def test_esr_from_referenced_capacitor(self):
        design = {'ldos': [ldo(esr_min_ohm=0.3, esr_max_ohm=22.0, cout_cap_id='C1')],
                  'capacitors': [{'id': 'C1', 'v_op_v': 3.3, 'v_rated_v': 10.0, 'esr_ohm': 0.01}]}
        self.assertEqual(len(pick(audit_design(design), 'LDO_ESR_UNSTABLE')), 1)
        design['capacitors'][0]['esr_ohm'] = 1.0
        self.assertEqual(pick(audit_design(design), 'LDO_ESR_UNSTABLE'), [])

    def test_esr_source_errors(self):
        with self.assertRaises(InputError):
            audit_design({'ldos': [ldo(esr_min_ohm=0.3, esr_max_ohm=22.0)]})
        with self.assertRaises(InputError):
            audit_design({'ldos': [ldo(esr_min_ohm=0.3, cout_cap_id='NOPE')]})
        with self.assertRaises(InputError):
            audit_design({'ldos': [ldo(esr_min_ohm=5.0, esr_max_ohm=1.0, cout_esr_ohm=2.0)]})
        with self.assertRaises(InputError):
            audit_design({'ldos': [ldo(esr_min_ohm=-1.0, cout_esr_ohm=2.0)]})


class VoltageDomainTests(unittest.TestCase):
    def test_unprotected_5v_into_3v3_input(self):
        res = audit_design(link())
        self.assertEqual([(f.rule, f.severity, f.component_id) for f in res.findings],
                         [('VOLTAGE_DOMAIN_CLASH', 'SMOKE', 'L1')])
        self.assertEqual(res.exit_code, 1)

    def test_series_resistor_values(self):
        self.assertEqual(len(pick(audit_design(link(series_resistor_ohm=0)))), 1)     # 0 ohm
        self.assertEqual(len(pick(audit_design(link(series_resistor_ohm=10)))), 1)    # 140 mA
        self.assertEqual(len(pick(audit_design(link(series_resistor_ohm=270)))), 1)   # 5.19 mA
        self.assertEqual(pick(audit_design(link(series_resistor_ohm=280))), [])       # 5.00 mA
        self.assertEqual(pick(audit_design(link(series_resistor_ohm=1000))), [])      # 1.4 mA

    def test_level_shifter_protects_even_with_zero_ohm(self):
        self.assertEqual(pick(audit_design(link(has_level_shifter=True))), [])
        self.assertEqual(pick(audit_design(link(has_level_shifter=True, series_resistor_ohm=0))), [])

    def test_five_volt_tolerant_pin(self):
        self.assertEqual(pick(audit_design(link(v_io_max_v=3.3, tolerant_5v=True, v_drv_v=5.5))), [])
        self.assertEqual(pick(audit_design(link(v_io_max_v=3.3, tolerant_5v=True, v_drv_v=5.8))), [])
        self.assertEqual(len(pick(audit_design(link(v_io_max_v=3.3, tolerant_5v=True, v_drv_v=5.9)))), 1)
        self.assertEqual(len(pick(audit_design(link(v_io_max_v=3.3, tolerant_5v=False, v_drv_v=5.0)))), 1)

    def test_margin_boundary(self):
        self.assertEqual(pick(audit_design(link(v_io_max_v=3.3, v_drv_v=3.6))), [])
        self.assertEqual(len(pick(audit_design(link(v_io_max_v=3.3, v_drv_v=3.61)))), 1)

    def test_validation(self):
        for bad in (link(series_resistor_ohm=-1), link(tolerant_5v='yes'),
                    link(v_drv_v=float('nan')), link(v_io_max_v=0), link(v_drv_v=False)):
            with self.subTest(bad=bad):
                with self.assertRaises(InputError):
                    audit_design(bad)


class I2cTests(unittest.TestCase):
    def test_good_bus(self):
        self.assertEqual(pick(audit_design(bus())), [])

    def test_missing_pullups(self):
        res = audit_design(bus(sda_pullup_ohm=None))
        self.assertEqual([(f.component_id, f.severity) for f in res.findings], [('I2C1.SDA', 'SMOKE')])
        res = audit_design(bus(scl_pullup_ohm=None))
        self.assertEqual([f.component_id for f in res.findings], ['I2C1.SCL'])
        d = bus()
        del d['i2c_buses'][0]['sda_pullup_ohm']
        del d['i2c_buses'][0]['scl_pullup_ohm']
        res = audit_design(d)
        self.assertEqual(sorted(f.component_id for f in res.findings), ['I2C1.SCL', 'I2C1.SDA'])
        self.assertEqual(len(pick(audit_design(bus(sda_pullup_ohm=0)))), 1)
        self.assertEqual(res.exit_code, 1)

    def test_rise_time_standard_mode(self):
        self.assertEqual(pick(audit_design(bus(mode='standard', sda_pullup_ohm=10000.0,
                                               scl_pullup_ohm=10000.0))), [])   # 847 ns
        res = audit_design(bus(mode='standard', sda_pullup_ohm=12000.0, scl_pullup_ohm=4700.0))
        self.assertEqual([(f.component_id, f.severity) for f in res.findings], [('I2C1.SDA', 'SMOKE')])
        self.assertIn('1016.8', res.findings[0].formula)

    def test_rise_time_fast_mode(self):
        self.assertEqual(pick(audit_design(bus(sda_pullup_ohm=3000.0, scl_pullup_ohm=3000.0))), [])
        res = audit_design(bus(sda_pullup_ohm=4000.0))                  # 338.9 ns
        self.assertEqual([(f.component_id, f.severity) for f in res.findings], [('I2C1.SDA', 'SMOKE')])

    def test_same_resistor_passes_100k_fails_400k(self):
        std = audit_design(bus(mode='standard', sda_pullup_ohm=5000.0, scl_pullup_ohm=5000.0))
        fast = audit_design(bus(mode='fast', sda_pullup_ohm=5000.0, scl_pullup_ohm=5000.0))
        self.assertEqual(pick(std), [])
        self.assertEqual(len(pick(fast, 'I2C_PULLUP_ERROR', 'SMOKE')), 2)

    def test_bus_capacitance_default_and_override(self):
        self.assertEqual(pick(audit_design(bus())), [])
        res = audit_design(bus(bus_cap_pf=400.0))                       # 745 ns
        self.assertEqual(len(pick(res, 'I2C_PULLUP_ERROR', 'SMOKE')), 2)
        with self.assertRaises(InputError):
            audit_design(bus(bus_cap_pf=0))

    def test_sink_current_warning(self):
        res = audit_design(bus(sda_pullup_ohm=1000.0))                  # 3.3 mA
        self.assertEqual([(f.component_id, f.severity) for f in res.findings], [('I2C1.SDA', 'WARN')])
        self.assertEqual(res.exit_code, 0)
        strict = audit_design(bus(sda_pullup_ohm=1000.0), strict=True)
        self.assertEqual(strict.exit_code, 1)
        self.assertEqual(pick(audit_design(bus(sda_pullup_ohm=1100.0))), [])   # 3.0 mA

    def test_negative_pullup_is_input_error(self):
        for key in ('sda_pullup_ohm', 'scl_pullup_ohm'):
            with self.subTest(key=key):
                with self.assertRaises(InputError):
                    audit_design(bus(**{key: -2200.0}))

    def test_protocol_and_mode_handling(self):
        self.assertEqual(pick(audit_design(bus(protocol='spi', sda_pullup_ohm=None))), [])
        self.assertEqual(len(pick(audit_design(bus(protocol='I2C', sda_pullup_ohm=None)))), 1)
        with self.assertRaises(InputError):
            audit_design(bus(mode='turbo'))
        d = bus()
        del d['i2c_buses'][0]['mode']
        self.assertEqual(pick(audit_design(d)), [])                      # defaults to standard


class UsbCTests(unittest.TestCase):
    def test_good_port(self):
        self.assertEqual(pick(audit_design(port())), [])

    def test_shared_resistor(self):
        res = audit_design(port(shared_cc_resistor=True))
        self.assertEqual([(f.rule, f.severity) for f in res.findings], [('USBC_CC_MISSING', 'SMOKE')])

    def test_missing_cc(self):
        res = audit_design(port(cc2_pulldown_ohm=None))
        self.assertEqual([f.component_id for f in res.findings], ['J1.CC2'])
        d = port()
        del d['usb_c_ports'][0]['cc1_pulldown_ohm']
        del d['usb_c_ports'][0]['cc2_pulldown_ohm']
        res = audit_design(d)
        self.assertEqual(sorted(f.component_id for f in res.findings), ['J1.CC1', 'J1.CC2'])

    def test_tolerance_bounds(self):
        for value in (4590.0, 5100.0, 5610.0):
            with self.subTest(r=value):
                self.assertEqual(pick(audit_design(port(cc1_pulldown_ohm=value))), [])
        for value in (4589.0, 5611.0, 10000.0, 0.0):
            with self.subTest(r=value):
                res = audit_design(port(cc1_pulldown_ohm=value))
                self.assertEqual([(f.component_id, f.severity) for f in res.findings], [('J1.CC1', 'SMOKE')])

    def test_negative_cc_pulldown_is_input_error(self):
        for key in ('cc1_pulldown_ohm', 'cc2_pulldown_ohm'):
            with self.subTest(key=key):
                with self.assertRaises(InputError):
                    audit_design(port(**{key: -5100.0}))

    def test_float_tolerance_edges_are_inclusive(self):
        # 5100*1.1 and float-noise neighbours of the bounds must stay inside 5.1k +/-10%
        for value in (5100 * 1.1, 5100 * 0.9, 5610.000000000001, 4589.999999999999):
            with self.subTest(r=value):
                self.assertEqual(pick(audit_design(port(cc1_pulldown_ohm=value))), [])
        for value in (5610.000000001, 4589.999999999):
            with self.subTest(r=value):
                self.assertEqual(len(pick(audit_design(port(cc1_pulldown_ohm=value)))), 1)

    def test_role_handling(self):
        self.assertEqual(pick(audit_design(port(role='source', cc1_pulldown_ohm=None))), [])
        self.assertEqual(len(pick(audit_design(port(role='SINK', cc1_pulldown_ohm=None)))), 1)
        d = port()
        del d['usb_c_ports'][0]['role']
        with self.assertRaises(InputError):
            audit_design(d)
        with self.assertRaises(InputError):
            audit_design(port(cc1_pulldown_ohm='5k1'))


class DeratingTests(unittest.TestCase):
    def test_rated_at_or_below_operating_is_smoke(self):
        for vr in (5.0, 4.0):
            with self.subTest(vr=vr):
                res = audit_design(cap(5.0, vr))
                self.assertEqual([(f.rule, f.severity) for f in res.findings], [('CAP_DERATING_LOW', 'SMOKE')])

    def test_between_1x_and_1p5x_is_warn(self):
        res = audit_design(cap(10.0, 12.0))
        self.assertEqual([(f.rule, f.severity) for f in res.findings], [('CAP_DERATING_LOW', 'WARN')])
        self.assertEqual(res.exit_code, 0)

    def test_strict_modes_escalate_warn(self):
        for kwargs in ({'strict': True}, {'strict_derating': True}):
            with self.subTest(kwargs=kwargs):
                res = audit_design(cap(10.0, 12.0), **kwargs)
                self.assertEqual(res.findings[0].severity, 'SMOKE')
                self.assertEqual(res.exit_code, 1)

    def test_at_or_above_1p5x_passes(self):
        for vr in (15.0, 16.0, 50.0):
            with self.subTest(vr=vr):
                self.assertEqual(pick(audit_design(cap(10.0, vr), strict=True)), [])

    def test_rail_lookup_and_abs(self):
        design = {'rails': {'5V': 5.0, 'NEG12': -12.0},
                  'capacitors': [{'id': 'C1', 'rail': '5V', 'v_rated_v': 6.0},
                                 {'id': 'C2', 'rail': 'NEG12', 'v_rated_v': 16.0},
                                 {'id': 'C3', 'rail': 'NEG12', 'v_rated_v': 18.0}]}
        res = audit_design(design)
        self.assertEqual([(f.component_id, f.severity) for f in res.findings],
                         [('C1', 'WARN'), ('C2', 'WARN')])

    def test_derating_validation(self):
        for bad in ({'capacitors': [{'id': 'C1', 'rail': 'NOPE', 'v_rated_v': 10.0}], 'rails': {'5V': 5.0}},
                    {'capacitors': [{'id': 'C1', 'v_rated_v': 10.0}]},
                    cap(5.0, 0.0), cap(5.0, -3.0), cap(5.0, True), cap(5.0, 10.0, capacitance_uf=-1.0)):
            with self.subTest(bad=bad):
                with self.assertRaises(InputError):
                    audit_design(bad)


class SchemaAndStrictTests(unittest.TestCase):
    def test_root_and_collection_types(self):
        for bad in ([], 'text', 5, None):
            with self.subTest(root=bad):
                with self.assertRaises(InputError):
                    audit_design(bad)
        for key in ('ldos', 'io_links', 'i2c_buses', 'usb_c_ports', 'capacitors'):
            with self.subTest(key=key):
                with self.assertRaises(InputError):
                    audit_design({key: {'a': 1}})
                with self.assertRaises(InputError):
                    audit_design({key: ['not-an-object']})
        with self.assertRaises(InputError):
            audit_design({'rails': [1, 2]})
        with self.assertRaises(InputError):
            audit_design({'ambient_c': float('nan')})

    def test_empty_design_passes(self):
        res = audit_design({})
        self.assertEqual(res.findings, [])
        self.assertEqual(res.exit_code, 0)
        self.assertEqual(res.status, 'PASS')

    def test_strict_fails_on_any_warn(self):
        design = thermal(90.0)
        self.assertEqual(design.exit_code, 0)
        strict = audit_design({'ldos': [ldo(vin_v=4.3, vout_v=3.3, iout_a=1.0, theta_ja_c_per_w=90.0)]},
                              strict=True)
        self.assertEqual(strict.exit_code, 1)
        self.assertEqual(strict.warn_count, 1)
        self.assertEqual(strict.smoke_count, 0)

    def test_finding_dict_contract(self):
        res = audit_design(link())
        d = res.to_dict()
        self.assertEqual(d['status'], 'FAIL')
        self.assertEqual(d['exit_code'], 1)
        for key in ('component_id', 'rule', 'severity', 'formula', 'calculation', 'message', 'fix'):
            self.assertTrue(d['findings'][0][key])
        self.assertIsInstance(res, AuditResult)


class FileLoadingTests(support.TmpMixin, unittest.TestCase):
    def test_load_and_audit_roundtrip(self):
        path = self.write_json('d.json', link())
        res = load_and_audit(path)
        self.assertEqual(res.exit_code, 1)

    def test_bad_files(self):
        with self.assertRaises(InputError):
            load_and_audit(self.write('bad.json', '{not json'))
        with self.assertRaises(InputError):
            load_and_audit(self.write('nan.json', '{"ambient_c": NaN}'))
        with self.assertRaises(InputError):
            load_and_audit(self.write('list.json', '[]'))
        with self.assertRaises(InputError):
            load_and_audit(self.write_bytes('bin.json', bytes([0xff, 0xfe, 0x00, 0x80])))
        with self.assertRaises(FileNotFoundError):
            load_and_audit(self.tmp / 'missing.json')

    def test_huge_integer_literal_is_input_error(self):
        # CPython's int parser raises ValueError (not JSONDecodeError) above its digit limit
        path = self.write('big.json', '{"ambient_c": ' + '9' * 5000 + '}')
        with self.assertRaises(InputError):
            load_and_audit(path)

    def test_utf8_bom_is_accepted(self):
        path = self.write_bytes('bom.json', bytes([0xef, 0xbb, 0xbf]) + b'{}')
        self.assertEqual(load_and_audit(path).exit_code, 0)


class ExampleFixtureTests(unittest.TestCase):
    def test_bad_board_triggers_every_rule_class(self):
        res = load_and_audit(support.EXAMPLES / 'smoke-board-bad.json')
        self.assertEqual(res.exit_code, 1)
        self.assertEqual({f.rule for f in res.findings},
                         {'DROPOUT_VIOLATION', 'MAGIC_SMOKE_THERMAL', 'LDO_ESR_UNSTABLE',
                          'VOLTAGE_DOMAIN_CLASH', 'I2C_PULLUP_ERROR', 'USBC_CC_MISSING',
                          'CAP_DERATING_LOW'})
        expected = ('AMS1117-3.3 @ 12.0V->3.3V, 0.50A: P_D=4.35W, Tj=286.0' + DEG +
                    'C >> 125.0' + DEG + 'C [MAGIC_SMOKE_THERMAL]')
        self.assertIn(expected, [f.message for f in res.findings])

    def test_good_board_is_clean_even_when_strict(self):
        res = load_and_audit(support.EXAMPLES / 'clean-board-good.json', strict=True)
        self.assertEqual(res.findings, [])
        self.assertEqual(res.exit_code, 0)


if __name__ == '__main__':
    unittest.main()
