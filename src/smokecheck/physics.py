'''Deterministic anti-smoke physics engine for SmokeCheck.

Standard library only. Malformed input raises InputError (exit code 2 in the
CLI) instead of crashing with a raw traceback.
'''
from __future__ import annotations

import json
import math
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional

DEG = chr(176)
BOM = chr(0xFEFF)

DEFAULT_AMBIENT_C = 25.0
DEFAULT_TJ_MAX_C = 125.0
THERMAL_WARN_FRACTION = 0.85
DERATING_FACTOR = 1.5
OVERVOLTAGE_MARGIN_V = 0.3
TOLERANT_5V_LIMIT_V = 5.5
CLAMP_CURRENT_LIMIT_A = 0.005
I2C_RISE_CONST = 0.8473
I2C_TR_MAX_NS = {'standard': 1000.0, 'fast': 300.0}
I2C_SINK_WARN_MA = 3.0
CC_MIN_OHM = 4590.0
CC_MAX_OHM = 5610.0


class InputError(ValueError):
    '''Invalid or malformed input (usage error, exit code 2).'''


# ---------------------------------------------------------------- results

@dataclass(frozen=True)
class Finding:
    component_id: str
    rule: str
    severity: str  # 'SMOKE' or 'WARN'
    formula: str
    message: str
    fix: str

    @property
    def calculation(self) -> str:
        return self.formula

    def to_dict(self) -> Dict[str, str]:
        return {
            'component_id': self.component_id,
            'rule': self.rule,
            'severity': self.severity,
            'formula': self.formula,
            'calculation': self.formula,
            'message': self.message,
            'fix': self.fix,
        }


@dataclass
class AuditResult:
    findings: List[Finding] = field(default_factory=list)
    strict: bool = False
    strict_derating: bool = False
    notes: List[str] = field(default_factory=list)

    @property
    def smoke_count(self) -> int:
        return sum(1 for f in self.findings if f.severity == 'SMOKE')

    @property
    def warn_count(self) -> int:
        return sum(1 for f in self.findings if f.severity == 'WARN')

    @property
    def exit_code(self) -> int:
        if self.smoke_count:
            return 1
        if self.strict and self.warn_count:
            return 1
        return 0

    @property
    def passed(self) -> bool:
        return self.exit_code == 0

    @property
    def status(self) -> str:
        return 'PASS' if self.passed else 'FAIL'

    def to_dict(self) -> Dict[str, Any]:
        return {
            'status': self.status,
            'exit_code': self.exit_code,
            'strict': self.strict,
            'strict_derating': self.strict_derating,
            'summary': {
                'smoke': self.smoke_count,
                'warn': self.warn_count,
                'total': len(self.findings),
            },
            'notes': list(self.notes),
            'findings': [f.to_dict() for f in self.findings],
        }


# ---------------------------------------------------------------- validation helpers

def _reject_constant(name: str) -> Any:
    raise InputError(f'non-finite JSON literal {name} is not allowed')


def read_json_file(path: Any) -> Any:
    '''Read a UTF-8 JSON file; raise InputError on malformed content.'''
    try:
        with open(Path(path), 'r', encoding='utf-8') as fh:
            text = fh.read()
    except UnicodeDecodeError as exc:
        raise InputError(f'{path}: file is not valid UTF-8 ({exc.reason})') from exc
    if text.startswith(BOM):
        text = text[1:]
    try:
        return json.loads(text, parse_constant=_reject_constant)
    except json.JSONDecodeError as exc:
        raise InputError(
            f'{path}: malformed JSON ({exc.msg} at line {exc.lineno} column {exc.colno})'
        ) from exc
    except ValueError as exc:
        raise InputError(f'{path}: malformed JSON ({exc})') from exc
    except RecursionError as exc:
        raise InputError(f'{path}: JSON is nested too deeply') from exc


