"""Deterministic cross-layer rules (hardware x firmware x silicon).

Pure Python >=3.10 standard library only.  The module never imports ``z3``;
the optional 4-state solver lives in :mod:`smokecheck.verifiers.state_smt`.

Each public rule function inspects one :class:`~smokecheck.ir.board_ir.BoardIR`,
one :class:`~smokecheck.ir.firmware_ir.FirmwareIR` and an optional
:class:`~smokecheck.ir.silicon_ir.SiliconChipSpec`, and returns
:class:`~smokecheck.ir.findings.CrossLayerFinding` objects carrying a
:class:`~smokecheck.ir.findings.ProofWitness` with concrete evidence strings.

The nine rules are intentionally conservative: when the source data does not
state a fact (no firmware pin intent, unknown silicon pin, missing bus speed)
the rule stays silent and an honest ``incomplete`` entry is recorded instead
of guessing.
"""
from __future__ import annotations

import math
import re
from dataclasses import dataclass, replace
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

from ..ir.board_ir import (
    BoardIR,
    McuIR,
    PinElectricalContext,
    _is_ground_net,
    _net_voltage,
)
from ..ir.firmware_ir import FirmwareIR, FirmwarePinIntent
from ..ir.findings import CoVerifyResult, CrossLayerFinding, ProofWitness

__all__ = [
    'STATES',
    'run_cross_rules',
]

STATES: Tuple[str, ...] = ('Reset', 'Boot', 'Active', 'Sleep')

_RULE_PP_CONTENTION = 'FW_HW_PP_CONTENTION'
_RULE_BACKPOWER = 'FW_HW_BACKPOWER_SLEEP'
_RULE_DOUBLE_NO_PULLUP = 'FW_HW_DOUBLE_NO_PULLUP'
_RULE_BOOTSTRAP = 'FW_HW_BOOTSTRAP_BRICK'
_RULE_PINMUX = 'FW_HW_PINMUX_ILLEGAL'
_RULE_ADC = 'FW_HW_ADC_OVERDRIVE'
_RULE_I2C_ADDR = 'FW_HW_I2C_ADDR_DRIFT'
_RULE_HSE = 'FW_HW_HSE_CLOCK_DRIFT'
_RULE_BUS_CAP = 'FW_HW_BUS_CAP_LOAD'

_OD_MODES = ('OUTPUT_OD', 'AF_OD')
_PP_MODES = ('OUTPUT_PP', 'AF_PP')
_DRIVE_MODES = ('OUTPUT_PP', 'OUTPUT_OD', 'AF_PP', 'AF_OD')
_SAFE_SLEEP_MODES = ('ANALOG', 'INPUT')

_I2C_RISE_CONST = 0.8473
_INTERNAL_PULLUP_OHM = 40000.0
_DEFAULT_BUS_CAP_PF = 50.0
_ESD_CLAMP_V = 0.3
_CLAMP_LIMIT_MA = 5.0
_MIN_SERIES_OHM = 100.0


# ---------------------------------------------------------------- containers

@dataclass(frozen=True)
class _PinRow:
    """One board pin plus its firmware intent and silicon specification."""

    mcu: McuIR
    ctx: PinElectricalContext
    intent: Optional[FirmwarePinIntent]
    pin_spec: Any  # SiliconPinSpec | None
    chip: Any  # SiliconChipSpec | None


class _Findings:
    """Ordered finding sink that de-duplicates on (rule, pin, net)."""

    def __init__(self) -> None:
        self.items: List[CrossLayerFinding] = []
        self._keys: set = set()

    def add(self, finding: CrossLayerFinding) -> None:
        key = (finding.rule, finding.pin_name, finding.net_name)
        if key in self._keys:
            return
        self._keys.add(key)
        self.items.append(finding)


# ---------------------------------------------------------------- helpers

def _norm(value: Any) -> str:
    return str(value or '').strip().upper()


def _fw_index(fw: FirmwareIR) -> Dict[str, FirmwarePinIntent]:
    index: Dict[str, FirmwarePinIntent] = {}
    for name, intent in fw.pins.items():
        index[_norm(name)] = intent
    return index


def _lookup_intent(index: Dict[str, FirmwarePinIntent],
                   ctx: PinElectricalContext,
                   chip: Any) -> Optional[FirmwarePinIntent]:
    for candidate in (ctx.pin_name, ctx.pin_number):
        if not candidate:
            continue
        found = index.get(_norm(candidate))
        if found is not None:
            return found
    if chip is not None:
        get_pin = getattr(chip, 'get_pin', None)
        if get_pin is not None:
            try:
                spec = get_pin(ctx.pin_name)
            except (KeyError, ValueError):
                spec = None
            if spec is not None:
                found = index.get(_norm(getattr(spec, 'name', '')))
                if found is not None:
                    return found
    return None


def _iter_rows(board: BoardIR, fw: FirmwareIR,
               silicon: Any = None) -> Iterable[_PinRow]:
    index = _fw_index(fw)
    for mcu in board.mcus:
        chip = silicon if silicon is not None else getattr(mcu, 'silicon_spec', None)
        seen: set = set()
        for ctx in mcu.pin_contexts.values():
            if id(ctx) in seen:
                continue
            seen.add(id(ctx))
            pin_spec = None
            if chip is not None:
                get_pin = getattr(chip, 'get_pin', None)
                if get_pin is not None:
                    try:
                        pin_spec = get_pin(ctx.pin_name)
                    except (KeyError, ValueError):
                        pin_spec = None
            yield _PinRow(mcu, ctx, _lookup_intent(index, ctx, chip), pin_spec, chip)


def _bus_index(fw: FirmwareIR) -> Dict[str, List[Tuple[Any, str]]]:
    index: Dict[str, List[Tuple[Any, str]]] = {}
    for bus in fw.buses:
        for role, pin in bus.pins.items():
            index.setdefault(_norm(pin), []).append((bus, role))
    return index


def _row_by_pin(rows: Sequence[_PinRow]) -> Dict[str, _PinRow]:
    out: Dict[str, _PinRow] = {}
    for row in rows:
        out.setdefault(_norm(row.ctx.pin_name), row)
        if row.ctx.pin_number:
            out.setdefault(_norm(row.ctx.pin_number), row)
    return out


def _max_v(ctx: PinElectricalContext, pin_spec: Any) -> Optional[float]:
    """Over-voltage limit: explicit pin max, else VDD domain + 0.3 V."""
    if pin_spec is not None and getattr(pin_spec, 'max_v', None) is not None:
        return float(pin_spec.max_v)
    if ctx.vdd_domain_v is not None:
        return float(ctx.vdd_domain_v) + _ESD_CLAMP_V
    return None


def _effective_rail_v(ctx: PinElectricalContext) -> Optional[float]:
    """Return steady-state open-circuit voltage on a pin, respecting dividers."""
    if ctx.divider_voltage_v is not None:
        return float(ctx.divider_voltage_v)
    return ctx.ext_pullup_rail_v


def _domain_v(ctx: PinElectricalContext) -> Optional[float]:
    return ctx.vdd_domain_v if ctx.vdd_domain_v is not None else None


def _hw_loc(row: _PinRow) -> str:
    net = row.ctx.net_name or 'unconnected'
    return f'{row.mcu.ref}.{row.ctx.pin_number} ({net}) @ {row.ctx.sheet_path or "/"}'


def _fw_loc(intent: Optional[FirmwarePinIntent]) -> str:
    if intent is None:
        return 'firmware: pin not mentioned (no explicit intent)'
    return intent.source_loc or 'firmware: unspecified location'


