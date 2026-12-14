"""Tests for the 4-state contract solver and the ``run_coverify`` pipeline.

The solver is exercised through both backends: the pure-Python ``builtin``
solver always runs, and the ``z3`` backend is tested dynamically when
``z3-solver`` is installed.  When z3 is absent the explicit ``z3`` backend must
fail cleanly with an install hint (and ``auto`` must fall back to builtin).
"""
from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

from tests.support import SRC

if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from smokecheck.ir.board_ir import BoardIR, McuIR, PinElectricalContext, PowerSwitchIR  # noqa: E402
from smokecheck.ir.firmware_ir import FeatureFlags, FirmwareIR, FirmwarePinIntent  # noqa: E402
from smokecheck.ir.silicon_ir import SiliconChipSpec, SiliconPinSpec  # noqa: E402
from smokecheck.physics import InputError  # noqa: E402
from smokecheck.verifiers import run_coverify  # noqa: E402
from smokecheck.verifiers.state_smt import STATES, solve_4state_contracts  # noqa: E402
from tests.test_cross_rules import board, chip, ctx, fw, intent, mcu  # noqa: E402

try:  # pragma: no cover - availability probe
    import z3  # noqa: F401
    HAVE_Z3 = True
except ImportError:  # pragma: no cover
    HAVE_Z3 = False


def _switch():
    return PowerSwitchIR(regulator_ref='U2', en_net='SENS_EN', in_rail='+3V3',
                         out_rail='VDD_SENS', out_voltage_v=1.8, load_ics=['U3'])


def _backpower_board():
    sig = ctx(pin_name='PA1', net='SIG_A', connected_ic_pins=['U3.VDD'])
    en = ctx(pin_name='PA2', pin_number='2', net='SENS_EN')
    return board([mcu([sig, en])], switches=[_switch()])


def _backpower_fw():
    return fw({'PA1': intent(mode='OUTPUT_PP')},
              features=FeatureFlags(low_power_modes=('STOP',)))


def _contention_board():
    return board([mcu([ctx(ext_pullup_ohm=10000, ext_pullup_rail_v=5.0)])])


def _contention_fw():
    return fw({'PA1': intent(mode='OUTPUT_PP')})


def _bootstrap_chip():
    return chip([SiliconPinSpec(
        name='GPIO0', boot_constraint='PUP',
        strapping='High for SPI Boot; Low for Download Mode')])


def _bootstrap_board(spec):
    return board([mcu([ctx(pin_name='GPIO0', net='BOOT',
                           ext_pulldown_ohm=10000)], spec=spec)])


def _bootstrap_fw():
    return fw({'GPIO0': intent(pin_name='GPIO0', mode='INPUT')})


class BuiltinSolverTests(unittest.TestCase):
    def test_backpower_contract(self):
        findings, backend = solve_4state_contracts(
            _backpower_board(), _backpower_fw(), backend='builtin')
        self.assertEqual(backend, 'builtin')
        match = next(f for f in findings if f.rule == 'FW_HW_BACKPOWER_SLEEP')
        self.assertEqual(match.severity, 'SMOKE')
        self.assertEqual(set(match.witness.state_assignment), set(STATES))
        self.assertIn('I_clamp', match.witness.state_assignment['Sleep'])
        self.assertTrue(match.witness.calculation)

    def test_contention_contract(self):
        findings, backend = solve_4state_contracts(
            _contention_board(), _contention_fw(), backend='builtin')
        self.assertEqual(backend, 'builtin')
        match = next(f for f in findings if f.rule == 'FW_HW_PP_CONTENTION')
        self.assertIn('V_rail', match.witness.state_assignment['Active'])
        self.assertEqual(set(match.witness.state_assignment), set(STATES))

    def test_bootstrap_contract(self):
        spec = _bootstrap_chip()
        findings, backend = solve_4state_contracts(
            _bootstrap_board(spec), _bootstrap_fw(), spec, backend='builtin')
        self.assertEqual(backend, 'builtin')
        match = next(f for f in findings if f.rule == 'FW_HW_BOOTSTRAP_BRICK')
        self.assertIn('Reset', match.witness.state_assignment)
        self.assertIn('expected HIGH', match.witness.state_assignment['Reset'])

    def test_clean_board_has_no_contracts(self):
        b = board([mcu([ctx(ext_pullup_ohm=10000, ext_pullup_rail_v=3.3)])])
        f = fw({'PA1': intent(mode='OUTPUT_PP')})
        findings, backend = solve_4state_contracts(b, f, backend='builtin')
        self.assertEqual(backend, 'builtin')
        self.assertEqual(findings, [])

    def test_invalid_backend_raises(self):
        with self.assertRaises(InputError):
            solve_4state_contracts(_contention_board(), _contention_fw(),
                                   backend='nonsense')


