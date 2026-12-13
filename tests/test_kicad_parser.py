import json
import unittest

import support
from smokecheck.kicad_parser import (
    KicadParseError,
    _ldo_voltage_from_value,
    _lib_pins,
    _transform,
    kicad_to_design,
    load_kicad_design,
    load_schematic,
    parse_capacitance_uf,
    parse_resistance,
    parse_sexpr,
    parse_voltage_rating,
)
from smokecheck.physics import InputError, audit_design

DEMO = support.EXAMPLES / 'power-tree-demo.kicad_sch'
PARAMS = support.EXAMPLES / 'power-tree-demo.params.json'


class SexprTests(unittest.TestCase):
    def test_parse_nested(self):
        tree = parse_sexpr('(a (b "hello world") (c 1 2))')
        self.assertEqual(tree[0][0], 'a')
        self.assertEqual(tree[0][1], ['b', 'hello world'])
        self.assertEqual(tree[0][2], ['c', '1', '2'])

    def test_escaped_string(self):
        tree = parse_sexpr('(a "line\\nquote\\"slash\\\\")')
        self.assertEqual(tree[0][1], 'line\nquote"slash\\')

    def test_unbalanced_raises(self):
        with self.assertRaises(KicadParseError):
            parse_sexpr('(a (b)')
        with self.assertRaises(KicadParseError):
            parse_sexpr('a)')


class ValueParserTests(unittest.TestCase):
    def test_resistance(self):
        cases = {
            '10k': 10000.0,
            '4k7': 4700.0,
            '5.1k': 5100.0,
            '22k1R': 22100.0,
            '0R': 0.0,
            '1M': 1e6,
            '100R': 100.0,
            '2.2R': 2.2,
        }
        for text, expected in cases.items():
            with self.subTest(text=text):
                self.assertAlmostEqual(parse_resistance(text), expected)

    def test_capacitance(self):
        self.assertAlmostEqual(parse_capacitance_uf('10uF 16V'), 10.0)
        self.assertAlmostEqual(parse_capacitance_uf('22pF 50V'), 0.000022)
        self.assertAlmostEqual(parse_capacitance_uf('100nF'), 0.1)
        self.assertAlmostEqual(parse_capacitance_uf('1F'), 1_000_000.0)
        self.assertIsNone(parse_capacitance_uf('10V'))

    def test_voltage_rating(self):
        self.assertEqual(parse_voltage_rating('10uF 16V'), 16.0)
        self.assertEqual(parse_voltage_rating('22pF/50V'), 50.0)
        self.assertIsNone(parse_voltage_rating('10uF'))


class TransformTests(unittest.TestCase):
    def test_rotation_matches_kicad_screen_matrix(self):
        # Probe geometry from a 3-pin LDO rotated 90 degrees: KiCad places
        # GND at +x, OUT at -y, and IN at +y relative to the symbol origin.
        cases = {
            (0.0, -7.62): (7.62, 0.0),
            (7.62, 0.0): (0.0, -7.62),
            (-7.62, 0.0): (0.0, 7.62),
        }
        for (dx, dy), expected in cases.items():
            with self.subTest(dx=dx, dy=dy):
                got = _transform(dx, dy, 90.0, None)
                self.assertAlmostEqual(got[0], expected[0])
                self.assertAlmostEqual(got[1], expected[1])

    def test_multi_unit_pins_are_filtered(self):
        lib = parse_sexpr(
            '(symbol "X" '
            '(symbol "X_0_1" (pin passive line (at 0 0 0) (name "COMMON") (number "0"))) '
            '(symbol "X_1_1" (pin passive line (at 1 0 0) (name "A") (number "1"))) '
            '(symbol "X_2_1" (pin passive line (at 2 0 0) (name "B") (number "2"))))'
        )[0]
        self.assertEqual([p[0] for p in _lib_pins(lib, 1)], ['0', '1'])
        self.assertEqual([p[0] for p in _lib_pins(lib, 2)], ['0', '2'])