def _sil_fact(row: _PinRow, extra: str = '') -> str:
    chip = row.chip
    part = getattr(chip, 'part_number', None) or getattr(chip, 'family', None) or 'unknown silicon'
    spec = row.pin_spec
    if spec is None:
        detail = 'pin not present in silicon spec'
    else:
        bits: List[str] = []
        if getattr(spec, 'max_v', None) is not None:
            bits.append(f'max_v={float(spec.max_v):.3g}V')
        if getattr(spec, 'five_v_tolerant', None) is not None:
            bits.append(f'5V-tolerant={bool(spec.five_v_tolerant)}')
        if getattr(spec, 'input_only', False):
            bits.append('input-only')
        if getattr(spec, 'flash_reserved', False):
            bits.append('flash-reserved')
        if getattr(spec, 'adc_unit', None) is not None:
            bits.append(f'adc_unit={spec.adc_unit}')
        if getattr(spec, 'strapping', None):
            bits.append(f'strapping="{spec.strapping}"')
        if getattr(spec, 'boot_constraint', None):
            bits.append(f'boot_constraint={spec.boot_constraint}')
        detail = ', '.join(bits) if bits else 'no electrical constraints recorded'
    if extra:
        detail = f'{detail}; {extra}' if detail else extra
    return f'{part} {getattr(spec, "name", row.ctx.pin_name)}: {detail}'


def _witness(hw: str, fw: str, sil: str, calc: str,
             states: Optional[Dict[str, str]] = None) -> ProofWitness:
    return ProofWitness(
        hw_evidence=hw,
        fw_evidence=fw,
        silicon_evidence=sil,
        state_assignment=states or {},
        calculation=calc,
    )


def _default_states(active: str, sleep: Optional[str] = None) -> Dict[str, str]:
    """A conservative four-state note used by the deterministic rules."""
    sleep_note = sleep if sleep is not None else active
    return {
        'Reset': 'input / not yet driven',
        'Boot': 'input / not yet driven',
        'Active': active,
        'Sleep': sleep_note,
    }


def _finding(row: _PinRow, rule: str, severity: str, formula: str,
             message: str, fix: str,
             witness: ProofWitness) -> CrossLayerFinding:
    return CrossLayerFinding(
        component_id=row.mcu.ref,
        pin_name=row.ctx.pin_name,
        net_name=row.ctx.net_name or '',
        rule=rule,
        severity=severity,
        hw_loc=_hw_loc(row),
        fw_loc=_fw_loc(row.intent),
        silicon_fact=_sil_fact(row),
        formula=formula,
        message=message,
        fix=fix,
        witness=witness,
    )


def _pin_is_ground_or_rail(board: BoardIR, net: Optional[str]) -> Optional[str]:
    """Return a description when ``net`` is directly tied to GND/a rail."""
    if not net:
        return None
    if _is_ground_net(net):
        return 'GND'
    voltage = _net_voltage(net, board.rails)
    if voltage is not None and math.isfinite(voltage) and voltage > 0.0:
        return f'{net} ({voltage:.3g} V rail)'
    return None


def _i2c_bus_for(row: _PinRow,
                 bus_index: Dict[str, List[Tuple[Any, str]]]) -> Optional[Any]:
    entries = bus_index.get(_norm(row.ctx.pin_name), [])
    for bus, _role in entries:
        if getattr(bus, 'bus_type', '') == 'I2C':
            return bus
    if row.intent is not None and row.intent.bus_name:
        # The intent records the bus instance name; match it.
        return None
    return None


def _speed_limit_for_i2c(speed_hz: Optional[int]) -> float:
    if speed_hz is not None and speed_hz >= 400000:
        return 300.0
    return 1000.0


# ---------------------------------------------------------------- rule 1

def _rule_pp_contention(rows: Sequence[_PinRow]) -> List[CrossLayerFinding]:
    sink = _Findings()
    for row in rows:
        ctx = row.ctx
        intent = row.intent
        mode = intent.mode if intent is not None else 'UNKNOWN'
        rail = ctx.ext_pullup_rail_v
        eff_rail = _effective_rail_v(ctx)
        vdd = ctx.vdd_domain_v
        triggers: List[str] = []

        if mode in _PP_MODES and eff_rail is not None and vdd is not None and eff_rail > vdd + 0.3:
            triggers.append(
                f'A: push-pull ({mode}) output fights a {eff_rail:.3g} V pull-up above '
                f'VDD {vdd:.3g} V + 0.3 V')
        if row.pin_spec is not None and getattr(row.pin_spec, 'five_v_tolerant', None) is False \
                and eff_rail is not None:
            limit = _max_v(ctx, row.pin_spec)
            if limit is not None and eff_rail > limit:
                triggers.append(
                    f'B: non-5V-tolerant pin exposed to {eff_rail:.3g} V > {limit:.3g} V')
        if mode in _PP_MODES and ctx.external_pp_driver:
            triggers.append('C: external push-pull driver shares the net with a PP MCU output')

        if not triggers:
            continue
        shown_rail = eff_rail if eff_rail is not None else rail
        current_ma = None
        if shown_rail is not None and ctx.ext_pullup_ohm and ctx.divider_voltage_v is None:
            current_ma = (shown_rail - (vdd or 0.0)) / ctx.ext_pullup_ohm * 1000.0
        calc = (
            f'V_pull={shown_rail if shown_rail is not None else "n/a"} V, V_domain='
            f'{vdd if vdd is not None else "n/a"} V'
        )
        if current_ma is not None:
            calc += f', I_pullup=(V_pull-V_domain)/R_pu={current_ma:.2f} mA'
        if shown_rail is not None and vdd is not None:
            calc += f'; margin = V_pull - (V_domain + 0.3) = {shown_rail - (vdd + 0.3):.2f} V'
        states = _default_states(
            active=(f'PP {mode}, external pull-up {shown_rail:.3g} V > VDD {vdd:.3g} V + 0.3 V'
                    if shown_rail is not None and vdd is not None else f'PP {mode}'),
            sleep='PP output still driven / pull-up still energised')
        sink.add(_finding(
            row, _RULE_PP_CONTENTION, 'SMOKE',
            'V_pull > V_domain + 0.3 V  =>  PP contention / over-voltage',
            'Push-pull pin contention: ' + '; '.join(triggers),
            'Do not drive this pin push-pull against a higher pull-up rail. Use an '
            'open-drain output, power the pull-up from the same VDD domain, or add a '
            'series resistor / level shifter.',
            _witness(_hw_loc(row),
                     f'{_fw_loc(intent)} mode={mode}',
                     _sil_fact(row),
                     calc, states),
        ))
    return sink.items


# ---------------------------------------------------------------- rule 2

_SLEEP_TOKENS = ('SLEEP', 'STOP', 'STANDBY', 'SHUTDOWN', 'DEEP', 'LOW_POWER', 'LIGHT_SLEEP')


def _fw_indicates_sleep(fw: FirmwareIR) -> bool:
    if fw.features.low_power_modes:
        return True
    for intent in fw.pins.values():
        if intent.sleep_mode or intent.sleep_level:
            return True
    return False


def _safe_sleep_transition(intent: Optional[FirmwarePinIntent]) -> bool:
    if intent is None:
        return False
    sleep_mode = intent.sleep_mode or intent.mode
    if sleep_mode in _SAFE_SLEEP_MODES:
        return True
    if intent.sleep_mode in _SAFE_SLEEP_MODES:
        return True
    if intent.sleep_level == 'LOW' and sleep_mode in _DRIVE_MODES:
        return True
    return False


