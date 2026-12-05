"""Regression tests for defects found on the real-board corpus (2026-12-05).

Each test pins a failure that was measured on real open-source KiCad schematics
before the fix. The board named in a test is one of 59 open-source KiCad boards
that were used as the measuring set on 2026-12-05; the schematic here is a
minimal hand-written reproduction of the same wiring, so the test needs no
corpus files to run.

Where a table is marked "real", every entry was checked against that set of
boards. The other entries are the same spelling with a number the boards do
not happen to use; they pin the rule, not a board.
"""
import unittest

from smokecheck.kicad_parser import kicad_to_design, load_schematic

MIN_KICAD = '(kicad_sch (version 20230121) (generator eeschema)'


def _power_sym(lib_id: str, ref: str, value: str, x: float, y: float) -> str:
    return (f'  (symbol (lib_id "{lib_id}") (at {x} {y} 0) (unit 1)'
            f' (property "Reference" "{ref}" (at 0 0 0))'
            f' (property "Value" "{value}" (at 0 0 0))'
            f' (pin "1" (uuid 00000000-0000-0000-0000-000000000001))'
            f' (instances (project "t" (path "/root" (reference "{ref}") (unit 1)))))')


def _two_pin_res(ref: str, value: str, x: float, y: float, lib='Device:R') -> str:
    return (f'  (symbol (lib_id "{lib}") (at {x} {y} 0) (unit 1)'
            f' (property "Reference" "{ref}" (at 0 0 0))'
            f' (property "Value" "{value}" (at 0 0 0))'
            f' (pin "1" (uuid 00000000-0000-0000-0000-000000000002))'
            f' (pin "2" (uuid 00000000-0000-0000-0000-000000000003))'
            f' (instances (project "t" (path "/root" (reference "{ref}") (unit 1)))))')


LIB_PINS = '''  (lib_symbols
    (symbol "power:GND" (power) (pin_names (offset 0)) (in_bom yes) (on_board yes)
      (property "Reference" "#PWR" (at 0 0 0))
      (property "Value" "GND" (at 0 0 0))
      (symbol "GND_0_1" (pin power_in line (at 0 0 0) (length 0)
        (name "GND" (effects (font (size 1.27 1.27)))) (number "1" (effects (font (size 1.27 1.27)))))))
    (symbol "power:+5V" (power) (pin_names (offset 0)) (in_bom yes) (on_board yes)
      (property "Reference" "#PWR" (at 0 0 0))
      (property "Value" "+5V" (at 0 0 0))
      (symbol "+5V_0_1" (pin power_in line (at 0 0 0) (length 0)
        (name "+5V" (effects (font (size 1.27 1.27)))) (number "1" (effects (font (size 1.27 1.27)))))))
    (symbol "power:PWR_FLAG" (power) (pin_names (offset 0)) (in_bom yes) (on_board yes)
      (property "Reference" "#FLG" (prefixed_by "#FLG") (at 0 0 0))
      (property "Reference" "#FLG" (at 0 0 0))
      (property "Value" "PWR_FLAG" (at 0 0 0))
      (symbol "PWR_FLAG_0_1" (pin power_out line (at 0 0 0) (length 0)
        (name "pwr" (effects (font (size 1.27 1.27)))) (number "1" (effects (font (size 1.27 1.27)))))))
    (symbol "Device:R" (pin_numbers hide) (pin_names (offset 0)) (in_bom yes) (on_board yes)
      (property "Reference" "R" (at 0 0 0))
      (property "Value" "R" (at 0 0 0))
      (symbol "R_0_1" (rectangle (start -1.016 -2.54) (end 1.016 2.54)))
      (symbol "R_1_1" (pin passive line (at 0 3.81 270) (length 1.27)
        (name "~" (effects (font (size 1.27 1.27)))) (number "1" (effects (font (size 1.27 1.27)))))
        (pin passive line (at 0 -3.81 90) (length 1.27)
        (name "~" (effects (font (size 1.27 1.27)))) (number "2" (effects (font (size 1.27 1.27)))))))
  )
'''


def _wire(x1: float, y1: float, x2: float, y2: float) -> str:
    return (f'  (wire (pts (xy {x1} {y1}) (xy {x2} {y2}))'
            f' (stroke (width 0) (type default)) (uuid 00000000-0000-0000-0000-000000000010))')


def _flag(x: float, y: float) -> str:
    return _power_sym('power:PWR_FLAG', '#FLG01', 'PWR_FLAG', x, y)