class DemoSchematicTests(unittest.TestCase):
    def setUp(self):
        self.sch = load_schematic(DEMO)

    def test_power_nets_and_components(self):
        self.assertAlmostEqual(self.sch.power_nets['+12V'], 12.0)
        self.assertAlmostEqual(self.sch.power_nets['+3V3'], 3.3)
        refs = {s.reference for s in self.sch.components}
        self.assertTrue({ 'U1', 'J1', 'C_BULK', 'C_OUT', 'R_SDA', 'R_CC1' } <= refs)

    def test_pin_nets(self):
        by_ref = {s.reference: s for s in self.sch.components}
        u1 = {p.name: p.net for p in by_ref['U1'].pins}
        self.assertEqual(u1['IN'], '+12V')
        self.assertEqual(u1['OUT'], '+3V3')
        self.assertEqual(u1['GND'], 'GND')
        r_sda = {p.number: p.net for p in by_ref['R_SDA'].pins}
        self.assertEqual(set(r_sda.values()), {'+3V3', 'SDA'})

    def test_conversion_extracts_power_tree(self):
        design = load_kicad_design(DEMO, PARAMS)
        self.assertEqual(design['rails']['+12V'], 12.0)
        self.assertEqual(len(design['ldos']), 1)
        ldo = design['ldos'][0]
        self.assertEqual(ldo['id'], 'U1')
        self.assertEqual(ldo['vin_v'], 12.0)
        self.assertEqual(ldo['vout_v'], 3.3)
        self.assertEqual(ldo['iout_a'], 0.5)
        self.assertEqual(len(design['i2c_buses']), 1)
        self.assertEqual(design['i2c_buses'][0]['sda_pullup_ohm'], 10000.0)
        self.assertNotIn('scl_pullup_ohm', design['i2c_buses'][0])
        self.assertEqual(design['usb_c_ports'][0]['cc1_pulldown_ohm'], 5100.0)
        self.assertNotIn('cc2_pulldown_ohm', design['usb_c_ports'][0])
        cap_ids = {c['id'] for c in design['capacitors']}
        self.assertEqual(cap_ids, {'C_BULK', 'C_OUT'})
        self.assertEqual(len(design['io_links']), 1)

    def test_conversion_without_params_notes_missing_ldo_data(self):
        design = kicad_to_design(self.sch)
        self.assertEqual(design['ldos'], [])
        self.assertTrue(any('missing' in n for n in design.get('notes', [])))

    def test_missing_params_file(self):
        with self.assertRaises(InputError):
            load_kicad_design(DEMO, support.EXAMPLES / 'nope.json')


class ParserErrorTests(support.TmpMixin, unittest.TestCase):
    def test_parse_errors(self):
        path = self.write('bad.kicad_sch', '(not-a-schematic)')
        with self.assertRaises(InputError):
            load_schematic(path)
        path = self.write('empty.kicad_sch', '  ')
        with self.assertRaises(InputError):
            load_schematic(path)
        path = self.write('broken.kicad_sch', '(kicad_sch (version 1)')
        with self.assertRaises(InputError):
            load_schematic(path)

    def test_non_utf8(self):
        path = self.write_bytes('bin.kicad_sch', bytes([0xff, 0xfe, 0x80, 0x81]))
        with self.assertRaises(InputError):
            load_schematic(path)

    def test_symbol_and_label_without_position_are_skipped(self):
        # A truncated or hand-written schematic can omit (at ...).  Such
        # objects have no usable geometry and must be skipped, not crash.
        text = (
            '(kicad_sch (version 1) (generator test) (lib_symbols)\n'
            '  (symbol (lib_id "Device:R") (property "Reference" "R1") (property "Value" "10k"))\n'
            '  (label "SDA")\n'
            '  (wire (pts (xy 0 0) (xy 10 0))))'
        )
        path = self.write('no-at.kicad_sch', text)
        sch = load_schematic(path)
        self.assertEqual(sch.symbols, [])
        self.assertEqual(sch.labels, [])
        self.assertEqual(len(sch.wires), 1)

    def test_malformed_params_shapes_raise_input_error(self):
        for name, payload in (
            ('ldo-list.json', {'ldo_params': []}),
            ('extra-list.json', {'extra': []}),
            ('cap-list.json', {'capacitor_params': []}),
            ('ldo-entry.json', {'ldo_params': {'U1': 'nope'}}),
        ):
            with self.subTest(name=name):
                path = self.write(name, json.dumps(payload))
                with self.assertRaises(InputError):
                    load_kicad_design(DEMO, path)

    def test_null_optional_params_do_not_crash(self):
        payload = {
            'ambient_c': None,
            'ldo_params': {'U1': {'ta_c': None, 'iout_a': None}},
            'capacitor_params': {'C_OUT': {'esr_ohm': None}},
            'extra': None,
        }
        path = self.write('nulls.json', json.dumps(payload))
        design = load_kicad_design(DEMO, path)
        self.assertEqual(design['ambient_c'], 25.0)
        self.assertEqual(design['ldos'], [])