def _rule_backpower_sleep(rows: Sequence[_PinRow], board: BoardIR,
                          fw: FirmwareIR) -> List[CrossLayerFinding]:
    sink = _Findings()
    if not board.power_switches or not _fw_indicates_sleep(fw):
        return sink.items
    rows_by_mcu: Dict[str, List[_PinRow]] = {}
    for row in rows:
        rows_by_mcu.setdefault(row.mcu.ref, []).append(row)
    for switch in board.power_switches:
        if not switch.en_net:
            continue
        for mcu_ref, mcu_rows in rows_by_mcu.items():
            en_rows = [row for row in mcu_rows if row.ctx.net_name == switch.en_net]
            if not en_rows:
                continue
            load_set = {str(ref).upper() for ref in switch.load_ics}
            if not load_set:
                continue
            for row in mcu_rows:
                refs = {str(item).split('.', 1)[0].upper()
                        for item in row.ctx.connected_ic_pins}
                if not (refs & load_set):
                    continue
                intent = row.intent
                mode = intent.mode if intent is not None else 'UNKNOWN'
                sleep_mode = (intent.sleep_mode if intent is not None and intent.sleep_mode
                              else mode)
                pulled_high = (row.ctx.ext_pullup_rail_v is not None
                               and row.ctx.ext_pullup_rail_v > _ESD_CLAMP_V)
                always_on = pulled_high and (
                    switch.out_voltage_v is None
                    or row.ctx.ext_pullup_rail_v is None
                    or abs(row.ctx.ext_pullup_rail_v - switch.out_voltage_v) > 0.05)
                # An always-on pull-up keeps back-feeding the unpowered load even
                # when the MCU tri-states the pin; only a safe transition can
                # suppress the *driven* path.
                if not always_on and _safe_sleep_transition(intent):
                    continue
                driven_pullup = sleep_mode in _PP_MODES and (
                    intent is None or intent.sleep_level in (None, 'UNKNOWN', 'HIGH'))
                if not (driven_pullup or (mode in _PP_MODES and _fw_indicates_sleep(fw))
                        or always_on):
                    continue
                if pulled_high:
                    v_pin = float(row.ctx.ext_pullup_rail_v)
                    source = f'external pull-up to {v_pin:.3g} V'
                else:
                    v_pin = float(row.ctx.vdd_domain_v) if row.ctx.vdd_domain_v is not None else 3.3
                    source = f'PP output driven from VDD {v_pin:.3g} V'
                load_series = [
                    row.ctx.connected_ic_series_r[ref]
                    for ref in (refs & load_set)
                    if ref in getattr(row.ctx, 'connected_ic_series_r', {})
                ]
                r_series = min(load_series) if load_series else float(row.ctx.series_r_ohm or 0.0)
                r_lim = max(r_series, _MIN_SERIES_OHM)
                i_clamp = (v_pin - _ESD_CLAMP_V) / r_lim * 1000.0
                if i_clamp <= _CLAMP_LIMIT_MA:
                    continue
                formula = (
                    'R_lim = max(R_series, 100 Ohm); '
                    'I_clamp_mA = (V_pin - 0.3 V) / R_lim * 1000')
                calc = (f'V_pin={v_pin:.3g} V ({source}), R_lim={r_lim:.4g} Ohm, '
                        f'I_clamp=({v_pin:.3g}-0.3)/{r_lim:.4g}*1000={i_clamp:.2f} mA '
                        f'> 5 mA')
                states = _default_states(
                    active=f'switch {switch.regulator_ref} ON, load powered',
                    sleep=(f'switch OFF: V_sub(Sleep)=0 V, pin {v_pin:.3g} V -> '
                           f'clamp current {i_clamp:.2f} mA'))
                sink.add(_finding(
                    row, _RULE_BACKPOWER, 'SMOKE', formula,
                    f'Back-powering during sleep: {row.ctx.pin_name} feeds '
                    f'{switch.out_rail or "the switched rail"} through the load IC clamp '
                    f'while {switch.regulator_ref} is disabled (I_clamp={i_clamp:.2f} mA).',
                    'Put this signal into ANALOG/INPUT or drive it LOW before entering '
                    'sleep, keep the pull-up on the switched rail, or add a series '
                    'resistor >= 1 kOhm to limit the clamp current below 5 mA.',
                    _witness(_hw_loc(row),
                             f'{_fw_loc(intent)} sleep_mode={sleep_mode} '
                             f'sleep_level={getattr(intent, "sleep_level", None)}',
                             _sil_fact(row),
                             calc, states),
                ))
    return sink.items


# ---------------------------------------------------------------- rule 3

def _is_active_low_led_sink(board: BoardIR, net: Optional[str]) -> bool:
    """True when ``net`` only drives a diode/LED cathode (valid OD sink without pull-up)."""
    if not net:
        return False
    for component in board.components:
        if component.is_dnp:
            continue
        if not str(component.ref).upper().startswith(('D', 'LED')):
            continue
        for pin in component.pins:
            if pin.net == net and (pin.name or '').strip().upper() in ('K', 'C', 'CATHODE', '-'):
                return True
    return False


def _rule_double_no_pullup(rows: Sequence[_PinRow], board: BoardIR, fw: FirmwareIR) -> List[CrossLayerFinding]:
    sink = _Findings()
    bus_index = _bus_index(fw)
    for row in rows:
        ctx = row.ctx
        intent = row.intent
        if intent is None:
            continue
        entries = bus_index.get(_norm(ctx.pin_name), [])
        i2c_bus = next((bus for bus, _role in entries
                        if getattr(bus, 'bus_type', '') == 'I2C'), None)
        role_text = f'{ctx.pin_name} {intent.af_peripheral or ""}'.upper()
        role_bus = ('SDA' in role_text or 'SCL' in role_text)
        is_od = intent.mode in _OD_MODES
        if i2c_bus is None and not is_od and not (role_bus and entries):
            continue
        if ctx.ext_pullup_ohm is not None:
            continue
        if i2c_bus is None and not role_bus and not ctx.connected_ic_pins \
                and _is_active_low_led_sink(board, ctx.net_name):
            continue
        speed = getattr(i2c_bus, 'speed_hz', None) if i2c_bus is not None else None
        pull = intent.pull if intent.pull else 'UNKNOWN'
        if pull in ('NONE', 'DOWN', 'UNKNOWN'):
            formula = 'R_pullup = none  =>  open-drain bus floats'
            sink.add(_finding(
                row, _RULE_DOUBLE_NO_PULLUP, 'SMOKE', formula,
                f'Open-drain/I2C pin {ctx.pin_name} has no hardware pull-up on the '
                f'board and firmware pull={pull}; the bus cannot produce a defined high level.',
                'Fit an external pull-up on SDA/SCL (do not rely on DNP resistors) or '
                'enable the MCU internal pull-up; size it for the bus capacitance.',
                _witness(_hw_loc(row),
                         f'{_fw_loc(intent)} mode={intent.mode} pull={pull}',
                         _sil_fact(row),
                         'R_ext_pullup = None (DNP parts are already stripped)',
                         _default_states('no pull-up; bus floats')),
            ))
            continue
        if pull != 'UP':
            continue
        c_bus_pf = float(ctx.shunt_cap_pf) if ctx.shunt_cap_pf else _DEFAULT_BUS_CAP_PF
        t_r_ns = _I2C_RISE_CONST * _INTERNAL_PULLUP_OHM * (c_bus_pf * 1e-12) * 1e9
        limit_ns = _speed_limit_for_i2c(speed)
        mode_name = 'Fast Mode' if limit_ns <= 300.0 else 'Standard Mode'
        if t_r_ns <= limit_ns:
            continue
        severity = 'SMOKE' if limit_ns <= 300.0 else 'WARN'
        formula = ('t_r_ns = 0.8473 * R_int(40 kOhm) * C_bus * 1e9; '
                   'limit = 300 ns (Fast) / 1000 ns (Standard)')
        calc = (f't_r=0.8473*40000*{c_bus_pf:.3g}e-12*1e9={t_r_ns:.1f} ns > '
                f'{limit_ns:.0f} ns ({mode_name}, speed={speed if speed is not None else "unknown"})')
        sink.add(_finding(
            row, _RULE_DOUBLE_NO_PULLUP, severity, formula,
            f'I2C relies on the {_INTERNAL_PULLUP_OHM / 1000.0:.0f} kOhm internal pull-up '
            f'with {c_bus_pf:.3g} pF bus capacitance: t_r={t_r_ns:.0f} ns exceeds the '
            f'{mode_name} {limit_ns:.0f} ns budget.',
            'Add an external pull-up sized as R_pu <= t_r_limit / (0.8473 * C_bus) '
            '(about 1.5 kOhm for 400 kHz / 50 pF), or lower the bus speed.',
            _witness(_hw_loc(row),
                     f'{_fw_loc(intent)} mode={intent.mode} pull=UP',
                     _sil_fact(row),
                     calc, _default_states('internal pull-up only; slow rise')),
        ))
    return sink.items


