"""Tests for the nine deterministic cross-layer rules.

Every rule has a bad sample (exact rule + severity + non-empty witness) and a
clean negative sample.  DNP controls prove that a DNP part never counts as
fitted (or, where DNP removal *is* the hazard, that the stripped part is still
reported).
"""
from __future__ import annotations

import sys
import unittest

from tests.support import SRC

if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from smokecheck.ir.board_ir import (  # noqa: E402
    BoardIR,
    ComponentIR,
    McuIR,
    PinElectricalContext,
    PinIR,
    PowerSwitchIR,
)
from smokecheck.ir.firmware_ir import (  # noqa: E402
    BusConfig,
    ClockConfig,
    FeatureFlags,
    FirmwareIR,
    FirmwarePinIntent,
)
from smokecheck.ir.silicon_ir import SiliconChipSpec, SiliconPinSpec  # noqa: E402
from smokecheck.verifiers.cross_rules import run_cross_rules  # noqa: E402


# ---------------------------------------------------------------- builders

def ctx(pin_name='PA1', pin_number='1', net='SIG_A', mcu_ref='U1', **kw):
    kw.setdefault('vdd_domain_v', 3.3)
    return PinElectricalContext(
        mcu_ref=mcu_ref, pin_name=pin_name, pin_number=pin_number,
        net_name=net, sheet_path='/', **kw)


def intent(pin_name='PA1', mode='INPUT', pull='UNKNOWN', loc='fw.c:1',
           af=None, sleep_mode=None, sleep_level=None, bus_name=None,
           active_polarity='UNKNOWN'):
    return FirmwarePinIntent(
        pin_name=pin_name, source_loc=loc, mode=mode, pull=pull,
        af_peripheral=af, active_polarity=active_polarity,
        sleep_mode=sleep_mode, sleep_level=sleep_level, bus_name=bus_name)


def mcu(contexts, ref='U1', spec=None):
    return McuIR(ref=ref, value='STM32F103C8T6', silicon_spec=spec,
                 pin_contexts={c.pin_name: c for c in contexts})


def board(mcus, components=None, switches=None, rails=None, name='t'):
    return BoardIR(name=name, root_path='t.kicad_sch',
                   components=components or [], mcus=mcus,
                   power_switches=switches or [], rails=rails or {})


def fw(pins=None, buses=None, clock=None, features=None):
    return FirmwareIR(
        source_kind='test', source_files=('fw',), mcu_target='STM32F103C8T6',
        pins=pins or {}, buses=buses or [],
        clock=clock or ClockConfig(),
        features=features or FeatureFlags())


def chip(pins, part='TESTCHIP', family='test', vendor='test'):
    return SiliconChipSpec(
        part_number=part, family=family, vendor=vendor,
        vdd_nominal_v=3.3, vdd_max_v=3.6,
        pins={spec.name: spec for spec in pins},
        source_license='test', source_commit='test')


def run(board_obj, fw_obj, silicon=None, strict=False):
    return run_cross_rules(board_obj, fw_obj, silicon, strict=strict)


def rules(result):
    return [finding.rule for finding in result.findings]


class FindingAssertions(unittest.TestCase):
    def assert_witness(self, finding):
        witness = finding.witness
        self.assertTrue(witness.hw_evidence, 'empty hw_evidence')
        self.assertTrue(witness.fw_evidence, 'empty fw_evidence')
        self.assertTrue(witness.silicon_evidence, 'empty silicon_evidence')
        self.assertTrue(witness.calculation, 'empty calculation')
        self.assertTrue(witness.state_assignment, 'empty state_assignment')
        self.assertIn('Reset', witness.state_assignment)
        self.assertIn('Boot', witness.state_assignment)
        self.assertIn('Active', witness.state_assignment)
        self.assertIn('Sleep', witness.state_assignment)

    def assert_rule(self, result, rule, severity=None):
        matches = [f for f in result.findings if f.rule == rule]
        self.assertTrue(matches, f'{rule} not found; got {rules(result)}')
        finding = matches[0]
        self.assert_witness(finding)
        if severity is not None:
            self.assertEqual(finding.severity, severity)
        return finding


# ---------------------------------------------------------------- rule 1

class PpContentionTests(FindingAssertions):
    RULE = 'FW_HW_PP_CONTENTION'

    def test_bad_pp_vs_higher_pullup(self):
        b = board([mcu([ctx(ext_pullup_ohm=10000, ext_pullup_rail_v=5.0)])])
        f = fw({'PA1': intent(mode='OUTPUT_PP')})
        found = self.assert_rule(run(b, f), self.RULE, 'SMOKE')
        self.assertEqual(found.pin_name, 'PA1')

    def test_bad_non_ft_overvoltage(self):
        spec = chip([SiliconPinSpec(name='PA1', five_v_tolerant=False, max_v=3.6)])
        b = board([mcu([ctx(ext_pullup_ohm=10000, ext_pullup_rail_v=5.0)], spec=spec)])
        f = fw({'PA1': intent(mode='INPUT')})
        self.assert_rule(run(b, f, spec), self.RULE, 'SMOKE')

    def test_bad_external_pp_driver(self):
        b = board([mcu([ctx(external_pp_driver=True)])])
        f = fw({'PA1': intent(mode='OUTPUT_PP')})
        self.assert_rule(run(b, f), self.RULE, 'SMOKE')

    def test_clean_same_domain_pullup(self):
        b = board([mcu([ctx(ext_pullup_ohm=10000, ext_pullup_rail_v=3.3)])])
        f = fw({'PA1': intent(mode='OUTPUT_PP')})
        self.assertEqual(rules(run(b, f)), [])

    def test_dnp_pullup_stripped_no_false_positive(self):
        # BoardIR strips DNP resistors, so no higher rail is present.
        b = board([mcu([ctx(ext_pullup_ohm=None, ext_pullup_rail_v=None)])])
        f = fw({'PA1': intent(mode='OUTPUT_PP')})
        self.assertEqual(rules(run(b, f)), [])


