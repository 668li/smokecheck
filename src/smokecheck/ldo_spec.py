'''LDO SPICE / bench-test spec verifier for SmokeCheck.

Standard library only. Reads a spec.json plus DC and/or AC CSV sweeps,
computes deterministic metrics and compares them against the spec limits.
Any malformed input raises InputError (exit code 2 in the CLI).

Note: Also maintained as a standalone zero-dependency package at ``D:/ldo-verify``
for the 2027 IC Innovation Competition (集创赛 · 曾益慧创).
'''
from __future__ import annotations

import csv
import io
import math
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from .physics import InputError, read_json_file

BOM = chr(0xFEFF)
REG_FRACTION = 0.98
EPS = 1e-9
PSRR_FREQ_HZ = 1000.0

DC_LIMITS = ('dropout_mv_max', 'line_reg_pct_per_v_max', 'load_reg_mv_per_ma_max',
             'load_reg_delta_mv_max', 'iq_max_ua')
AC_LIMITS = ('phase_margin_min_deg', 'psrr_1khz_min_db', 'psrr_min_db')
# limit key -> (metric name, unit, comparator)
LIMIT_META = {
    'dropout_mv_max': ('dropout_mv', 'mV', '<='),
    'line_reg_pct_per_v_max': ('line_reg_pct_per_v', '%/V', '<='),
    'load_reg_mv_per_ma_max': ('load_reg_mv_per_ma', 'mV/mA', '<='),
    'load_reg_delta_mv_max': ('load_reg_delta_mv', 'mV', '<='),
    'iq_max_ua': ('iq_max_ua', 'uA', '<='),
    'phase_margin_min_deg': ('phase_margin_deg', 'deg', '>='),
    'psrr_1khz_min_db': ('psrr_1khz_db', 'dB', '>='),
    'psrr_min_db': ('psrr_min_db', 'dB', '>='),
}
NONNEG_LIMITS = set(DC_LIMITS)


# ---------------------------------------------------------------- results

@dataclass(frozen=True)
class Metric:
    name: str
    limit_key: str
    value: Optional[float]
    limit: float
    op: str
    unit: str
    passed: bool
    detail: str = ''

    def to_dict(self) -> Dict[str, Any]:
        return {
            'name': self.name,
            'limit_key': self.limit_key,
            'value': self.value,
            'limit': self.limit,
            'comparator': self.op,
            'unit': self.unit,
            'status': 'PASS' if self.passed else 'FAIL',
            'detail': self.detail,
        }


@dataclass
class LdoResult:
    part_name: Optional[str]
    vout_nom_v: float
    metrics: List[Metric]

    @property
    def passed(self) -> bool:
        return all(m.passed for m in self.metrics)

    @property
    def exit_code(self) -> int:
        return 0 if self.passed else 1

    @property
    def status(self) -> str:
        return 'PASS' if self.passed else 'FAIL'

    def to_dict(self) -> Dict[str, Any]:
        return {
            'status': self.status,
            'exit_code': self.exit_code,
            'part_name': self.part_name,
            'vout_nom_v': self.vout_nom_v,
            'summary': {
                'passed': sum(1 for m in self.metrics if m.passed),
                'failed': sum(1 for m in self.metrics if not m.passed),
                'total': len(self.metrics),
            },
            'metrics': [m.to_dict() for m in self.metrics],
        }


@dataclass(frozen=True)
class DcRow:
    vin: float
    vout: float
    iout_ma: float
    iq_ua: Optional[float]


@dataclass(frozen=True)
class AcRow:
    freq_hz: float
    gain_db: float
    phase_deg: float
    psrr_db: Optional[float]


# ---------------------------------------------------------------- spec parsing

def _spec_num(spec: Dict[str, Any], key: str, gt: Optional[float] = None,
              ge: Optional[float] = None) -> Optional[float]:
    value = spec.get(key)
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise InputError(f'spec.{key}: expected a number, got {value!r}')
    try:
        out = float(value)
    except OverflowError as exc:
        raise InputError(f'spec.{key}: number out of range') from exc
    if not math.isfinite(out):
        raise InputError(f'spec.{key}: must be finite')
    if gt is not None and out <= gt:
        raise InputError(f'spec.{key}: must be > {gt:g} (got {out:g})')
    if ge is not None and out < ge:
        raise InputError(f'spec.{key}: must be >= {ge:g} (got {out:g})')
    return out


