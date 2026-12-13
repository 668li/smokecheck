"""Structured board-level intermediate representation (pure stdlib).

``BoardIR`` is the electrical topology SmokeCheck reasons over: components,
global nets, recognised MCUs with their per-pin electrical context, and
regulator/load-switch enable mappings.  It is deliberately independent from
the HTML report and the physics engine.

The extractor understands both flat and hierarchical KiCad schematics because
it builds on :func:`smokecheck.kicad_parser.load_schematic`.  DNP (do not
populate) parts are kept in ``components`` for reference but are ignored by
every electrical inference below.
"""

from __future__ import annotations

import heapq
import math
import re
from dataclasses import asdict, dataclass, field, is_dataclass, replace
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

from ..kicad_parser import (
    InputError,
    Schematic,
    Symbol,
    _collect_rails,
    _collect_user_rails,
    _ldo_voltage_from_value,
    _power_voltage,
    load_schematic,
    parse_capacitance_uf,
    parse_resistance,
    parse_voltage_rating,
)

__all__ = [
    "ComponentIR",
    "NetIR",
    "PinElectricalContext",
    "PinIR",
    "PowerSwitchIR",
    "McuIR",
    "BoardIR",
    "extract_board_ir",
    "enrich_board_ir_with_pcb_bom",
]


# ---------------------------------------------------------------- data model

@dataclass(frozen=True)
class PinIR:
    """One symbol pin after net resolution."""

    number: str
    name: str
    type: str = ''
    net: Optional[str] = None


@dataclass(frozen=True)
class ComponentIR:
    ref: str
    value: str = ''
    lib_id: str = ''
    footprint: str = ''
    sheet_path: str = '/'
    mpn: Optional[str] = None
    lcsc: Optional[str] = None
    rating: Optional[float] = None
    is_dnp: bool = False
    dnp_source: Optional[str] = None
    pins: List[PinIR] = field(default_factory=list)


@dataclass(frozen=True)
class NetIR:
    name: str
    voltage_v: Optional[float] = None
    is_power: bool = False
    pins: List[Tuple[str, str]] = field(default_factory=list)  # (ref, pin_number)


@dataclass(frozen=True)
class PowerSwitchIR:
    regulator_ref: str
    en_net: Optional[str] = None
    en_active_high: bool = True
    in_rail: Optional[str] = None
    out_rail: Optional[str] = None
    out_voltage_v: Optional[float] = None
    load_ics: List[str] = field(default_factory=list)


@dataclass(frozen=True)
class PinElectricalContext:
    mcu_ref: str
    pin_name: str
    pin_number: str
    net_name: Optional[str] = None
    sheet_path: str = '/'
    vdd_domain_v: Optional[float] = None
    ext_pullup_ohm: Optional[float] = None
    ext_pullup_rail_v: Optional[float] = None
    ext_pullup_ref: Optional[str] = None
    ext_pulldown_ohm: Optional[float] = None
    ext_pulldown_ref: Optional[str] = None
    series_r_ohm: Optional[float] = None
    series_r_ref: Optional[str] = None
    shunt_cap_pf: Optional[float] = None
    shunt_cap_ref: Optional[str] = None
    divider_ratio: Optional[float] = None
    divider_top_r_ohm: Optional[float] = None
    divider_bot_r_ohm: Optional[float] = None
    divider_source_v: Optional[float] = None
    divider_voltage_v: Optional[float] = None
    connected_ic_pins: List[str] = field(default_factory=list)
    connected_ic_series_r: Dict[str, float] = field(default_factory=dict)
    hardware_i2c_addr_7bit: Optional[int] = None
    hardware_i2c_sensor: Optional[str] = None
    hardware_i2c_sensors: List[Tuple[int, str]] = field(default_factory=list)
    crystal_freq_hz: Optional[float] = None
    crystal_ref: Optional[str] = None
    crystal_dnp: bool = False
    controls_rail_en: bool = False
    controlled_rail_name: Optional[str] = None
    controlled_rail_v: Optional[float] = None
    external_pp_driver: bool = False


@dataclass(frozen=True)
class McuIR:
    ref: str
    value: str = ''
    mpn: Optional[str] = None
    footprint: str = ''
    silicon_spec: Any = None
    vdd_rails: Dict[str, float] = field(default_factory=dict)
    pin_contexts: Dict[str, PinElectricalContext] = field(default_factory=dict)


@dataclass(frozen=True)
class BoardIR:
    name: str
    root_path: str = ''
    sheet_count: int = 1
    hierarchy_notes: List[str] = field(default_factory=list)
    rails: Dict[str, float] = field(default_factory=dict)
    components: List[ComponentIR] = field(default_factory=list)
    nets: List[NetIR] = field(default_factory=list)
    mcus: List[McuIR] = field(default_factory=list)
    power_switches: List[PowerSwitchIR] = field(default_factory=list)
    pcb_enriched: bool = False
    notes: List[str] = field(default_factory=list)


# ---------------------------------------------------------------- small helpers

def _norm_key(value: str) -> str:
    return re.sub(r'[^a-z0-9]', '', str(value).lower())


def _prop(symbol: Symbol, *names: str) -> Optional[str]:
    properties = symbol.properties or {}
    if not properties:
        return None
    lowered = {_norm_key(key): value for key, value in properties.items()}
    for name in names:
        value = lowered.get(_norm_key(name))
        if value:
            return value
    return None


def _is_ground_net(name: Optional[str]) -> bool:
    if not name:
        return False
    upper = name.upper().strip()
    if upper in ('0', '0V', 'GND', 'AGND', 'DGND', 'PGND', 'VSS', 'VSSA', 'EARTH'):
        return True
    return upper.startswith(('GND', 'AGND', 'DGND', 'PGND', 'VSS'))