# ---------------------------------------------------------------- rule 2

class BackpowerSleepTests(FindingAssertions):
    RULE = 'FW_HW_BACKPOWER_SLEEP'

    def _switch(self):
        return PowerSwitchIR(regulator_ref='U2', en_net='SENS_EN',
                             in_rail='+3V3', out_rail='VDD_SENS',
                             out_voltage_v=1.8, load_ics=['U3'])

    def _mcu(self, sig_ctx):
        en = ctx(pin_name='PA2', pin_number='2', net='SENS_EN')
        return mcu([sig_ctx, en])

    def test_bad_backpower_through_load_ic(self):
        b = board([self._mcu(ctx(pin_name='PA1', net='SIG_A',
                                 connected_ic_pins=['U3.VDD']))],
                  switches=[self._switch()])
        f = fw({'PA1': intent(mode='OUTPUT_PP')},
               features=FeatureFlags(low_power_modes=('STOP',)))
        found = self.assert_rule(run(b, f), self.RULE, 'SMOKE')
        self.assertIn('I_clamp', found.witness.calculation)

    def test_bad_pullup_always_on(self):
        b = board([self._mcu(ctx(pin_name='PA1', net='SIG_A',
                                 ext_pullup_ohm=10000, ext_pullup_rail_v=3.3,
                                 connected_ic_pins=['U3.VDD']))],
                  switches=[self._switch()])
        f = fw({'PA1': intent(mode='OUTPUT_PP', pull='UP')},
               features=FeatureFlags(low_power_modes=('STOP',)))
        self.assert_rule(run(b, f), self.RULE, 'SMOKE')

    def test_clean_series_resistor_limits_current(self):
        b = board([self._mcu(ctx(pin_name='PA1', net='SIG_A', series_r_ohm=1000,
                                 connected_ic_pins=['U3.VDD']))],
                  switches=[self._switch()])
        f = fw({'PA1': intent(mode='OUTPUT_PP')},
               features=FeatureFlags(low_power_modes=('STOP',)))
        self.assertEqual(rules(run(b, f)), [])

    def test_clean_safe_sleep_transition(self):
        b = board([self._mcu(ctx(pin_name='PA1', net='SIG_A',
                                 connected_ic_pins=['U3.VDD']))],
                  switches=[self._switch()])
        f = fw({'PA1': intent(mode='OUTPUT_PP', sleep_mode='INPUT')},
               features=FeatureFlags(low_power_modes=('STOP',)))
        self.assertEqual(rules(run(b, f)), [])

    def test_dnp_control_no_low_power_mode(self):
        b = board([self._mcu(ctx(pin_name='PA1', net='SIG_A',
                                 connected_ic_pins=['U3.VDD']))],
                  switches=[self._switch()])
        f = fw({'PA1': intent(mode='OUTPUT_PP')})
        self.assertEqual(rules(run(b, f)), [])


# ---------------------------------------------------------------- rule 3

class DoubleNoPullupTests(FindingAssertions):
    RULE = 'FW_HW_DOUBLE_NO_PULLUP'

    def _i2c(self, speed=400000, targets=()):
        return BusConfig(bus_type='I2C', instance='I2C1',
                         pins={'scl': 'PA1', 'sda': 'PA2'},
                         speed_hz=speed, i2c_targets_7bit=targets)

    def test_bad_open_drain_no_pullup(self):
        b = board([mcu([ctx(pin_name='PA1', net='SCL')])])
        f = fw({'PA1': intent(mode='AF_OD', pull='NONE')},
               buses=[self._i2c()])
        self.assert_rule(run(b, f), self.RULE, 'SMOKE')

    def test_bad_internal_pullup_fast_mode(self):
        b = board([mcu([ctx(pin_name='PA1', net='SCL', shunt_cap_pf=50.0)])])
        f = fw({'PA1': intent(mode='AF_OD', pull='UP')}, buses=[self._i2c(400000)])
        self.assert_rule(run(b, f), self.RULE, 'SMOKE')

    def test_standard_mode_internal_pullup_warns(self):
        b = board([mcu([ctx(pin_name='PA1', net='SCL', shunt_cap_pf=50.0)])])
        f = fw({'PA1': intent(mode='AF_OD', pull='UP')}, buses=[self._i2c(100000)])
        self.assert_rule(run(b, f), self.RULE, 'WARN')

    def test_clean_external_pullup(self):
        b = board([mcu([ctx(pin_name='PA1', net='SCL', shunt_cap_pf=50.0,
                            ext_pullup_ohm=4700, ext_pullup_rail_v=3.3)])])
        f = fw({'PA1': intent(mode='AF_OD', pull='NONE')}, buses=[self._i2c()])
        self.assertEqual(rules(run(b, f)), [])

    def test_dnp_pullup_stripped_is_still_detected(self):
        # A DNP pull-up is removed by BoardIR: ext_pullup_ohm is None, which is
        # exactly the hazard this rule is meant to catch.
        b = board([mcu([ctx(pin_name='PA1', net='SCL', ext_pullup_ohm=None)])])
        f = fw({'PA1': intent(mode='AF_OD', pull='NONE')}, buses=[self._i2c()])
        found = self.assert_rule(run(b, f), self.RULE, 'SMOKE')
        self.assertIn('DNP', found.witness.calculation)


# ---------------------------------------------------------------- rule 4