def load_spec(path: Any) -> Dict[str, Any]:
    '''Load and validate spec.json; return a normalised dict.'''
    raw = read_json_file(path)
    if not isinstance(raw, dict):
        raise InputError(f'spec root must be a JSON object, got {type(raw).__name__}')
    if raw.get('vout_nom_v') is None:
        raise InputError("spec: missing required field 'vout_nom_v'")
    spec: Dict[str, Any] = {'vout_nom_v': _spec_num(raw, 'vout_nom_v', gt=0)}
    for key in ('iout_rated_ma', 'vin_nom_v'):
        val = _spec_num(raw, key, gt=0)
        if val is not None:
            spec[key] = val
    for key in DC_LIMITS:
        val = _spec_num(raw, key, ge=0)
        if val is not None:
            spec[key] = val
    for key in AC_LIMITS:
        val = _spec_num(raw, key)
        if val is not None:
            spec[key] = val
    unit = raw.get('iout_unit')
    if unit is not None:
        if unit not in ('A', 'mA'):
            raise InputError(f"spec.iout_unit: must be 'A' or 'mA', got {unit!r}")
        spec['iout_unit'] = unit
    name = raw.get('part_name')
    if name is not None:
        if not isinstance(name, str):
            raise InputError('spec.part_name: must be a string')
        spec['part_name'] = name
    return spec


# ---------------------------------------------------------------- CSV parsing

def _fnum(text: str, where: str) -> float:
    s = text.strip()
    if '_' in s:
        raise InputError(f'{where}: non-numeric value {text!r}')
    try:
        out = float(s)
    except ValueError:
        raise InputError(f'{where}: non-numeric value {text!r}') from None
    if not math.isfinite(out):
        raise InputError(f'{where}: value must be finite, got {text!r}')
    return out


def _read_csv(path: Any, label: str) -> Tuple[List[str], List[Tuple[int, Dict[str, Optional[str]]]]]:
    try:
        with open(Path(path), 'r', encoding='utf-8', newline='') as fh:
            text = fh.read()
    except UnicodeDecodeError as exc:
        raise InputError(f'{path}: {label} CSV is not valid UTF-8') from exc
    if text.startswith(BOM):
        text = text[1:]
    if not text.strip():
        raise InputError(f'{path}: {label} CSV is empty')
    rows: List[Tuple[int, Dict[str, Optional[str]]]] = []
    try:
        reader = csv.DictReader(io.StringIO(text, newline=''))
        raw = reader.fieldnames
        if not raw:
            raise InputError(f'{path}: {label} CSV has no header row')
        fields = [(h or '').strip().lower() for h in raw]
        if len(set(fields)) != len(fields):
            raise InputError(f'{path}: {label} CSV has duplicate column names')
        reader.fieldnames = fields
        for rec in reader:
            if None in rec:
                raise InputError(f'{path} line {reader.line_num}: more cells than header columns')
            if all(v is None or not v.strip() for v in rec.values()):
                continue
            rows.append((reader.line_num, rec))
    except csv.Error as exc:
        raise InputError(f'{path}: malformed {label} CSV ({exc})') from exc
    if not rows:
        raise InputError(f'{path}: {label} CSV has no data rows')
    return fields, rows


def _cell(rec: Dict[str, Optional[str]], col: str, path: Any, line: int) -> float:
    raw = rec.get(col)
    if raw is None or not raw.strip():
        raise InputError(f'{path} line {line}: column {col!r} is empty or missing')
    return _fnum(raw, f'{path} line {line} column {col!r}')


def _first(fields: List[str], names: Tuple[str, ...], path: Any) -> str:
    for name in names:
        if name in fields:
            return name
    raise InputError(f'{path}: missing required column ({" or ".join(names)})')