def _net_voltage(name: Optional[str], rails: Dict[str, float]) -> Optional[float]:
    if not name:
        return None
    if name in rails and math.isfinite(rails[name]):
        return rails[name]
    voltage = _power_voltage(name)
    if voltage is not None:
        return voltage
    tail = name.rsplit('/', 1)[-1]
    if tail != name:
        if tail in rails and math.isfinite(rails[tail]):
            return rails[tail]
        voltage = _power_voltage(tail)
        if voltage is not None:
            return voltage
    return None


def _rail_voltage(name: Optional[str], rails: Dict[str, float]) -> Optional[float]:
    voltage = _net_voltage(name, rails)
    if voltage is None or not math.isfinite(voltage) or voltage <= 0.0:
        return None
    return voltage


def _rating_volts(value: Optional[str]) -> Optional[float]:
    if value is None or value == '':
        return None
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        number = float(value)
        return number if math.isfinite(number) else None
    text = str(value)
    parsed = parse_voltage_rating(text)
    if parsed is not None:
        return parsed
    try:
        number = float(text.strip().rstrip('Vv'))
    except ValueError:
        return None
    return number if math.isfinite(number) else None


def _merge_multi_unit_components(components: Sequence[ComponentIR]) -> List[ComponentIR]:
    """Merge multi-unit KiCad symbols sharing the same concrete reference designator."""
    grouped: Dict[str, List[ComponentIR]] = {}
    passthrough: List[ComponentIR] = []
    for comp in components:
        ref = (comp.ref or '').strip()
        if not ref or ref.startswith('#') or '?' in ref:
            passthrough.append(comp)
        elif ref.upper().startswith(('R', 'C', 'L', 'D', 'F', 'TP')) and len(comp.pins) <= 2:
            passthrough.append(comp)
        else:
            grouped.setdefault(ref.upper(), []).append(comp)

    merged: List[ComponentIR] = list(passthrough)
    for key in sorted(grouped):
        group = grouped[key]
        if len(group) == 1:
            merged.append(group[0])
            continue
        seen_pins: set = set()
        pins: List[PinIR] = []
        for unit in group:
            for pin in unit.pins:
                pk = (pin.number.strip(), pin.name.strip(), pin.net or '')
                if pk in seen_pins:
                    continue
                seen_pins.add(pk)
                pins.append(pin)
        first = group[0]
        merged.append(ComponentIR(
            ref=first.ref,
            value=next((u.value for u in group if u.value), first.value),
            lib_id=next((u.lib_id for u in group if u.lib_id), first.lib_id),
            footprint=next((u.footprint for u in group if u.footprint), first.footprint),
            sheet_path=next((u.sheet_path for u in group if u.sheet_path), first.sheet_path),
            mpn=next((u.mpn for u in group if u.mpn), None),
            lcsc=next((u.lcsc for u in group if u.lcsc), None),
            rating=next((u.rating for u in group if u.rating is not None), None),
            is_dnp=any(u.is_dnp for u in group),
            dnp_source=next((u.dnp_source for u in group if u.dnp_source), None),
            pins=pins,
        ))
    merged.sort(key=lambda item: item.ref)
    return merged


def _components_from_schematic(sch: Schematic) -> List[ComponentIR]:
    components: List[ComponentIR] = []
    for symbol in sch.components:
        if not symbol.reference:
            continue
        mpn = _prop(symbol, 'MPN', 'Manufacturer Part Number', 'Mfr Part Number',
                    'Part Number', 'PartNumber')
        lcsc = _prop(symbol, 'LCSC', 'LCSC Part', 'LCSC Part Number',
                     'JLCPCB Part #', 'JLCPCB Part Number')
        rating_text = _prop(symbol, 'Rating', 'Voltage', 'Voltage Rating', 'V_Rated')
        rating = _rating_volts(rating_text)
        pins = [PinIR(pin.number, pin.name, pin.type, pin.net) for pin in symbol.pins]
        components.append(ComponentIR(
            ref=symbol.reference,
            value=symbol.value,
            lib_id=symbol.lib_id,
            footprint=symbol.footprint,
            sheet_path=symbol.sheet_path or '/',
            mpn=mpn,
            lcsc=lcsc,
            rating=rating,
            is_dnp=symbol.is_dnp,
            dnp_source=symbol.dnp_source,
            pins=pins,
        ))
    return _merge_multi_unit_components(components)


# ---------------------------------------------------------------- enrichment

def _flag_true(value: Any) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return bool(value)
    if isinstance(value, str):
        return value.strip().lower() in (
            '1', 'true', 'yes', 'y', 'x', 'dnp', 'dni', 'nm', 'checked',
            'do not populate', 'not fitted', 'not populated',
        )
    return False


def _as_dict(info: Any) -> Optional[Dict[str, Any]]:
    if isinstance(info, dict):
        return info
    if is_dataclass(info) and not isinstance(info, type):
        return asdict(info)
    return None


def _ref_map(meta: Any) -> Dict[str, Dict[str, Any]]:
    """Normalize PCB/BOM metadata to ``{ref: info}``."""
    if not isinstance(meta, dict):
        return {}
    out: Dict[str, Dict[str, Any]] = {}

    def absorb(mapping: Any) -> None:
        if not isinstance(mapping, dict):
            return
        for ref, info in mapping.items():
            d = _as_dict(info)
            if d is not None:
                out.setdefault(str(ref).upper(), {}).update(d)
            elif isinstance(info, str):
                out.setdefault(str(ref).upper(), {}).setdefault('footprint', info)

    absorb(meta.get('components'))
    absorb(meta.get('footprints'))
    absorb(meta.get('parts'))
    lines = meta.get('lines') or meta.get('bom_lines')
    if isinstance(lines, list):
        for line in lines:
            if not isinstance(line, dict):
                continue
            refs = line.get('refs') or line.get('references') or line.get('ref')
            if isinstance(refs, str):
                refs = [refs]
            if not isinstance(refs, list):
                continue
            entry = {key: value for key, value in line.items()
                     if key not in ('refs', 'references', 'ref')}
            for ref in refs:
                out.setdefault(str(ref).upper(), {}).update(entry)
    # A direct ``{ref: {...}}`` or ``{ref: PcbFootprintMeta}`` mapping is also accepted.
    for ref, info in meta.items():
        if ref in ('components', 'footprints', 'parts', 'lines', 'bom_lines'):
            continue
        d = _as_dict(info)
        if d is not None:
            out.setdefault(str(ref).upper(), {}).update(d)
        elif isinstance(info, str):
            out.setdefault(str(ref).upper(), {}).setdefault('footprint', info)
    return out