class BootstrapBrickTests(FindingAssertions):
    RULE = 'FW_HW_BOOTSTRAP_BRICK'

    def test_bad_gpio0_pulldown(self):
        spec = chip([SiliconPinSpec(
            name='GPIO0', boot_constraint='PUP',
            strapping='High for SPI Boot; Low for Download Mode')])
        b = board([mcu([ctx(pin_name='GPIO0', net='BOOT',
                            ext_pulldown_ohm=10000)], spec=spec)])
        f = fw({'GPIO0': intent(pin_name='GPIO0', mode='INPUT')})
        self.assert_rule(run(b, f, spec), self.RULE, 'SMOKE')

    def test_bad_gpio12_pullup(self):
        spec = chip([SiliconPinSpec(
            name='GPIO12', boot_constraint='PDOWN',
            strapping='Voltage of Internal LDO')])
        b = board([mcu([ctx(pin_name='GPIO12', net='MTDI',
                            ext_pullup_ohm=10000, ext_pullup_rail_v=3.3)], spec=spec)])
        f = fw({'GPIO12': intent(pin_name='GPIO12', mode='INPUT')})
        self.assert_rule(run(b, f, spec), self.RULE, 'SMOKE')

    def test_bad_stm32_boot0_pullup(self):
        spec = chip([SiliconPinSpec(name='BOOT0', boot_constraint='PUP')])
        b = board([mcu([ctx(pin_name='BOOT0', net='BOOT0',
                            ext_pullup_ohm=10000, ext_pullup_rail_v=3.3)], spec=spec)])
        f = fw({'BOOT0': intent(pin_name='BOOT0', mode='INPUT')})
        self.assert_rule(run(b, f, spec), self.RULE, 'SMOKE')

    def test_bad_gpio15_opposing_pulldown_warns(self):
        spec = chip([SiliconPinSpec(
            name='GPIO15', boot_constraint='PUP',
            strapping='Toggle for Debugging Log over UART0')])
        b = board([mcu([ctx(pin_name='GPIO15', net='GPIO15',
                            ext_pulldown_ohm=10000)], spec=spec)])
        f = fw({'GPIO15': intent(pin_name='GPIO15', mode='INPUT')})
        self.assert_rule(run(b, f, spec), self.RULE, 'WARN')

    def test_clean_gpio0_pullup(self):
        spec = chip([SiliconPinSpec(
            name='GPIO0', boot_constraint='PUP',
            strapping='High for SPI Boot; Low for Download Mode')])
        b = board([mcu([ctx(pin_name='GPIO0', net='BOOT',
                            ext_pullup_ohm=10000, ext_pullup_rail_v=3.3)], spec=spec)])
        f = fw({'GPIO0': intent(pin_name='GPIO0', mode='INPUT')})
        self.assertEqual(rules(run(b, f, spec)), [])

    def test_dnp_pullup_stripped_no_false_positive(self):
        spec = chip([SiliconPinSpec(
            name='GPIO12', boot_constraint='PDOWN',
            strapping='Voltage of Internal LDO')])
        # DNP pull-up is already stripped by BoardIR.
        b = board([mcu([ctx(pin_name='GPIO12', net='MTDI',
                            ext_pullup_ohm=None)], spec=spec)])
        f = fw({'GPIO12': intent(pin_name='GPIO12', mode='INPUT')})
        self.assertEqual(rules(run(b, f, spec)), [])


# ---------------------------------------------------------------- rule 5

class PinmuxIllegalTests(FindingAssertions):
    RULE = 'FW_HW_PINMUX_ILLEGAL'

    def test_bad_af_not_supported(self):
        spec = chip([SiliconPinSpec(name='PA1', af_map={'I2C1_SCL': ''})])
        b = board([mcu([ctx()], spec=spec)])
        f = fw({'PA1': intent(af='SPI1_SCK')})
        self.assert_rule(run(b, f, spec), self.RULE, 'SMOKE')

    def test_bad_input_only_driven(self):
        spec = chip([SiliconPinSpec(name='GPIO34', input_only=True)])
        b = board([mcu([ctx(pin_name='GPIO34', net='X')], spec=spec)])
        f = fw({'GPIO34': intent(pin_name='GPIO34', mode='OUTPUT_PP')})
        self.assert_rule(run(b, f, spec), self.RULE, 'SMOKE')

    def test_bad_flash_reserved(self):
        spec = chip([SiliconPinSpec(name='GPIO6', flash_reserved=True)])
        b = board([mcu([ctx(pin_name='GPIO6', net='X')], spec=spec)])
        f = fw({'GPIO6': intent(pin_name='GPIO6', mode='OUTPUT_PP')})
        self.assert_rule(run(b, f, spec), self.RULE, 'SMOKE')

    def test_bad_adc2_with_wifi(self):
        spec = chip([SiliconPinSpec(name='GPIO25', adc_unit=2,
                                    adc_channels=('ADC2_CH8',))])
        b = board([mcu([ctx(pin_name='GPIO25', net='X')], spec=spec)])
        f = fw({'GPIO25': intent(pin_name='GPIO25', mode='ANALOG')},
               features=FeatureFlags(wifi_enabled=True))
        self.assert_rule(run(b, f, spec), self.RULE, 'SMOKE')

    def test_bad_driving_grounded_net(self):
        spec = chip([SiliconPinSpec(name='PA1')])
        b = board([mcu([ctx(net='GND')], spec=spec)])
        f = fw({'PA1': intent(mode='OUTPUT_PP')})
        self.assert_rule(run(b, f, spec), self.RULE, 'SMOKE')

    def test_clean_valid_af_and_input_only_input(self):
        spec = chip([
            SiliconPinSpec(name='PA1', af_map={'I2C1_SCL': '4'}),
            SiliconPinSpec(name='GPIO34', input_only=True),
        ])
        b = board([mcu([
            ctx(pin_name='PA1', net='SCL'),
            ctx(pin_name='GPIO34', pin_number='2', net='X'),
        ], spec=spec)])
        f = fw({
            'PA1': intent(af='I2C1_SCL'),
            'GPIO34': intent(pin_name='GPIO34', mode='INPUT', pull='NONE'),
        })
        self.assertEqual(rules(run(b, f, spec)), [])

    def test_dnp_component_does_not_create_pin_conflict(self):
        spec = chip([SiliconPinSpec(name='PA1', af_map={'I2C1_SCL': '4'})])
        dnp = ComponentIR(ref='R9', value='0', is_dnp=True,
                          pins=[PinIR(number='1', name='~', net='SCL')])
        b = board([mcu([ctx(net='SCL')], spec=spec)], components=[dnp])
        f = fw({'PA1': intent(af='I2C1_SCL')})
        self.assertEqual(rules(run(b, f, spec)), [])