def _net_test_schematic() -> str:
    """Two separate nets, each carrying one PWR_FLAG.

    +5V rail: a power symbol and a PWR_FLAG on the same wire.
    GND rail:  a power symbol and a PWR_FLAG on another wire, far from the first.

    The two flags share the value ``PWR_FLAG``. Treating that value as a net
    name merges +5V and GND into one net.
    """
    top = _wire(50, 50, 60, 50)
    bottom = _wire(50, 100, 60, 100)
    parts = [
        MIN_KICAD,
        LIB_PINS,
        # +5V rail
        _power_sym('power:+5V', '#PWR01', '+5V', 50, 50),
        _flag(60, 50),
        top,
        # GND rail
        _power_sym('power:GND', '#PWR02', 'GND', 50, 100),
        _flag(60, 100),
        bottom,
        # A resistor between the two rails lets a test read both net names.
        _two_pin_res('R1', '10k', 50, 50),
        ')\n',
    ]
    return '\n'.join(parts)


def _load(text: str):
    import tempfile
    from pathlib import Path
    with tempfile.TemporaryDirectory() as tmp:
        p = Path(tmp) / 't.kicad_sch'
        p.write_text(text, encoding='utf-8')
        return load_schematic(p)


class PwrFlagTests(unittest.TestCase):
    def test_pwr_flag_does_not_merge_two_rails(self):
        sch = _load(_net_test_schematic())
        flags = [s for s in sch.symbols if s.lib_id == 'power:PWR_FLAG']
        self.assertEqual(len(flags), 2)
        nets = {s.pins[0].net for s in flags if s.pins}
        # Before the fix both flags reported "GND": the two rails were merged.
        self.assertEqual(len(nets), 2, f'rails were merged through PWR_FLAG: {nets}')

    def test_pwr_flag_does_not_swallow_a_rail(self):
        sch = _load(_net_test_schematic())
        five = [s for s in sch.symbols if s.value == '+5V' and s.pins]
        gnd = [s for s in sch.symbols if s.value == 'GND' and s.pins]
        self.assertEqual(len(five), 1)
        self.assertEqual(len(gnd), 1)
        self.assertEqual(five[0].pins[0].net, '+5V')
        self.assertEqual(gnd[0].pins[0].net, 'GND')

    def test_rails_reach_the_design(self):
        sch = _load(_net_test_schematic())
        design = kicad_to_design(sch)
        self.assertEqual(design['rails'].get('+5V'), 5.0)
        # GND must stay a ground net at 0 V. If the rails merged, the design
        # would describe a board with its supply shorted to ground.
        self.assertEqual(sch.power_nets.get('GND'), 0.0)
        self.assertNotIn('GND', design['rails'])
        gnd_pins = [p.net for s in sch.symbols if s.value == 'GND'
                    and s.reference.startswith('#PWR') for p in s.pins]
        self.assertEqual(gnd_pins, ['GND'])