# ---------------------------------------------------------------- rule 4

_ESP_BOOT_PINS_WARN = {'GPIO15', 'GPIO45', 'GPIO46', 'GPIO8', 'GPIO9'}


def _net_has_jumper(board: BoardIR, net: Optional[str]) -> bool:
    """Whether a button / jumper / switch sits on ``net`` (safe BOOT0 strap)."""
    if not net:
        return False
    for component in board.components:
        ref = str(component.ref).upper()
        is_switch = ref.startswith(('SW', 'J', 'JP')) or (
            ref.startswith('S') and ref[1:].isdigit())
        if not is_switch:
            continue
        for pin in component.pins:
            if pin.net == net:
                return True
    return False


def _rule_bootstrap_brick(rows: Sequence[_PinRow], board: BoardIR) -> List[CrossLayerFinding]:
    sink = _Findings()
    for row in rows:
        spec = row.pin_spec
        ctx = row.ctx
        intent = row.intent
        name = _norm(getattr(spec, 'name', ctx.pin_name) if spec is not None else ctx.pin_name)
        is_boot0 = name == 'BOOT0' or 'BOOT0' in _norm(ctx.pin_name)
        is_stm32 = (
            'STM32' in _norm(row.mcu.value)
            or 'STM32' in _norm(getattr(row.chip, 'family', ''))
            or 'STM32' in _norm(getattr(row.chip, 'part_number', ''))
        )
        if spec is None and not (is_boot0 and is_stm32):
            continue
        boot_constraint = _norm(getattr(spec, 'boot_constraint', '')) if spec is not None else ''
        strapping = _norm(getattr(spec, 'strapping', '')) if spec is not None else ''
        pullup = ctx.ext_pullup_ohm is not None
        pulldown = (
            ctx.ext_pulldown_ohm is not None
            and float(ctx.ext_pulldown_ohm) < 200_000.0
        )
        mode = intent.mode if intent is not None else 'UNKNOWN'

        rule_message: Optional[str] = None
        severity = 'SMOKE'
        fix = ''
        evidence = ''

        has_strap = bool(strapping.strip())
        if is_boot0:
            if pullup and not _net_has_jumper(board, ctx.net_name):
                rule_message = (
                    'STM32 BOOT0 is tied HIGH by an external pull-up with no '
                    'button/jumper: the part boots into the system bootloader instead '
                    'of executing Flash.')
                fix = ('Fit a BOOT0 jumper/button to GND or leave BOOT0 floating/low '
                       'for normal Flash boot; do not hard-wire it to VDD.')
                evidence = (f'BOOT0 ext_pullup={ctx.ext_pullup_ohm} Ohm '
                            f'({ctx.ext_pullup_ref}), no SW/J/JP on net {ctx.net_name}')
        elif has_strap and boot_constraint == 'PUP' and 'DOWNLOAD' in strapping.upper():
            # ESP32/S3 GPIO0 or ESP32-C3/C6 GPIO9: must be HIGH at reset for SPI boot.
            if pulldown:
                rule_message = (
                    f'ESP32 {name} is strapped LOW at reset by an external pull-down; '
                    'the chip will enter Download Mode instead of booting the '
                    'application from SPI Flash.')
                fix = (f'Remove the pull-down on {name} (keep it HIGH through a pull-up/'
                       'eFuse at reset), or drive it HIGH during the Reset state.')
                evidence = (f'{name} ext_pulldown={ctx.ext_pulldown_ohm} Ohm '
                            f'({ctx.ext_pulldown_ref}); boot constraint {boot_constraint}')
            elif mode == 'OUTPUT_PP' and intent is not None \
                    and intent.active_polarity == 'LOW':
                rule_message = (
                    f'Firmware drives ESP32 {name} push-pull LOW, contradicting the '
                    'HIGH-at-reset SPI-boot strap.')
                fix = f'Drive {name} HIGH (or leave it input with a pull-up) until the boot phase finishes.'
                evidence = f'{name} firmware mode=OUTPUT_PP active_polarity=LOW'
        elif has_strap and (name in ('GPIO12', 'MTDI') or 'MTDI' in _norm(getattr(spec, 'name', ''))
                            or 'INTERNAL LDO' in strapping.upper()):
            # GPIO12 (MTDI): PDOWN at reset -> 3.3 V flash; pulled HIGH -> 1.8 V.
            if pullup:
                rule_message = (
                    'ESP32 GPIO12/MTDI is pulled HIGH at reset; the internal LDO then '
                    'selects 1.8 V VDD_SDIO and the 3.3 V SPI flash is bricked.')
                fix = ('Keep GPIO12 LOW at reset (remove the external pull-up, keep the '
                       'internal PDOWN), or burn the 3.3 V VDD_SDIO eFuse.')
                evidence = (f'GPIO12 ext_pullup={ctx.ext_pullup_ohm} Ohm '
                            f'({ctx.ext_pullup_ref}); boot constraint {boot_constraint}')
        elif has_strap and boot_constraint == 'PUP' and pulldown:
            severity = 'WARN'
            rule_message = (
                f'Boot-strap pin {name} expects a HIGH at reset (PUP) but an external '
                f'pull-down fights the strap.')
            fix = 'Remove the opposing pull-down or use a series resistor so the strap wins.'
            evidence = f'{name} boot_constraint=PUP, ext_pulldown={ctx.ext_pulldown_ohm} Ohm'
        elif has_strap and boot_constraint == 'PDOWN' and pullup and name in _ESP_BOOT_PINS_WARN:
            severity = 'WARN'
            rule_message = (
                f'Boot-strap pin {name} expects a LOW at reset (PDOWN) but an external '
                f'pull-up fights the strap.')
            fix = 'Remove the opposing pull-up or use a series resistor so the strap wins.'
            evidence = f'{name} boot_constraint=PDOWN, ext_pullup={ctx.ext_pullup_ohm} Ohm'

        if rule_message is None:
            continue
        states = _default_states(
            active='normal application operation',
            sleep='normal application operation')
        states['Reset'] = evidence
        states['Boot'] = evidence
        calc = evidence
        sink.add(_finding(
            row, _RULE_BOOTSTRAP, severity,
            'boot strap level at Reset/Boot must match the silicon boot_constraint',
            rule_message,
            fix,
            _witness(_hw_loc(row),
                     f'{_fw_loc(intent)} mode={mode}',
                     _sil_fact(row, extra=f'boot_constraint={boot_constraint or "none"}'),
                     calc, states),
        ))
    return sink.items