# ---------------------------------------------------------------- rule 6

class AdcOverdriveTests(FindingAssertions):
    RULE = 'FW_HW_ADC_OVERDRIVE'

    def _divider_ctx(self, voltage=3.8, mode_net='ADC_IN'):
        return ctx(pin_name='PA5', net=mode_net, vdd_domain_v=3.3,
                   divider_ratio=0.5, divider_top_r_ohm=10000,
                   divider_bot_r_ohm=10000, divider_source_v=voltage * 2,
                   divider_voltage_v=voltage)

    def test_bad_divider_overvoltage(self):
        spec = chip([SiliconPinSpec(name='PA5', max_v=3.6)])
        b = board([mcu([self._divider_ctx(3.8)], spec=spec)])
        f = fw({'PA5': intent(pin_name='PA5', mode='ANALOG')})
        self.assert_rule(run(b, f, spec), self.RULE, 'SMOKE')

    def test_bad_divider_pin_driven_output(self):
        spec = chip([SiliconPinSpec(name='PA5', max_v=3.6)])
        b = board([mcu([self._divider_ctx(2.0)], spec=spec)])
        f = fw({'PA5': intent(pin_name='PA5', mode='OUTPUT_PP')})
        self.assert_rule(run(b, f, spec), self.RULE, 'SMOKE')

    def test_bad_adc_pulled_above_max(self):
        spec = chip([SiliconPinSpec(name='PA5', max_v=3.6)])
        b = board([mcu([ctx(pin_name='PA5', net='ADC_IN',
                            ext_pullup_ohm=10000, ext_pullup_rail_v=5.0)], spec=spec)])
        f = fw({'PA5': intent(pin_name='PA5', mode='ANALOG')})
        self.assert_rule(run(b, f, spec), self.RULE, 'SMOKE')

    def test_clean_divider_within_range(self):
        spec = chip([SiliconPinSpec(name='PA5', max_v=3.6)])
        b = board([mcu([self._divider_ctx(1.65)], spec=spec)])
        f = fw({'PA5': intent(pin_name='PA5', mode='ANALOG')})
        self.assertEqual(rules(run(b, f, spec)), [])

    def test_dnp_pullup_stripped_no_false_positive(self):
        spec = chip([SiliconPinSpec(name='PA5', max_v=3.6)])
        b = board([mcu([ctx(pin_name='PA5', net='ADC_IN',
                            ext_pullup_ohm=None)], spec=spec)])
        f = fw({'PA5': intent(pin_name='PA5', mode='ANALOG')})
        self.assertEqual(rules(run(b, f, spec)), [])


# ---------------------------------------------------------------- rule 7

class I2cAddrDriftTests(FindingAssertions):
    RULE = 'FW_HW_I2C_ADDR_DRIFT'

    def _bus(self, targets):
        return BusConfig(bus_type='I2C', instance='I2C1',
                         pins={'scl': 'PA1', 'sda': 'PA2'},
                         speed_hz=400000, i2c_targets_7bit=targets)

    def test_bad_address_drift(self):
        b = board([mcu([ctx(pin_name='PA1', net='SCL',
                            ext_pullup_ohm=4700, ext_pullup_rail_v=3.3,
                            hardware_i2c_addr_7bit=0x69)])])
        f = fw({'PA1': intent(mode='AF_OD')}, buses=[self._bus((0x68,))])
        found = self.assert_rule(run(b, f), self.RULE, 'SMOKE')
        self.assertIn('0x69', found.message)

    def test_bad_shift_hint_is_reported(self):
        b = board([mcu([ctx(pin_name='PA1', net='SCL',
                            ext_pullup_ohm=4700, ext_pullup_rail_v=3.3,
                            hardware_i2c_addr_7bit=0x69)])])
        f = fw({'PA1': intent(mode='AF_OD')}, buses=[self._bus((0xD2,))])
        found = self.assert_rule(run(b, f), self.RULE, 'SMOKE')
        self.assertIn('8-bit', found.fix)

    def test_clean_address_matches(self):
        b = board([mcu([ctx(pin_name='PA1', net='SCL',
                            ext_pullup_ohm=4700, ext_pullup_rail_v=3.3,
                            hardware_i2c_addr_7bit=0x69)])])
        f = fw({'PA1': intent(mode='AF_OD')}, buses=[self._bus((0x68, 0x69))])
        self.assertEqual(rules(run(b, f)), [])

    def test_dnp_sensor_has_no_hardware_address(self):
        # A DNP sensor is stripped, so no strap address reaches BoardIR.
        b = board([mcu([ctx(pin_name='PA1', net='SCL',
                            ext_pullup_ohm=4700, ext_pullup_rail_v=3.3,
                            hardware_i2c_addr_7bit=None)])])
        f = fw({'PA1': intent(mode='AF_OD')}, buses=[self._bus((0x68,))])
        self.assertEqual(rules(run(b, f)), [])


# ---------------------------------------------------------------- rule 8