def _first_value(info: Dict[str, Any], *names: str) -> Optional[Any]:
    lowered = {_norm_key(key): value for key, value in info.items()}
    for name in names:
        value = lowered.get(_norm_key(name))
        if value not in (None, ''):
            return value
    return None


def enrich_board_ir_with_pcb_bom(
    components: Sequence[ComponentIR],
    pcb_meta: Any = None,
    bom_meta: Any = None,
) -> List[ComponentIR]:
    """Return components enriched with PCB footprint and BOM identity data.

    ``pcb_meta`` supplies footprints (and optionally identity fields);
    ``bom_meta`` supplies MPN/LCSC/rating.  Both accept a direct
    ``{ref: {...}}`` mapping or a ``{"components": ...}`` / ``{"lines": ...}``
    container.  Existing values are kept when the metadata does not override
    them.
    """
    pcb_by_ref = _ref_map(pcb_meta)
    bom_by_ref = _ref_map(bom_meta)
    enriched: List[ComponentIR] = []
    for component in components:
        ref = component.ref.upper()
        pcb = pcb_by_ref.get(ref, {})
        bom = bom_by_ref.get(ref, {})
        footprint = _first_value(pcb, 'footprint', 'package', 'footprint_name')
        mpn = _first_value(bom, 'mpn', 'manufacturer_part_number', 'part_number',
                           'mfr_part_number') or _first_value(
            pcb, 'mpn', 'manufacturer_part_number')
        lcsc = _first_value(bom, 'lcsc', 'lcsc_part', 'lcsc_part_number',
                            'jlcpcb_part') or _first_value(pcb, 'lcsc')
        rating = _rating_volts(_first_value(bom, 'rating', 'voltage_rating', 'voltage')
                               or _first_value(pcb, 'rating'))
        updates: Dict[str, Any] = {}
        if footprint:
            updates['footprint'] = str(footprint)
        if mpn:
            updates['mpn'] = str(mpn)
        if lcsc:
            updates['lcsc'] = str(lcsc)
        if rating is not None:
            updates['rating'] = rating
        pcb_dnp = _flag_true(pcb.get('is_dnp') if 'is_dnp' in pcb else pcb.get('dnp'))
        bom_dnp = _flag_true(bom.get('is_dnp') if 'is_dnp' in bom else bom.get('dnp'))
        if not component.is_dnp and (pcb_dnp or bom_dnp):
            updates['is_dnp'] = True
            updates['dnp_source'] = (
                bom.get('dnp_source') if bom_dnp else pcb.get('dnp_source')
            ) or ('bom_dnp' if bom_dnp else 'pcb_dnp')
        enriched.append(replace(component, **updates) if updates else component)
    return enriched


# ---------------------------------------------------------------- indexes

@dataclass(frozen=True)
class _Resistor:
    ref: str
    ohm: float
    nets: Tuple[Optional[str], Optional[str]]

    def other(self, net: str) -> Optional[str]:
        if self.nets[0] == net:
            return self.nets[1]
        if self.nets[1] == net:
            return self.nets[0]
        return None


@dataclass(frozen=True)
class _Capacitor:
    ref: str
    pf: float
    nets: Tuple[Optional[str], Optional[str]]

    def other(self, net: str) -> Optional[str]:
        if self.nets[0] == net:
            return self.nets[1]
        if self.nets[1] == net:
            return self.nets[0]
        return None


def _two_pin_nets(component: ComponentIR) -> Tuple[Optional[str], Optional[str]]:
    nets = [pin.net for pin in component.pins if pin.net]
    if len(nets) >= 2:
        return nets[0], nets[1]
    return (nets[0], None) if nets else (None, None)


def _build_resistors(components: Sequence[ComponentIR]) -> List[_Resistor]:
    resistors: List[_Resistor] = []
    for component in components:
        if component.is_dnp:
            continue
        if not component.ref.upper().startswith('R'):
            continue
        ohm = parse_resistance(component.value)
        if ohm is None:
            continue
        nets = _two_pin_nets(component)
        if nets[0] is None or nets[1] is None:
            continue
        resistors.append(_Resistor(component.ref, ohm, nets))
    resistors.sort(key=lambda item: item.ref)
    return resistors


def _build_capacitors(components: Sequence[ComponentIR]) -> List[_Capacitor]:
    caps: List[_Capacitor] = []
    for component in components:
        if component.is_dnp:
            continue
        if not component.ref.upper().startswith('C'):
            continue
        uf = parse_capacitance_uf(component.value)
        if uf is None:
            continue
        nets = _two_pin_nets(component)
        if nets[0] is None or nets[1] is None:
            continue
        caps.append(_Capacitor(component.ref, uf * 1e6, nets))
    caps.sort(key=lambda item: item.ref)
    return caps


def _norm_text(value: Optional[str]) -> str:
    return re.sub(r'[^A-Z0-9]', '', str(value or '').upper())


def _is_crystal(component: ComponentIR) -> bool:
    ref = component.ref.upper()
    if ref.startswith(('Y', 'X')):
        return True
    hay = f'{component.lib_id} {component.value}'.upper()
    return any(token in hay for token in ('CRYSTAL', 'RESONATOR', 'XTAL'))