# ---------------------------------------------------------------- rule 5

_ESP_MATRIX_PREFIXES = (
    'I2C_', 'SPI_', 'UART_', 'I2S_', 'QSPI_', 'PWM_', 'LEDC_', 'TWAI_', 'CAN_', 'RMT_'
)


def _supports_af_normalized(chip: Any, spec: Any, pin_name: str, af: str) -> Optional[bool]:
    """Check AF compatibility with CubeMX aliases and ESP32 GPIO Matrix rules."""
    af_up = _norm(af)
    if not af_up:
        return None
    vendor = _norm(getattr(chip, 'vendor', ''))
    family = _norm(getattr(chip, 'family', ''))
    is_esp = ('ESPRESSIF' in vendor) or ('ESP32' in family)
    if is_esp and af_up.startswith(_ESP_MATRIX_PREFIXES):
        if getattr(spec, 'flash_reserved', False):
            return False
        # Matrix output signals cannot sit on input-only pins; RX/MISO/SDA-in are caught separately if driven.
        if getattr(spec, 'input_only', False) and not af_up.endswith(('_RX', '_MISO', '_CTS')):
            return False
        return True

    # STM32 CubeMX aliases: S_TIM2_CH2 -> TIM2_CH2, DEBUG_JTMS-SWDIO -> SYS_JTMS, ADCx_INP19 -> ADC*_INP19
    candidates = [af]
    if af_up.startswith('S_'):
        candidates.append(af[2:])
    for cand in list(candidates):
        m_etr = re.fullmatch(r'(TIM\d+)_CH(\d+)_ETR', _norm(cand))
        if m_etr:
            candidates.append(f'{m_etr.group(1)}_CH{m_etr.group(2)}')
            candidates.append(f'{m_etr.group(1)}_ETR')
    if af_up.startswith(('DEBUG_', 'SYS_JT', 'SYS_SW', 'TRACE')):
        # CubeMX names debug pins DEBUG_JTMS-SWDIO / SYS_JTMS-SWDIO while stm32-data
        # only lists peripheral AFs (or uses SYS_JTMS); debug port pins are valid on SWD/JTAG pins.
        debug_pins = {'PA13', 'PA14', 'PA15', 'PB3', 'PB4'}
        if _norm(getattr(spec, 'name', pin_name)) in debug_pins:
            return True
    if af_up.startswith('ADCX_'):
        suffix = af_up.split('_', 1)[1]
        channels = tuple(getattr(spec, 'adc_channels', ()) or ())
        if any(_norm(ch).endswith('_' + suffix) for ch in channels):
            return True
        if channels:
            return False
    m_adc = re.fullmatch(r'ADC_IN(\d+)', af_up)
    if m_adc:
        suffix = f'_IN{m_adc.group(1)}'
        channels = tuple(getattr(spec, 'adc_channels', ()) or ())
        if any(_norm(ch).endswith(suffix) or _norm(ch) == af_up for ch in channels):
            return True
    if af_up == 'ADC':
        channels = tuple(getattr(spec, 'adc_channels', ()) or ())
        return bool(channels or getattr(spec, 'adc_unit', None) is not None)
    if re.fullmatch(r'(?:I2C|SPI|USART|UART|TIM|CAN|FDCAN|QUADSPI|OCTOSPI|SDMMC|SAI)\d*', af_up):
        af_keys = getattr(spec, 'af_map', {}) or {}
        if any(_norm(k) == af_up or _norm(k).startswith(af_up + '_') for k in af_keys):
            return True
    if af_up in ('OTG_FS', 'OTG_HS'):
        af_keys = getattr(spec, 'af_map', {}) or {}
        usb_prefix = f'USB_{af_up}_'
        if any(_norm(k).startswith(usb_prefix) for k in af_keys):
            return True

    supports = getattr(chip, 'supports_af', None)
    if supports is None:
        return None
    for cand in candidates:
        try:
            res = supports(pin_name, cand)
        except (KeyError, ValueError):
            res = None
        if res is True:
            return True
    return False


def _rule_pinmux_illegal(rows: Sequence[_PinRow], board: BoardIR,
                         fw: FirmwareIR) -> List[CrossLayerFinding]:
    sink = _Findings()
    adc2_notes: Dict[str, str] = {}
    if fw.features.wifi_enabled is True:
        for note in getattr(fw, 'notes', ()) or ():
            match = re.search(r'\bADC2_CHANNEL_(\d+)\s+configured\s+at\s+(\S+)', str(note))
            if match:
                adc2_notes.setdefault(f'ADC2_CH{int(match.group(1))}', match.group(2))
    for row in rows:
        ctx = row.ctx
        intent = row.intent
        spec = row.pin_spec
        chip = row.chip
        if intent is None and spec is None:
            continue
        mode = intent.mode if intent is not None else 'UNKNOWN'
        af = intent.af_peripheral if intent is not None else None
        problems: List[str] = []

        if af and chip is not None and spec is not None:
            supported = _supports_af_normalized(chip, spec, ctx.pin_name, af)
            if supported is False:
                problems.append(
                    f'AF "{af}" is not available on {ctx.pin_name} in the silicon spec')

        if fw.features.wifi_enabled is True and spec is not None:
            spec_channels = {
                _norm(ch) for ch in (getattr(spec, 'adc_channels', ()) or ())
            }
            matched_adc2_note = next(
                ((ch_tok, loc) for ch_tok, loc in adc2_notes.items() if ch_tok in spec_channels),
                None,
            )
            if matched_adc2_note is not None:
                problems.append(
                    f'{matched_adc2_note[0]} ({matched_adc2_note[1]}) cannot be used while '
                    f'Wi-Fi is enabled on this ESP32 silicon')
            elif getattr(spec, 'adc_unit', None) == 2 and (
                    mode == 'ANALOG'
                    or (af and 'ADC' in _norm(af))
                    or (intent is not None and 'ADC' in _norm(intent.mode))):
                problems.append(
                    'ADC2 cannot be used while Wi-Fi is enabled on this ESP32 silicon')

        if spec is not None and getattr(spec, 'input_only', False):
            if mode in _DRIVE_MODES or (intent is not None and intent.pull in ('UP', 'DOWN')):
                problems.append(
                    f'{ctx.pin_name} is input-only but firmware configures mode={mode} '
                    f'pull={getattr(intent, "pull", None)}')

        if spec is not None and getattr(spec, 'flash_reserved', False):
            if intent is not None and (mode not in ('UNKNOWN', None) or af):
                problems.append(
                    f'{ctx.pin_name} is reserved for the SPI flash but firmware '
                    f'configures it (mode={mode}, af={af})')

        tied = _pin_is_ground_or_rail(board, ctx.net_name)
        if tied is not None and mode in _DRIVE_MODES:
            problems.append(
                f'firmware drives {ctx.pin_name} ({mode}) while the net is tied to {tied}')

        if not problems:
            continue
        formula = ('silicon AF table / input-only / flash-reserved / net-tie '
                   'constraints must all be satisfiable simultaneously')
        sink.add(_finding(
            row, _RULE_PINMUX, 'SMOKE', formula,
            'Illegal pin multiplexing: ' + '; '.join(problems),
            'Use a pin/alternate function that the silicon actually supports, keep '
            'input-only and flash-reserved pins untouched, and never drive a net that '
            'is hard-tied to GND or a supply rail.',
            _witness(_hw_loc(row),
                     f'{_fw_loc(intent)} mode={mode} af={af}',
                     _sil_fact(row),
                     '; '.join(problems),
                     _default_states('firmware applies the illegal configuration')),
        ))
    return sink.items