def parse_dc_csv(path: Any, spec: Dict[str, Any], need_iq: bool = False) -> List[DcRow]:
    fields, recs = _read_csv(path, 'DC')
    vin_c = _first(fields, ('vin', 'vin_v'), path)
    vout_c = _first(fields, ('vout', 'vout_v'), path)
    if 'iout_ma' in fields:
        i_c, scale = 'iout_ma', 1.0
    elif 'iout_a' in fields:
        i_c, scale = 'iout_a', 1000.0
    elif 'iout' in fields:
        i_c = 'iout'
        scale = 1.0 if spec.get('iout_unit') == 'mA' else 1000.0
    else:
        raise InputError(f'{path}: missing required column (iout_ma or iout_a or iout)')
    has_iq = 'iq_ua' in fields
    if need_iq and not has_iq:
        raise InputError(f'{path}: spec has iq_max_ua but DC CSV has no iq_ua column')
    rows: List[DcRow] = []
    for line, rec in recs:
        vin = _cell(rec, vin_c, path, line)
        vout = _cell(rec, vout_c, path, line)
        iout = _cell(rec, i_c, path, line) * scale
        if iout < 0:
            raise InputError(f'{path} line {line}: negative load current')
        iq = None
        if has_iq:
            iq = _cell(rec, 'iq_ua', path, line)
            if iq < 0:
                raise InputError(f'{path} line {line}: negative iq_ua')
        rows.append(DcRow(vin, vout, iout, iq))
    return rows


def parse_ac_csv(path: Any, need_psrr: bool = False) -> List[AcRow]:
    fields, recs = _read_csv(path, 'AC')
    for col in ('freq_hz', 'gain_db', 'phase_deg'):
        if col not in fields:
            raise InputError(f'{path}: missing required column {col}')
    has_psrr = 'psrr_db' in fields
    if need_psrr and not has_psrr:
        raise InputError(f'{path}: spec has a PSRR limit but AC CSV has no psrr_db column')
    rows: List[AcRow] = []
    for line, rec in recs:
        freq = _cell(rec, 'freq_hz', path, line)
        if freq <= 0:
            raise InputError(f'{path} line {line}: freq_hz must be > 0')
        gain = _cell(rec, 'gain_db', path, line)
        phase = _cell(rec, 'phase_deg', path, line)
        psrr = _cell(rec, 'psrr_db', path, line) if has_psrr else None
        rows.append(AcRow(freq, gain, phase, psrr))
    rows.sort(key=lambda r: r.freq_hz)
    for a, b in zip(rows, rows[1:]):
        if a.freq_hz == b.freq_hz:
            raise InputError(f'{path}: duplicate frequency {a.freq_hz:g} Hz')
    if len(rows) < 2:
        raise InputError(f'{path}: AC CSV needs at least 2 rows')
    return rows


# ---------------------------------------------------------------- metric calculations
# Each returns (value or None, detail). value None means the metric FAILS.

def _span(rows: List[DcRow], attr: str) -> float:
    vals = [getattr(r, attr) for r in rows]
    return max(vals) - min(vals)


def _rated_group(rows: List[DcRow], spec: Dict[str, Any]) -> Tuple[List[DcRow], str]:
    rated = spec.get('iout_rated_ma')
    if rated is not None:
        tol = 1e-6 * max(1.0, rated)
        return [r for r in rows if abs(r.iout_ma - rated) <= tol], f'rated load {rated:g}mA'
    groups: Dict[float, List[DcRow]] = {}
    for r in rows:
        groups.setdefault(round(r.iout_ma, 9), []).append(r)
    key, grp = max(groups.items(), key=lambda kv: (_span(kv[1], 'vin'), kv[0]))
    return grp, f'load {key:g}mA'


def _regulated(rows: List[DcRow], vnom: float) -> List[DcRow]:
    return [r for r in rows if r.vout >= REG_FRACTION * vnom - EPS]


def calc_dropout(rows: List[DcRow], spec: Dict[str, Any]) -> Tuple[Optional[float], str]:
    vnom = spec['vout_nom_v']
    thr = REG_FRACTION * vnom
    grp, label = _rated_group(rows, spec)
    if not grp:
        return None, f'no DC rows at {label}'
    reg = _regulated(grp, vnom)
    if not reg:
        return None, f'NO_REGULATION: no row at {label} reaches Vout >= {thr:.4g}V'
    r = min(reg, key=lambda x: x.vin)
    return (r.vin - r.vout) * 1000.0, f'{label}, min regulated Vin={r.vin:g}V Vout={r.vout:g}V'