class RegressionFixTests(support.TmpMixin, unittest.TestCase):
    def test_scl_only_pullup_is_preserved_when_sda_is_missing(self):
        # Swap SDA and SCL on the demo schematic so SCL has a 10k pull-up to +3V3 and SDA floats.
        swapped = DEMO.read_text(encoding='utf-8')
        swapped = swapped.replace('"SDA"', '"__TMP_SDA__"').replace('"SCL"', '"SDA"').replace('"__TMP_SDA__"', '"SCL"')
        path = self.write('scl_only.kicad_sch', swapped)
        design = load_kicad_design(path, PARAMS)
        bus = design['i2c_buses'][0]
        self.assertEqual(bus['vdd_v'], 3.3)
        self.assertAlmostEqual(bus['scl_pullup_ohm'], 10000.0)
        self.assertNotIn('sda_pullup_ohm', bus)
        res = audit_design(design)
        i2c_ids = [f.component_id for f in res.findings if f.rule == 'I2C_PULLUP_ERROR' and f.severity == 'SMOKE']
        self.assertIn('I2C_1.SDA', i2c_ids)
        self.assertNotIn('I2C_1.SCL', i2c_ids)

    def test_params_rails_override_participates_in_extraction(self):
        # Replace +12V power symbol with +BATT (no intrinsic voltage) and supply it via params.rails.
        text = DEMO.read_text(encoding='utf-8').replace('+12V', '+BATT')
        sch_path = self.write('batt.kicad_sch', text)
        params_payload = json.loads(PARAMS.read_text(encoding='utf-8'))
        params_payload['rails'] = {'+BATT': 12.0}
        params_path = self.write('batt.params.json', json.dumps(params_payload))
        design = load_kicad_design(sch_path, params_path)
        self.assertEqual(design['rails']['+BATT'], 12.0)
        self.assertEqual(design['ldos'][0]['vin_v'], 12.0)
        cap = next(c for c in design['capacitors'] if c['id'] == 'C_BULK')
        self.assertEqual(cap['rail'], '+BATT')
        self.assertFalse(any("'+BATT'" in n for n in design.get('notes', [])))

    def test_params_rails_validation_rejects_bad_values(self):
        for bad in ({'VCC': True}, {'VCC': 'five'}, {'VCC': None}):
            with self.subTest(bad=bad):
                p = self.write('bad_rails.json', json.dumps({'rails': bad}))
                with self.assertRaises(InputError):
                    load_kicad_design(DEMO, p)

    def test_ldo_voltage_from_value_rejects_part_suffix_numbers(self):
        self.assertEqual(_ldo_voltage_from_value('AMS1117-3.3'), 3.3)
        self.assertEqual(_ldo_voltage_from_value('LM1117-3V3'), 3.3)
        self.assertEqual(_ldo_voltage_from_value('AMS1117-5V'), 5.0)
        self.assertEqual(_ldo_voltage_from_value('AP2112K-1.8V'), 1.8)
        self.assertIsNone(_ldo_voltage_from_value('MCP1700-3302'))
        self.assertIsNone(_ldo_voltage_from_value('HT7333-1'))
        self.assertIsNone(_ldo_voltage_from_value('SPX3819M5-L-3-3'))