class HseClockDriftTests(FindingAssertions):
    RULE = 'FW_HW_HSE_CLOCK_DRIFT'

    def _fw(self, hz, enabled=True):
        return fw(clock=ClockConfig(hse_freq_hz=hz, hse_enabled=enabled))

    def test_bad_hse_enabled_without_crystal(self):
        b = board([mcu([ctx(pin_name='PA1', net='OSC_IN')])])
        self.assert_rule(run(b, self._fw(8e6)), self.RULE, 'SMOKE')

    def test_bad_frequency_mismatch(self):
        b = board([mcu([ctx(pin_name='PA1', net='OSC_IN',
                            crystal_ref='Y1', crystal_freq_hz=25e6)])])
        found = self.assert_rule(run(b, self._fw(8e6)), self.RULE, 'SMOKE')
        self.assertIn('25', found.message)

    def test_clean_frequency_matches(self):
        b = board([mcu([ctx(pin_name='PA1', net='OSC_IN',
                            crystal_ref='Y1', crystal_freq_hz=8e6)])])
        self.assertEqual(rules(run(b, self._fw(8e6))), [])

    def test_clean_hse_disabled(self):
        b = board([mcu([ctx(pin_name='PA1', net='OSC_IN')])])
        self.assertEqual(rules(run(b, self._fw(8e6, enabled=False))), [])

    def test_dnp_crystal_counts_as_not_populated(self):
        b = board([mcu([ctx(pin_name='PA1', net='OSC_IN', crystal_ref='Y1',
                            crystal_freq_hz=8e6, crystal_dnp=True)])])
        found = self.assert_rule(run(b, self._fw(8e6)), self.RULE, 'SMOKE')
        self.assertIn('DNP', found.message)


# ---------------------------------------------------------------- rule 9

class BusCapLoadTests(FindingAssertions):
    RULE = 'FW_HW_BUS_CAP_LOAD'

    def test_bad_qspi_huge_shunt_cap(self):
        b = board([mcu([ctx(pin_name='PB2', net='QSPI_CLK', shunt_cap_pf=100000.0)])])
        f = fw(buses=[BusConfig(bus_type='QSPI', instance='QUADSPI',
                                pins={'clk': 'PB2'})])
        found = self.assert_rule(run(b, f), self.RULE, 'SMOKE')
        self.assertIn('11000', found.witness.calculation)

    def test_bad_i2c_cap_with_pullup(self):
        b = board([mcu([ctx(pin_name='PA1', net='SCL', shunt_cap_pf=5000.0,
                            ext_pullup_ohm=4700, ext_pullup_rail_v=3.3)])])
        f = fw(buses=[BusConfig(bus_type='I2C', instance='I2C1',
                                pins={'scl': 'PA1'}, speed_hz=400000)])
        self.assert_rule(run(b, f), self.RULE, 'SMOKE')

    def test_clean_small_cap(self):
        b = board([mcu([ctx(pin_name='PB2', net='QSPI_CLK', shunt_cap_pf=10.0)])])
        f = fw(buses=[BusConfig(bus_type='QSPI', instance='QUADSPI',
                                pins={'clk': 'PB2'})])
        self.assertEqual(rules(run(b, f)), [])

    def test_dnp_capacitor_stripped_no_false_positive(self):
        # A DNP capacitor never reaches BoardIR's shunt-cap total.
        b = board([mcu([ctx(pin_name='PB2', net='QSPI_CLK', shunt_cap_pf=None)])])
        f = fw(buses=[BusConfig(bus_type='QSPI', instance='QUADSPI',
                                pins={'clk': 'PB2'})])
        self.assertEqual(rules(run(b, f)), [])


# ---------------------------------------------------------------- result model

class ResultModelTests(unittest.TestCase):
    def test_exit_code_and_status(self):
        b = board([mcu([ctx(ext_pullup_ohm=10000, ext_pullup_rail_v=5.0)])])
        f = fw({'PA1': intent(mode='OUTPUT_PP')})
        result = run(b, f)
        self.assertEqual(result.smoke_count, 1)
        self.assertEqual(result.exit_code, 1)
        self.assertFalse(result.passed)
        self.assertEqual(result.status, 'FAIL')
        payload = result.to_dict()
        self.assertEqual(payload['status'], 'FAIL')
        self.assertEqual(payload['smt_backend'], 'none')
        self.assertTrue(isinstance(payload['findings'], list))

    def test_incomplete_when_no_silicon_spec(self):
        b = board([mcu([ctx()])])
        result = run(b, fw())
        kinds = {entry['kind'] for entry in result.incomplete}
        self.assertIn('silicon', kinds)

    def test_strict_turns_warning_into_failure(self):
        spec = chip([SiliconPinSpec(
            name='GPIO15', boot_constraint='PUP',
            strapping='Toggle for Debugging Log over UART0')])
        b = board([mcu([ctx(pin_name='GPIO15', net='GPIO15',
                            ext_pulldown_ohm=10000)], spec=spec)])
        f = fw({'GPIO15': intent(pin_name='GPIO15', mode='INPUT')})
        lenient = run(b, f, spec, strict=False)
        strict = run(b, f, spec, strict=True)
        self.assertEqual(lenient.warn_count, 1)
        self.assertEqual(lenient.exit_code, 0)
        self.assertEqual(strict.exit_code, 1)