def calc_line_reg(rows: List[DcRow], spec: Dict[str, Any]) -> Tuple[Optional[float], str]:
    vnom = spec['vout_nom_v']
    grp, label = _rated_group(rows, spec)
    if not grp:
        return None, f'no DC rows at {label}'
    reg = _regulated(grp, vnom)
    if len(reg) < 2:
        return None, f'needs >= 2 regulated rows at {label}, found {len(reg)}'
    vin_span = _span(reg, 'vin')
    if vin_span <= 0:
        return None, f'regulated rows at {label} have no Vin span'
    dv = _span(reg, 'vout')
    val = dv / (vin_span * vnom) * 100.0
    return val, f'{label}, {len(reg)} regulated rows, dVout={dv * 1000:.4g}mV over dVin={vin_span:g}V'


def calc_load_reg(rows: List[DcRow], spec: Dict[str, Any]) -> Tuple[Optional[float], Optional[float], str]:
    vnom = spec['vout_nom_v']
    thr = REG_FRACTION * vnom
    vin_nom = spec.get('vin_nom_v')
    if vin_nom is not None:
        tol = 1e-6 * max(1.0, vin_nom)
        grp = [r for r in rows if abs(r.vin - vin_nom) <= tol]
        label = f'Vin={vin_nom:g}V'
        if min((r.vout for r in grp), default=0.0) < thr - EPS:
            return None, None, (f'NO_REGULATION: no row at {label} reaches Vout >= {thr:.4g}V '
                                f'for every load current')
    else:
        groups: Dict[float, List[DcRow]] = {}
        for r in rows:
            groups.setdefault(round(r.vin, 9), []).append(r)
        cands = {k: g for k, g in groups.items() if len({round(r.iout_ma, 9) for r in g}) >= 2}
        if not cands:
            return None, None, 'no constant-Vin sweep with >= 2 distinct load currents'
        reg = {k: g for k, g in cands.items() if min(r.vout for r in g) >= thr - EPS}
        if not reg:
            return None, None, (f'NO_REGULATION: no constant-Vin sweep with >= 2 distinct load currents '
                                f'reaches Vout >= {thr:.4g}V at every load current')
        key, grp = max(reg.items(), key=lambda kv: (_span(kv[1], 'iout_ma'), kv[0]))
        label = f'Vin={key:g}V'
    if len({round(r.iout_ma, 9) for r in grp}) < 2:
        return None, None, f'need >= 2 distinct load currents at {label}'
    d_i = _span(grp, 'iout_ma')
    d_v = _span(grp, 'vout') * 1000.0
    return d_v / d_i, d_v, f'{label}, dVout={d_v:.4g}mV over dIout={d_i:.4g}mA'


def calc_iq(rows: List[DcRow], spec: Dict[str, Any]) -> Tuple[Optional[float], str]:
    reg = _regulated(rows, spec['vout_nom_v'])
    if not reg:
        return None, 'no active-regulation rows (Vout >= 0.98*Vnom)'
    vals = [r.iq_ua for r in reg if r.iq_ua is not None]
    if not vals:
        return None, 'no iq_ua values in regulated rows'
    return max(vals), f'max over {len(reg)} regulated rows'


def calc_phase_margin(rows: List[AcRow]) -> Tuple[Optional[float], str]:
    phases = [r.phase_deg for r in rows if r.gain_db == 0.0]
    for a, b in zip(rows, rows[1:]):
        if (a.gain_db < 0.0 < b.gain_db) or (a.gain_db > 0.0 > b.gain_db):
            t = (0.0 - a.gain_db) / (b.gain_db - a.gain_db)
            phases.append(a.phase_deg + t * (b.phase_deg - a.phase_deg))
    if not phases:
        return None, 'NO_UNITY_GAIN_CROSSOVER: gain never crosses 0 dB'
    pm = min(180.0 + p for p in phases)
    return pm, f'{len(phases)} unity-gain crossing(s), worst phase {min(phases):.4g}deg'