class Z3BackendTests(unittest.TestCase):
    @unittest.skipUnless(HAVE_Z3, 'z3-solver not installed')
    def test_backpower_with_z3(self):
        findings, backend = solve_4state_contracts(
            _backpower_board(), _backpower_fw(), backend='z3')
        self.assertEqual(backend, 'z3')
        match = next(f for f in findings if f.rule == 'FW_HW_BACKPOWER_SLEEP')
        self.assertEqual(set(match.witness.state_assignment), set(STATES))
        self.assertIn('z3=', match.witness.calculation)

    @unittest.skipUnless(HAVE_Z3, 'z3-solver not installed')
    def test_contention_with_z3(self):
        findings, backend = solve_4state_contracts(
            _contention_board(), _contention_fw(), backend='z3')
        self.assertEqual(backend, 'z3')
        self.assertTrue(any(f.rule == 'FW_HW_PP_CONTENTION' for f in findings))
        match = next(f for f in findings if f.rule == 'FW_HW_PP_CONTENTION')
        self.assertIn('z3=', match.witness.calculation)

    @unittest.skipUnless(HAVE_Z3, 'z3-solver not installed')
    def test_bootstrap_with_z3(self):
        spec = _bootstrap_chip()
        findings, backend = solve_4state_contracts(
            _bootstrap_board(spec), _bootstrap_fw(), spec, backend='z3')
        self.assertEqual(backend, 'z3')
        self.assertTrue(any(f.rule == 'FW_HW_BOOTSTRAP_BRICK' for f in findings))

    @unittest.skipUnless(HAVE_Z3, 'z3-solver not installed')
    def test_auto_prefers_z3(self):
        _findings, backend = solve_4state_contracts(
            _contention_board(), _contention_fw(), backend='auto')
        self.assertEqual(backend, 'z3')

    def test_explicit_z3_without_install_raises_with_hint(self):
        from unittest.mock import patch
        with patch.dict(sys.modules, {'z3': None}):
            with self.assertRaises(InputError) as caught:
                solve_4state_contracts(_contention_board(), _contention_fw(),
                                       backend='z3')
            self.assertIn('pip install smokecheck[smt]', str(caught.exception))

    def test_auto_falls_back_to_builtin(self):
        from unittest.mock import patch
        with patch.dict(sys.modules, {'z3': None}):
            _findings, backend = solve_4state_contracts(
                _contention_board(), _contention_fw(), backend='auto')
            self.assertEqual(backend, 'builtin')


# ---------------------------------------------------------------- end to end

def _pin(num, name, x, y):
    return (
        f'      (pin bidirectional line (at {x} {y} 0) (length 0)\n'
        f'        (name "{name}" (effects (font (size 1.27 1.27))))\n'
        f'        (number "{num}" (effects (font (size 1.27 1.27)))))\n')


def _power_lib(lib, value):
    short = lib.split(':', 1)[1]
    return (
        f'    (symbol "{lib}" (power) (pin_names (offset 0)) (in_bom yes) (on_board yes)\n'
        f'      (property "Reference" "#PWR" (at 0 0 0))\n'
        f'      (property "Value" "{value}" (at 0 0 0))\n'
        f'      (symbol "{short}_1_1" (pin power_in line (at 0 0 0) (length 0)\n'
        f'        (name "{value}" (effects (font (size 1.27 1.27))))\n'
        f'        (number "1" (effects (font (size 1.27 1.27)))))))\n')