# ---------------------------------------------------------------- rule 6

def _rule_adc_overdrive(rows: Sequence[_PinRow], board: Optional[BoardIR] = None) -> List[CrossLayerFinding]:
    sink = _Findings()
    rails = board.rails if board is not None else {}
    for row in rows:
        ctx = row.ctx
        intent = row.intent
        spec = row.pin_spec
        mode = intent.mode if intent is not None else 'UNKNOWN'
        af = intent.af_peripheral if intent is not None else None
        problems: List[str] = []
        calc_bits: List[str] = []
        limit = _max_v(ctx, spec)

        if ctx.divider_voltage_v is not None:
            divider_v = float(ctx.divider_voltage_v)
            if limit is not None and divider_v > limit:
                problems.append(
                    f'divider node sits at {divider_v:.3g} V > limit {limit:.3g} V')
                calc_bits.append(
                    f'V_div=V_source*R_bot/(R_top+R_bot)='
                    f'{ctx.divider_source_v:.3g}*{ctx.divider_bot_r_ohm:.4g}/'
                    f'({ctx.divider_top_r_ohm:.4g}+{ctx.divider_bot_r_ohm:.4g})'
                    f'={divider_v:.3g} V' if ctx.divider_source_v is not None
                    and ctx.divider_top_r_ohm and ctx.divider_bot_r_ohm
                    else f'V_div={divider_v:.3g} V')
            if mode in ('OUTPUT_PP', 'OUTPUT_OD', 'AF_PP'):
                problems.append(
                    f'firmware drives the divider node as {mode} instead of ANALOG/INPUT')

        adc_mode = mode == 'ANALOG' or (af is not None and 'ADC' in _norm(af))
        if adc_mode and ctx.divider_voltage_v is None:
            direct_rail_v = _net_voltage(ctx.net_name, rails) if ctx.net_name else None
            if direct_rail_v is not None and limit is not None and direct_rail_v > limit:
                problems.append(
                    f'ADC pin is wired directly to {ctx.net_name} ({direct_rail_v:.3g} V) '
                    f'> limit {limit:.3g} V')
                calc_bits.append(
                    f'V_net={direct_rail_v:.3g} V > max_v/limit {limit:.3g} V')
            elif ctx.ext_pullup_rail_v is not None and limit is not None \
                    and ctx.ext_pullup_rail_v > limit:
                problems.append(
                    f'ADC pin is pulled to {ctx.ext_pullup_rail_v:.3g} V > limit {limit:.3g} V')
                calc_bits.append(
                    f'V_pull={ctx.ext_pullup_rail_v:.3g} V > max_v/limit {limit:.3g} V')

        if not problems:
            continue
        formula = ('V_node > min(pin max_v, VDD + 0.3 V)  =>  ESD clamp / ADC '
                   'over-drive; divider pins must be ANALOG/INPUT')
        sink.add(_finding(
            row, _RULE_ADC, 'SMOKE', formula,
            'ADC over-drive: ' + '; '.join(problems),
            'Scale the divider so the node never exceeds the ADC range, power the '
            'pull-up from the ADC domain, and configure the pin as ANALOG/INPUT '
            'instead of an output.',
            _witness(_hw_loc(row),
                     f'{_fw_loc(intent)} mode={mode} af={af}',
                     _sil_fact(row),
                     '; '.join(calc_bits) if calc_bits else '; '.join(problems),
                     _default_states('ADC pin over-driven by hardware/firmware')),
        ))
    return sink.items


# ---------------------------------------------------------------- rule 7

def _rule_i2c_addr_drift(rows: Sequence[_PinRow], fw: FirmwareIR) -> List[CrossLayerFinding]:
    sink = _Findings()
    bus_index = _bus_index(fw)
    for row in rows:
        ctx = row.ctx
        sensors = list(getattr(ctx, 'hardware_i2c_sensors', ()) or ())
        if not sensors and ctx.hardware_i2c_addr_7bit is not None:
            sensors = [(ctx.hardware_i2c_addr_7bit, ctx.hardware_i2c_sensor or '')]
        if not sensors:
            continue
        bus = _i2c_bus_for(row, bus_index)
        if bus is None:
            # Try to find any I2C bus whose pins share this net.
            for candidate in fw.buses:
                if getattr(candidate, 'bus_type', '') != 'I2C':
                    continue
                if ctx.net_name and ctx.net_name in _bus_net_names(candidate, rows):
                    bus = candidate
                    break
        if bus is None:
            continue
        targets = tuple(getattr(bus, 'i2c_targets_7bit', ()) or ())
        if not targets:
            continue
        for hw_addr, hw_sensor in sensors:
            if hw_addr in targets:
                continue
            fix = ('Align the firmware I2C address with the hardware strap: set the '
                   'sensor ADDR/AD0 pin or update the driver address constant.')
            if (hw_addr << 1) in targets or hw_addr in {target >> 1 for target in targets}:
                fix += (' The 8-bit HAL address (7-bit addr << 1) matches the hardware; '
                        'this is the classic 7-bit vs 8-bit shift mistake.')
            label = f' ({hw_sensor})' if hw_sensor else ''
            calc = (f'hardware 7-bit address 0x{hw_addr:02X}{label} not in firmware targets '
                    f'{[hex(t) for t in targets]}')
            sink.add(_finding(
                row, _RULE_I2C_ADDR, 'SMOKE',
                'hardware strap address (AD0/SDO/ADDR) must be one of bus.i2c_targets_7bit',
                (f'I2C address drift: schematic strap{label} sets 0x{hw_addr:02X} but firmware '
                 f'only probes {", ".join("0x%02X" % t for t in targets)} on '
                 f'{getattr(bus, "instance", "I2C")}.'),
                fix,
                _witness(_hw_loc(row),
                         f'{_fw_loc(row.intent)} bus={getattr(bus, "instance", "?")} '
                         f'targets={[hex(t) for t in targets]}',
                         _sil_fact(row, extra=f'hardware_i2c_addr_7bit=0x{hw_addr:02X}'),
                         calc, _default_states('address mismatch while probing')),
            ))
    return sink.items


def _bus_net_names(bus: Any, rows: Sequence[_PinRow]) -> set:
    wanted = {_norm(pin) for pin in getattr(bus, 'pins', {}).values()}
    names = set()
    for row in rows:
        if _norm(row.ctx.pin_name) in wanted:
            if row.ctx.net_name:
                names.add(row.ctx.net_name)
    return names


# ---------------------------------------------------------------- rule 8