def calc_psrr_1khz(rows: List[AcRow]) -> Tuple[Optional[float], str]:
    f0 = PSRR_FREQ_HZ
    for r in rows:
        if abs(r.freq_hz - f0) <= 1e-9 * f0:
            return r.psrr_db, 'exact 1 kHz row'
    if f0 < rows[0].freq_hz or f0 > rows[-1].freq_hz:
        return None, f'1 kHz outside AC sweep range [{rows[0].freq_hz:g}, {rows[-1].freq_hz:g}]Hz'
    for a, b in zip(rows, rows[1:]):
        if a.freq_hz < f0 < b.freq_hz:
            t = (math.log10(f0) - math.log10(a.freq_hz)) / (math.log10(b.freq_hz) - math.log10(a.freq_hz))
            val = a.psrr_db + t * (b.psrr_db - a.psrr_db)
            return val, f'log-interpolated between {a.freq_hz:g}Hz and {b.freq_hz:g}Hz'
    return None, '1 kHz not bracketed by sweep'


def calc_psrr_min(rows: List[AcRow]) -> Tuple[Optional[float], str]:
    return min(r.psrr_db for r in rows), f'min over {len(rows)} AC points'


# ---------------------------------------------------------------- verification

def _judge(limit_key: str, value: Optional[float], limit: float, detail: str) -> Metric:
    name, unit, op = LIMIT_META[limit_key]
    if value is None:
        return Metric(name, limit_key, None, limit, op, unit, False, detail)
    ok = value <= limit + EPS if op == '<=' else value >= limit - EPS
    return Metric(name, limit_key, value, limit, op, unit, ok, detail)


def verify_ldo_spec(spec_path: Any, dc_csv_path: Any = None, ac_csv_path: Any = None) -> LdoResult:
    '''Verify measured/simulated LDO sweeps against spec.json limits.'''
    spec = load_spec(spec_path)
    if dc_csv_path is None and ac_csv_path is None:
        raise InputError('at least one of --dc-csv / --ac-csv is required')
    limits = [k for k in DC_LIMITS + AC_LIMITS if k in spec]
    if not limits:
        raise InputError('spec defines no limits to verify')
    need_dc = any(k in spec for k in DC_LIMITS)
    need_ac = any(k in spec for k in AC_LIMITS)
    if need_dc and dc_csv_path is None:
        raise InputError('spec has DC limits but --dc-csv was not supplied')
    if need_ac and ac_csv_path is None:
        raise InputError('spec has AC limits but --ac-csv was not supplied')
    dc_rows = None
    ac_rows = None
    if dc_csv_path is not None:
        dc_rows = parse_dc_csv(dc_csv_path, spec, need_iq='iq_max_ua' in spec)
    if ac_csv_path is not None:
        need_psrr = 'psrr_1khz_min_db' in spec or 'psrr_min_db' in spec
        ac_rows = parse_ac_csv(ac_csv_path, need_psrr=need_psrr)

    metrics: List[Metric] = []
    load_cache = None
    for key in DC_LIMITS + AC_LIMITS:
        if key not in spec:
            continue
        limit = spec[key]
        if key == 'dropout_mv_max':
            val, det = calc_dropout(dc_rows, spec)
        elif key == 'line_reg_pct_per_v_max':
            val, det = calc_line_reg(dc_rows, spec)
        elif key in ('load_reg_mv_per_ma_max', 'load_reg_delta_mv_max'):
            if load_cache is None:
                load_cache = calc_load_reg(dc_rows, spec)
            per_ma, delta, det = load_cache
            val = per_ma if key == 'load_reg_mv_per_ma_max' else delta
        elif key == 'iq_max_ua':
            val, det = calc_iq(dc_rows, spec)
        elif key == 'phase_margin_min_deg':
            val, det = calc_phase_margin(ac_rows)
        elif key == 'psrr_1khz_min_db':
            val, det = calc_psrr_1khz(ac_rows)
        else:
            val, det = calc_psrr_min(ac_rows)
        metrics.append(_judge(key, val, limit, det))
    return LdoResult(part_name=spec.get('part_name'), vout_nom_v=spec['vout_nom_v'], metrics=metrics)