class RealBoardCalibrationRegressionTests(unittest.TestCase):
    def test_safe_5v_divider_does_not_false_trigger_overvoltage(self):
        spec = chip([SiliconPinSpec(name='GPIO1', five_v_tolerant=False, max_v=3.6)],
                    family='ESP32-C3', vendor='Espressif')
        b = board([mcu([ctx(pin_name='GPIO1', net='VUSB_DET',
                            ext_pullup_ohm=68000, ext_pullup_rail_v=5.0,
                            ext_pulldown_ohm=100000, divider_voltage_v=2.976,
                            divider_source_v=5.0, divider_top_r_ohm=68000,
                            divider_bot_r_ohm=100000)], spec=spec)])
        f = fw({'GPIO1': intent(pin_name='GPIO1', mode='INPUT')})
        self.assertEqual(rules(run(b, f, spec)), [])

    def test_esp32_matrix_i2c_spi_and_non_strap_gpio18_clean(self):
        spec = chip([
            SiliconPinSpec(name='GPIO8', five_v_tolerant=False, max_v=3.6, af_map={'SPICS0': ''}),
            SiliconPinSpec(name='GPIO18', five_v_tolerant=False, max_v=3.6,
                           boot_constraint='PUP', strapping=None),
        ], family='ESP32-C6', vendor='Espressif')
        b = board([mcu([
            ctx(pin_name='GPIO8', net='OLED_SDA', ext_pullup_ohm=4700, ext_pullup_rail_v=3.3),
            ctx(pin_name='GPIO18', net='CHG_EN', ext_pulldown_ohm=100000),
        ], spec=spec)])
        f = fw({
            'GPIO8': intent(pin_name='GPIO8', mode='AF_OD', pull='NONE', af='I2C_SDA'),
            'GPIO18': intent(pin_name='GPIO18', mode='INPUT'),
        })
        self.assertEqual(rules(run(b, f, spec)), [])

    def test_stm32_cubemx_aliases_and_rf_module_xtal_exemption(self):
        stm_spec = chip([
            SiliconPinSpec(name='PA5', adc_unit=1, adc_channels=('ADC1_INP19',)),
            SiliconPinSpec(name='PB3', af_map={'TIM2_CH2': '1'}),
            SiliconPinSpec(name='PA13', af_map={}),
        ], family='STM32H7', vendor='STMicroelectronics')
        b_stm = board([mcu([
            ctx(pin_name='PA5', net='POT'),
            ctx(pin_name='PB3', net='PWM'),
            ctx(pin_name='PA13', net='SWDIO'),
        ], spec=stm_spec)])
        f_stm = fw({
            'PA5': intent(pin_name='PA5', mode='ANALOG', af='ADCx_INP19'),
            'PB3': intent(pin_name='PB3', mode='AF_PP', af='S_TIM2_CH2'),
            'PA13': intent(pin_name='PA13', mode='UNKNOWN', af='DEBUG_JTMS-SWDIO'),
        })
        self.assertEqual(rules(run(b_stm, f_stm, stm_spec)), [])

        esp_spec = chip([SiliconPinSpec(name='GPIO0')], family='ESP32-S3', vendor='Espressif')
        b_esp = board([McuIR(ref='U1', value='ESP32-S3-MINI-1-N8', silicon_spec=esp_spec,
                             pin_contexts={'GPIO0': ctx(pin_name='GPIO0', net='IO0')})])
        f_esp = fw(clock=ClockConfig(hse_freq_hz=40_000_000.0, hse_enabled=True, source_loc='sdkconfig:1'))
        self.assertEqual(rules(run(b_esp, f_esp, esp_spec)), [])