def make_schematic(pullup_5v: bool = False) -> str:
    lib = ('    (symbol "MCU_ST_STM32:STM32F103C8Tx" (pin_names (offset 1.016))\n'
           '      (in_bom yes) (on_board yes)\n'
           '      (property "Reference" "U" (at 0 0 0))\n'
           '      (property "Value" "STM32F103C8Tx" (at 0 0 0))\n'
           '      (symbol "STM32F103C8Tx_1_1"\n')
    lib += _pin('1', 'PA1', 0, 0)
    lib += _pin('2', 'PA2', 0, 2.54)
    lib += _pin('3', 'PB6', 0, 5.08)
    lib += '        (pin power_in line (at 5.08 0 0) (length 0)\n'
    lib += '          (name "VDD" (effects (font (size 1.27 1.27))))\n'
    lib += '          (number "4" (effects (font (size 1.27 1.27)))))\n'
    lib += '        (pin power_in line (at 5.08 2.54 0) (length 0)\n'
    lib += '          (name "VSS" (effects (font (size 1.27 1.27))))\n'
    lib += '          (number "5" (effects (font (size 1.27 1.27)))))\n'
    lib += '      ))\n'
    lib += _power_lib('power:+3V3', '+3V3')
    lib += _power_lib('power:GND', 'GND')
    if pullup_5v:
        lib += _power_lib('power:+5V', '+5V')
        lib += ('    (symbol "Device:R" (pin_numbers hide) (pin_names (offset 0))\n'
                '      (in_bom yes) (on_board yes)\n'
                '      (property "Reference" "R" (at 0 0 0))\n'
                '      (property "Value" "R" (at 0 0 0))\n'
                '      (symbol "R_1_1"\n'
                '        (pin passive line (at 0 2.54 270) (length 0)\n'
                '          (name "~" (effects (font (size 1.27 1.27))))\n'
                '          (number "1" (effects (font (size 1.27 1.27)))))\n'
                '        (pin passive line (at 0 -2.54 90) (length 0)\n'
                '          (name "~" (effects (font (size 1.27 1.27))))\n'
                '          (number "2" (effects (font (size 1.27 1.27)))))))\n')

    text = '(kicad_sch (version 20230121) (generator eeschema)\n'
    text += '  (lib_symbols\n' + lib + '  )\n'
    text += ('  (symbol (lib_id "MCU_ST_STM32:STM32F103C8Tx") (at 100 100 0) (unit 1)\n'
             '    (property "Reference" "U1" (at 0 0 0))\n'
             '    (property "Value" "STM32F103C8T6" (at 0 0 0))\n'
             '    (instances (project "t" (path "/root" (reference "U1") (unit 1)))))\n')
    text += ('  (symbol (lib_id "power:+3V3") (at 105.08 100 0) (unit 1)\n'
             '    (property "Reference" "#PWR01" (at 0 0 0))\n'
             '    (property "Value" "+3V3" (at 0 0 0))\n'
             '    (pin "1" (uuid 00000000-0000-0000-0000-000000000001))\n'
             '    (instances (project "t" (path "/root" (reference "#PWR01") (unit 1)))))\n')
    text += ('  (symbol (lib_id "power:GND") (at 105.08 97.46 0) (unit 1)\n'
             '    (property "Reference" "#PWR02" (at 0 0 0))\n'
             '    (property "Value" "GND" (at 0 0 0))\n'
             '    (pin "1" (uuid 00000000-0000-0000-0000-000000000002))\n'
             '    (instances (project "t" (path "/root" (reference "#PWR02") (unit 1)))))\n')
    for name, x, y in (('SCL', 100, 100), ('SDA', 100, 97.46), ('LED', 100, 94.92)):
        text += (f'  (global_label "{name}" (shape input) (at {x} {y} 0)\n'
                 f'    (effects (font (size 1.27 1.27)) (justify left)))\n')
    if pullup_5v:
        # A 10 kOhm pull-up from the LED net (PB6) to a 5 V rail.
        text += ('  (symbol (lib_id "Device:R") (at 100 90 0) (unit 1)\n'
                 '    (property "Reference" "R1" (at 0 0 0))\n'
                 '    (property "Value" "10k" (at 0 0 0))\n'
                 '    (instances (project "t" (path "/root" (reference "R1") (unit 1)))))\n')
        text += ('  (symbol (lib_id "power:+5V") (at 100 84.92 0) (unit 1)\n'
                 '    (property "Reference" "#PWR03" (at 0 0 0))\n'
                 '    (property "Value" "+5V" (at 0 0 0))\n'
                 '    (pin "1" (uuid 00000000-0000-0000-0000-000000000003))\n'
                 '    (instances (project "t" (path "/root" (reference "#PWR03") (unit 1)))))\n')
        text += ('  (wire (pts (xy 100 94.92) (xy 100 92.54))'
                 ' (stroke (width 0) (type default)) (uuid 00000000-0000-0000-0000-000000000010))\n')
        text += ('  (wire (pts (xy 100 87.46) (xy 100 84.92))'
                 ' (stroke (width 0) (type default)) (uuid 00000000-0000-0000-0000-000000000011))\n')
    text += ')\n'
    return text