def _has_integrated_xtal_module(board: BoardIR, fw: FirmwareIR) -> bool:
    """True when the board mounts a pre-oscillated module or devboard (e.g. ESP32-WROOM, Blue Pill)."""
    esp_tokens = ('WROOM', 'WROVER', 'MINI', 'PICO', 'DEVKIT', 'XIAO', 'SENSE', 'FEATHER')
    devboard_tokens = ('BLUE_PILL', 'BLUEPILL', 'BLACK_PILL', 'BLACKPILL', 'NUCLEO', 'DEVBOARD', 'DISCOVERY')
    for mcu in board.mcus:
        hay = _norm(f'{mcu.value} {mcu.mpn or ""} {mcu.footprint}')
        spec = getattr(mcu, 'silicon_spec', None)
        fam = _norm(getattr(spec, 'family', '')) if spec is not None else ''
        if ('ESP32' in hay or 'ESP32' in fam) and any(tok in hay for tok in esp_tokens):
            return True
        if any(tok in hay for tok in devboard_tokens):
            return True
    return False


def _rule_hse_clock_drift(rows: Sequence[_PinRow], board: BoardIR,
                          fw: FirmwareIR) -> List[CrossLayerFinding]:
    sink = _Findings()
    if fw.clock.hse_enabled is not True:
        return sink.items

    populated: Dict[str, Tuple[float, str]] = {}
    dnp: Dict[str, Tuple[Optional[float], str]] = {}
    for row in rows:
        ref = row.ctx.crystal_ref
        if not ref:
            continue
        freq = row.ctx.crystal_freq_hz
        pin_up = _norm(row.ctx.pin_name)
        is_lse_rtc = (
            (freq is not None and 20_000.0 <= float(freq) <= 100_000.0)
            or pin_up in ('PC14', 'PC15', 'OSC32_IN', 'OSC32_OUT')
        )
        if is_lse_rtc:
            continue
        if row.ctx.crystal_dnp:
            dnp.setdefault(ref, (freq, ref))
        elif freq is not None:
            populated.setdefault(ref, (float(freq), ref))

    hse_hz = fw.clock.hse_freq_hz
    if not populated:
        if not dnp and _has_integrated_xtal_module(board, fw):
            return sink.items
        # Report against a board-level HSE placeholder row on the first MCU.
        if not board.mcus:
            return sink.items
        mcu = board.mcus[0]
        row = _PinRow(mcu, _placeholder_ctx(mcu), None, None, getattr(mcu, 'silicon_spec', None))
        dnp_note = ''
        if dnp:
            dnp_note = ' (only DNP crystals: ' + ', '.join(sorted(dnp)) + ')'
        calc = (f'HSE requested at {hse_hz:.0f} Hz' if hse_hz is not None
                else 'HSE enabled but no HSE_VALUE')
        sink.add(_finding(
            row, _RULE_HSE, 'SMOKE',
            'fw.clock.hse_enabled == True requires a populated crystal on the board',
            f'Firmware enables HSE but no populated crystal is fitted{dnp_note}.',
            'Fit/populate the HSE crystal (or switch the firmware clock source to '
            'HSI/PLL derived from an available oscillator).',
            _witness(f'{mcu.ref}: no populated crystal found',
                     f'{_fw_loc(None)} hse_enabled=True hse_freq={hse_hz}',
                     'schematic crystal_dnp / no crystal detected',
                     calc, _default_states('clock initialises at Reset/Boot')),
        ))
        return sink.items

    if hse_hz is not None:
        for ref, (hw_hz, _ref) in sorted(populated.items()):
            delta = abs(hw_hz - float(hse_hz)) / hw_hz
            if delta <= 0.005:
                continue
            owner = next((row for row in rows if row.ctx.crystal_ref == ref), rows[0])
            calc = (f'|{float(hse_hz):.0f} Hz - {hw_hz:.0f} Hz| / {hw_hz:.0f} Hz = '
                    f'{delta * 100.0:.3f}% > 0.5%')
            sink.add(_finding(
                owner, _RULE_HSE, 'SMOKE',
                '|f_fw - f_hw| / f_hw <= 0.005 (0.5%)',
                (f'HSE clock drift: firmware configures HSE_VALUE={float(hse_hz):.0f} Hz '
                 f'but the populated crystal {ref} is {hw_hz:.0f} Hz.'),
                'Set RCC.HSE_VALUE / clock-frequency to the fitted crystal frequency, '
                'or fit the crystal the firmware expects.',
                _witness(f'{owner.mcu.ref} crystal {ref}={hw_hz:.0f} Hz populated',
                         f'{_fw_loc(None)} hse_freq_hz={float(hse_hz):.0f}',
                         _sil_fact(owner, extra=f'crystal={hw_hz:.0f} Hz'),
                         calc, _default_states('PLL multiplies the wrong reference')),
            ))
    return sink.items


class _PlaceholderCtx:
    """Minimal stand-in context for board-level findings without a pin row."""

    pin_name = 'HSE'
    pin_number = '-'
    net_name = None
    sheet_path = '/'
    connected_ic_pins: List[str] = []
    crystal_ref = None
    crystal_freq_hz = None
    crystal_dnp = False
    ext_pullup_ohm = None
    ext_pullup_rail_v = None
    ext_pulldown_ohm = None
    shunt_cap_pf = None
    series_r_ohm = None
    vdd_domain_v = None
    hardware_i2c_addr_7bit = None
    divider_voltage_v = None


def _placeholder_ctx(mcu: McuIR) -> Any:
    return _PlaceholderCtx()


# ---------------------------------------------------------------- rule 9

def _rule_bus_cap_load(rows: Sequence[_PinRow], fw: FirmwareIR) -> List[CrossLayerFinding]:
    sink = _Findings()
    by_pin = _row_by_pin(rows)
    for bus in fw.buses:
        bus_type = _norm(getattr(bus, 'bus_type', ''))
        if bus_type not in ('QSPI', 'SPI', 'SDIO', 'I2C'):
            continue
        speed = getattr(bus, 'speed_hz', None)
        for role, pin in sorted(getattr(bus, 'pins', {}).items()):
            row = by_pin.get(_norm(pin))
            if row is None:
                continue
            ctx = row.ctx
            cap_pf = ctx.shunt_cap_pf
            if cap_pf is None or cap_pf <= 0:
                continue
            cap_pf = float(cap_pf)
            if bus_type == 'I2C':
                r_pu = ctx.ext_pullup_ohm
                if r_pu is None:
                    continue
                t_r = _I2C_RISE_CONST * float(r_pu) * (cap_pf * 1e-12) * 1e9
                limit = _speed_limit_for_i2c(speed)
                if t_r <= limit:
                    continue
                formula = 't_r_ns = 0.8473 * R_pu * C_bus * 1e9 <= 300 ns (Fast) / 1000 ns (Std)'
                calc = (f't_r=0.8473*{float(r_pu):.4g}*{cap_pf:.3g}e-12*1e9='
                        f'{t_r:.1f} ns > {limit:.0f} ns')
                detail = (f'bus capacitance {cap_pf:.0f} pF with R_pu={float(r_pu):.4g} Ohm '
                          f'gives t_r={t_r:.0f} ns > {limit:.0f} ns')
            else:
                if speed is None:
                    if bus_type != 'QSPI':
                        continue
                    speed = 10_000_000
                speed = float(speed)
                if speed < 1_000_000:
                    continue
                t_r = 2.2 * 50.0 * (cap_pf * 1e-12) * 1e9
                budget = 0.1 * (1e9 / speed)
                if bus_type in ('QSPI', 'SDIO'):
                    budget = min(budget, 25.0)
                if t_r <= budget:
                    continue
                formula = ('t_r_ns = 2.2 * R_drive(50 Ohm) * C_bus * 1e9; '
                           'budget = 0.1 * (1e9 / speed), capped at 25 ns for QSPI/SDIO')
                calc = (f't_r=2.2*50*{cap_pf:.3g}e-12*1e9={t_r:.1f} ns > '
                        f'budget {budget:.1f} ns (speed={speed:.0f} Hz)')
                detail = (f'{bus_type} bus at {speed / 1e6:.3g} MHz with {cap_pf:.0f} pF '
                          f'shunt gives t_r={t_r:.0f} ns > {budget:.1f} ns')
            sink.add(_finding(
                row, _RULE_BUS_CAP, 'SMOKE', formula,
                f'Bus capacitive load too high on {role} ({pin}): {detail}.',
                'Reduce the shunt capacitance / stub length, raise the drive strength, '
                'lower the bus speed, or (for I2C) reduce the pull-up resistance.',
                _witness(_hw_loc(row),
                         f'{_fw_loc(row.intent)} {bus_type} {getattr(bus, "instance", "?")} '
                         f'role={role} speed={speed}',
                         _sil_fact(row),
                         calc,
                         _default_states('bus transitions cannot meet timing')),
            ))
    return sink.items