_FREQ_RE = re.compile(r'(\d+(?:\.\d+)?)\s*([kKmMgG]?)\s*(?:Hz|HZ|hz|H)\b')
_FREQ_BARE_RE = re.compile(r'(\d+(?:\.\d+)?)\s*([kKmMgG])\s*$')


def _parse_frequency_hz(value: Optional[str]) -> Optional[float]:
    if not value:
        return None
    text = str(value).strip()
    match = _FREQ_RE.search(text)
    if match is None:
        match = _FREQ_BARE_RE.search(text)
        if match is None:
            return None
    multiplier = {'': 1.0, 'k': 1e3, 'm': 1e6, 'g': 1e9}[match.group(2).lower()]
    try:
        return float(match.group(1)) * multiplier
    except (TypeError, ValueError):
        return None


def _pin_label(pin: PinIR) -> str:
    name = (pin.name or '').strip()
    return name if name and name != '~' else pin.number


def _find_pin(component: ComponentIR, names: Iterable[str]) -> Optional[PinIR]:
    wanted = {name.upper() for name in names}
    for pin in component.pins:
        name = (pin.name or '').strip().upper()
        if name in wanted:
            return pin
    # Tolerate "AD0/SDO" style names by checking each slash-separated token.
    for pin in component.pins:
        tokens = {token.strip().upper()
                  for token in re.split(r'[/\s]+', pin.name or '') if token.strip()}
        if tokens & wanted:
            return pin
    return None


def _find_pin_net(component: ComponentIR, names: Iterable[str]) -> Optional[str]:
    pin = _find_pin(component, names)
    return pin.net if pin is not None else None


def _normalize_pin_name(name: Optional[str]) -> str:
    return re.sub(r'[^A-Z0-9]', '', str(name or '').upper())


def _pin_is_active_low(name: Optional[str]) -> bool:
    raw = str(name or '').strip()
    upper = raw.upper()
    if any(marker in raw for marker in ('~', '/', '!', '#')):
        return True
    if upper.startswith('N') and upper[1:] in ('EN', 'ENABLE', 'CE'):
        return True
    if upper.endswith(('_N', '_LOW')):
        return True
    return 'SHDN' in upper or 'SHUTDOWN' in upper


_EN_PIN_NAMES = ('EN', 'ENABLE', 'CE', 'SHDN', 'SHUTDOWN', 'ON', 'RUN', 'PWREN')
_IN_PIN_NAMES = ('IN', 'VIN', 'V_IN', 'VI', 'VDD_IN', 'VDDIN')
_OUT_PIN_NAMES = ('OUT', 'VOUT', 'V_OUT', 'VO', 'VDD_OUT', 'VOUT1')


def _is_ic(component: ComponentIR) -> bool:
    ref = component.ref.upper()
    if ref.startswith(('U', 'IC', 'MOD', 'A')):
        return True
    return 'SENSOR' in component.lib_id.upper()


_SENSOR_PATTERNS = (
    ('mpu', ('MPU6050', 'MPU9250', 'ICM20948', 'ICM42688', 'BMI270')),
    ('bme', ('BME280', 'BMP280', 'BMP388')),
    ('ina', ('INA219', 'INA226')),
    ('eeprom', ('AT24C',)),
    ('ads', ('ADS1115',)),
    ('pcf', ('PCF8574',)),
    ('sht', ('SHT3',)),
)


def _sensor_kind(component: ComponentIR) -> Optional[str]:
    hay = _norm_text(component.value) + '|' + _norm_text(component.lib_id)
    for kind, patterns in _SENSOR_PATTERNS:
        if any(pattern in hay for pattern in patterns):
            return kind
    return None


def _strap_level(component: ComponentIR, names: Iterable[str],
                 rails: Dict[str, float],
                 sda_net: Optional[str], scl_net: Optional[str]) -> Optional[str]:
    net = _find_pin_net(component, names)
    if not net:
        return None
    if _is_ground_net(net):
        return 'low'
    if _rail_voltage(net, rails) is not None:
        return 'high'
    upper = net.upper()
    if sda_net and net == sda_net:
        return 'sda'
    if scl_net and net == scl_net:
        return 'scl'
    if 'SDA' in upper:
        return 'sda'
    if 'SCL' in upper:
        return 'scl'
    if any(token in upper for token in ('VCC', 'VDD', 'VS', 'VBUS', '3V3', '5V')):
        return 'high'
    return None


def _compute_i2c_address(component: ComponentIR, kind: str,
                         rails: Dict[str, float]) -> Optional[int]:
    sda_net = _find_pin_net(component, ('SDA',))
    scl_net = _find_pin_net(component, ('SCL',))

    def level(*names: str) -> Optional[str]:
        return _strap_level(component, names, rails, sda_net, scl_net)

    if kind == 'mpu':
        state = level('AD0', 'SDO', 'SA0')
        return {'low': 0x68, 'high': 0x69}.get(state)  # type: ignore[arg-type]
    if kind == 'bme':
        state = level('SDO', 'SA0')
        return {'low': 0x76, 'high': 0x77}.get(state)  # type: ignore[arg-type]
    if kind == 'ina':
        address = 0x40
        if level('A0') == 'high':
            address += 1
        if level('A1') == 'high':
            address += 4
        return address
    if kind == 'eeprom':
        address = 0x50
        for bit, name in enumerate(('A0', 'A1', 'A2')):
            if level(name) == 'high':
                address += 1 << bit
        return address
    if kind == 'ads':
        state = level('ADDR', 'ADDR/SDA')
        return {'low': 0x48, 'high': 0x49, 'sda': 0x4A, 'scl': 0x4B}.get(state)  # type: ignore[arg-type]
    if kind == 'pcf':
        address = 0x20
        for bit, name in enumerate(('A0', 'A1', 'A2')):
            if level(name) == 'high':
                address += 1 << bit
        return address
    if kind == 'sht':
        state = level('ADDR')
        return {'low': 0x44, 'high': 0x45}.get(state)  # type: ignore[arg-type]
    return None