def _num(value: Any, where: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise InputError(f'{where}: expected a number, got {value!r}')
    try:
        out = float(value)
    except OverflowError as exc:
        raise InputError(f'{where}: number out of range') from exc
    if not math.isfinite(out):
        raise InputError(f'{where}: must be a finite number')
    return out


def _range(out: float, where: str, ge: Optional[float], gt: Optional[float]) -> float:
    if ge is not None and out < ge:
        raise InputError(f'{where}: must be >= {ge:g} (got {out:g})')
    if gt is not None and out <= gt:
        raise InputError(f'{where}: must be > {gt:g} (got {out:g})')
    return out


def _req(obj: Dict[str, Any], key: str, ctx: str, ge: Optional[float] = None,
         gt: Optional[float] = None) -> float:
    if obj.get(key) is None:
        raise InputError(f'{ctx}: missing required field {key!r}')
    where = f'{ctx}.{key}'
    return _range(_num(obj[key], where), where, ge, gt)


def _opt(obj: Dict[str, Any], key: str, ctx: str, default: Optional[float] = None,
         ge: Optional[float] = None, gt: Optional[float] = None) -> Optional[float]:
    if obj.get(key) is None:
        return default
    where = f'{ctx}.{key}'
    return _range(_num(obj[key], where), where, ge, gt)


def _flag(obj: Dict[str, Any], key: str, ctx: str, default: bool = False) -> bool:
    value = obj.get(key)
    if value is None:
        return default
    if not isinstance(value, bool):
        raise InputError(f'{ctx}.{key}: expected true/false, got {value!r}')
    return value


def _items(data: Dict[str, Any], key: str) -> List[Dict[str, Any]]:
    value = data.get(key)
    if value is None:
        return []
    if not isinstance(value, list):
        raise InputError(f'{key}: must be a list, got {type(value).__name__}')
    for idx, item in enumerate(value):
        if not isinstance(item, dict):
            raise InputError(f'{key}[{idx}]: must be an object')
    return value


def _ident(obj: Dict[str, Any], kind: str, idx: int) -> str:
    raw = obj.get('id')
    if raw is None:
        return f'{kind}[{idx}]'
    if not isinstance(raw, str) or not raw.strip():
        raise InputError(f'{kind}[{idx}].id: must be a non-empty string')
    return raw


def _opt_text(obj: Dict[str, Any], key: str, ctx: str) -> Optional[str]:
    value = obj.get(key)
    if value is None:
        return None
    if not isinstance(value, str):
        raise InputError(f'{ctx}.{key}: must be a string')
    return value.strip() or None


@dataclass(frozen=True)
class _Cap:
    cid: str
    rail: Optional[str]
    v_op: float
    v_rated: float
    esr: Optional[float]


def _parse_rails(data: Dict[str, Any]) -> Dict[str, float]:
    raw = data.get('rails')
    if raw is None:
        return {}
    if not isinstance(raw, dict):
        raise InputError('rails: must be an object mapping rail name to volts')
    rails: Dict[str, float] = {}
    for name, value in raw.items():
        if isinstance(value, dict):
            value = value.get('v_v', value.get('voltage_v'))
        rails[str(name)] = _num(value, f'rails.{name}')
    return rails


def _parse_caps(items: List[Dict[str, Any]], rails: Dict[str, float]) -> List[_Cap]:
    caps: List[_Cap] = []
    for idx, cap in enumerate(items):
        cid = _ident(cap, 'capacitor', idx)
        ctx = f'capacitors[{cid}]'
        v_rated = _req(cap, 'v_rated_v', ctx, gt=0)
        rail = _opt_text(cap, 'rail', ctx)
        v_op = _opt(cap, 'v_op_v', ctx)
        if v_op is None:
            if rail is None:
                raise InputError(f'{ctx}: needs v_op_v or a rail name')
            if rail not in rails:
                raise InputError(f'{ctx}: unknown rail {rail!r}')
            v_op = rails[rail]
        esr = _opt(cap, 'esr_ohm', ctx, ge=0)
        _opt(cap, 'capacitance_uf', ctx, ge=0)
        _opt(cap, 'cap_uf', ctx, ge=0)
        caps.append(_Cap(cid, rail, abs(v_op), v_rated, esr))
    return caps


# ---------------------------------------------------------------- rule 1 + 2: LDOs

def _thermal_fix(vin: float, vout: float, iout: float, ta: float, theta: float,
                 limit: float) -> str:
    p_max = (limit - ta) / theta
    if p_max <= 0:
        return ('Ambient temperature alone reaches the limit; cool the enclosure '
                'or pick a part with a higher Tj,max.')
    parts = [f'Keep P_D <= {p_max:.2f}W for Tj <= {limit:.1f}{DEG}C']
    if iout > 0 and vin > vout:
        parts.append(
            f'(max Iout {p_max / (vin - vout):.3f}A at this Vin, '
            f'or max Vin {vout + p_max / iout:.2f}V at this Iout).')
    parts.append('Use a buck pre-regulator, a lower theta_JA package with more copper, or a heatsink.')
    return ' '.join(parts)


def _check_ldos(data: Dict[str, Any], ambient: float, cap_by_id: Dict[str, _Cap]) -> List[Finding]:
    out: List[Finding] = []
    for idx, ldo in enumerate(_items(data, 'ldos')):
        lid = _ident(ldo, 'ldo', idx)
        ctx = f'ldos[{lid}]'
        label = _opt_text(ldo, 'part', ctx) or lid
        vin = _req(ldo, 'vin_v', ctx, ge=0)
        vout = _req(ldo, 'vout_v', ctx, ge=0)
        iout = _req(ldo, 'iout_a', ctx, ge=0)
        vdo = _req(ldo, 'v_do_v', ctx, ge=0)
        theta = _req(ldo, 'theta_ja_c_per_w', ctx, gt=0)
        ta = _opt(ldo, 'ta_c', ctx, default=ambient)
        tjmax = _opt(ldo, 'tj_max_c', ctx, default=DEFAULT_TJ_MAX_C, gt=0)
        esr_min = _opt(ldo, 'esr_min_ohm', ctx, ge=0)
        esr_max = _opt(ldo, 'esr_max_ohm', ctx, ge=0)
        cout_esr = _opt(ldo, 'cout_esr_ohm', ctx, ge=0)
        if esr_min is not None and esr_max is not None and esr_min > esr_max:
            raise InputError(f'{ctx}: esr_min_ohm ({esr_min:g}) must be <= esr_max_ohm ({esr_max:g})')

        # Rule 1a: dropout
        drop = vin - vout
        if round(drop, 9) < round(vdo, 9):
            out.append(Finding(
                component_id=lid,
                rule='DROPOUT_VIOLATION',
                severity='SMOKE',
                formula=f'Vin-Vout={vin:g}-{vout:g}={drop:.3f}V < Vdo={vdo:g}V',
                message=(f'{label} @ {vin:.1f}V->{vout:.1f}V, {iout:.2f}A: '
                         f'Vin-Vout={drop:.3f}V < Vdo={vdo:.3f}V, regulator drops out '
                         f'[DROPOUT_VIOLATION]'),
                fix=(f'Raise Vin to at least {vout + vdo:.2f}V (Vout+Vdo), lower Vout, '
                     f'or choose a lower-dropout LDO (Vdo < {max(drop, 0.0):.3f}V).'),
            ))

        # Rule 1b: thermal (only when Vin >= Vout; no bogus negative dissipation)
        if vin >= vout:
            pd = round((vin - vout) * iout, 12)
            tj = ta + pd * theta
            warn_at = THERMAL_WARN_FRACTION * tjmax
            formula = (f'P_D=({vin:g}-{vout:g})x{iout:g}={pd:.4g}W; '
                       f'Tj={ta:g}+{pd:.4g}x{theta:g}={tj:.1f}{DEG}C')
            if round(tj, 9) > round(tjmax, 9):
                out.append(Finding(
                    component_id=lid, rule='MAGIC_SMOKE_THERMAL', severity='SMOKE',
                    formula=formula + f' > Tj_max={tjmax:g}{DEG}C',
                    message=(f'{label} @ {vin:.1f}V->{vout:.1f}V, {iout:.2f}A: '
                             f'P_D={pd:.2f}W, Tj={tj:.1f}{DEG}C >> {tjmax:.1f}{DEG}C '
                             f'[MAGIC_SMOKE_THERMAL]'),
                    fix=_thermal_fix(vin, vout, iout, ta, theta, tjmax),
                ))
            elif round(tj, 9) > round(warn_at, 9):
                out.append(Finding(
                    component_id=lid, rule='MAGIC_SMOKE_THERMAL', severity='WARN',
                    formula=formula + f' > 0.85xTj_max={warn_at:.2f}{DEG}C',
                    message=(f'{label} @ {vin:.1f}V->{vout:.1f}V, {iout:.2f}A: '
                             f'P_D={pd:.2f}W, Tj={tj:.1f}{DEG}C > {warn_at:.1f}{DEG}C '
                             f'(85% of {tjmax:.1f}{DEG}C) [MAGIC_SMOKE_THERMAL]'),
                    fix=_thermal_fix(vin, vout, iout, ta, theta, warn_at),
                ))

        # Rule 2: output-capacitor ESR stability window
        if esr_min is not None or esr_max is not None:
            esr = cout_esr
            src = 'cout_esr_ohm'
            if esr is None:
                ref = ldo.get('cout_cap_id')
                if ref is None:
                    raise InputError(
                        f'{ctx}: declares ESR bounds but neither cout_esr_ohm nor cout_cap_id is given')
                if not isinstance(ref, str) or ref not in cap_by_id:
                    raise InputError(f'{ctx}: cout_cap_id {ref!r} does not match any capacitor id')
                cap = cap_by_id[ref]
                if cap.esr is None:
                    raise InputError(f'{ctx}: capacitor {ref} has no esr_ohm')
                esr = cap.esr
                src = f'capacitor {ref}'
            lo_txt = f'{esr_min:g}' if esr_min is not None else '0'
            hi_txt = f'{esr_max:g}' if esr_max is not None else 'inf'
            below = esr_min is not None and round(esr, 9) < round(esr_min, 9)
            above = esr_max is not None and round(esr, 9) > round(esr_max, 9)
            if below or above:
                if below:
                    formula = f'ESR={esr:g}ohm < ESR_min={esr_min:g}ohm'
                    fix = (f'Add about {esr_min - esr:.3g}ohm in series with Cout, use a tantalum/polymer '
                           f'cap with ESR in [{lo_txt}, {hi_txt}]ohm, or switch to a ceramic-stable LDO.')
                else:
                    formula = f'ESR={esr:g}ohm > ESR_max={esr_max:g}ohm'
                    fix = f'Use a lower-ESR output capacitor (ESR <= {hi_txt}ohm).'
                out.append(Finding(
                    component_id=lid, rule='LDO_ESR_UNSTABLE', severity='SMOKE',
                    formula=formula,
                    message=(f'{label}: output-cap ESR {esr:g}ohm ({src}) outside stable window '
                             f'[{lo_txt}, {hi_txt}]ohm [LDO_ESR_UNSTABLE]'),
                    fix=fix,
                ))
    return out


# ---------------------------------------------------------------- rule 3: IO links

def _check_io_links(data: Dict[str, Any]) -> List[Finding]:
    out: List[Finding] = []
    for idx, link in enumerate(_items(data, 'io_links')):
        lid = _ident(link, 'link', idx)
        ctx = f'io_links[{lid}]'
        vdrv = _req(link, 'v_drv_v', ctx, ge=0)
        vmax = _req(link, 'v_io_max_v', ctx, gt=0)
        tolerant = _flag(link, 'tolerant_5v', ctx)
        shifter = _flag(link, 'has_level_shifter', ctx)
        rser = _opt(link, 'series_resistor_ohm', ctx, ge=0)
        driver = _opt_text(link, 'driver', ctx)
        receiver = _opt_text(link, 'receiver', ctx)
        desc = f'{driver} -> {receiver}' if driver and receiver else lid
        eff = max(vmax, TOLERANT_5V_LIMIT_V) if tolerant else vmax
        if round(vdrv, 9) <= round(eff + OVERVOLTAGE_MARGIN_V, 9):
            continue
        if shifter:
            continue
        iclamp = None
        if rser is not None and rser > 0:
            iclamp = (vdrv - eff) / rser
            if round(iclamp, 12) <= CLAMP_CURRENT_LIMIT_A:
                continue
        if iclamp is None:
            prot = 'no level shifter and no series resistor' if rser is None else 'no level shifter and 0ohm series resistor'
        else:
            prot = (f'R_series={rser:g}ohm -> I_clamp=({vdrv:g}-{eff:g})/{rser:g}='
                    f'{iclamp * 1000:.2f}mA > {CLAMP_CURRENT_LIMIT_A * 1000:.2f}mA')
        r_need = (vdrv - eff) / CLAMP_CURRENT_LIMIT_A
        out.append(Finding(
            component_id=lid, rule='VOLTAGE_DOMAIN_CLASH', severity='SMOKE',
            formula=f'V_drv={vdrv:g}V > V_io_max_eff={eff:g}V + {OVERVOLTAGE_MARGIN_V:g}V; {prot}',
            message=(f'{desc}: {vdrv:.1f}V driver into input limited to {eff:.1f}V '
                     f'(+0.3V margin) without level shifter or adequate series resistor '
                     f'[VOLTAGE_DOMAIN_CLASH]'),
            fix=(f'Add a level shifter or divider, or a series resistor >= {math.ceil(r_need)}ohm '
                 f'so clamp current <= 5mA, or use a 5V-tolerant input pin.'),
        ))
    return out


# ---------------------------------------------------------------- rule 4: I2C

def _check_i2c(data: Dict[str, Any]) -> List[Finding]:
    out: List[Finding] = []
    for idx, bus in enumerate(_items(data, 'i2c_buses')):
        bid = _ident(bus, 'i2c', idx)
        ctx = f'i2c_buses[{bid}]'
        proto = bus.get('protocol')
        if proto is None:
            proto = 'i2c'
        if not isinstance(proto, str):
            raise InputError(f'{ctx}.protocol: must be a string')
        if proto.strip().lower() != 'i2c':
            continue
        mode_raw = bus.get('mode')
        if mode_raw is None:
            mode_raw = 'standard'
        if not isinstance(mode_raw, str) or mode_raw.strip().lower() not in I2C_TR_MAX_NS:
            raise InputError(f'{ctx}.mode: must be one of standard, fast (got {mode_raw!r})')
        mode = mode_raw.strip().lower()
        trmax = I2C_TR_MAX_NS[mode]
        vdd = _req(bus, 'vdd_v', ctx, gt=0)
        cbus = _opt(bus, 'bus_cap_pf', ctx, default=100.0, gt=0)
        for line, key in (('SDA', 'sda_pullup_ohm'), ('SCL', 'scl_pullup_ohm')):
            rp = _opt(bus, key, ctx, ge=0)
            cid = f'{bid}.{line}'
            if rp is None or rp <= 0:
                out.append(Finding(
                    component_id=cid, rule='I2C_PULLUP_ERROR', severity='SMOKE',
                    formula=f'{key} missing or <= 0 (got {rp!r})',
                    message=f'{cid}: no usable pull-up resistor on {line}, bus cannot idle high [I2C_PULLUP_ERROR]',
                    fix=(f'Add a pull-up from {line} to Vdd ({vdd:g}V), typically 2.2k-4.7k for fast mode '
                         f'and 4.7k-10k for standard mode.'),
                ))
                continue
            tr = I2C_RISE_CONST * rp * cbus * 1e-3
            rp_max = trmax / (I2C_RISE_CONST * cbus * 1e-3)
            rp_min = vdd / (I2C_SINK_WARN_MA * 1e-3)
            if round(tr, 9) > round(trmax, 9):
                out.append(Finding(
                    component_id=cid, rule='I2C_PULLUP_ERROR', severity='SMOKE',
                    formula=(f't_r=0.8473x{rp:g}ohmx{cbus:g}pF={tr:.1f}ns > t_r,max={trmax:g}ns ({mode} mode)'),
                    message=(f'{cid}: rise time {tr:.1f}ns > {trmax:g}ns limit with Rp={rp:g}ohm, '
                             f'C_bus={cbus:g}pF ({mode} mode) [I2C_PULLUP_ERROR]'),
                    fix=(f'Lower the {line} pull-up to <= {rp_max:.0f}ohm (keep >= {rp_min:.0f}ohm for '
                         f'3mA sink) or reduce bus capacitance.'),
                ))
            isink = vdd / rp * 1000.0
            if round(isink, 9) > I2C_SINK_WARN_MA:
                out.append(Finding(
                    component_id=cid, rule='I2C_PULLUP_ERROR', severity='WARN',
                    formula=f'I_sink=Vdd/Rp={vdd:g}V/{rp:g}ohm={isink:.2f}mA > {I2C_SINK_WARN_MA:g}mA',
                    message=(f'{cid}: sink current {isink:.2f}mA > {I2C_SINK_WARN_MA:g}mA '
                             f'(Rp={rp:g}ohm at {vdd:g}V) [I2C_PULLUP_ERROR]'),
                    fix=f'Raise the {line} pull-up to >= {rp_min:.0f}ohm to keep sink current <= 3mA.',
                ))
    return out


# ---------------------------------------------------------------- rule 5: USB-C

def _check_usbc(data: Dict[str, Any]) -> List[Finding]:
    out: List[Finding] = []
    for idx, port in enumerate(_items(data, 'usb_c_ports')):
        pid = _ident(port, 'usbc', idx)
        ctx = f'usb_c_ports[{pid}]'
        role = port.get('role')
        if not isinstance(role, str) or not role.strip():
            raise InputError(f'{ctx}: missing required field \'role\'')
        if role.strip().lower() != 'sink':
            continue
        shared = _flag(port, 'shared_cc_resistor', ctx)
        cc = {'CC1': _opt(port, 'cc1_pulldown_ohm', ctx, ge=0),
              'CC2': _opt(port, 'cc2_pulldown_ohm', ctx, ge=0)}
        if shared:
            out.append(Finding(
                component_id=pid, rule='USBC_CC_MISSING', severity='SMOKE',
                formula='shared_cc_resistor=true: one Rd shared by CC1 and CC2',
                message=f'{pid}: CC1 and CC2 share one pull-down resistor [USBC_CC_MISSING]',
                fix='Give CC1 and CC2 each their own 5.1k pull-down to GND.',
            ))
        for name, rval in cc.items():
            cid = f'{pid}.{name}'
            if rval is None:
                out.append(Finding(
                    component_id=cid, rule='USBC_CC_MISSING', severity='SMOKE',
                    formula=f'{name.lower()}_pulldown_ohm missing (required {CC_MIN_OHM:g}..{CC_MAX_OHM:g}ohm)',
                    message=f'{cid}: no 5.1k pull-down, sink will not be detected [USBC_CC_MISSING]',
                    fix=f'Add a 5.1k (+/-10%) resistor from {name} to GND.',
                ))
            elif not (CC_MIN_OHM <= round(rval, 9) <= CC_MAX_OHM):
                out.append(Finding(
                    component_id=cid, rule='USBC_CC_MISSING', severity='SMOKE',
                    formula=f'Rd={rval:g}ohm outside [{CC_MIN_OHM:g}, {CC_MAX_OHM:g}]ohm',
                    message=(f'{cid}: pull-down {rval:g}ohm outside 5.1k+/-10% '
                             f'[{CC_MIN_OHM:g}, {CC_MAX_OHM:g}]ohm [USBC_CC_MISSING]'),
                    fix=f'Replace with a 5.1k 1% resistor from {name} to GND.',
                ))
    return out


# ---------------------------------------------------------------- rule 6: derating

def _check_derating(caps: List[_Cap], strict: bool, strict_derating: bool) -> List[Finding]:
    out: List[Finding] = []
    for cap in caps:
        vop, vr = cap.v_op, cap.v_rated
        where = f' on {cap.rail}' if cap.rail else ''
        need = DERATING_FACTOR * vop
        if round(vr, 9) <= round(vop, 9):
            sev = 'SMOKE'
            formula = f'V_rated={vr:g}V <= V_op={vop:g}V'
        elif round(vr, 9) < round(need, 9):
            sev = 'SMOKE' if (strict or strict_derating) else 'WARN'
            formula = f'V_rated={vr:g}V < 1.5xV_op={need:g}V (ratio {vr / vop:.2f}x)'
        else:
            continue
        ratio = vr / vop if vop > 0 else float('inf')
        out.append(Finding(
            component_id=cap.cid, rule='CAP_DERATING_LOW', severity=sev,
            formula=formula,
            message=(f'{cap.cid}{where}: rated {vr:g}V vs {vop:g}V operating '
                     f'({ratio:.2f}x, need >= 1.50x) [CAP_DERATING_LOW]'),
            fix=(f'Use a capacitor rated >= {need:g}V; DC-bias derating collapses MLCC '
                 f'capacitance near rated voltage.'),
        ))
    return out


# ---------------------------------------------------------------- entry points

def audit_design(data: Any, *, strict: bool = False, strict_derating: bool = False) -> AuditResult:
    '''Run all 6 anti-smoke rules on a parsed design dict.'''
    if not isinstance(data, dict):
        raise InputError(f'design root must be a JSON object, got {type(data).__name__}')
    ambient = _opt(data, 'ambient_c', 'design', default=DEFAULT_AMBIENT_C)
    rails = _parse_rails(data)
    caps = _parse_caps(_items(data, 'capacitors'), rails)
    cap_by_id: Dict[str, _Cap] = {}
    for cap in caps:
        if cap.cid in cap_by_id:
            raise InputError(f'capacitors: duplicate id {cap.cid!r}')
        cap_by_id[cap.cid] = cap
    findings: List[Finding] = []
    findings += _check_ldos(data, ambient, cap_by_id)
    findings += _check_io_links(data)
    findings += _check_i2c(data)
    findings += _check_usbc(data)
    findings += _check_derating(caps, strict, strict_derating)
    incomplete = data.get('incomplete')
    if incomplete is not None:
        if not isinstance(incomplete, list):
            raise InputError('incomplete: must be a list')
        for idx, item in enumerate(incomplete):
            if not isinstance(item, dict):
                raise InputError(f'incomplete[{idx}]: must be an object')
            cid = str(item.get('id') or f'incomplete[{idx}]')
            part = str(item.get('part') or '')
            reason = str(item.get('reason') or 'schematic extraction incomplete')
            findings.append(Finding(
                component_id=cid,
                rule='EXTRACTION_INCOMPLETE',
                severity='SMOKE',
                formula='schematic extraction incomplete; physics audit cannot run',
                message=f'{cid}' + (f' ({part})' if part else '') + f': {reason}',
                fix='Provide the missing fields in the --params sidecar (see docs/KICAD-SUBSET.md).',
            ))
    raw_notes = data.get('notes')
    notes = [str(note) for note in raw_notes] if isinstance(raw_notes, list) else []
    return AuditResult(findings=findings, strict=strict, strict_derating=strict_derating, notes=notes)


def load_and_audit(path: Any, *, strict: bool = False, strict_derating: bool = False,
                   params: Any = None) -> AuditResult:
    '''Load a design file (JSON or .kicad_sch) and audit it.

    ``.kicad_sch`` files are converted by :mod:`smokecheck.kicad_parser`;
    ``params`` is an optional JSON sidecar with operating conditions that a
    schematic cannot express (load current, thermal resistance, ESR, ...).
    '''
    p = Path(path)
    if p.suffix.lower() == '.kicad_sch':
        from .kicad_parser import load_kicad_design
        data = load_kicad_design(p, params_path=params)
    else:
        data = read_json_file(p)
    return audit_design(data, strict=strict, strict_derating=strict_derating)