class RailNameTests(unittest.TestCase):
    """Voltage from a net name.

    Real net names (checked against the boards): v33, +3V3_INT, +3.0VA, 3V3_A,
    +3V3, +3.3V, +5V, VBUS, 12V, +18V, 1V8, 2V5. The rest of NAMED is the same
    spelling with a number those boards do not use.
    """

    # A number in a power-style name gives the voltage.
    NAMED = {
        'v33': 3.3,            # nyan-keys: the I2C pull-up rail, was unrecognised
        '+3V3_INT': 3.3,      # ProtoConn
        '+3.0VA': 3.0,        # analog rail, suffix A
        'VDD_3V3': 3.3,       # prefix VDD_
        'P3V3': 3.3,          # Raspberry Pi style prefix P
        'VCC_3V3': 3.3,
        '3V3_A': 3.3,
        'VDDA_3V3': 3.3,
        '3V3': 3.3, '+3V3': 3.3, '+3.3V': 3.3,
        '+5V': 5.0, '5V0': 5.0, 'VBUS': 5.0, '+5VA': 5.0,
        '12V': 12.0, '+18V': 18.0, '+24V': 24.0, 'VDD_1V8': 1.8,
        '1V8': 1.8, '2V5': 2.5,
    }

    # No voltage in the name. The tool must say so instead of guessing:
    # a wrong rail voltage produces a false SMOKE on a correct board.
    UNNAMED = [
        'VCC', 'VDD', 'VDDH', 'VDD_NRF', 'IPS', 'VDC', 'VBAT', '+BATT', 'BATT+',
        'VIN', 'V+', 'VCC_CART', 'VCC-DDR', 'AVDD', 'DVDD', 'VDDA',
    ]

    # Signal nets that happen to contain a voltage-looking token.
    SIGNALS = [
        'SDA_3V3', 'SCL_3V3', 'IO10_', 'USB_CC1', 'ADC_5V_IN', 'TX_3V3',
        '3V3_EN', '5V_TRIG', 'N$18', '3V3_OE',
    ]

    def test_named_rails_give_a_voltage(self):
        from smokecheck.kicad_parser import _power_voltage
        for name, want in self.NAMED.items():
            with self.subTest(name=name):
                got = _power_voltage(name)
                self.assertIsNotNone(got)
                assert got is not None
                self.assertAlmostEqual(got, want)

    def test_unnamed_rails_stay_unknown(self):
        from smokecheck.kicad_parser import _power_voltage
        for name in self.UNNAMED:
            with self.subTest(name=name):
                self.assertIsNone(_power_voltage(name))

    def test_signal_nets_are_not_rails(self):
        from smokecheck.kicad_parser import _power_voltage
        for name in self.SIGNALS:
            with self.subTest(name=name):
                self.assertIsNone(_power_voltage(name))

    def test_no_finite_number_no_crash(self):
        from smokecheck.kicad_parser import _power_voltage
        for name in ('', '   ', '-', '+', 'V', 'VV', '3', '1.2.3V', '0V', None):
            if name is None:
                continue
            _power_voltage(name)  # must not raise


class CapValueTests(unittest.TestCase):
    """Capacitor values as written on the corpus boards."""

    # value -> microfarads. Real on the boards, except `22p1` (same rule).
    NAMED = {
        '100n': 0.1, '10u': 10.0, '1u': 1.0, '1n': 0.001, '10n': 0.01,
        '18p': 1.8e-5, '220p': 2.2e-4, '470n': 0.47, '4u7': 4.7, '100u': 100.0,
        '100nF': 0.1, '0.1uF': 0.1, '0.1µF': 0.1, '100NF': 0.1, '10µF': 10.0,
        '220u-63V': 220.0, '47u-50V': 47.0, '3300u-6V3': 3300.0,
        '3N9 COG': 0.0039, '22p1': 2.21e-5, '1000u-25V': 1000.0,
    }

    # value -> volts rating written in the same field.
    RATED = {
        '220u-63V': 63.0, '47u-50V': 50.0, '47u-63V-BP': 63.0,
        '22u-50V': 50.0, '3300u-6V3': 6.3, '47uF 25V': 25.0,
    }

    def test_values_give_a_capacitance(self):
        from smokecheck.kicad_parser import parse_capacitance_uf
        for value, want in self.NAMED.items():
            with self.subTest(value=value):
                got = parse_capacitance_uf(value)
                self.assertIsNotNone(got)
                assert got is not None
                self.assertAlmostEqual(got, want, places=9)

    def test_rating_in_the_same_field(self):
        from smokecheck.kicad_parser import parse_voltage_rating
        for value, want in self.RATED.items():
            with self.subTest(value=value):
                got = parse_voltage_rating(value)
                self.assertIsNotNone(got)
                assert got is not None
                self.assertAlmostEqual(got, want)

    def test_no_rating_means_none(self):
        from smokecheck.kicad_parser import parse_voltage_rating
        for value in ('100n', '10u', '4u7', 'C_Small', 'C', 'C 0603', '', None):
            with self.subTest(value=value):
                self.assertIsNone(parse_voltage_rating(value))