IOC_TEXT = '''\
Mcu.Name=STM32F103C8T6
Mcu.UserName=STM32F103C8T6
PA1.Signal=I2C1_SCL
PA2.Signal=I2C1_SDA
PB6.Signal=GPIO_Output
PB6.GPIO_ModeDefaultOutputPP=GPIO_MODE_OUTPUT_PP
PB6.GPIO_PuPd=GPIO_NOPULL
I2C1.I2C_Speed_Mode=I2C_Fast
RCC.HSEState=RCC_HSE_OFF
'''

PCB_TEXT = '''(kicad_pcb (version 20221018) (generator pcbnew)
  (footprint "Resistor_SMD:R_0603"
    (property "Reference" "R1" (at 0 0 0))
    (property "Value" "10k" (at 0 0 0)))
)
'''

BOM_TEXT = 'Designator,Value,Footprint\nR1,10k,R_0603\n'


class RunCoverifyEndToEndTests(unittest.TestCase):
    def setUp(self):
        self._td = tempfile.TemporaryDirectory()
        self.addCleanup(self._td.cleanup)
        self.tmp = Path(self._td.name)
        self.sch = self.tmp / 'board.kicad_sch'
        self.sch.write_text(make_schematic(), encoding='utf-8')
        self.ioc = self.tmp / 'board.ioc'
        self.ioc.write_text(IOC_TEXT, encoding='utf-8')

    def test_pipeline_detects_floating_i2c(self):
        result = run_coverify(self.sch, self.ioc, mcu='STM32F103C8T6')
        self.assertEqual(result.firmware_summary['source_kind'], 'ioc')
        self.assertEqual(result.board_summary['name'], 'board')
        self.assertTrue(result.findings)
        match = next(f for f in result.findings
                     if f.rule == 'FW_HW_DOUBLE_NO_PULLUP')
        self.assertEqual(match.severity, 'SMOKE')
        self.assertTrue(match.witness.hw_evidence)
        self.assertEqual(result.status, 'FAIL')
        self.assertEqual(result.exit_code, 1)

    def test_smt_builtin_backend_enriches_states(self):
        result = run_coverify(self.sch, self.ioc, mcu='STM32F103C8T6',
                              smt=True, smt_backend='builtin')
        self.assertEqual(result.smt_backend, 'builtin')
        self.assertTrue(all(f.witness.state_assignment for f in result.findings))

    def test_auto_discovers_sibling_pcb_and_bom(self):
        (self.tmp / 'board.kicad_pcb').write_text(PCB_TEXT, encoding='utf-8')
        (self.tmp / 'bom.csv').write_text(BOM_TEXT, encoding='utf-8')
        result = run_coverify(self.sch, self.ioc, mcu='STM32F103C8T6')
        joined = '\n'.join(result.notes)
        self.assertIn('auto-discovered PCB file', joined)
        self.assertIn('auto-discovered BOM file', joined)
        self.assertTrue(result.board_summary['pcb_enriched'])

    def test_smt_enriches_contention_state_assignment(self):
        sch = self.tmp / 'pullup.kicad_sch'
        sch.write_text(make_schematic(pullup_5v=True), encoding='utf-8')
        result = run_coverify(sch, self.ioc, mcu='STM32F103C8T6',
                              smt=True, smt_backend='builtin')
        match = next(f for f in result.findings
                     if f.rule == 'FW_HW_PP_CONTENTION')
        active = match.witness.state_assignment['Active']
        self.assertIn('V_rail', active)
        self.assertIn('5', active)

    def test_strict_flag_propagates(self):
        result = run_coverify(self.sch, self.ioc, mcu='STM32F103C8T6', strict=True)
        self.assertTrue(result.strict)

    def test_unknown_mcu_override_raises(self):
        with self.assertRaises(InputError):
            run_coverify(self.sch, self.ioc, mcu='NOT-A-REAL-MCU')

    def test_missing_schematic_raises(self):
        with self.assertRaises(InputError):
            run_coverify(self.tmp / 'missing.kicad_sch', self.ioc)

    def test_smt_parity_switched_rail_pullup_and_low_rail_external_driver(self):
        from smokecheck.ir.board_ir import BoardIR, McuIR, PinElectricalContext, PowerSwitchIR
        from smokecheck.ir.firmware_ir import FeatureFlags, FirmwareIR, FirmwarePinIntent
        from smokecheck.ir.silicon_ir import SiliconChipSpec, SiliconPinSpec
        from smokecheck.silicon_db.loader import get_silicon_db
        from smokecheck.verifiers.cross_rules import run_cross_rules
        from smokecheck.verifiers.state_smt import solve_4state_contracts

        # P0-2a: pull-up sits on the switched rail itself + safe ANALOG sleep -> clean
        b_sw = BoardIR(
            name='sw',
            mcus=[McuIR(ref='U1', value='STM32F405RGT6', pin_contexts={
                'PA0': PinElectricalContext(
                    mcu_ref='U1', pin_name='PA0', pin_number='0', net_name='EN',
                ),
                'PA1': PinElectricalContext(
                    mcu_ref='U1', pin_name='PA1', pin_number='1', net_name='SIG',
                    vdd_domain_v=3.3, ext_pullup_ohm=4700, ext_pullup_rail_v=3.3,
                    ext_pullup_ref='R1', connected_ic_pins=['U2.IN'],
                    connected_ic_series_r={'U2': 0.0},
                ),
            })],
            power_switches=[PowerSwitchIR(regulator_ref='U3', en_net='EN',
                                          out_rail='3V3_SW', out_voltage_v=3.3, load_ics=['U2'])],
        )
        f_sw = FirmwareIR(
            source_kind='ioc',
            source_files=('a.ioc',),
            pins={'PA1': FirmwarePinIntent(pin_name='PA1', source_loc='a.ioc:1',
                                           mode='OUTPUT_PP', sleep_mode='ANALOG')},
            features=FeatureFlags(low_power_modes=('stop',)),
        )
        self.assertEqual(run_cross_rules(b_sw, f_sw).findings, [])
        res_sw_builtin, _ = solve_4state_contracts(b_sw, f_sw, backend='builtin')
        self.assertEqual(res_sw_builtin, [])
        res_sw_auto, _ = solve_4state_contracts(b_sw, f_sw, backend='auto')
        self.assertEqual(res_sw_auto, [])

        # P0-2b: external PP driver with ext_pullup_rail_v < vdd_domain_v must NOT drop in Z3
        b_ext = BoardIR(
            name='ext',
            mcus=[McuIR(ref='U1', value='STM32F405RGT6', pin_contexts={
                'PA2': PinElectricalContext(
                    mcu_ref='U1', pin_name='PA2', pin_number='2', net_name='BUS',
                    vdd_domain_v=3.3, ext_pullup_ohm=10000, ext_pullup_rail_v=1.8,
                    external_pp_driver=True,
                ),
            })],
        )
        f_ext = FirmwareIR(
            source_kind='ioc',
            source_files=('a.ioc',),
            pins={'PA2': FirmwarePinIntent(pin_name='PA2', source_loc='a.ioc:2', mode='OUTPUT_PP')},
        )
        res_ext_z3, _ = solve_4state_contracts(b_ext, f_ext, backend='auto')
        self.assertEqual([f.rule for f in res_ext_z3], ['FW_HW_PP_CONTENTION'])

        # P0-1 + P1-6: real STM32F405RGT6 BOOT0 brick + WARN severity for GPIO15 strap
        db = get_silicon_db()
        stm_spec = db.lookup_chip('STM32F405RGT6')
        b_boot = BoardIR(
            name='boot',
            mcus=[McuIR(ref='U1', value='STM32F405RGT6', silicon_spec=stm_spec, pin_contexts={
                'BOOT0': PinElectricalContext(
                    mcu_ref='U1', pin_name='BOOT0', pin_number='60', net_name='BOOT0',
                    ext_pullup_ohm=10000, ext_pullup_rail_v=3.3, ext_pullup_ref='R9',
                ),
            })],
        )
        res_boot, _ = solve_4state_contracts(b_boot, FirmwareIR(source_kind='ioc', source_files=('a.ioc',)), stm_spec, backend='builtin')
        self.assertEqual([f.rule for f in res_boot], ['FW_HW_BOOTSTRAP_BRICK'])

        esp_spec = SiliconChipSpec(
            part_number='ESP32-TEST', family='ESP32', vendor='Espressif',
            vdd_nominal_v=3.3, vdd_max_v=3.6,
            pins={'GPIO15': SiliconPinSpec(name='GPIO15', boot_constraint='PUP', strapping='UART0 log')},
            source_license='test', source_commit='test',
        )
        b_warn = BoardIR(
            name='warn',
            mcus=[McuIR(ref='U1', value='ESP32', silicon_spec=esp_spec, pin_contexts={
                'GPIO15': PinElectricalContext(
                    mcu_ref='U1', pin_name='GPIO15', pin_number='23', net_name='GPIO15',
                    ext_pulldown_ohm=10000,
                ),
            })],
        )
        res_warn, _ = solve_4state_contracts(b_warn, FirmwareIR(source_kind='espidf', source_files=('main.c',)), esp_spec, backend='builtin')
        self.assertEqual([(f.rule, f.severity) for f in res_warn], [('FW_HW_BOOTSTRAP_BRICK', 'WARN')])

    @unittest.skipUnless(HAVE_Z3, 'z3-solver not installed')
    def test_z3_symbolic_state_proves_safe_tristate_unsat_and_witness_sat(self):
        from smokecheck.verifiers.state_smt import _Contract, _import_z3, _z3_check
        z3 = _import_z3()
        self.assertIsNotNone(z3)

        safe_c = _Contract(
            kind='backpower', rule='FW_HW_BACKPOWER_SLEEP', severity='SMOKE',
            component_id='U1', pin_name='PA1', net_name='SIG',
            hw_evidence='U1.PA1', fw_evidence='sleep=ANALOG', silicon_evidence='3.3V',
            formula='I_clamp > 5 mA', message='test', fix='test', states=('Sleep',),
            v_domain=3.3, v_rail=3.3, v_pin=3.3, v_sub=0.0, r_lim=100.0,
            en_off_in_sleep=True, always_on_pullup=False, sleep_safe_tristate=True,
            driven_pp=False, v_sub_on=3.3,
        )
        self.assertIsNone(_z3_check(z3, safe_c))

        bad_c = _Contract(
            kind='backpower', rule='FW_HW_BACKPOWER_SLEEP', severity='SMOKE',
            component_id='U1', pin_name='PA1', net_name='SIG',
            hw_evidence='U1.PA1', fw_evidence='sleep=OUTPUT_PP', silicon_evidence='3.3V',
            formula='I_clamp > 5 mA', message='test', fix='test', states=('Sleep',),
            v_domain=3.3, v_rail=3.3, v_pin=3.3, v_sub=0.0, r_lim=100.0,
            en_off_in_sleep=True, always_on_pullup=False, sleep_safe_tristate=False,
            driven_pp=True, v_sub_on=3.3,
        )
        res = _z3_check(z3, bad_c)
        self.assertIsNotNone(res)
        self.assertIn('en=0 drv=1 hi=1', res[1]['Sleep'])

        always_on_low = _Contract(
            kind='backpower', rule='FW_HW_BACKPOWER_SLEEP', severity='SMOKE',
            component_id='U1', pin_name='PA1', net_name='SIG',
            hw_evidence='U1.PA1', fw_evidence='sleep=OUTPUT_PP', silicon_evidence='3.3V',
            formula='I_clamp > 5 mA', message='test', fix='test', states=('Sleep',),
            v_domain=3.3, v_rail=3.3, v_pin=3.3, v_sub=0.0, r_lim=100.0,
            en_off_in_sleep=True, always_on_pullup=True, sleep_safe_tristate=False,
            sleep_low=True, driven_pp=True, v_sub_on=3.3,
        )
        self.assertIsNotNone(_z3_check(z3, always_on_low))


if __name__ == '__main__':
    unittest.main()