class RedTeamRound1RegressionTests(unittest.TestCase):
    def test_p0_1_real_silicondb_stm32_boot0_pullup_bricks(self):
        from smokecheck.silicon_db.loader import get_silicon_db
        db = get_silicon_db()
        spec = db.lookup_chip('STM32F405RGT6')
        self.assertIsNotNone(spec)
        self.assertIsNone(spec.get_pin('BOOT0'))
        b = board([McuIR(
            ref='U1', value='STM32F405RGT6', silicon_spec=spec,
            pin_contexts={
                'BOOT0': ctx(pin_name='BOOT0', pin_number='60', net='BOOT0',
                             ext_pullup_ohm=10000, ext_pullup_rail_v=3.3, ext_pullup_ref='R9'),
            },
        )])
        f = fw()
        res = run(b, f, spec)
        self.assertEqual(rules(res), ['FW_HW_BOOTSTRAP_BRICK'])

    def test_p0_4_multi_sensor_i2c_flags_second_sensor_drift(self):
        b = board([mcu([ctx(
            pin_name='PB6', net='I2C1_SCL',
            ext_pullup_ohm=4700, ext_pullup_rail_v=3.3,
            hardware_i2c_addr_7bit=0x76, hardware_i2c_sensor='BME280',
            hardware_i2c_sensors=[(0x76, 'BME280'), (0x69, 'MPU6050')],
        )])])
        f = fw(
            {'PB6': intent(pin_name='PB6', mode='AF_OD', af='I2C1_SCL')},
            buses=[BusConfig(bus_type='I2C', instance='I2C1', pins={'scl': 'PB6'},
                             speed_hz=100000, i2c_targets_7bit=(0x76, 0x68))],
        )
        res = run(b, f)
        self.assertEqual(rules(res), ['FW_HW_I2C_ADDR_DRIFT'])
        self.assertIn('0x69', res.findings[0].message)

    def test_p0_5_branch_resistor_does_not_suppress_backpower(self):
        from smokecheck.ir.board_ir import _Extractor
        comps = [
            ComponentIR(ref='U1', value='STM32F405RGT6', lib_id='MCU_ST_STM32F4:STM32F405RGTx',
                        pins=[PinIR('1', 'PA1', 'bidirectional', 'SPI_MOSI'),
                              PinIR('2', 'PA2', 'output', 'SENS_EN')]),
            ComponentIR(ref='U2', value='IMU', lib_id='Sensor:MPU6050',
                        pins=[PinIR('1', 'DI', 'input', 'SPI_MOSI')]),
            ComponentIR(ref='R99', value='10k', lib_id='Device:R',
                        pins=[PinIR('1', '~', 'passive', 'SPI_MOSI'),
                              PinIR('2', '~', 'passive', 'LED_ANODE')]),
        ]
        extracted = _Extractor(None, {}, comps, None).extract_mcus()
        pa1_ctx = extracted[0].pin_contexts['PA1']
        self.assertEqual(pa1_ctx.connected_ic_series_r.get('U2'), 0.0)
        self.assertIsNone(pa1_ctx.series_r_ohm)

        b = board(
            [mcu([
                ctx(pin_name='PA1', net='SPI_MOSI',
                    series_r_ohm=None,
                    connected_ic_pins=['U2.DI'],
                    connected_ic_series_r={'U2': 0.0, 'U3': 10000.0}),
                ctx(pin_name='PA2', pin_number='2', net='SENS_EN'),
            ])],
            switches=[PowerSwitchIR(regulator_ref='U4', en_net='SENS_EN',
                                    out_rail='3V3_SW', out_voltage_v=3.3, load_ics=['U2'])],
        )
        f = fw({'PA1': intent(pin_name='PA1', mode='OUTPUT_PP')},
               features=FeatureFlags(low_power_modes=('stop',)))
        self.assertEqual(rules(run(b, f)), ['FW_HW_BACKPOWER_SLEEP'])

    def test_p0_6_adc_direct_rail_tie_and_missing_vdd_domain_divider(self):
        esp_spec = chip([SiliconPinSpec(name='GPIO34', five_v_tolerant=False, max_v=3.6)],
                        family='ESP32', vendor='Espressif')
        b_direct = board([mcu([ctx(pin_name='PA0', net='+5V', vdd_domain_v=3.3)])])
        b_direct = BoardIR(name='t', rails={'+5V': 5.0}, mcus=b_direct.mcus)
        f_direct = fw({'PA0': intent(pin_name='PA0', mode='ANALOG', af='ADC1_IN0')})
        self.assertEqual(rules(run(b_direct, f_direct)), ['FW_HW_ADC_OVERDRIVE'])

        b_div = board([mcu([ctx(
            pin_name='GPIO34', net='BAT_DIV', vdd_domain_v=None,
            divider_voltage_v=6.0, divider_source_v=12.0,
            divider_top_r_ohm=10000, divider_bot_r_ohm=10000,
        )], spec=esp_spec)])
        f_div = fw({'GPIO34': intent(pin_name='GPIO34', mode='ANALOG')})
        self.assertIn('FW_HW_ADC_OVERDRIVE', rules(run(b_div, f_div, esp_spec)))

    def test_p1_1_2_3_4_regressions(self):
        # P1-1: 5V_EN enable signal net is not a power rail
        b_en = board([mcu([ctx(pin_name='PA1', net='5V_EN')])])
        f_en = fw({'PA1': intent(pin_name='PA1', mode='OUTPUT_PP')})
        self.assertEqual(rules(run(b_en, f_en)), [])

        # P1-2: 32.768 kHz LSE crystal alongside 8 MHz HSE crystal must not trigger HSE drift
        b_xtal = board([mcu([
            ctx(pin_name='PB6', net='I2C_SCL'),
            ctx(pin_name='PH0', net='OSC_IN', crystal_freq_hz=8_000_000.0, crystal_ref='Y1'),
            ctx(pin_name='PC14', net='OSC32_IN', crystal_freq_hz=32_768.0, crystal_ref='Y2'),
        ])])
        f_xtal = fw(clock=ClockConfig(hse_enabled=True, hse_freq_hz=8_000_000.0, source_loc='app.ioc:1'))
        self.assertEqual(rules(run(b_xtal, f_xtal)), [])

        # Missing crystal attaches to HSE placeholder, not PB6
        b_no_xtal = board([mcu([ctx(pin_name='PB6', net='I2C_SCL')])])
        res_no_xtal = run(b_no_xtal, f_xtal)
        self.assertEqual(rules(res_no_xtal), ['FW_HW_HSE_CLOCK_DRIFT'])
        self.assertEqual(res_no_xtal.findings[0].pin_name, 'HSE')

        # P1-3: safe 5V -> 2.5V divider does not false-trigger Trigger A PP contention
        b_div = board([mcu([ctx(
            pin_name='PA2', net='DIV_MID', vdd_domain_v=3.3,
            ext_pullup_ohm=10000, ext_pullup_rail_v=5.0,
            ext_pulldown_ohm=10000, divider_voltage_v=2.5,
        )])])
        f_div = fw({'PA2': intent(pin_name='PA2', mode='OUTPUT_PP')})
        self.assertNotIn('FW_HW_PP_CONTENTION', rules(run(b_div, f_div)))

        # P1-4: Wi-Fi + ADC2_CHANNEL note flags ESP32 pinmux
        esp_spec = chip([
            SiliconPinSpec(name='GPIO13', adc_unit=2, adc_channels=('ADC2_CH4',),
                           five_v_tolerant=False, max_v=3.6),
        ], family='ESP32', vendor='Espressif')
        b_adc2 = board([mcu([ctx(pin_name='GPIO13', net='SENS_ADC')], spec=esp_spec)])
        f_adc2 = FirmwareIR(
            source_kind='espidf', source_files=('main.c',),
            features=FeatureFlags(wifi_enabled=True, source_loc='main.c:1'),
            notes=['ADC2_CHANNEL_4 configured at main.c:12'],
        )
        self.assertEqual(rules(run(b_adc2, f_adc2, esp_spec)), ['FW_HW_PINMUX_ILLEGAL'])

    def test_m25_inconclusive_verdict_and_led_od_exemption(self):
        # Unmatched firmware/board pins -> INCONCLUSIVE (never vacuous PASS)
        b_empty = board([mcu([ctx(pin_name='PA1', net='SIG')])])
        f_unmatched = fw({'GPIO99': intent(pin_name='GPIO99', mode='OUTPUT_PP')})
        res_inc = run(b_empty, f_unmatched)
        self.assertEqual(res_inc.matched_pin_count, 0)
        self.assertTrue(res_inc.inconclusive)
        self.assertEqual(res_inc.status, 'INCONCLUSIVE')
        self.assertFalse(res_inc.passed)
        self.assertEqual(res_inc.exit_code, 0)
        self.assertEqual(run(b_empty, f_unmatched, strict=True).exit_code, 1)

        # Matched clean pin -> PASS
        f_matched = fw({'PA1': intent(pin_name='PA1', mode='OUTPUT_PP')})
        res_pass = run(b_empty, f_matched)
        self.assertEqual(res_pass.matched_pin_count, 1)
        self.assertFalse(res_pass.inconclusive)
        self.assertEqual(res_pass.status, 'PASS')

        # Active-low LED cathode sink driven OUTPUT_OD is valid without pull-up
        b_led = board(
            [mcu([ctx(pin_name='PB15', net='LED3_N')])],
            components=[ComponentIR(
                ref='D3', value='LED', lib_id='Device:LED',
                pins=[PinIR('1', 'K', 'passive', 'LED3_N'),
                      PinIR('2', 'A', 'passive', 'LED3_R')],
            )],
        )
        f_led = fw({'PB15': intent(pin_name='PB15', mode='OUTPUT_OD', pull='NONE')})
        self.assertEqual(rules(run(b_led, f_led)), [])

        # P0-2 defense-in-depth: UNKNOWN-only intent must NOT count as configured match
        f_unknown = fw({'PA1': intent(pin_name='PA1', mode='UNKNOWN', pull='UNKNOWN')})
        res_unk = run(b_empty, f_unknown)
        self.assertEqual(res_unk.matched_pin_count, 0)
        self.assertTrue(res_unk.inconclusive)
        self.assertEqual(res_unk.status, 'INCONCLUSIVE')

    def test_m3_cubemx_af_aliases_and_high_z_bleed_resistor_exemption(self):
        # 1. CubeMX ADC_IN0 -> ADC1_IN0, S_TIM2_CH1_ETR -> TIM2_CH1, OTG_FS -> USB_OTG_FS_*
        from smokecheck.silicon_db import lookup_chip
        b_f4 = board([mcu([
            ctx(pin_name='PA0', net='N_ADC'),
            ctx(pin_name='PA11', net='USB_DM'),
        ], spec=lookup_chip('STM32F446RE'))])
        f_f4 = fw({
            'PA0': intent(pin_name='PA0', mode='ANALOG', af='ADC_IN0'),
            'PA11': intent(pin_name='PA11', mode='AF_PP', af='OTG_FS'),
        })
        self.assertEqual(rules(run(b_f4, f_f4)), [])

        b_f1 = board([mcu([
            ctx(pin_name='PA0', net='N_TIM'),
        ], spec=lookup_chip('STM32F103C8'))])
        f_f1 = fw({'PA0': intent(pin_name='PA0', mode='AF_PP', af='S_TIM2_CH1_ETR')})
        self.assertEqual(rules(run(b_f1, f_f1)), [])

        # 2. High-Z 1 MOhm bleed resistor on ESP32-C3 GPIO9 does not defeat internal PUP
        b_bleed = board([McuIR(
            ref='U1', value='ESP32-C3', silicon_spec=lookup_chip('ESP32-C3'),
            pin_contexts={'GPIO9': ctx(pin_name='GPIO9', net='BUZZER', ext_pulldown_ohm=1_000_000.0, ext_pulldown_ref='R10')},
        )])
        f_bleed = fw({'GPIO9': intent(pin_name='GPIO9', mode='INPUT')})
        self.assertEqual(rules(run(b_bleed, f_bleed)), [])

        # 3. Devboard carrier module (e.g. STM32_Blue_Pill_DevBoard) carries onboard HSE
        b_bp = board([McuIR(
            ref='A1', value='STM32_Blue_Pill_DevBoard',
            pin_contexts={'PA1': ctx(pin_name='PA1', net='SIG')},
        )])
        f_bp = fw({'PA1': intent(pin_name='PA1', mode='OUTPUT_PP')}, clock=ClockConfig(hse_enabled=True))
        self.assertEqual(rules(run(b_bp, f_bp)), [])

    def test_m3_redteam_p0_remediations(self):
        from smokecheck.silicon_db import lookup_chip

        # P0-1: Bare AF='ADC' (from Arduino analogRead) is valid on ADC-capable ESP32-S3 GPIO1, illegal on GPIO0
        s3_spec = lookup_chip('ESP32-S3')
        b_s3 = board([McuIR(
            ref='U1', value='ESP32-S3', silicon_spec=s3_spec,
            pin_contexts={
                'GPIO1': ctx(pin_name='GPIO1', net='VSENS'),
                'GPIO0': ctx(pin_name='GPIO0', net='STRAP'),
            },
        )])
        self.assertEqual(rules(run(b_s3, fw({'GPIO1': intent(pin_name='GPIO1', mode='ANALOG', af='ADC')}))), [])
        self.assertEqual(rules(run(b_s3, fw({'GPIO0': intent(pin_name='GPIO0', mode='ANALOG', af='ADC')}))), ['FW_HW_PINMUX_ILLEGAL'])

        # P0-2: STM32 HAL bare peripheral AF ('I2C1', 'USART1') matches 'I2C1_SCL'/'USART1_TX' in af_map
        f4_spec = lookup_chip('STM32F446RE')
        b_f4 = board([McuIR(
            ref='U1', value='STM32F446RE', silicon_spec=f4_spec,
            pin_contexts={
                'PB6': ctx(pin_name='PB6', net='SCL', ext_pullup_ohm=4700.0, ext_pullup_rail_v=3.3),
                'PA9': ctx(pin_name='PA9', net='TX'),
            },
        )])
        f_f4 = fw({
            'PB6': intent(pin_name='PB6', mode='AF_OD', af='I2C1'),
            'PA9': intent(pin_name='PA9', mode='AF_PP', af='USART1'),
        })
        self.assertEqual(rules(run(b_f4, f_f4)), [])

        # P0-3: Zero-MCU schematic with hse_enabled=True must report INCONCLUSIVE, never vacuous PASS
        b_nomcu = board([])
        f_hse = fw({}, clock=ClockConfig(hse_enabled=True))
        res_nomcu = run(b_nomcu, f_hse)
        self.assertEqual(res_nomcu.status, 'INCONCLUSIVE')
        self.assertTrue(res_nomcu.inconclusive)

        # P1: PowerSwitchIR with en_net=None must not match unconnected pins
        b_sw = board(
            [mcu([ctx(pin_name='PA1', net=None, connected_ic_pins=['U2.IN'])])],
            switches=[PowerSwitchIR(regulator_ref='U3', en_net=None, out_rail='3V3_SW', load_ics=['U2'])],
        )
        f_sw = fw(
            {'PA1': intent(pin_name='PA1', mode='OUTPUT_PP', sleep_mode='OUTPUT_PP')},
            features=FeatureFlags(low_power_modes=('stop',)),
        )
        self.assertEqual(rules(run(b_sw, f_sw)), [])


if __name__ == '__main__':
    unittest.main()
