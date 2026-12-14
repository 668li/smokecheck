"""Optional 4-state (Reset/Boot/Active/Sleep) contract solver.

The solver models four discrete power states and looks for
back-powering, push-pull contention and boot-strap violations that only exist
in a particular state (typically ``Sleep`` or ``Reset``).

Two interchangeable backends are provided:

* ``builtin`` -- deterministic pure-Python evaluation of the same contract
  specification (always available, Python >= 3.10 stdlib only).
* ``z3`` -- a real ``z3.Solver`` model with ``z3.Real`` / ``z3.Bool``
  variables per ``(rail/pin, state)``.  ``z3`` is imported lazily *inside* a
  helper so importing :mod:`smokecheck` without ``z3-solver`` never fails.

The default ``backend='auto'`` uses z3 when it is installed and silently falls
back to ``builtin`` otherwise.  Asking explicitly for ``backend='z3'`` without
``z3`` raises :class:`~smokecheck.physics.InputError` with an install hint.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Sequence, Tuple

from ..ir.board_ir import BoardIR
from ..ir.firmware_ir import FirmwareIR
from ..ir.findings import CrossLayerFinding, ProofWitness
from ..physics import InputError
from .cross_rules import (
    STATES,
    _PinRow,
    _ESD_CLAMP_V,
    _CLAMP_LIMIT_MA,
    _MIN_SERIES_OHM,
    _fw_indicates_sleep,
    _fw_loc,
    _hw_loc,
    _iter_rows,
    _max_v,
    _net_has_jumper,
    _safe_sleep_transition,
    _sil_fact,
)

__all__ = ['STATES', 'solve_4state_contracts']


# ---------------------------------------------------------------- contracts

@dataclass
class _Contract:
    """One state-dependent hazard specification."""

    kind: str  # 'contention' | 'backpower' | 'bootstrap'
    rule: str
    severity: str
    component_id: str
    pin_name: str
    net_name: str
    hw_evidence: str
    fw_evidence: str
    silicon_evidence: str
    formula: str
    message: str
    fix: str
    states: Tuple[str, ...] = ('Active', 'Sleep')
    # Voltage model values (volts / ohms).
    v_domain: float = 0.0
    v_rail: float = 0.0
    v_pin: float = 0.0
    v_sub: float = 0.0
    r_lim: float = 100.0
    expected_level: str = 'HIGH'  # bootstrap only
    driven: bool = True
    rail_high: bool = False
    pin_over_limit: bool = False
    external_driver: bool = False
    en_off_in_sleep: bool = True
    always_on_pullup: bool = False
    sleep_safe_tristate: bool = False
    sleep_low: bool = False
    driven_pp: bool = True
    v_sub_on: float = 3.3
    detail: str = ''


def _trigger_contention(
        row: _PinRow) -> Optional[Tuple[str, float, float, str, bool, bool, bool]]:
    ctx = row.ctx
    intent = row.intent
    mode = intent.mode if intent is not None else 'UNKNOWN'
    rail = ctx.ext_pullup_rail_v
    eff_rail = float(ctx.divider_voltage_v) if ctx.divider_voltage_v is not None else rail
    vdd = ctx.vdd_domain_v
    reasons: List[str] = []
    rail_high = False
    pin_over_limit = False
    external = False
    if mode in ('OUTPUT_PP', 'AF_PP') and eff_rail is not None and vdd is not None \
            and eff_rail > vdd + _ESD_CLAMP_V:
        rail_high = True
        reasons.append(f'PP {mode} vs {eff_rail:.3g} V pull-up above VDD {vdd:.3g} V')
    if row.pin_spec is not None and getattr(row.pin_spec, 'five_v_tolerant', None) is False \
            and eff_rail is not None:
        limit = _max_v(ctx, row.pin_spec)
        if limit is not None and eff_rail > limit:
            pin_over_limit = True
            reasons.append(f'non-FT pin exposed to {eff_rail:.3g} V > {limit:.3g} V')
    if mode in ('OUTPUT_PP', 'AF_PP') and ctx.external_pp_driver:
        external = True
        reasons.append('external push-pull driver on the same net')
    if not reasons:
        return None
    chosen_rail = eff_rail if eff_rail is not None else rail
    return ('; '.join(reasons),
            float(chosen_rail) if chosen_rail is not None else float(vdd or 3.3),
            float(vdd) if vdd is not None else 3.3,
            mode, rail_high, pin_over_limit, external)


def _build_contracts(board: BoardIR, fw: FirmwareIR,
                     silicon: Any = None) -> List[_Contract]:
    rows = list(_iter_rows(board, fw, silicon))
    contracts: List[_Contract] = []

    # -- contention (Active / Sleep) --------------------------------------
    for row in rows:
        trigger = _trigger_contention(row)
        if trigger is None:
            continue
        reason, v_rail, v_dom, mode, rail_high, pin_over_limit, external = trigger
        contracts.append(_Contract(
            kind='contention',
            rule='FW_HW_PP_CONTENTION',
            severity='SMOKE',
            component_id=row.mcu.ref,
            pin_name=row.ctx.pin_name,
            net_name=row.ctx.net_name or '',
            hw_evidence=_hw_loc(row),
            fw_evidence=f'{_fw_loc(row.intent)} mode={mode}',
            silicon_evidence=_sil_fact(row),
            formula='V_rail > V_domain + 0.3 V while driving push-pull',
            message=f'Push-pull contention ({reason}).',
            fix='Use open-drain, match the pull-up rail to the IO domain, or add a '
                'series resistor / level shifter.',
            states=('Active', 'Sleep'),
            v_domain=v_dom,
            v_rail=v_rail,
            v_pin=v_dom,
            rail_high=rail_high,
            pin_over_limit=pin_over_limit,
            external_driver=external,
            detail=reason,
        ))

    # -- back-powering (Sleep) -------------------------------------------
    if board.power_switches and _fw_indicates_sleep(fw):
        rows_by_mcu: Dict[str, List[_PinRow]] = {}
        for row in rows:
            rows_by_mcu.setdefault(row.mcu.ref, []).append(row)
        for switch in board.power_switches:
            if not switch.en_net:
                continue
            load_set = {str(ref).upper() for ref in switch.load_ics}
            if not load_set:
                continue
            for mcu_rows in rows_by_mcu.values():
                if not any(row.ctx.net_name == switch.en_net for row in mcu_rows):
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
                    if not always_on and _safe_sleep_transition(intent):
                        continue
                    driven_pullup = sleep_mode in ('OUTPUT_PP', 'AF_PP') and (
                        intent is None or intent.sleep_level in (None, 'UNKNOWN', 'HIGH'))
                    if not (driven_pullup or (mode in ('OUTPUT_PP', 'AF_PP') and _fw_indicates_sleep(fw))
                            or always_on):
                        continue
                    if pulled_high:
                        v_pin = float(row.ctx.ext_pullup_rail_v)
                        source = f'ext pull-up {v_pin:.3g} V'
                    else:
                        v_pin = float(row.ctx.vdd_domain_v or 3.3)
                        source = f'PP drive from VDD {v_pin:.3g} V'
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
                    v_sub_on = float(switch.out_voltage_v
                                     or row.ctx.ext_pullup_rail_v
                                     or row.ctx.vdd_domain_v or 3.3)
                    contracts.append(_Contract(
                        kind='backpower',
                        rule='FW_HW_BACKPOWER_SLEEP',
                        severity='SMOKE',
                        component_id=row.mcu.ref,
                        pin_name=row.ctx.pin_name,
                        net_name=row.ctx.net_name or '',
                        hw_evidence=_hw_loc(row),
                        fw_evidence=f'{_fw_loc(intent)} sleep_mode={sleep_mode}',
                        silicon_evidence=_sil_fact(row),
                        formula='I_clamp_mA = (V_pin - 0.3 V) / max(R_series, 100 Ohm) * 1000',
                        message=(f'Back-powering: {row.ctx.pin_name} ({source}) feeds '
                                 f'{switch.out_rail or "the switched rail"} through the load '
                                 f'IC clamp while {switch.regulator_ref} is off '
                                 f'(I_clamp={i_clamp:.2f} mA).'),
                        fix='Tri-state the signal (ANALOG/INPUT/LOW) before sleep, move the '
                            'pull-up to the switched rail, or add R_series >= 1 kOhm.',
                        states=('Sleep',),
                        v_domain=float(row.ctx.vdd_domain_v or v_sub_on),
                        v_rail=v_sub_on,
                        v_pin=v_pin,
                        v_sub=0.0,
                        r_lim=r_lim,
                        en_off_in_sleep=True,
                        always_on_pullup=always_on,
                        sleep_safe_tristate=(sleep_mode in ('ANALOG', 'INPUT')),
                        sleep_low=(intent is not None and intent.sleep_level == 'LOW'
                                   and sleep_mode in ('OUTPUT_PP', 'OUTPUT_OD', 'AF_PP', 'AF_OD')),
                        driven_pp=(sleep_mode in ('OUTPUT_PP', 'AF_PP')
                                   or (mode in ('OUTPUT_PP', 'AF_PP') and _fw_indicates_sleep(fw))),
                        v_sub_on=v_sub_on,
                        detail=f'{source}, R_lim={r_lim:.4g} Ohm, I_clamp={i_clamp:.2f} mA',
                    ))

    # -- boot-strap (Reset / Boot) ---------------------------------------
    for row in rows:
        spec = row.pin_spec
        ctx = row.ctx
        name = str((getattr(spec, 'name', ctx.pin_name) if spec is not None else ctx.pin_name) or '').upper()
        is_boot0 = name == 'BOOT0' or 'BOOT0' in str(ctx.pin_name or '').upper()
        is_stm32 = (
            'STM32' in str(row.mcu.value or '').upper()
            or 'STM32' in str(getattr(row.chip, 'family', '') or '').upper()
            or 'STM32' in str(getattr(row.chip, 'part_number', '') or '').upper()
        )
        if spec is None and not (is_boot0 and is_stm32):
            continue
        bc = str(getattr(spec, 'boot_constraint', '') or '').upper() if spec is not None else ''
        strapping = str(getattr(spec, 'strapping', '') or '').strip() if spec is not None else ''
        has_strap = bool(strapping)
        pullup = ctx.ext_pullup_ohm is not None
        pulldown = (
            ctx.ext_pulldown_ohm is not None
            and float(ctx.ext_pulldown_ohm) < 200_000.0
        )
        intent = row.intent
        mode = intent.mode if intent is not None else 'UNKNOWN'
        expected: Optional[str] = None
        severity = 'SMOKE'
        v_pin = 0.0
        detail = ''
        if is_boot0 and pullup:
            if _net_has_jumper(board, ctx.net_name):
                continue
            expected, v_pin = 'LOW', float(ctx.ext_pullup_rail_v or 3.3)
            detail = f'BOOT0 ext pull-up {ctx.ext_pullup_ohm} Ohm at reset'
        elif has_strap and bc == 'PUP' and 'DOWNLOAD' in strapping.upper():
            if pulldown:
                expected, v_pin = 'HIGH', 0.0
                detail = f'{name} ext pulldown {ctx.ext_pulldown_ohm} Ohm at reset'
            elif mode == 'OUTPUT_PP' and intent is not None and intent.active_polarity == 'LOW':
                expected, v_pin = 'HIGH', 0.0
                detail = f'{name} firmware drives OUTPUT_PP LOW during reset strap'
        elif has_strap and (name in ('GPIO12', 'MTDI') or 'INTERNAL LDO' in strapping.upper()) and pullup:
            expected, v_pin = 'LOW', float(ctx.ext_pullup_rail_v or 3.3)
            detail = f'{name} ext pull-up {ctx.ext_pullup_ohm} Ohm at reset'
        elif has_strap and bc == 'PUP' and pulldown:
            severity = 'WARN'
            expected, v_pin = 'HIGH', 0.0
            detail = f'{name} expects HIGH (PUP) but ext pulldown present'
        elif has_strap and bc == 'PDOWN' and pullup and name in ('GPIO15', 'GPIO45', 'GPIO46', 'GPIO8', 'GPIO9'):
            severity = 'WARN'
            expected, v_pin = 'LOW', float(ctx.ext_pullup_rail_v or 3.3)
            detail = f'{name} expects LOW (PDOWN) but ext pull-up present'
        if expected is None:
            continue
        contracts.append(_Contract(
            kind='bootstrap',
            rule='FW_HW_BOOTSTRAP_BRICK',
            severity=severity,
            component_id=row.mcu.ref,
            pin_name=ctx.pin_name,
            net_name=ctx.net_name or '',
            hw_evidence=_hw_loc(row),
            fw_evidence=_fw_loc(row.intent),
            silicon_evidence=_sil_fact(row),
            formula=f'strap level at Reset/Boot must be {expected}',
            message=f'Boot-strap brick risk: {detail}.',
            fix='Make the reset-time level match the silicon boot constraint; remove the '
                'opposing resistor or add a jumper.',
            states=('Reset', 'Boot'),
            v_domain=float(ctx.vdd_domain_v or 3.3),
            v_rail=v_pin,
            v_pin=v_pin,
            expected_level=expected,
            driven=False,
            detail=detail,
        ))
    return contracts


# ---------------------------------------------------------------- builtin

def _builtin_findings(contracts: Sequence[_Contract]) -> List[CrossLayerFinding]:
    out: List[CrossLayerFinding] = []
    for contract in contracts:
        if contract.kind == 'contention':
            assignment = {
                'Reset': 'input / not yet driven',
                'Boot': 'input / not yet driven',
                'Active': f'V_rail={contract.v_rail:.3g} V > V_domain={contract.v_domain:.3g} V + 0.3 V',
                'Sleep': f'PP drive / pull-up ({contract.v_rail:.3g} V) still active',
            }
            calc = (f'max(V_pin) = {contract.v_rail:.3g} V > V_domain + 0.3 = '
                    f'{contract.v_domain + _ESD_CLAMP_V:.3g} V (Active/Sleep)')
        elif contract.kind == 'backpower':
            i_clamp = (contract.v_pin - contract.v_sub - _ESD_CLAMP_V) / contract.r_lim * 1000.0
            assignment = {
                'Reset': 'switched rail off, pin not driven',
                'Boot': 'switched rail off, pin not driven',
                'Active': f'V_sub={contract.v_rail:.3g} V, switch ON',
                'Sleep': (f'V_sub=0 V, V_pin={contract.v_pin:.3g} V, '
                          f'I_clamp={i_clamp:.2f} mA'),
            }
            calc = (f'I_clamp=({contract.v_pin:.3g}-0.3)/{contract.r_lim:.4g}*1000='
                    f'{i_clamp:.2f} mA > 5 mA (Sleep)')
        else:
            ok = (contract.v_pin >= 0.7 * contract.v_domain
                  if contract.expected_level == 'HIGH'
                  else contract.v_pin <= 0.3 * contract.v_domain)
            assignment = {
                'Reset': (f'V_pin={contract.v_pin:.3g} V, expected {contract.expected_level}'
                          f' -> {"ok" if ok else "violated"}'),
                'Boot': f'boot strap sampled ({contract.detail})',
                'Active': 'application running',
                'Sleep': 'not relevant to strap',
            }
            calc = (f'V_pin={contract.v_pin:.3g} V vs expected {contract.expected_level} '
                    f'(V_domain={contract.v_domain:.3g} V)')
        out.append(CrossLayerFinding(
            component_id=contract.component_id,
            pin_name=contract.pin_name,
            net_name=contract.net_name,
            rule=contract.rule,
            severity=contract.severity,
            hw_loc=contract.hw_evidence,
            fw_loc=contract.fw_evidence,
            silicon_fact=contract.silicon_evidence,
            formula=contract.formula,
            message=contract.message,
            fix=contract.fix,
            witness=ProofWitness(
                hw_evidence=contract.hw_evidence,
                fw_evidence=contract.fw_evidence,
                silicon_evidence=contract.silicon_evidence,
                state_assignment=assignment,
                calculation=calc,
            ),
        ))
    return out


# ---------------------------------------------------------------- z3 backend

def _import_z3() -> Any:
    """Lazily import z3.  Importing smokecheck must never require it."""
    try:
        import z3  # type: ignore[import-not-found]
    except ImportError:
        return None
    return z3


def _z3_check(z3: Any, contract: _Contract) -> Optional[Tuple[bool, Dict[str, Any], str]]:
    """Build a real z3 model for one contract; return (sat, model, calc)."""
    solver = z3.Solver()
    state_vars: Dict[str, Dict[str, Any]] = {}
    for state in STATES:
        state_vars[state] = {
            'v_domain': z3.Real(f'v_domain_{state}'),
            'v_rail': z3.Real(f'v_rail_{state}'),
            'v_pin': z3.Real(f'v_pin_{state}'),
            'v_sub': z3.Real(f'v_sub_{state}'),
            'driven': z3.Bool(f'driven_{state}'),
            'en_high': z3.Bool(f'en_high_{state}'),
            'pin_high': z3.Bool(f'pin_high_{state}'),
        }

    def var(state: str, name: str) -> Any:
        return state_vars[state][name]

    for state in STATES:
        solver.add(var(state, 'v_domain') >= 0)
        solver.add(var(state, 'v_rail') >= 0)
        solver.add(var(state, 'v_pin') >= 0)
        solver.add(var(state, 'v_sub') >= 0)
        if contract.kind == 'backpower':
            solver.add(var(state, 'v_domain') == contract.v_domain)
            solver.add(var(state, 'v_rail') == contract.v_rail)
            solver.add(var(state, 'v_sub') == z3.If(var(state, 'en_high'), contract.v_sub_on, 0.0))
            if state == 'Active':
                solver.add(var(state, 'en_high') == True)  # noqa: E712
            elif state == 'Sleep':
                solver.add(var(state, 'en_high') == (not contract.en_off_in_sleep))
                if contract.sleep_safe_tristate:
                    solver.add(var(state, 'driven') == False)  # noqa: E712
                elif contract.driven_pp:
                    solver.add(var(state, 'driven') == True)  # noqa: E712
                if contract.sleep_low:
                    solver.add(var(state, 'pin_high') == False)  # noqa: E712
            else:
                solver.add(var(state, 'en_high') == False)  # noqa: E712
                solver.add(var(state, 'driven') == False)  # noqa: E712
            solver.add(var(state, 'v_pin') == z3.If(
                z3.And(var(state, 'driven'), var(state, 'pin_high')),
                contract.v_pin,
                z3.If(
                    contract.always_on_pullup,
                    contract.v_pin,
                    0.0,
                ),
            ))
        elif state in contract.states:
            solver.add(var(state, 'v_domain') == contract.v_domain)
            solver.add(var(state, 'v_rail') == contract.v_rail)
            solver.add(var(state, 'v_pin') == contract.v_pin)
            solver.add(var(state, 'v_sub') == contract.v_sub)
            solver.add(var(state, 'driven') == (contract.driven is True))
        else:
            solver.add(var(state, 'v_domain') == contract.v_domain)
            solver.add(var(state, 'v_rail') == contract.v_rail)
            solver.add(var(state, 'v_pin') <= contract.v_rail + 0.001)
            solver.add(var(state, 'driven') == False)  # noqa: E712 - z3 Bool

    if contract.kind == 'contention':
        for state in contract.states:
            rail_high = z3.Bool(f'rail_high_{state}')
            over_limit = z3.Bool(f'pin_over_limit_{state}')
            ext_driver = z3.Bool(f'external_driver_{state}')
            solver.add(rail_high == contract.rail_high)
            solver.add(over_limit == contract.pin_over_limit)
            solver.add(ext_driver == contract.external_driver)
            solver.add(var(state, 'v_pin') >= var(state, 'v_domain'))
            solver.add(var(state, 'v_pin') <= z3.If(
                var(state, 'v_rail') >= var(state, 'v_domain'),
                var(state, 'v_rail'),
                var(state, 'v_domain'),
            ))
            solver.add(var(state, 'driven') == True)  # noqa: E712
            solver.add(z3.Or(
                z3.And(var(state, 'driven'), rail_high),
                over_limit,
                z3.And(var(state, 'driven'), ext_driver),
            ))
    elif contract.kind == 'backpower':
        state = contract.states[0]
        i_clamp = z3.Real('i_clamp')
        solver.add(i_clamp == (var(state, 'v_pin') - var(state, 'v_sub')
                               - _ESD_CLAMP_V) / contract.r_lim * 1000.0)
        solver.add(var(state, 'v_sub') == 0)
        solver.add(i_clamp > _CLAMP_LIMIT_MA)
    else:  # bootstrap
        for state in contract.states:
            strap_ok = z3.Bool(f'strap_ok_{state}')
            if contract.expected_level == 'HIGH':
                solver.add(strap_ok == (var(state, 'v_pin') >= 0.7 * var(state, 'v_domain')))
            else:
                solver.add(strap_ok == (var(state, 'v_pin') <= 0.3 * var(state, 'v_domain')))
            solver.add(z3.Not(strap_ok))

    if solver.check() != z3.sat:
        return None
    model = solver.model()

    def value(state: str, name: str) -> float:
        expr = model.eval(var(state, name), model_completion=True)
        try:
            return float(expr.as_decimal(4).rstrip('?'))
        except Exception:  # pragma: no cover - defensive for exotic z3 builds
            try:
                return float(expr.numerator_as_long()) / float(expr.denominator_as_long())
            except Exception:
                return contract.v_pin

    def bval(state: str, name: str) -> bool:
        expr = model.eval(var(state, name), model_completion=True)
        return z3.is_true(expr)

    assignment: Dict[str, Any] = {}
    for state in STATES:
        v_pin = value(state, 'v_pin')
        v_rail = value(state, 'v_rail')
        v_dom = value(state, 'v_domain')
        v_sub = value(state, 'v_sub')
        if contract.kind == 'backpower':
            en = bval(state, 'en_high')
            drv = bval(state, 'driven')
            hi = bval(state, 'pin_high')
            assignment[state] = (
                f'en={int(en)} drv={int(drv)} hi={int(hi)} -> '
                f'V_pin={v_pin:.3g} V, V_sub={v_sub:.3g} V'
            )
        else:
            assignment[state] = (
                f'V_pin={v_pin:.3g} V, V_rail={v_rail:.3g} V, V_domain={v_dom:.3g} V, '
                f'V_sub={v_sub:.3g} V'
            )
    calc = (f'z3={z3.get_version_string()}: model sat; ' +
            ', '.join(f'{state}:{assignment[state]}' for state in contract.states))
    return True, assignment, calc


def _z3_findings(z3: Any, contracts: Sequence[_Contract]
                 ) -> Tuple[List[CrossLayerFinding], List[str]]:
    out: List[CrossLayerFinding] = []
    notes: List[str] = []
    for contract in contracts:
        result = _z3_check(z3, contract)
        if result is None:
            notes.append(f'z3 proved {contract.rule} on {contract.pin_name} UNSAT; skipped')
            continue
        _sat, assignment, calc = result
        out.append(CrossLayerFinding(
            component_id=contract.component_id,
            pin_name=contract.pin_name,
            net_name=contract.net_name,
            rule=contract.rule,
            severity=contract.severity,
            hw_loc=contract.hw_evidence,
            fw_loc=contract.fw_evidence,
            silicon_fact=contract.silicon_evidence,
            formula=contract.formula,
            message=contract.message,
            fix=contract.fix,
            witness=ProofWitness(
                hw_evidence=contract.hw_evidence,
                fw_evidence=contract.fw_evidence,
                silicon_evidence=contract.silicon_evidence,
                state_assignment=assignment,
                calculation=calc,
            ),
        ))
    return out, notes


# ---------------------------------------------------------------- entry point

def solve_4state_contracts(board: BoardIR, fw: FirmwareIR, silicon: Any = None, *,
                           backend: str = 'auto'
                           ) -> Tuple[List[CrossLayerFinding], str]:
    """Solve state-dependent cross-layer contracts.

    Returns ``(findings, backend_used)`` where ``backend_used`` is ``'z3'`` or
    ``'builtin'``.
    """
    if backend not in ('auto', 'builtin', 'z3'):
        raise InputError(f"unknown SMT backend {backend!r}; use 'auto', 'builtin' or 'z3'")

    contracts = _build_contracts(board, fw, silicon)

    if backend in ('auto', 'z3'):
        z3 = _import_z3()
        if z3 is not None:
            findings, _notes = _z3_findings(z3, contracts)
            return findings, 'z3'
        if backend == 'z3':
            raise InputError(
                "z3 backend requested but 'z3-solver' is not installed; "
                "install it with: pip install smokecheck[smt]")
    return _builtin_findings(contracts), 'builtin'