class RedTeamRound2Tests(unittest.TestCase):
    """Each case was reported by an independent read-only review on 2026-12-05
    and reproduced before the fix. All three produced a wrong number or a lost
    one; each line names the input and the result that is required."""

    def test_io_suffix_keeps_its_voltage(self):
        # The suffix table dropped IO, so 3V3_IO went from 3.3 V to unknown.
        from smokecheck.kicad_parser import _power_voltage
        for name, want in (('3V3_IO', 3.3), ('3V3IO', 3.3), ('+3V3_IO', 3.3),
                           ('5V_IO', 5.0), ('12V_IO', 12.0)):
            with self.subTest(name=name):
                self.assertAlmostEqual(_power_voltage(name), want)

    def test_two_voltages_in_one_value_is_no_rating(self):
        # `4.7uF 2V5-25V`: the field states two voltages and does not say which
        # one is the rating. Reading 2.5 V for it would put a false SMOKE on a
        # part that is rated 25 V.
        from smokecheck.kicad_parser import parse_voltage_rating
        for value in ('4.7uF 2V5-25V', '4.7uF 2V5/25V', '16V 10uF 25V', '50V/100nF/63V'):
            with self.subTest(value=value):
                self.assertIsNone(parse_voltage_rating(value))

    def test_one_voltage_after_the_value_is_the_rating(self):
        # One voltage in the field is the rating, whatever its size.
        from smokecheck.kicad_parser import parse_voltage_rating
        for value, want in (('10uF 2V5', 2.5), ('47uF 25V', 25.0), ('16V 10uF', 16.0),
                            ('10u/16V', 16.0), ('22pF/50V', 50.0)):
            with self.subTest(value=value):
                self.assertAlmostEqual(parse_voltage_rating(value), want)

    def test_uppercase_v_two_digits_is_not_tenths(self):
        # V24 is 24 V on boards that name rails V48P / V35P. Not 2.4 V.
        from smokecheck.kicad_parser import _power_voltage
        for name in ('V24', 'V36', 'V48', 'V50', 'V28', 'V90', 'V05', 'V00', 'V12', 'V18'):
            with self.subTest(name=name):
                self.assertIsNone(_power_voltage(name))

    def test_lowercase_v_still_reads(self):
        from smokecheck.kicad_parser import _power_voltage
        self.assertAlmostEqual(_power_voltage('v33'), 3.3)
        self.assertIsNone(_power_voltage('v12'))


class FixIsRealTests(unittest.TestCase):
    """Each test here builds the pre-fix behaviour and checks that the fix matters.

    A regression test that would also pass without the fix proves nothing. These
    rebuild the old behaviour in place and assert the measurement moves.
    """

    def test_pwr_flag_tests_fail_without_the_fix(self):
        import smokecheck.kicad_parser as kp
        original = kp._is_power_symbol
        kp._is_power_symbol = lambda sym: sym.lib_id.startswith('power:') or sym.reference.startswith('#PWR')
        try:
            sch = _load(_net_test_schematic())
            flags = [s for s in sch.symbols if s.lib_id == 'power:PWR_FLAG']
            merged_nets = {s.pins[0].net for s in flags if s.pins}
        finally:
            kp._is_power_symbol = original
        # With the old rule both flags land on one net: this is the defect.
        self.assertEqual(len(merged_nets), 1, 'the control no longer reproduces the defect; this test proves nothing')
        # With the fix they are on two nets.
        sch = _load(_net_test_schematic())
        flags = [s for s in sch.symbols if s.lib_id == 'power:PWR_FLAG']
        self.assertEqual(len({s.pins[0].net for s in flags if s.pins}), 2)


class CapUnitGuardTests(unittest.TestCase):
    """M and F are not unit prefixes on their own. Reported by review, 2026-12-05.

    None of the 741 corpus capacitors writes a bare `M` or `F`. Reading them as
    prefixes turned a tolerance letter into farads: `104M` (100 nF, 20 %) came
    out as 104000 uF, and `1M 1uF` changed from 1.0 to 1000.0.
    """

    def test_part_codes_and_dielectrics_are_not_capacitances(self):
        from smokecheck.kicad_parser import parse_capacitance_uf
        for value in ('104M', '106M', '474M', '226M', '1812M', 'Z5U', 'C 0603'):
            with self.subTest(value=value):
                self.assertIsNone(parse_capacitance_uf(value))

    def test_rating_or_note_before_the_value_does_not_win(self):
        from smokecheck.kicad_parser import parse_capacitance_uf
        self.assertAlmostEqual(parse_capacitance_uf('1M 1uF'), 1.0)
        self.assertAlmostEqual(parse_capacitance_uf('1M-1uF'), 1.0)

    def test_units_that_do_occur_still_read(self):
        from smokecheck.kicad_parser import parse_capacitance_uf
        for value, want in (('0.1µF', 0.1), ('10µf', 10.0), ('1UF', 1.0), ('100NF', 0.1),
                            ('22pF', 2.2e-5), ('3N9 COG', 0.0039), ('4u7', 4.7), ('100n', 0.1)):
            with self.subTest(value=value):
                self.assertAlmostEqual(parse_capacitance_uf(value), want)


def main():
    unittest.main()


if __name__ == '__main__':
    main()