# ---------------------------------------------------------------- extraction

_XIAO_ESP32C3_PINS: Dict[str, str] = {
    'D0': 'GPIO2', 'D1': 'GPIO3', 'D2': 'GPIO4', 'D3': 'GPIO5',
    'D4': 'GPIO6', 'D5': 'GPIO7', 'D6': 'GPIO21', 'D7': 'GPIO20',
    'D8': 'GPIO8', 'D9': 'GPIO9', 'D10': 'GPIO10',
    'A0': 'GPIO2', 'A1': 'GPIO3', 'A2': 'GPIO4',
}
_XIAO_ESP32S3_PINS: Dict[str, str] = {
    'D0': 'GPIO1', 'D1': 'GPIO2', 'D2': 'GPIO3', 'D3': 'GPIO4',
    'D4': 'GPIO5', 'D5': 'GPIO6', 'D6': 'GPIO43', 'D7': 'GPIO44',
    'D8': 'GPIO7', 'D9': 'GPIO8', 'D10': 'GPIO9',
    'A0': 'GPIO1', 'A1': 'GPIO2', 'A2': 'GPIO3',
}
_XIAO_ESP32C6_PINS: Dict[str, str] = {
    'D0': 'GPIO0', 'D1': 'GPIO1', 'D2': 'GPIO2', 'D3': 'GPIO21',
    'D4': 'GPIO22', 'D5': 'GPIO23', 'D6': 'GPIO16', 'D7': 'GPIO17',
    'D8': 'GPIO19', 'D9': 'GPIO20', 'D10': 'GPIO18',
    'A0': 'GPIO0', 'A1': 'GPIO1', 'A2': 'GPIO2',
}


def _devboard_pin_map(component: Optional[ComponentIR], spec: Optional[Any]) -> Dict[str, str]:
    if component is None:
        return {}
    hay = ' '.join(
        str(x or '') for x in (
            component.value,
            component.mpn,
            component.lib_id,
            component.footprint,
            getattr(spec, 'part_number', ''),
            getattr(spec, 'family', ''),
        )
    ).upper()
    compact = re.sub(r'[^A-Z0-9]', '', hay)
    if 'XIAO' not in compact:
        return {}
    if 'ESP32C3' in compact:
        return _XIAO_ESP32C3_PINS
    if 'ESP32S3' in compact:
        return _XIAO_ESP32S3_PINS
    if 'ESP32C6' in compact:
        return _XIAO_ESP32C6_PINS
    return {}