# ---------------------------------------------------------------- summaries

def _board_summary(board: BoardIR) -> Dict[str, Any]:
    return {
        'name': board.name,
        'root_path': board.root_path,
        'sheet_count': board.sheet_count,
        'component_count': len(board.components),
        'net_count': len(board.nets),
        'mcus': [
            {
                'ref': mcu.ref,
                'value': mcu.value,
                'mpn': mcu.mpn,
                'silicon': getattr(mcu.silicon_spec, 'part_number', None),
                'pin_count': len({id(ctx) for ctx in mcu.pin_contexts.values()}),
            }
            for mcu in board.mcus
        ],
        'power_switches': [
            {
                'regulator_ref': switch.regulator_ref,
                'en_net': switch.en_net,
                'out_rail': switch.out_rail,
                'out_voltage_v': switch.out_voltage_v,
                'load_ics': list(switch.load_ics),
            }
            for switch in board.power_switches
        ],
        'rails': {name: voltage for name, voltage in sorted(board.rails.items())},
        'pcb_enriched': board.pcb_enriched,
    }


def _firmware_summary(fw: FirmwareIR) -> Dict[str, Any]:
    return {
        'source_kind': fw.source_kind,
        'source_files': list(fw.source_files),
        'mcu_target': fw.mcu_target,
        'pin_count': len(fw.pins),
        'buses': [
            {
                'bus_type': bus.bus_type,
                'instance': bus.instance,
                'pins': dict(bus.pins),
                'speed_hz': bus.speed_hz,
                'i2c_targets_7bit': [int(t) for t in bus.i2c_targets_7bit],
            }
            for bus in fw.buses
        ],
        'hse_enabled': fw.clock.hse_enabled,
        'hse_freq_hz': fw.clock.hse_freq_hz,
        'wifi_enabled': fw.features.wifi_enabled,
        'low_power_modes': list(fw.features.low_power_modes),
    }


def _incomplete(rows: Sequence[_PinRow], board: BoardIR, fw: FirmwareIR) -> List[Dict[str, str]]:
    out: List[Dict[str, str]] = []
    if not board.mcus and fw.pins:
        out.append({
            'kind': 'board',
            'component_id': '-',
            'detail': ('no MCU was recognised in the schematic; cross-layer pin '
                       'rules were skipped'),
        })
    for mcu in board.mcus:
        chip = getattr(mcu, 'silicon_spec', None)
        if chip is None:
            out.append({
                'kind': 'silicon',
                'component_id': mcu.ref,
                'detail': ('no SiliconChipSpec matched this MCU; silicon-dependent '
                           'rules (pinmux/boot/ADC) were skipped'),
            })
    matched = {_norm(row.ctx.pin_name) for row in rows}
    matched |= {_norm(row.ctx.pin_number) for row in rows if row.ctx.pin_number}
    unmatched = sorted(name for name in fw.pins if _norm(name) not in matched)
    for name in unmatched[:50]:
        out.append({
            'kind': 'firmware-pin',
            'component_id': fw.mcu_target or '-',
            'detail': f'firmware pin {name} has no matching board pin context',
        })
    if board.mcus and not fw.pins:
        out.append({
            'kind': 'firmware',
            'component_id': '-',
            'detail': 'firmware IR contains no pin intents; cross-layer rules skip pin checks',
        })
    for bus in fw.buses:
        if bus.bus_type in ('QSPI', 'SPI', 'SDIO', 'I2C') and bus.speed_hz is None \
                and bus.bus_type != 'QSPI':
            out.append({
                'kind': 'firmware-bus',
                'component_id': bus.instance,
                'detail': f'{bus.bus_type} {bus.instance} has no speed_hz; timing rules use only documented limits',
            })
    return out


# ---------------------------------------------------------------- entry point

def run_cross_rules(board: BoardIR, fw: FirmwareIR, silicon: Any = None, *,
                    strict: bool = False) -> CoVerifyResult:
    """Run all nine deterministic cross-layer rules.

    ``silicon`` overrides the per-MCU ``silicon_spec`` (for example when the
    user passes ``--mcu``).  Missing data never raises; it is recorded in
    ``incomplete``.
    """
    rows = list(_iter_rows(board, fw, silicon))
    findings: List[CrossLayerFinding] = []
    findings.extend(_rule_pp_contention(rows))
    findings.extend(_rule_backpower_sleep(rows, board, fw))
    findings.extend(_rule_double_no_pullup(rows, board, fw))
    findings.extend(_rule_bootstrap_brick(rows, board))
    findings.extend(_rule_pinmux_illegal(rows, board, fw))
    findings.extend(_rule_adc_overdrive(rows, board))
    findings.extend(_rule_i2c_addr_drift(rows, fw))
    findings.extend(_rule_hse_clock_drift(rows, board, fw))
    findings.extend(_rule_bus_cap_load(rows, fw))

    # De-duplicate identical findings emitted by overlapping paths.
    sink = _Findings()
    for finding in findings:
        sink.add(finding)

    notes: List[str] = list(board.notes) + list(fw.notes)
    if silicon is not None:
        notes.append(f'user-selected silicon override: '
                     f'{getattr(silicon, "part_number", "unknown")}')
    matched_pin_count = sum(
        1 for row in rows
        if row.intent is not None and (
            row.intent.mode not in ('UNKNOWN', None, '')
            or row.intent.pull not in ('UNKNOWN', None, '')
            or row.intent.af_peripheral is not None
            or row.intent.bus_name is not None
        )
    )
    has_clock_check = bool(board.mcus) and (fw.clock.hse_enabled is True)
    inconclusive = (
        len(sink.items) == 0
        and matched_pin_count == 0
        and not has_clock_check
    )
    if inconclusive:
        notes.append(
            'INCONCLUSIVE: 0 cross-layer pin pairs matched between schematic and '
            'firmware (treat PASS with caution; use --strict to fail on inconclusive).'
        )

    return CoVerifyResult(
        findings=sink.items,
        incomplete=_incomplete(rows, board, fw),
        notes=notes,
        board_summary=_board_summary(board),
        firmware_summary=_firmware_summary(fw),
        smt_backend='none',
        strict=strict,
        matched_pin_count=matched_pin_count,
        inconclusive=inconclusive,
    )