class RatingUnitAndPropertyTests(support.TmpMixin, unittest.TestCase):
    def test_dc_ac_and_kv_suffixes(self):
        self.assertEqual(parse_voltage_rating('10uF 25VDC'), 25.0)
        self.assertEqual(parse_voltage_rating('1nF 1kV'), 1000.0)
        self.assertEqual(parse_voltage_rating('2.2nF/2.5kV'), 2500.0)
        self.assertEqual(parse_voltage_rating('100nF 275VAC'), 275.0)
        self.assertEqual(parse_voltage_rating('1kV 1nF'), 1000.0)
        self.assertEqual(parse_voltage_rating('10uF 25V/25VDC'), 25.0)
        self.assertIsNone(parse_voltage_rating('10uF 25VDC/50VDC'))
        self.assertIsNone(parse_voltage_rating('TVS5V'))

    def test_capacitor_rating_property_triggers_derating_audit(self):
        # Replace C_BULK's "10uF 6.3V" with bare Value "10uF" plus custom Rating/Voltage property.
        base = DEMO.read_text(encoding='utf-8')
        target = '(property "Value" "10uF 6.3V" (at 101.6 101.27 0))'
        self.assertIn(target, base)

        warn_path = self.write('cap_prop_warn.kicad_sch', base.replace(
            target,
            '(property "Value" "10uF" (at 101.6 101.27 0))\n\t\t(property "Rating" "16VDC" (at 101.6 101.27 0))',
        ))
        design_warn = load_kicad_design(warn_path, PARAMS)
        c_bulk = next(c for c in design_warn['capacitors'] if c['id'] == 'C_BULK')
        self.assertEqual(c_bulk['v_rated_v'], 16.0)
        res_warn = audit_design(design_warn)
        derate_warn = [f for f in res_warn.findings if f.component_id == 'C_BULK' and f.rule == 'CAP_DERATING_LOW']
        self.assertEqual(len(derate_warn), 1)
        self.assertEqual(derate_warn[0].severity, 'WARN')

        smoke_path = self.write('cap_prop_smoke.kicad_sch', base.replace(
            target,
            '(property "Value" "10uF" (at 101.6 101.27 0))\n\t\t(property "Voltage" "6.3V" (at 101.6 101.27 0))',
        ))
        design_smoke = load_kicad_design(smoke_path, PARAMS)
        res_smoke = audit_design(design_smoke)
        derate_smoke = [f for f in res_smoke.findings if f.component_id == 'C_BULK' and f.rule == 'CAP_DERATING_LOW']
        self.assertEqual(len(derate_smoke), 1)
        self.assertEqual(derate_smoke[0].severity, 'SMOKE')

    def test_suffixed_power_rails_and_word_bounded_signals(self):
        from smokecheck.kicad_parser import _power_voltage
        for net, expected in (
            ('+3V3_ESP', 3.3),
            ('+3V3_LOGIC', 3.3),
            ('+5V_SYS', 5.0),
            ('+5V_CART', 5.0),
            ('3V3_SENSOR', 3.3),
        ):
            self.assertAlmostEqual(_power_voltage(net), expected, msg=net)
        for sig in ('5V_EN', '3V3_EN', 'SDA_3V3', '5V_SENSE', '5V_PG',
                    '5V_DIN', '3V3_DOUT', '3V3_AIN', '3V3_AOUT', '5V_SDIN', '3V3_SDOUT'):
            self.assertIsNone(_power_voltage(sig), msg=sig)


if __name__ == '__main__':
    unittest.main()