class _Extractor:
    def __init__(self, sch: Schematic, rails: Dict[str, float],
                 components: Sequence[ComponentIR], silicon_db: Any):
        self.sch = sch
        self.rails = rails
        self.components = list(components)
        self.silicon_db = silicon_db
        self.resistors = _build_resistors(self.components)
        self.capacitors = _build_capacitors(self.components)
        self.crystals = [component for component in self.components
                         if _is_crystal(component)]
        self.notes: List[str] = []
        self.power_switches: List[PowerSwitchIR] = []
        self._switch_seen: set = set()

    # -- MCU recognition --------------------------------------------------

    def _silicon_spec(self, component: ComponentIR) -> Optional[Any]:
        db = self.silicon_db
        if db is None:
            return None
        candidates = [component.value, component.mpn,
                      component.lib_id.split(':', 1)[-1]]
        for candidate in candidates:
            if not candidate:
                continue
            lookup = getattr(db, 'lookup_chip', None)
            if lookup is None:
                return None
            try:
                spec = lookup(candidate)
            except (KeyError, ValueError, OSError):
                spec = None
            if spec is not None:
                return spec
        return None

    def _looks_like_mcu(self, component: ComponentIR, spec: Optional[Any]) -> bool:
        if spec is not None:
            return True
        hay = f'{component.lib_id} {component.value} {component.mpn or ""}'.upper()
        return any(token in hay for token in
                   ('MCU_ST_STM32', 'STM32', 'RF_MODULE:ESP32', 'ESP32'))

    def extract_mcus(self) -> List[McuIR]:
        mcus: List[McuIR] = []
        for component in self.components:
            spec = self._silicon_spec(component)
            if not self._looks_like_mcu(component, spec):
                continue
            mcus.append(self._build_mcu(component, spec))
        return mcus

    def _power_pins(self, component: ComponentIR) -> List[PinIR]:
        pins: List[PinIR] = []
        for pin in component.pins:
            name = _normalize_pin_name(pin.name)
            if not name:
                continue
            if _is_ground_net(pin.name):
                continue
            grounded = any(token in name for token in ('VSS', 'GND'))
            if grounded:
                continue
            if (name.startswith(('VDD', 'VCC', 'VBAT', 'VREF', 'AVDD', 'DVDD', 'IOVDD'))
                    or name in ('3V3', '5V', 'VIN')
                    or (pin.type or '').lower() in ('power_in', 'power_out')):
                pins.append(pin)
        return pins

    def _vdd_information(self, component: ComponentIR) -> Tuple[Dict[str, float], Optional[float]]:
        vdd_rails: Dict[str, float] = {}
        for pin in self._power_pins(component):
            if not pin.net:
                continue
            voltage = _rail_voltage(pin.net, self.rails)
            if voltage is not None:
                vdd_rails[pin.net] = voltage
        positive = sorted({round(voltage, 6) for voltage in vdd_rails.values()})
        if len(positive) == 1:
            domain = positive[0]
        elif positive:
            domain = max(positive)
        else:
            board_positive = {round(v, 6) for v in self.rails.values()
                              if math.isfinite(v) and v > 0}
            domain = 3.3 if board_positive == {3.3} else None
        return vdd_rails, domain

    @staticmethod
    def _pin_key(pin: PinIR, spec: Optional[Any],
                 component: Optional[ComponentIR] = None) -> str:
        raw_name = (pin.name or '').strip()
        tokens: List[str] = []
        alias_map = _devboard_pin_map(component, spec)
        for part in re.split(r'[/\s]+', raw_name):
            part = part.strip()
            if not part:
                continue
            tokens.append(part)
            mapped = alias_map.get(part.upper())
            if mapped and mapped not in tokens:
                tokens.append(mapped)
            cleaned = re.sub(r'[^A-Za-z0-9]', '', part)
            if cleaned and cleaned not in tokens:
                tokens.append(cleaned)
                mapped_cleaned = alias_map.get(cleaned.upper())
                if mapped_cleaned and mapped_cleaned not in tokens:
                    tokens.append(mapped_cleaned)
        tokens.append((pin.number or '').strip())
        if spec is not None:
            get_pin = getattr(spec, 'get_pin', None)
            if get_pin is not None:
                for token in tokens:
                    if not token:
                        continue
                    try:
                        resolved = get_pin(token)
                    except (KeyError, ValueError):
                        resolved = None
                    if resolved is not None:
                        return getattr(resolved, 'name', token)
        if alias_map:
            for token in tokens:
                if token.upper() in alias_map:
                    return alias_map[token.upper()]
        if raw_name and raw_name != '~':
            return raw_name
        return (pin.number or '').strip()

    # -- signal graph -----------------------------------------------------

    def _signal_graph(self, net: Optional[str]) -> Dict[str, Tuple[float, Optional[_Resistor]]]:
        """Return shortest series-resistance map ``{reachable_net: (ohm, first_resistor)}``."""
        if not net:
            return {}
        distances: Dict[str, Tuple[float, Optional[_Resistor]]] = {net: (0.0, None)}
        heap: List[Tuple[float, str]] = [(0.0, net)]
        while heap:
            dist, current = heapq.heappop(heap)
            if dist > distances[current][0]:
                continue
            for resistor in self.resistors:
                other = resistor.other(current)
                if other is None:
                    continue
                if _is_ground_net(other):
                    continue
                if _rail_voltage(other, self.rails) is not None:
                    continue
                new_dist = dist + resistor.ohm
                if other not in distances or new_dist < distances[other][0]:
                    first_resistor = distances[current][1] or resistor
                    distances[other] = (new_dist, first_resistor)
                    heapq.heappush(heap, (new_dist, other))
        return distances

    def _pullup(self, net: Optional[str]) -> Optional[Tuple[str, float, float]]:
        if not net:
            return None
        candidates: List[Tuple[str, float, float]] = []
        for resistor in self.resistors:
            other = resistor.other(net)
            if other is None or _is_ground_net(other):
                continue
            voltage = _rail_voltage(other, self.rails)
            if voltage is not None:
                candidates.append((resistor.ref, resistor.ohm, voltage))
        if not candidates:
            return None
        return min(candidates, key=lambda item: (item[1], item[0]))

    def _pulldown(self, net: Optional[str]) -> Optional[Tuple[str, float]]:
        if not net:
            return None
        candidates: List[Tuple[str, float]] = []
        for resistor in self.resistors:
            other = resistor.other(net)
            if other is not None and _is_ground_net(other):
                candidates.append((resistor.ref, resistor.ohm))
        if not candidates:
            return None
        return min(candidates, key=lambda item: (item[1], item[0]))

    def _shunt_caps(self, nets: Iterable[str]) -> Tuple[Optional[float], Optional[str]]:
        wanted = set(nets)
        total_pf = 0.0
        refs: List[str] = []
        for capacitor in self.capacitors:
            for pin_net in capacitor.nets:
                if pin_net not in wanted:
                    continue
                other = capacitor.other(pin_net)  # type: ignore[arg-type]
                if other is not None and _is_ground_net(other):
                    total_pf += capacitor.pf
                    refs.append(capacitor.ref)
                    break
        if not refs:
            return None, None
        return total_pf, '+'.join(sorted(set(refs)))

    def _divider(self, net: Optional[str]) -> Optional[Tuple[float, float, float, float, float]]:
        if not net:
            return None
        tops: List[Tuple[str, float, float]] = []
        bottoms: List[Tuple[str, float]] = []
        for resistor in self.resistors:
            other = resistor.other(net)
            if other is None:
                continue
            voltage = _rail_voltage(other, self.rails)
            if voltage is not None:
                tops.append((resistor.ref, resistor.ohm, voltage))
            elif _is_ground_net(other):
                bottoms.append((resistor.ref, resistor.ohm))
        for top_ref, top_ohm, source_v in sorted(tops, key=lambda item: (item[0], item[1])):
            for bot_ref, bot_ohm in sorted(bottoms, key=lambda item: (item[0], item[1])):
                total = top_ohm + bot_ohm
                if total <= 0:
                    continue
                ratio = bot_ohm / total
                return ratio, top_ohm, bot_ohm, source_v, source_v * ratio
        return None

    def _crystal(self, nets: Iterable[str]) -> Optional[Tuple[Optional[float], str, bool]]:
        wanted = set(nets)
        fallback: Optional[Tuple[Optional[float], str, bool]] = None
        for component in self.crystals:
            if any(pin.net in wanted for pin in component.pins):
                entry = (_parse_frequency_hz(component.value), component.ref, component.is_dnp)
                if not component.is_dnp:
                    return entry
                if fallback is None:
                    fallback = entry
        return fallback

    def _i2c_sensors(self, nets: Iterable[str]) -> List[Tuple[int, str]]:
        wanted = set(nets)
        found: List[Tuple[int, str]] = []
        for component in self.components:
            if component.is_dnp:
                continue
            kind = _sensor_kind(component)
            if kind is None:
                continue
            sda_net = _find_pin_net(component, ('SDA',))
            scl_net = _find_pin_net(component, ('SCL',))
            if sda_net not in wanted and scl_net not in wanted:
                continue
            address = _compute_i2c_address(component, kind, self.rails)
            if address is not None:
                found.append((address, component.value or component.ref))
        return found

    def _i2c_sensor(self, nets: Iterable[str]) -> Optional[Tuple[int, str]]:
        sensors = self._i2c_sensors(nets)
        return sensors[0] if sensors else None

    def _connected_ics_with_r(
        self,
        mcu_ref: str,
        net_distances: Dict[str, Tuple[float, Optional[_Resistor]]],
    ) -> Tuple[List[str], Dict[str, float], Optional[Tuple[float, str]]]:
        connected: List[str] = []
        min_r_by_ic: Dict[str, float] = {}
        min_nonzero_path: Optional[Tuple[float, str]] = None
        for component in self.components:
            if component.ref == mcu_ref or not _is_ic(component):
                continue
            ic_key = component.ref.upper()
            for pin in component.pins:
                if pin.net in net_distances:
                    connected.append(f'{component.ref}.{_pin_label(pin)}')
                    r_val, path_res = net_distances[pin.net]
                    prev = min_r_by_ic.get(ic_key)
                    if prev is None or r_val < prev:
                        min_r_by_ic[ic_key] = r_val
                    if r_val > 0.0 and path_res is not None:
                        if min_nonzero_path is None or r_val < min_nonzero_path[0]:
                            min_nonzero_path = (r_val, path_res.ref)
        series_choice: Optional[Tuple[float, str]] = None
        if min_r_by_ic and min(min_r_by_ic.values()) > 0.0:
            series_choice = min_nonzero_path
        return sorted(set(connected)), min_r_by_ic, series_choice

    def _connected_ics(self, mcu_ref: str, nets: Iterable[str]) -> List[str]:
        wanted = set(nets)
        connected: List[str] = []
        for component in self.components:
            if component.ref == mcu_ref or not _is_ic(component):
                continue
            for pin in component.pins:
                if pin.net in wanted:
                    connected.append(f'{component.ref}.{_pin_label(pin)}')
        return sorted(set(connected))

    def _external_driver(self, mcu_ref: str, nets: Iterable[str]) -> bool:
        wanted = set(nets)
        for component in self.components:
            if component.ref == mcu_ref or component.ref.startswith('#'):
                continue
            for pin in component.pins:
                if pin.net in wanted and (pin.type or '').lower() == 'output':
                    return True
        return False

    def _power_switch(self, net: Optional[str]) -> Optional[PowerSwitchIR]:
        if not net:
            return None
        for component in self.components:
            if component.is_dnp:
                continue
            en_pin = _find_pin(component, _EN_PIN_NAMES)
            if en_pin is None or en_pin.net != net:
                continue
            out_pin = _find_pin(component, _OUT_PIN_NAMES)
            if out_pin is None or not out_pin.net:
                continue
            in_pin = _find_pin(component, _IN_PIN_NAMES)
            out_rail = out_pin.net
            voltage = _rail_voltage(out_rail, self.rails)
            if voltage is None:
                voltage = _ldo_voltage_from_value(component.value)
            load_ics: List[str] = []
            for other in self.components:
                if other.ref == component.ref or other.is_dnp:
                    continue
                if other.ref.upper().startswith(('R', 'C', 'L', 'D', 'Y', 'FB', 'TP')):
                    continue
                if any(pin.net == out_rail for pin in other.pins):
                    load_ics.append(other.ref)
            switch = PowerSwitchIR(
                regulator_ref=component.ref,
                en_net=net,
                en_active_high=not _pin_is_active_low(en_pin.name),
                in_rail=in_pin.net if in_pin is not None else None,
                out_rail=out_rail,
                out_voltage_v=voltage,
                load_ics=sorted(set(load_ics)),
            )
            key = (switch.regulator_ref, switch.en_net)
            if key not in self._switch_seen:
                self._switch_seen.add(key)
                self.power_switches.append(switch)
            return switch
        return None

    # -- per-MCU construction --------------------------------------------

    def _build_mcu(self, component: ComponentIR, spec: Optional[Any]) -> McuIR:
        vdd_rails, vdd_domain = self._vdd_information(component)
        contexts: Dict[str, PinElectricalContext] = {}
        for pin in component.pins:
            name = _normalize_pin_name(pin.name)
            if not name:
                continue
            if _is_ground_net(pin.name) or any(token in name for token in ('VSS', 'GND')):
                continue
            if (name.startswith(('VDD', 'VCC', 'VBAT', 'VREF', 'AVDD', 'DVDD', 'IOVDD'))
                    or name in ('3V3', '5V', 'VIN')
                    or (pin.type or '').lower() in ('power_in', 'power_out')):
                continue
            key = self._pin_key(pin, spec, component)
            if not key or key in contexts:
                continue
            context = self._pin_context(component, pin, key, vdd_domain)
            contexts[key] = context
            # Keep the raw KiCad name as an alias when it differs from the
            # canonical silicon pin name (e.g. a package pin number resolved
            # to PB6, or "GPIO0/BOOT" resolved to GPIO0).
            raw_name = (pin.name or '').strip()
            if raw_name and raw_name != '~' and raw_name not in contexts:
                contexts[raw_name] = context
        return McuIR(
            ref=component.ref,
            value=component.value,
            mpn=component.mpn,
            footprint=component.footprint,
            silicon_spec=spec,
            vdd_rails=vdd_rails,
            pin_contexts=contexts,
        )

    def _pin_context(self, component: ComponentIR, pin: PinIR, key: str,
                     vdd_domain: Optional[float]) -> PinElectricalContext:
        net = pin.net
        net_distances = self._signal_graph(net)
        effective_nets = set(net_distances)
        candidate_nets = [
            cand for cand, _ in sorted(net_distances.items(), key=lambda kv: (kv[1][0], kv[0]))
        ]
        low_r_nets = [cand for cand in candidate_nets if net_distances[cand][0] <= 1000.0]

        pullup = None
        for cand in low_r_nets:
            pullup = self._pullup(cand)
            if pullup is not None:
                break
        pulldown = None
        for cand in low_r_nets:
            pulldown = self._pulldown(cand)
            if pulldown is not None:
                break
        shunt_pf, shunt_ref = self._shunt_caps(effective_nets)
        divider = None
        for candidate in candidate_nets:
            divider = self._divider(candidate)
            if divider is not None:
                break
        crystal = self._crystal(effective_nets)
        i2c_sensors = self._i2c_sensors(effective_nets)
        i2c_sensor = i2c_sensors[0] if i2c_sensors else None
        switch = None
        for cand in low_r_nets:
            switch = self._power_switch(cand)
            if switch is not None:
                break
        connected, connected_ic_series_r, series_choice = self._connected_ics_with_r(
            component.ref, net_distances)
        driver = self._external_driver(component.ref, effective_nets)

        context = PinElectricalContext(
            mcu_ref=component.ref,
            pin_name=key,
            pin_number=pin.number,
            net_name=net,
            sheet_path=component.sheet_path,
            vdd_domain_v=vdd_domain,
            ext_pullup_ohm=pullup[1] if pullup else None,
            ext_pullup_rail_v=pullup[2] if pullup else None,
            ext_pullup_ref=pullup[0] if pullup else None,
            ext_pulldown_ohm=pulldown[1] if pulldown else None,
            ext_pulldown_ref=pulldown[0] if pulldown else None,
            series_r_ohm=series_choice[0] if series_choice else None,
            series_r_ref=series_choice[1] if series_choice else None,
            shunt_cap_pf=shunt_pf,
            shunt_cap_ref=shunt_ref,
            divider_ratio=divider[0] if divider else None,
            divider_top_r_ohm=divider[1] if divider else None,
            divider_bot_r_ohm=divider[2] if divider else None,
            divider_source_v=divider[3] if divider else None,
            divider_voltage_v=divider[4] if divider else None,
            connected_ic_pins=connected,
            connected_ic_series_r=connected_ic_series_r,
            hardware_i2c_addr_7bit=i2c_sensor[0] if i2c_sensor else None,
            hardware_i2c_sensor=i2c_sensor[1] if i2c_sensor else None,
            hardware_i2c_sensors=i2c_sensors,
            crystal_freq_hz=crystal[0] if crystal else None,
            crystal_ref=crystal[1] if crystal else None,
            crystal_dnp=crystal[2] if crystal else False,
            controls_rail_en=switch is not None,
            controlled_rail_name=switch.out_rail if switch else None,
            controlled_rail_v=switch.out_voltage_v if switch else None,
            external_pp_driver=driver,
        )
        return context


def _resolve_silicon_db(silicon_db: Any) -> Any:
    if silicon_db is not None:
        return silicon_db
    try:
        from ..silicon_db import get_silicon_db
    except (ImportError, OSError, ValueError):
        return None
    try:
        return get_silicon_db()
    except (OSError, ValueError, KeyError):
        return None


def _build_nets(components: Sequence[ComponentIR], rails: Dict[str, float],
                power_nets: Dict[str, float]) -> List[NetIR]:
    pins_by_net: Dict[str, List[Tuple[str, str]]] = {}
    for component in components:
        for pin in component.pins:
            if not pin.net:
                continue
            pins_by_net.setdefault(pin.net, []).append((component.ref, pin.number))
    nets: List[NetIR] = []
    for name in sorted(pins_by_net):
        voltage = _net_voltage(name, rails)
        is_power = bool(
            _is_ground_net(name)
            or name in power_nets
            or (voltage is not None and math.isfinite(voltage))
        )
        nets.append(NetIR(
            name=name,
            voltage_v=voltage,
            is_power=is_power,
            pins=sorted(set(pins_by_net[name])),
        ))
    return nets


def extract_board_ir(sch_path: Any, silicon_db: Any = None,
                     params: Optional[Dict[str, Any]] = None,
                     pcb_meta: Any = None, bom_meta: Any = None) -> BoardIR:
    """Extract a :class:`BoardIR` from a KiCad schematic (flat or hierarchical).

    ``silicon_db`` may be a :class:`smokecheck.silicon_db.SiliconDB`; when
    ``None`` the packaged offline database is used.  ``params`` accepts the
    same ``rails`` override section as :func:`kicad_to_design`.
    """
    if params is not None and not isinstance(params, dict):
        raise InputError(f'params must be a JSON object, got {type(params).__name__}')
    params = params or {}
    sch = load_schematic(sch_path)
    notes: List[str] = []
    rails = _collect_rails(sch, notes)
    rails.update(_collect_user_rails(params))

    components = _components_from_schematic(sch)
    components = enrich_board_ir_with_pcb_bom(components, pcb_meta, bom_meta)
    nets = _build_nets(components, rails, sch.power_nets)

    db = _resolve_silicon_db(silicon_db)
    extractor = _Extractor(sch, rails, components, db)
    mcus = extractor.extract_mcus()
    notes.extend(extractor.notes)

    return BoardIR(
        name=sch.path.stem,
        root_path=str(sch.path),
        sheet_count=sch.sheet_count,
        hierarchy_notes=list(sch.hierarchy_notes),
        rails=dict(rails),
        components=components,
        nets=nets,
        mcus=mcus,
        power_switches=list(extractor.power_switches),
        pcb_enriched=bool(pcb_meta or bom_meta),
        notes=notes,
    )
