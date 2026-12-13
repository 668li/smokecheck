'''Lightweight KiCad schematic (`.kicad_sch`) reader for SmokeCheck.

The parser understands the subset of the KiCad 6+ S-expression schematic
format that is needed to rebuild a power tree and feed the deterministic
physics engine:

* symbol instances (reference, value, footprint, position, rotation, mirror)
* library pin positions/types from the embedded ``lib_symbols`` block
* wires, junctions and local/global/hierarchical labels
* power symbols such as ``+3V3``, ``+5V``, ``VBUS`` and ``GND``

No KiCad installation is required.  Anything outside this subset (buses,
hierarchical sheets, simulation models) is ignored.  Operating conditions
that are not represented in a schematic - LDO load current, thermal
resistance, capacitor ESR, and cross-domain IO links - can be supplied with
an optional JSON "params" sidecar; see ``docs/KICAD-SUBSET.md``.
'''
from __future__ import annotations

import math
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

from .physics import InputError, read_json_file

BOM = chr(0xFEFF)
_EPS = 1e-4


class KicadParseError(InputError):
    '''A malformed or unsupported KiCad schematic.'''


# ---------------------------------------------------------------- S-expression

@dataclass(frozen=True)
class _Token:
    value: str
    line: int
    column: int
    quoted: bool = False


def _tokenize(text: str) -> List[_Token]:
    tokens: List[_Token] = []
    i = 0
    line = 1
    column = 1
    n = len(text)
    while i < n:
        ch = text[i]
        if ch in ' \t\r\n':
            if ch == '\n':
                line += 1
                column = 1
            else:
                column += 1
            i += 1
            continue
        if ch in '()':
            tokens.append(_Token(ch, line, column))
            i += 1
            column += 1
            continue
        if ch == '"':
            start_line, start_col = line, column
            i += 1
            column += 1
            parts: List[str] = []
            while i < n:
                c = text[i]
                if c == '\\':
                    if i + 1 >= n:
                        raise KicadParseError(f'unterminated escape at line {line} column {column}')
                    nxt = text[i + 1]
                    mapping = {'n': '\n', 'r': '\r', 't': '\t', '"': '"', '\\': '\\'}
                    parts.append(mapping.get(nxt, nxt))
                    i += 2
                    column += 2
                elif c == '"':
                    i += 1
                    column += 1
                    break
                else:
                    parts.append(c)
                    if c == '\n':
                        line += 1
                        column = 1
                    else:
                        column += 1
                    i += 1
            else:
                raise KicadParseError(f'unterminated string at line {start_line} column {start_col}')
            tokens.append(_Token(''.join(parts), start_line, start_col, quoted=True))
            continue
        start = i
        start_col = column
        while i < n and text[i] not in ' \t\r\n()"':
            i += 1
            column += 1
        tokens.append(_Token(text[start:i], line, start_col))
    return tokens


def parse_sexpr(text: str) -> List[Any]:
    '''Parse an S-expression document into nested Python lists.

    Atoms are returned as strings.  Strings are unquoted.  The top level is
    always a list of expressions.
    '''
    tokens = _tokenize(text)
    stack: List[List[Any]] = [[]]
    for tok in tokens:
        if tok.value == '(':
            stack.append([])
        elif tok.value == ')':
            if len(stack) == 1:
                raise KicadParseError(f'unexpected ")" at line {tok.line} column {tok.column}')
            node = stack.pop()
            stack[-1].append(node)
        else:
            stack[-1].append(tok.value)
    if len(stack) != 1:
        raise KicadParseError('unbalanced parentheses: missing ")"')
    return stack[0]


def _children(node: Sequence[Any], tag: str) -> List[List[Any]]:
    return [ch for ch in node[1:] if isinstance(ch, list) and ch and ch[0] == tag]


def _first(node: Sequence[Any], tag: str) -> Optional[List[Any]]:
    for ch in node[1:]:
        if isinstance(ch, list) and ch and ch[0] == tag:
            return ch
    return None


def _atom(node: Sequence[Any], tag: str, default: Optional[str] = None) -> Optional[str]:
    child = _first(node, tag)
    if child is None or len(child) < 2 or isinstance(child[1], list):
        return default
    return str(child[1])


def _num(node: Sequence[Any], tag: str, default: Optional[float] = None) -> Optional[float]:
    value = _atom(node, tag)
    if value is None:
        return default
    try:
        return float(value)
    except ValueError:
        return default


def _num_at(node: Optional[Sequence[Any]], index: int, default: Optional[float] = None) -> Optional[float]:
    if node is None:
        return default
    try:
        value = node[index]
    except IndexError:
        return default
    if isinstance(value, list):
        return default
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


# ---------------------------------------------------------------- model

@dataclass
class Pin:
    number: str
    name: str
    type: str
    x: float
    y: float
    net: Optional[str] = None


@dataclass
class Symbol:
    lib_id: str
    reference: str
    value: str
    footprint: str
    x: float
    y: float
    angle: float
    mirror: Optional[str]
    unit: int = 1
    properties: Dict[str, str] = field(default_factory=dict)
    pins: List[Pin] = field(default_factory=list)
    # Provenance: '/' for the root sheet, '/SubSheet/...' for nested pages.
    sheet_path: str = '/'
    # Populated from (dnp yes), (in_bom no), a DNP property, or a DNP/DNI/NM
    # token in Value/Footprint.  ``dnp_source`` names the evidence found.
    is_dnp: bool = False
    dnp_source: Optional[str] = None
    # (path, reference) pairs from a KiCad 7+ (instances ...) block.  Used to
    # resolve per-sheet-instance reference designators for reused child sheets.
    instances: List[Tuple[str, str]] = field(default_factory=list)


@dataclass
class Wire:
    x1: float
    y1: float
    x2: float
    y2: float


@dataclass
class Label:
    text: str
    x: float
    y: float
    kind: str  # 'label' | 'global_label' | 'hierarchical_label'
    # Final net name after hierarchical scoping.  ``None`` for a single flat
    # sheet, where ``text`` is already the net name.
    net: Optional[str] = None


@dataclass
class Schematic:
    path: Path
    version: Optional[str]
    generator: Optional[str]
    symbols: List[Symbol]
    wires: List[Wire]
    labels: List[Label]
    junctions: List[Tuple[float, float]]
    power_nets: Dict[str, float]
    # Multi-page awareness.  Single-sheet callers keep the defaults.
    sheet_count: int = 1
    hierarchy_notes: List[str] = field(default_factory=list)
    sheets: List[Any] = field(default_factory=list)
    is_hierarchical: bool = False

    @property
    def components(self) -> List[Symbol]:
        return [s for s in self.symbols if not s.reference.startswith('#')]


def _lib_pins(lib_symbol: Sequence[Any], unit: int = 1) -> List[Tuple[str, str, str, float, float]]:
    '''Return (number, name, type, x, y) for pins of one symbol unit.'''
    pins: List[Tuple[str, str, str, float, float]] = []
    # Pins live in nested unit/style sub-symbols such as NAME_0_1 / NAME_1_1.
    for child in lib_symbol[1:]:
        if not (isinstance(child, list) and child and child[0] == 'symbol'):
            continue
        child_unit = 0
        if len(child) > 1 and isinstance(child[1], str):
            match = re.search(r'_(\d+)_(\d+)$', child[1])
            if match:
                child_unit = int(match.group(1))
        if child_unit not in (0, unit):
            continue
        for pin in _children(child, 'pin'):
            if len(pin) < 3 or isinstance(pin[2], list):
                continue
            number = _atom(pin, 'number', '') or ''
            name = _atom(pin, 'name', '') or ''
            at = _first(pin, 'at')
            px = _num_at(at, 1, 0.0) if at else 0.0
            py = _num_at(at, 2, 0.0) if at else 0.0
            pins.append((number, name, str(pin[1]), px or 0.0, py or 0.0))
    # Deduplicate pins with the same number (alternate body styles repeat them).
    seen: Dict[str, Tuple[str, str, str, float, float]] = {}
    for item in pins:
        seen.setdefault(item[0], item)
    return list(seen.values())


def _transform(dx: float, dy: float, angle: float, mirror: Optional[str]) -> Tuple[float, float]:
    # KiCad library symbols use a Y-up coordinate system; schematics are Y-down.
    dy = -dy
    if mirror == 'x':
        dy = -dy
    elif mirror == 'y':
        dx = -dx
    rad = math.radians(angle)
    cos_a, sin_a = math.cos(rad), math.sin(rad)
    # Screen coordinates are Y-down, so a positive KiCad angle (CCW on screen)
    # needs the opposite sign from a textbook Y-up rotation matrix.
    return dx * cos_a + dy * sin_a, -dx * sin_a + dy * cos_a


# A voltage written the way schematics write it: 3V3, 3.3V, 5V0, 18V, 1V8.
_VOLT_TOKEN_RE = re.compile(r'(\d+)(?:\.(\d+))?V(\d+)?')

# A supply prefix in front of the voltage: VDD_3V3, P3V3, VCC_12V, VBUS_5V0.
_RAIL_PREFIX_RE = re.compile(r'(?:P|V(?:DD|CC|BUS|IN|DDA|CCA|BAT|IO|AA)\d*_|VBUS_)')

def _rail_suffix_pattern() -> str:
    tokens = (
        r'(?:A|ANALOG|D|DIGITAL|INT|INTERNAL|IO|MCU|CPU|DDR|SENSOR|SENS|AUD|AUDIO|'
        r'USB|RTC|LCD|SD|RAIL|OUT|IN|LDO|BAT|SYS|LOGIC|ESP|SW|SWITCHED|REG|MAIN|CORE|'
        r'PERIPH|RF|WIFI|LED|MOTOR|CART|EXT|AUX|BUS|DISP|OLED|CAM|GPS|BLE|CAN|ETH|'
        r'BUCK|BOOST|FILT|CLEAN|STBY|AON|ALWAYS|PWR|SUP|SUPPLY|BOARD|CARD|MOD|MODULE|'
        r'FLASH|MEM|AMP|SPK|MIC|TOUCH|KEY|FAN|SERVO|STEP|VA|VD)'
    )
    return rf'(?:(?:A|D|IO)(?:_{tokens}\d*)*|(?:_{tokens}\d*)+)'


# A suffix after the voltage that keeps it a rail: +3.0VA, 3V3_INT, 5V_USB, +3V3_ESP.
_RAIL_SUFFIX_RE = re.compile(_rail_suffix_pattern())

# A net named after a signal is not a rail, whatever number it carries.
# `SDA_3V3` is an I2C line in a 3.3 V domain, not a 3.3 V supply; reading it
# as one would make every I2C pull-up look like it goes to the wrong rail.
_SIGNAL_WORDS_RE = re.compile(
    r'(?<![A-Z])(?:SDA|SCL|MOSI|MISO|SCK|CS|CLK|TRIG|EN|OE|IRQ|NMI|RESET|RST|TX|RX|'
    r'ADC|DAC|PWM|UART|PG|PGOOD|FAULT|DET|STAT|SEL|CTRL|DRV|GATE|SHDN|MON|FB|SENSE|SNS|DIV|'
    r'DIN|DOUT|AIN|AOUT|SDIN|SDOUT|SIN|SOUT|CC[12]|D[+-]\d|IO\d+|GPIO\d*|NTC|THERM)(?![A-Z])'
)


def _voltage_token(text: str) -> Optional[float]:
    """Voltage from `3V3`, `3.3V`, `5V0`, `18V`, `1V8`. None if the text is not one."""
    m = _VOLT_TOKEN_RE.fullmatch(text)
    if not m:
        return None
    whole, frac, dec = m.group(1), m.group(2), m.group(3)
    if frac is not None:                       # 3.3V
        return float(f'{whole}.{frac}')
    if dec is not None:                        # 3V3, 1V8, 5V0
        return float(f'{whole}.{dec}')
    return float(whole)                       # 5V, 12V


def _power_voltage(name: str) -> Optional[float]:
    """Infer a rail voltage from a KiCad net name.

    Returns None when the name carries no voltage. A wrong voltage turns into a
    false SMOKE on a correct board, so names such as `VCC` or `VDDH` stay
    unknown rather than guessed.

    Recognised: `3V3`, `+5V`, `18V`, `v33`, `VDD_3V3`, `P3V3`, `+3.0VA`,
    `3V3_INT`.  Not recognised: `SDA_3V3`, `3V3_EN`, `VCC`, `VDDH`.
    """
    if not name:
        return None
    stripped = name.strip().replace('−', '-')
    # `v33`, `v50`: a lowercase v with two digits is 3.3 V and 5.0 V, the way
    # nyan-keys writes its rails. An uppercase `V24` is 24 V on boards that name
    # rails V48P / V35P, so it is not read at all. `v12` is not read either: it
    # is 1.2 V on nyan-keys and 12 V elsewhere, and the name cannot tell.
    m = re.fullmatch(r'\+?v([2-9])(\d)', stripped)
    if m:
        return float(f'{m.group(1)}.{m.group(2)}')
    upper = stripped.upper().lstrip('+')
    aliases = {
        'GND': 0.0, 'GNDA': 0.0, 'GNDD': 0.0, '0V': 0.0,
        'VBUS': 5.0, 'VUSB': 5.0, 'VCC5': 5.0, '5V0': 5.0,
        'VCC3': 3.3, 'VCC33': 3.3, '3V3': 3.3, '3V0': 3.0,
        'VCC1': 1.0, '1V8': 1.8, '1V2': 1.2, '2V5': 2.5,
    }
    if upper in aliases:
        return aliases[upper]
    if _SIGNAL_WORDS_RE.search(upper):
        return None
    voltage = _voltage_token(upper)
    if voltage is not None:
        return voltage
    prefix = _RAIL_PREFIX_RE.match(upper)
    rest = upper[prefix.end():] if prefix else upper
    for width in range(len(rest), 0, -1):
        voltage = _voltage_token(rest[:width])
        if voltage is None:
            continue
        tail = rest[width:]
        if not tail or _RAIL_SUFFIX_RE.fullmatch(tail):
            return voltage
    return None


# ---------------------------------------------------------------- sheet blocks

@dataclass
class SheetPin:
    '''A hierarchical pin declared on a ``(sheet ...)`` block.'''
    name: str
    direction: str
    x: float
    y: float
    angle: float = 0.0


@dataclass
class SheetBlock:
    '''One ``(sheet ...)`` instance in a parent schematic.'''
    name: str
    filename: str
    uuid: str
    x: float
    y: float
    pins: List[SheetPin] = field(default_factory=list)


@dataclass
class ParsedSheet:
    '''Everything one ``.kicad_sch`` file contains, before net assignment.'''
    path: Path
    version: Optional[str]
    generator: Optional[str]
    uuid: Optional[str]
    symbols: List[Symbol]
    wires: List[Wire]
    labels: List[Label]
    junctions: List[Tuple[float, float]]
    power_nets: Dict[str, float]
    sheets: List[SheetBlock]
    has_bus: bool
    notes: List[str]


# DNP/DNI/NM as standalone tokens (not the NM in NMOS or a part number run).
_DNP_TOKEN_RE = re.compile(r'(?<![A-Za-z0-9])(?:DNP|DNI|NM)(?![A-Za-z0-9])', re.IGNORECASE)
_DNP_TRUE = {'1', 'yes', 'true', 'y', 'dnp', 'dni'}


def _detect_dnp(node: Sequence[Any], properties: Dict[str, str],
                value: str, footprint: str) -> Tuple[bool, Optional[str]]:
    '''Return ``(is_dnp, source)`` using the evidence a schematic carries.'''
    dnp_node = _first(node, 'dnp')
    if dnp_node is not None:
        # ``(dnp yes)`` always means DNP; a bare ``(dnp)`` is treated the same.
        if len(dnp_node) < 2 or isinstance(dnp_node[1], list):
            return True, 'dnp'
        if str(dnp_node[1]).strip().lower() in _DNP_TRUE:
            return True, 'dnp'
    for key, prop_value in properties.items():
        if re.sub(r'[^a-z]', '', key.lower()) == 'dnp':
            if str(prop_value).strip().lower() in _DNP_TRUE:
                return True, 'property'
    in_bom = _atom(node, 'in_bom')
    if in_bom is not None and in_bom.strip().lower() == 'no':
        return True, 'in_bom'
    if value and _DNP_TOKEN_RE.search(value):
        return True, 'value'
    if footprint and _DNP_TOKEN_RE.search(footprint):
        return True, 'footprint'
    return False, None


def _symbol_instances(node: Sequence[Any]) -> List[Tuple[str, str]]:
    '''Extract (instance path, reference) pairs from ``(instances ...)``.'''
    entries: List[Tuple[str, str]] = []
    inst_node = _first(node, 'instances')
    if inst_node is None:
        return entries
    for project in _children(inst_node, 'project'):
        for path_node in _children(project, 'path'):
            if len(path_node) < 2 or not isinstance(path_node[1], str):
                continue
            reference = _atom(path_node, 'reference')
            if reference is None:
                continue
            entries.append((path_node[1], reference))
    return entries


def _lib_symbol_properties(lib_symbol: Optional[Sequence[Any]]) -> Dict[str, str]:
    props: Dict[str, str] = {}
    if lib_symbol is None:
        return props
    for prop in _children(lib_symbol, 'property'):
        if len(prop) > 2 and isinstance(prop[1], str) and isinstance(prop[2], str):
            props[prop[1]] = prop[2]
    return props


def _sub_symbol_key(name: str) -> str:
    match = re.search(r'_(\d+)_(\d+)$', name)
    return f'{match.group(1)}_{match.group(2)}' if match else name


def _find_lib_symbol(name: str, lib_symbols: Dict[str, Sequence[Any]],
                     prefer_lib: Optional[str] = None) -> Optional[str]:
    if name in lib_symbols:
        return name
    # ``(extends "LM2904")`` names the parent without its library prefix.
    short = name.split(':', 1)[-1].lower()
    matches = [key for key in lib_symbols if key.split(':', 1)[-1].lower() == short]
    if len(matches) == 1:
        return matches[0]
    if matches:
        if prefer_lib and ':' not in name:
            pref = f'{prefer_lib}:{short}'.lower()
            for key in matches:
                if key.lower() == pref:
                    return key
        return sorted(matches)[0]
    return None


def _merge_sub_symbol(parent: Sequence[Any], child: Sequence[Any]) -> List[Any]:
    '''Merge one parent/child sub-symbol, with child pins overriding by number.'''
    merged: List[Any] = [child[0]]
    parent_pins: Dict[str, List[Any]] = {}
    child_pins: Dict[str, List[Any]] = {}
    for item in parent[1:]:
        if isinstance(item, list) and item and item[0] == 'pin':
            parent_pins[_atom(item, 'number', '') or ''] = item
        else:
            merged.append(item)
    for item in child[1:]:
        if isinstance(item, list) and item and item[0] == 'pin':
            child_pins[_atom(item, 'number', '') or ''] = item
        else:
            merged.append(item)
    pins = dict(parent_pins)
    pins.update(child_pins)
    merged.extend(pins.values())
    return merged


def _merge_lib_symbol(child: Sequence[Any], parent: Sequence[Any],
                      parent_props: Dict[str, str]) -> Tuple[List[Any], Dict[str, str]]:
    '''Merge a derived symbol over its parent's sub-symbols and properties.'''
    child_props = _lib_symbol_properties(child)
    props = dict(parent_props)
    props.update(child_props)
    prop_nodes: Dict[str, List[Any]] = {}
    for source in (parent, child):
        for prop in _children(source, 'property'):
            if len(prop) > 2 and isinstance(prop[1], str):
                prop_nodes[prop[1]] = prop
    attrs: Dict[str, List[Any]] = {}
    parent_subs: Dict[str, List[Any]] = {}
    child_subs: Dict[str, List[Any]] = {}
    for source, target in ((parent, parent_subs), (child, child_subs)):
        for item in source[1:]:
            if not isinstance(item, list) or not item:
                continue
            tag = item[0]
            if tag in ('property', 'extends'):
                continue
            if tag == 'symbol' and len(item) > 1 and isinstance(item[1], str):
                target[_sub_symbol_key(item[1])] = item
            else:
                attrs[tag] = item
    subs: Dict[str, List[Any]] = dict(parent_subs)
    for key, child_sub in child_subs.items():
        if key in parent_subs:
            subs[key] = _merge_sub_symbol(parent_subs[key], child_sub)
        else:
            subs[key] = child_sub
    merged: List[Any] = [child[0]]
    merged.extend(attrs.values())
    merged.extend(prop_nodes.values())
    merged.extend(subs.values())
    return merged, props


def _resolve_lib_symbols(lib_symbols: Dict[str, Sequence[Any]],
                         notes: List[str]) -> Dict[str, Tuple[List[Any], Dict[str, str]]]:
    '''Resolve ``(extends "Parent")`` chains into self-contained symbols.'''
    cache: Dict[str, Tuple[List[Any], Dict[str, str]]] = {}

    def resolve(name: str, stack: Tuple[str, ...],
                prefer_lib: Optional[str] = None) -> Optional[Tuple[List[Any], Dict[str, str]]]:
        if name in cache:
            return cache[name]
        key = _find_lib_symbol(name, lib_symbols, prefer_lib=prefer_lib)
        node = lib_symbols.get(key) if key is not None else None
        if node is None:
            return None
        assert key is not None
        if key in stack:
            notes.append(f'UNSUPPORTED_EXTENDS: cycle in extends chain at {key!r}; parent ignored')
            result = (list(node), _lib_symbol_properties(node))
            cache[key] = result
            return result
        extends = _atom(node, 'extends')
        if extends is None:
            result = (list(node), _lib_symbol_properties(node))
            cache[key] = result
            return result
        lib_prefix = key.split(':', 1)[0] if ':' in key else prefer_lib
        parent = resolve(extends, stack + (key,), prefer_lib=lib_prefix)
        if parent is None:
            notes.append(f'UNSUPPORTED_EXTENDS: {key!r} extends unknown symbol {extends!r}; parent ignored')
            result = (list(node), _lib_symbol_properties(node))
            cache[key] = result
            return result
        parent_node, parent_props = parent
        merged, props = _merge_lib_symbol(node, parent_node, parent_props)
        result = (merged, props)
        cache[key] = result
        return result

    out: Dict[str, Tuple[List[Any], Dict[str, str]]] = {}
    for name in lib_symbols:
        resolved = resolve(name, ())
        if resolved is not None:
            out[name] = resolved
    return out


def _parse_sheet_blocks(root: Sequence[Any]) -> List[SheetBlock]:
    blocks: List[SheetBlock] = []
    for node in _children(root, 'sheet'):
        properties: Dict[str, str] = {}
        for prop in _children(node, 'property'):
            if len(prop) > 2 and isinstance(prop[1], str) and isinstance(prop[2], str):
                properties[re.sub(r'[^a-z]', '', prop[1].lower())] = prop[2]
        name = properties.get('sheetname', '')
        filename = properties.get('sheetfile', '')
        at = _first(node, 'at')
        x = _num_at(at, 1, 0.0) or 0.0
        y = _num_at(at, 2, 0.0) or 0.0
        pins: List[SheetPin] = []
        for pin_node in _children(node, 'pin'):
            if len(pin_node) < 2 or not isinstance(pin_node[1], str):
                continue
            direction = pin_node[2] if len(pin_node) > 2 and isinstance(pin_node[2], str) else ''
            pin_at = _first(pin_node, 'at')
            pins.append(SheetPin(
                pin_node[1],
                direction,
                _num_at(pin_at, 1, 0.0) or 0.0,
                _num_at(pin_at, 2, 0.0) or 0.0,
                _num_at(pin_at, 3, 0.0) or 0.0,
            ))
        blocks.append(SheetBlock(
            name=name,
            filename=filename,
            uuid=_atom(node, 'uuid') or '',
            x=x,
            y=y,
            pins=pins,
        ))
    return blocks


def _parse_sheet_file(path: Any) -> ParsedSheet:
    '''Parse one ``.kicad_sch`` file into a :class:`ParsedSheet`.'''
    p = Path(path)
    try:
        text = p.read_text(encoding='utf-8')
    except UnicodeDecodeError as exc:
        raise KicadParseError(f'{p}: file is not valid UTF-8 ({exc.reason})') from exc
    if text.startswith(BOM):
        text = text[1:]
    if not text.strip():
        raise KicadParseError(f'{p}: empty schematic file')
    try:
        root_list = parse_sexpr(text)
    except KicadParseError as exc:
        raise KicadParseError(f'{p}: {exc}') from exc
    if not root_list or not isinstance(root_list[0], list) or not root_list[0]:
        raise KicadParseError(f'{p}: not an S-expression document')
    root = root_list[0]
    if root[0] != 'kicad_sch':
        # Never repr an arbitrary parsed subtree: deeply nested input can
        # exhaust Python's repr recursion limit while building the error.
        got = repr(root[0]) if isinstance(root[0], str) else f'<{type(root[0]).__name__}>'
        raise KicadParseError(f'{p}: expected a kicad_sch root, got {got}')

    notes: List[str] = []
    lib_symbols: Dict[str, Sequence[Any]] = {}
    lib_block = _first(root, 'lib_symbols')
    if lib_block is not None:
        for sym in _children(lib_block, 'symbol'):
            if len(sym) > 1 and isinstance(sym[1], str):
                lib_symbols[sym[1]] = sym
    resolved_lib = _resolve_lib_symbols(lib_symbols, notes)

    symbols: List[Symbol] = []
    power_nets: Dict[str, float] = {}
    for node in _children(root, 'symbol'):
        lib_id = _atom(node, 'lib_id')
        if lib_id is None:
            continue
        at = _first(node, 'at')
        if at is None:
            # A symbol without a placement has no usable geometry.
            continue
        x = _num_at(at, 1, 0.0) or 0.0
        y = _num_at(at, 2, 0.0) or 0.0
        angle = _num_at(at, 3, 0.0) or 0.0
        mirror = _atom(node, 'mirror')
        unit_value = _num(node, 'unit')
        unit = int(unit_value) if unit_value is not None else 1
        properties: Dict[str, str] = {}
        for prop in _children(node, 'property'):
            if len(prop) > 2 and isinstance(prop[1], str) and isinstance(prop[2], str):
                properties[prop[1]] = prop[2]
        reference = properties.get('Reference', '')
        value = properties.get('Value', '')
        footprint = properties.get('Footprint', '')
        lib_entry = resolved_lib.get(lib_id)
        lib_node: Optional[Sequence[Any]] = None
        lib_props: Dict[str, str] = {}
        if lib_entry is not None:
            lib_node, lib_props = lib_entry
        else:
            # Tolerate a symbol only reachable through a suffix match.
            key = _find_lib_symbol(lib_id, lib_symbols)
            if key is not None and key in resolved_lib:
                lib_node, lib_props = resolved_lib[key]
        if not value and lib_props:
            value = lib_props.get('Value', '')
        if not footprint and lib_props:
            footprint = lib_props.get('Footprint', '')
        pins: List[Pin] = []
        if lib_node:
            for number, name, ptype, px, py in _lib_pins(lib_node, unit):
                dx, dy = _transform(px, py, angle, mirror)
                pins.append(Pin(number, name, ptype, round(x + dx, 4), round(y + dy, 4)))
        is_dnp, dnp_source = _detect_dnp(node, properties, value, footprint)
        symbol = Symbol(lib_id, reference, value, footprint, x, y, angle, mirror,
                        unit, properties, pins, '/', is_dnp, dnp_source,
                        _symbol_instances(node))
        symbols.append(symbol)
        if _is_power_symbol(symbol):
            voltage = _power_voltage(value or lib_id.split(':', 1)[-1])
            net_name = value or lib_id.split(':', 1)[-1]
            if net_name:
                power_nets[net_name] = voltage if voltage is not None else float('nan')

    wires: List[Wire] = []
    for node in _children(root, 'wire'):
        pts = _first(node, 'pts')
        if pts is None:
            continue
        xy = _children(pts, 'xy')
        if len(xy) < 2:
            continue
        x1 = _num_at(xy[0], 1)
        y1 = _num_at(xy[0], 2)
        x2 = _num_at(xy[1], 1)
        y2 = _num_at(xy[1], 2)
        if x1 is not None and y1 is not None and x2 is not None and y2 is not None:
            wires.append(Wire(float(x1), float(y1), float(x2), float(y2)))

    labels: List[Label] = []
    for tag in ('label', 'global_label', 'hierarchical_label'):
        for node in _children(root, tag):
            if len(node) < 2 or not isinstance(node[1], str):
                continue
            at = _first(node, 'at')
            lx = _num_at(at, 1)
            ly = _num_at(at, 2)
            if lx is None or ly is None:
                continue
            labels.append(Label(node[1], float(lx), float(ly), tag))

    junctions: List[Tuple[float, float]] = []
    for node in _children(root, 'junction'):
        at = _first(node, 'at')
        jx = _num_at(at, 1)
        jy = _num_at(at, 2)
        if jx is not None and jy is not None:
            junctions.append((float(jx), float(jy)))

    version = _atom(root, 'version')
    generator = _atom(root, 'generator')
    uuid = _atom(root, 'uuid')
    has_bus = bool(_children(root, 'bus') or _children(root, 'bus_entry'))
    return ParsedSheet(
        path=p,
        version=version,
        generator=generator,
        uuid=uuid,
        symbols=symbols,
        wires=wires,
        labels=labels,
        junctions=junctions,
        power_nets=power_nets,
        sheets=_parse_sheet_blocks(root),
        has_bus=has_bus,
        notes=notes,
    )


def _build_flat_schematic(parsed: ParsedSheet) -> Schematic:
    sch = Schematic(
        parsed.path,
        parsed.version,
        parsed.generator,
        parsed.symbols,
        parsed.wires,
        parsed.labels,
        parsed.junctions,
        parsed.power_nets,
        hierarchy_notes=list(parsed.notes),
    )
    _assign_nets(sch)
    return sch


def load_schematic(path: Any) -> Schematic:
    '''Load a `.kicad_sch` file and return the extracted schematic model.

    When the file contains ``(sheet ...)`` blocks the whole hierarchy is
    loaded: each child file is parsed relative to its parent, child reference
    designators are resolved per sheet instance, and nets are merged with
    KiCad's scoping rules.  Flat single-sheet files take the exact same path
    as before.
    '''
    parsed = _parse_sheet_file(path)
    if parsed.sheets:
        from .parsers.kicad_sch import build_hierarchical_schematic
        return build_hierarchical_schematic(parsed, _parse_sheet_file)
    return _build_flat_schematic(parsed)


# ---------------------------------------------------------------- connectivity

def _key(x: float, y: float) -> Tuple[float, float]:
    return round(x, 3), round(y, 3)


def _on_segment(px: float, py: float, wire: Wire) -> bool:
    vx = wire.x2 - wire.x1
    vy = wire.y2 - wire.y1
    length2 = vx * vx + vy * vy
    if length2 <= _EPS * _EPS:
        return abs(px - wire.x1) <= _EPS and abs(py - wire.y1) <= _EPS
    wx = px - wire.x1
    wy = py - wire.y1
    # Perpendicular distance from the point to the infinite line.
    if abs(wx * vy - wy * vx) > _EPS * math.sqrt(length2):
        return False
    t = (wx * vx + wy * vy) / length2
    return -_EPS <= t <= 1.0 + _EPS


def _wire_lookup(wires: List[Wire]):
    '''Return a function mapping a point to candidate wires near its cell.

    Connectivity checking is conceptually O(points x wires); a tiny uniform
    grid keeps large flat schematics fast without changing the result.
    '''
    if not wires:
        return lambda x, y: ()

    for w in wires:
        if not (math.isfinite(w.x1) and math.isfinite(w.y1)
                and math.isfinite(w.x2) and math.isfinite(w.y2)):
            raise InputError('schematic contains non-finite wire coordinates')
    min_x = min(min(w.x1, w.x2) for w in wires)
    max_x = max(max(w.x1, w.x2) for w in wires)
    min_y = min(min(w.y1, w.y2) for w in wires)
    max_y = max(max(w.y1, w.y2) for w in wires)
    span = max(max_x - min_x, max_y - min_y, 1.0)
    cell = max(span / 256.0, 1e-3)

    grid: Dict[Tuple[int, int], List[Wire]] = {}
    for wire in wires:
        x0, x1 = sorted((wire.x1, wire.x2))
        y0, y1 = sorted((wire.y1, wire.y2))
        ix0, ix1 = math.floor(x0 / cell), math.floor(x1 / cell)
        iy0, iy1 = math.floor(y0 / cell), math.floor(y1 / cell)
        for ix in range(ix0, ix1 + 1):
            for iy in range(iy0, iy1 + 1):
                grid.setdefault((ix, iy), []).append(wire)

    def lookup(x: float, y: float):
        if not (math.isfinite(x) and math.isfinite(y)):
            return ()
        return grid.get((math.floor(x / cell), math.floor(y / cell)), ())

    return lookup


class _UnionFind:
    def __init__(self) -> None:
        self.parent: Dict[Tuple[float, float], Tuple[float, float]] = {}

    def add(self, key: Tuple[float, float]) -> None:
        self.parent.setdefault(key, key)

    def find(self, key: Tuple[float, float]) -> Tuple[float, float]:
        self.add(key)
        root = key
        while self.parent[root] != root:
            root = self.parent[root]
        while self.parent[key] != root:
            nxt = self.parent[key]
            self.parent[key] = root
            key = nxt
        return root

    def union(self, a: Tuple[float, float], b: Tuple[float, float]) -> None:
        ra, rb = self.find(a), self.find(b)
        if ra != rb:
            self.parent[rb] = ra


def _is_power_symbol(sym: Symbol) -> bool:
    '''True for a symbol that names a net, such as power:GND or power:+5V.

    PWR_FLAG is excluded. It only tells KiCad's ERC that a net is driven; it
    carries no net name. Every PWR_FLAG on a sheet shares the value
    ``PWR_FLAG``, so treating that value as a net name merges every flagged
    net into one. On a real board that reported VBUS and +5V pins as GND.
    '''
    if sym.lib_id == 'power:PWR_FLAG' or sym.value == 'PWR_FLAG':
        return False
    if sym.lib_id.startswith('power:') or sym.reference.startswith('#PWR'):
        return True
    # Eagle/Altium imports name power symbols like ``#+3V07`` with value ``+3V3``.
    if sym.reference.startswith('#') and not sym.reference.startswith('#FLG'):
        candidate = sym.value or sym.lib_id.split(':', 1)[-1]
        if _power_voltage(candidate) is not None:
            return True
    return False


def _assign_nets(sch: Schematic) -> None:
    uf = _UnionFind()
    all_points: List[Tuple[float, float]] = []
    for wire in sch.wires:
        a = _key(wire.x1, wire.y1)
        b = _key(wire.x2, wire.y2)
        uf.union(a, b)
        all_points.extend((a, b))
    for sym in sch.symbols:
        for pin in sym.pins:
            key = _key(pin.x, pin.y)
            uf.add(key)
            all_points.append(key)
    for label in sch.labels:
        key = _key(label.x, label.y)
        uf.add(key)
        all_points.append(key)
    for jx, jy in sch.junctions:
        key = _key(jx, jy)
        uf.add(key)
        all_points.append(key)

    # Any point that sits on a wire segment belongs to that wire's net.
    candidates = _wire_lookup(sch.wires)
    for key in set(all_points):
        for wire in candidates(key[0], key[1]):
            if _on_segment(key[0], key[1], wire):
                uf.union(key, _key(wire.x1, wire.y1))
                uf.union(key, _key(wire.x2, wire.y2))

    # Merge same-named nets: power symbols connect globally, and labels with
    # the same text on one sheet are the same net.
    name_roots: Dict[str, Tuple[float, float]] = {}
    for sym in sch.symbols:
        if not _is_power_symbol(sym):
            continue
        net_name = sym.value or sym.lib_id.split(':', 1)[-1]
        if not net_name or not sym.pins:
            continue
        root = uf.find(_key(sym.pins[0].x, sym.pins[0].y))
        if net_name in name_roots:
            uf.union(name_roots[net_name], root)
        else:
            name_roots[net_name] = root
    for label in sch.labels:
        root = uf.find(_key(label.x, label.y))
        if label.text in name_roots:
            uf.union(name_roots[label.text], root)
        else:
            name_roots[label.text] = root

    # Choose a display name per net root: power name first, then global, then local.
    root_names: Dict[Tuple[float, float], List[Tuple[int, str]]] = {}
    for sym in sch.symbols:
        if not _is_power_symbol(sym):
            continue
        net_name = sym.value or sym.lib_id.split(':', 1)[-1]
        if net_name and sym.pins:
            root = uf.find(_key(sym.pins[0].x, sym.pins[0].y))
            root_names.setdefault(root, []).append((0, net_name))
    for label in sch.labels:
        root = uf.find(_key(label.x, label.y))
        priority = 1 if label.kind == 'global_label' else 2
        root_names.setdefault(root, []).append((priority, label.text))

    names: Dict[Tuple[float, float], str] = {}
    used: Dict[str, int] = {}
    for root in {uf.find(k) for k in all_points}:
        candidates = root_names.get(root, [])
        if candidates:
            candidates.sort()
            names[root] = candidates[0][1]
        else:
            base = f'N${len(names) + 1}'
            names[root] = base
        used[names[root]] = used.get(names[root], 0) + 1

    for sym in sch.symbols:
        for pin in sym.pins:
            pin.net = names[uf.find(_key(pin.x, pin.y))]


# ---------------------------------------------------------------- value parsing

_RES_RE = re.compile(r'^(\d+)(?:\.(\d+))?([KMR]?)(\d*)(R?)$')


def parse_resistance(value: str) -> Optional[float]:
    '''Parse common schematic resistor values: 10k, 4k7, 5.1k, 22k1R, 0R.'''
    if not value:
        return None
    token = value.strip().split()[0].replace('Ω', 'R').replace('ω', 'R').upper()
    if token.endswith('%'):
        token = token[:-1]
    m = _RES_RE.match(token)
    if not m:
        return None
    whole, frac, unit, tail, r_mark = m.groups()
    if frac is not None:
        number = float(f'{whole}.{frac}')
        if unit:
            number *= {'K': 1e3, 'M': 1e6, 'R': 1.0}[unit]
    elif unit in ('K', 'M'):
        number = float(whole) * {'K': 1e3, 'M': 1e6}[unit]
        if tail:
            number += float(f'0.{tail}') * {'K': 1e3, 'M': 1e6}[unit]
    elif unit == 'R' or r_mark:
        number = float(whole)
        if tail:
            number += float(f'0.{tail}')
    else:
        number = float(whole)
    return number


# A number as written on a capacitor: 100, 4.7, .1
_CAP_NUM = r'(\d+(?:\.\d+)?|\.\d+)'
# Groups: 1 number, 2 unit letter, 3 optional F, 4 optional decimal digit (4u7).
_CAP_UNIT = r'(P|N|U|µ|Μ|M|F)(F?)'
_CAP_RE2 = re.compile(_CAP_NUM + r'\s*' + _CAP_UNIT + r'(\d)?', re.IGNORECASE)

# The rating follows the value, separated by `-`, a space or `/`: 220u-63V, 47uF 25V, 22pF/50V, 25VDC, 1kV, 275VAC.
_VOLT_TAIL_RE = re.compile(
    r'[-\s/]+(\d+(?:\.\d+)?)\s*(?:(k)V|V(\d)?)(?:DC|AC)?(?![\dA-Za-z])',
    re.IGNORECASE,
)
# Unchanged from the first version: the first voltage anywhere in the field.
_VOLT_RE = re.compile(
    r'(?<![A-Za-z])(\d+(?:\.\d+)?)\s*(?:(k)V|V(\d)?)(?:DC|AC)?(?![\dA-Za-z])',
    re.IGNORECASE,
)
# Every voltage in the field, to notice a field that states more than one.
_ANY_VOLT_RE = re.compile(
    r'(?<![A-Za-z])(\d+(?:\.\d+)?)\s*(?:(k)V|V(\d)?)(?:DC|AC)?(?![\dA-Za-z])',
    re.IGNORECASE,
)


def _tail_volts(m) -> float:
    if m.group(2):
        return float(m.group(1)) * 1000.0
    return float(f'{m.group(1)}.{m.group(3)}') if m.group(3) else float(m.group(1))


# A digit that follows a letter belongs to a part code or a dielectric: the
# `5U` in `Z5U`, the `04M` in `104M`. It is not a capacitance.
_LETTER_BEFORE = re.compile(r'[A-Za-z]$')


def parse_capacitance_uf(value: str) -> Optional[float]:
    if not value:
        return None
    for m in _CAP_RE2.finditer(value):
        if m.start() > 0 and _LETTER_BEFORE.match(value[m.start() - 1]):
            continue
        unit = m.group(2).upper().replace('Μ', 'U').replace('µ', 'U')
        # `m` must carry the F: `1mF` is 1000 uF. A bare `104M` is a part code
        # (100 nF, 20 %) and no capacitor on the corpus writes milli- without the F.
        if unit == 'M' and not m.group(3):
            continue
        # `mF` on a schematic means millifarad: scaled like microfarad x 1000.
        scale = {'P': 1e-6, 'N': 1e-3, 'U': 1.0, 'M': 1e3, 'F': 1e6}[unit]
        number = float(m.group(1))
        if m.group(4):
            number += int(m.group(4)) / 10.0
        return number * scale
    return None



def parse_voltage_rating(value: str) -> Optional[float]:
    if not value:
        return None
    # `4.7uF 2V5-25V` states two voltages and does not say which is the rating.
    # Picking one would be a guess that turns into a false SMOKE, so: unknown.
    volts = [_tail_volts(m) for m in _ANY_VOLT_RE.finditer(value)]
    if len(set(volts)) > 1:
        return None
    # A rating written after the capacitance: 220u-63V, 47uF 25V, 3300u-6V3.
    m = _VOLT_TAIL_RE.search(value)
    if m:
        return _tail_volts(m)
    # Otherwise the first voltage in the field, as before: 50V, 12 V, +3.3V, 1kV 1nF, 6V3.
    m = _VOLT_RE.search(value)
    return _tail_volts(m) if m else None


_LDO_RE = re.compile(
    r'(?i)(AMS1117|LM1117|AP2112|MIC5205|MCP1700|TLV7\d{2,4}|XC6206|SPX3819|HT73\d{2}|'
    r'RT9013|LP2985|LT1963|L78\d{2}|LM317|TPS7A\d*|MAX8510|ADP151|NCP170|SGM2019|'
    r'ME6211|XC6210)'
)


def _looks_like_ldo(sym: Symbol) -> bool:
    if sym.reference.startswith('#'):
        return False
    haystack = f'{sym.lib_id} {sym.value}'
    if 'Regulator_Linear' in sym.lib_id:
        return True
    return bool(_LDO_RE.search(haystack))


def _pin_by_names(sym: Symbol, names: Iterable[str]) -> Optional[Pin]:
    wanted = {n.upper() for n in names}
    for pin in sym.pins:
        if pin.name.upper() in wanted:
            return pin
    return None


def _pin_net(sym: Symbol, names: Iterable[str]) -> Optional[str]:
    pin = _pin_by_names(sym, names)
    return pin.net if pin is not None else None


def _rail_for_net(net: Optional[str], rails: Dict[str, float]) -> Optional[float]:
    if not net:
        return None
    if net in rails:
        return rails[net]
    # Some schematics use local labels such as 3V3 without a power symbol.
    return _power_voltage(net)


def _ldo_voltage_from_value(value: str) -> Optional[float]:
    m = re.search(r'(?:[-/])(\d+\.\d+V?|\d+V\d+|\d+V)$', value.strip(), re.IGNORECASE)
    if not m:
        return None
    token = m.group(1).upper()
    if not token.endswith('V') and 'V' not in token:
        token += 'V'
    volts = _voltage_token(token)
    if volts is None or not (0.5 <= volts <= 60.0):
        return None
    return volts


# ---------------------------------------------------------------- conversion

def _resistor_between(sch: Schematic, net_a: str, net_b: str) -> List[Tuple[str, float]]:
    out: List[Tuple[str, float]] = []
    for sym in sch.components:
        if sym.is_dnp:
            continue
        if not sym.reference.upper().startswith('R'):
            continue
        nets = [p.net for p in sym.pins]
        if len(nets) < 2:
            continue
        pair = {nets[0], nets[1]}
        if pair == {net_a, net_b}:
            value = parse_resistance(sym.value)
            if value is not None:
                out.append((sym.reference, value))
    return out


def _resistor_to_ground(sch: Schematic, net: str, ground_names: Sequence[str]) -> List[Tuple[str, float]]:
    out: List[Tuple[str, float]] = []
    for sym in sch.components:
        if sym.is_dnp:
            continue
        if not sym.reference.upper().startswith('R'):
            continue
        nets = [p.net for p in sym.pins]
        if len(nets) < 2:
            continue
        other = nets[1] if nets[0] == net else nets[0] if nets[1] == net else None
        if other is None:
            continue
        if other in ground_names or other.upper().startswith('GND'):
            value = parse_resistance(sym.value)
            if value is not None:
                out.append((sym.reference, value))
    return out


def _collect_rails(sch: Schematic, notes: List[str]) -> Dict[str, float]:
    rails: Dict[str, float] = {}
    for name, voltage in sch.power_nets.items():
        if name.upper().startswith('GND'):
            continue
        if math.isfinite(voltage):
            rails[name] = voltage
        else:
            notes.append(f'power net {name!r} has no recognisable voltage; add it to rails manually')
    # Local/global labels are often the only source of a rail name on a
    # hierarchical or hand-written sheet (for example a label ``3V3``).
    # ``label.net`` carries the hierarchy-resolved net name when one exists.
    for label in sch.labels:
        net_name = label.net or label.text
        if net_name in rails:
            continue
        voltage = _power_voltage(label.text)
        if voltage is not None and voltage > 0:
            rails[net_name] = voltage
    return rails


def _params_section(params: Dict[str, Any], key: str) -> Dict[str, Any]:
    value = params.get(key)
    if value is None:
        return {}
    if not isinstance(value, dict):
        raise InputError(f'params.{key}: expected a JSON object, got {type(value).__name__}')
    return value


def _params_entry(section: Dict[str, Any], key: str, where: str) -> Dict[str, Any]:
    value = section.get(key)
    if value is None:
        return {}
    if not isinstance(value, dict):
        raise InputError(f'{where}: expected a JSON object, got {type(value).__name__}')
    return value


def _param_number(container: Dict[str, Any], key: str, where: str) -> Optional[float]:
    value = container.get(key)
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise InputError(f'{where}.{key}: expected a number, got {value!r}')
    try:
        out = float(value)
    except OverflowError as exc:
        raise InputError(f'{where}.{key}: number out of range') from exc
    if not math.isfinite(out):
        raise InputError(f'{where}.{key}: must be a finite number')
    return out


def _collect_ldos(sch: Schematic, rails: Dict[str, float], params: Dict[str, Any],
                  notes: List[str]) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
    ldos: List[Dict[str, Any]] = []
    blocked: List[Dict[str, Any]] = []
    ldo_params = _params_section(params, 'ldo_params')
    for sym in sch.components:
        if sym.is_dnp:
            continue
        if not _looks_like_ldo(sym):
            continue
        in_net = _pin_net(sym, ('IN', 'VIN', 'V_IN', 'VI', 'VDD_IN'))
        out_net = _pin_net(sym, ('OUT', 'VOUT', 'V_OUT', 'VO', 'VDD_OUT'))
        if in_net is None or out_net is None:
            notes.append(f'{sym.reference}: recognised as an LDO but IN/OUT pins were not found; skipped')
            blocked.append({'id': sym.reference or f'LDO_{len(ldos) + 1}',
                            'part': sym.value or sym.lib_id,
                            'reason': 'recognised as an LDO but IN/OUT pins were not found'})
            continue
        where = f'params.ldo_params.{sym.reference}'
        extra = _params_entry(ldo_params, sym.reference, where)
        vin = _param_number(extra, 'vin_v', where)
        if vin is None:
            vin = _rail_for_net(in_net, rails)
        vout = _param_number(extra, 'vout_v', where)
        if vout is None:
            vout = _rail_for_net(out_net, rails) or _ldo_voltage_from_value(sym.value)
        iout = _param_number(extra, 'iout_a', where)
        vdo = _param_number(extra, 'v_do_v', where)
        theta = _param_number(extra, 'theta_ja_c_per_w', where)
        missing = [k for k, v in (('vin_v', vin), ('vout_v', vout), ('iout_a', iout),
                                  ('v_do_v', vdo), ('theta_ja_c_per_w', theta)) if v is None]
        if missing:
            notes.append(
                f'{sym.reference} ({sym.value}): LDO recognised but missing {", ".join(missing)}; '
                f'supply them under "ldo_params" in the params JSON to audit it')
            blocked.append({'id': sym.reference or f'LDO_{len(ldos) + 1}',
                            'part': sym.value or sym.lib_id,
                            'reason': f'LDO recognised but missing {", ".join(missing)}; '
                                      f'supply them under "ldo_params" in the params JSON to audit it'})
            continue
        assert vin is not None and vout is not None and iout is not None
        assert vdo is not None and theta is not None
        entry: Dict[str, Any] = {
            'id': sym.reference or f'LDO_{len(ldos) + 1}',
            'part': sym.value or sym.lib_id,
            'vin_v': float(vin),
            'vout_v': float(vout),
            'iout_a': float(iout),
            'v_do_v': float(vdo),
            'theta_ja_c_per_w': float(theta),
        }
        for key in ('ta_c', 'tj_max_c', 'esr_min_ohm', 'esr_max_ohm', 'cout_esr_ohm'):
            value = _param_number(extra, key, where)
            if value is not None:
                entry[key] = value
        if 'cout_cap_id' in extra and extra['cout_cap_id'] is not None:
            entry['cout_cap_id'] = str(extra['cout_cap_id'])
        ldos.append(entry)
    return ldos, blocked


def _collect_capacitors(sch: Schematic, rails: Dict[str, float], params: Dict[str, Any],
                        notes: List[str]) -> List[Dict[str, Any]]:
    caps: List[Dict[str, Any]] = []
    cap_params = _params_section(params, 'capacitor_params')
    ground_names = [n for n in sch.power_nets if n.upper().startswith('GND')]
    for sym in sch.components:
        if sym.is_dnp:
            continue
        if not sym.reference.upper().startswith('C') or len(sym.pins) < 2:
            continue
        where = f'params.capacitor_params.{sym.reference}'
        extra = _params_entry(cap_params, sym.reference, where)
        net_a, net_b = sym.pins[0].net, sym.pins[1].net
        rail = None
        if net_a and net_a not in ground_names and net_a in rails:
            rail = net_a
        elif net_b and net_b not in ground_names and net_b in rails:
            rail = net_b
        if rail is None:
            continue
        v_op = rails[rail]
        v_rated = _param_number(extra, 'v_rated_v', where)
        if v_rated is None:
            v_rated = parse_voltage_rating(sym.value)
        if v_rated is None and sym.properties:
            props_lower = {k.strip().lower(): v for k, v in sym.properties.items()}
            for prop_key in ('rating', 'voltage', 'voltage rating', 'v_rated'):
                prop_val = props_lower.get(prop_key)
                if prop_val:
                    v_rated = parse_voltage_rating(prop_val)
                    if v_rated is not None:
                        break
        if v_rated is None:
            notes.append(f'{sym.reference}: no voltage rating in value {sym.value!r}; skipped derating check')
            continue
        assert v_rated is not None
        entry: Dict[str, Any] = {'id': sym.reference, 'rail': rail, 'v_rated_v': float(v_rated)}
        cap_uf = _param_number(extra, 'capacitance_uf', where)
        if cap_uf is None:
            cap_uf = parse_capacitance_uf(sym.value)
        if cap_uf is not None:
            entry['capacitance_uf'] = float(cap_uf)
        esr = _param_number(extra, 'esr_ohm', where)
        if esr is not None:
            entry['esr_ohm'] = esr
        v_op_v = _param_number(extra, 'v_op_v', where)
        if v_op_v is not None:
            entry['v_op_v'] = v_op_v
        caps.append(entry)
    return caps


def _collect_i2c(sch: Schematic, rails: Dict[str, float], params: Dict[str, Any],
                 notes: List[str]) -> List[Dict[str, Any]]:
    buses: List[Dict[str, Any]] = []
    # Find nets that look like I2C lines, either through labels or pin names.
    named_lines: Dict[str, Dict[str, str]] = {}
    for label in sch.labels:
        upper = label.text.upper()
        if 'SDA' in upper or 'SCL' in upper:
            root = label.text
            prefix = re.sub(r'(SDA|SCL)\d*$', '', upper)
            line = 'SDA' if 'SDA' in upper else 'SCL'
            named_lines.setdefault(prefix, {})[line] = label.net or label.text
    bus_params = _params_section(params, 'i2c_params')
    used_prefixes = set()
    for prefix, lines in sorted(named_lines.items()):
        if 'SDA' not in lines or 'SCL' not in lines:
            notes.append(f'I2C pair {prefix or "(unnamed)"}: only one of SDA/SCL found; skipped auto-detection')
            continue
        sda_net, scl_net = lines['SDA'], lines['SCL']
        # Find pull-up resistors on SDA and SCL independently against known rails.
        vdd = None
        sda_r = None
        scl_r = None
        scl_vdd = None
        for rail_name, rail_v in rails.items():
            if sda_r is None:
                candidates = _resistor_between(sch, sda_net, rail_name)
                if candidates:
                    sda_r = candidates[0][1]
                    vdd = rail_v
            if scl_r is None:
                scl_candidates = _resistor_between(sch, scl_net, rail_name)
                if scl_candidates:
                    scl_r = scl_candidates[0][1]
                    scl_vdd = rail_v
            if sda_r is not None and scl_r is not None:
                break
        if vdd is None and scl_vdd is not None:
            vdd = scl_vdd
        if vdd is None:
            # A missing pull-up is a finding, not an extraction failure: use 3.3V default.
            vdd = 3.3
            notes.append(f'I2C {prefix or sda_net}: no pull-up rail detected; assuming Vdd=3.3V')
        entry: Dict[str, Any] = {'id': f'I2C_{prefix or len(buses) + 1}', 'protocol': 'i2c',
                                 'mode': 'standard', 'vdd_v': float(vdd)}
        if sda_r is not None:
            entry['sda_pullup_ohm'] = float(sda_r)
        if scl_r is not None:
            entry['scl_pullup_ohm'] = float(scl_r)
        key = prefix.lower() or str(len(buses))
        if key in used_prefixes:
            continue
        used_prefixes.add(key)
        override = _params_entry(bus_params, entry['id'], f'params.i2c_params.{entry["id"]}')
        entry.update({k: v for k, v in override.items() if k in ('mode', 'bus_cap_pf', 'vdd_v')})
        buses.append(entry)
    return buses


def _collect_usbc(sch: Schematic, params: Dict[str, Any], notes: List[str]) -> List[Dict[str, Any]]:
    ports: List[Dict[str, Any]] = []
    ground_names = [n for n in sch.power_nets if n.upper().startswith('GND')]
    for sym in sch.components:
        if sym.is_dnp:
            continue
        haystack = f'{sym.lib_id} {sym.value}'.upper()
        if 'USB' not in haystack and not sym.reference.upper().startswith('J'):
            continue
        cc1 = _pin_by_names(sym, ('CC1',))
        cc2 = _pin_by_names(sym, ('CC2',))
        if cc1 is None and cc2 is None:
            continue
        entry: Dict[str, Any] = {'id': sym.reference or f'USB{len(ports) + 1}', 'role': 'sink'}
        nets = [p.net for p in (cc1, cc2) if p is not None and p.net]
        shared = bool(cc1 and cc2 and cc1.net and cc1.net == cc2.net)
        entry['shared_cc_resistor'] = shared
        for line, pin in (('CC1', cc1), ('CC2', cc2)):
            if pin is None or not pin.net:
                continue
            resistors = _resistor_to_ground(sch, pin.net, ground_names)
            if resistors:
                entry[f'{line.lower()}_pulldown_ohm'] = float(resistors[0][1])
        override = _params_entry(_params_section(params, 'usb_c_params'), sym.reference,
                                 f'params.usb_c_params.{sym.reference}')
        entry.update(override)
        if not nets:
            notes.append(f'{sym.reference}: USB-C connector found but CC pins are not connected')
        ports.append(entry)
    return ports


def _merge_extra(design: Dict[str, Any], params: Dict[str, Any]) -> None:
    extra_params = _params_section(params, 'extra')
    for key in ('io_links', 'i2c_buses', 'usb_c_ports', 'capacitors', 'ldos'):
        extra = extra_params.get(key)
        if extra is None:
            continue
        if not isinstance(extra, list):
            raise InputError(f'params.extra.{key}: expected a JSON array, got {type(extra).__name__}')
        for idx, item in enumerate(extra):
            if not isinstance(item, dict):
                raise InputError(f'params.extra.{key}[{idx}]: expected a JSON object')
        design.setdefault(key, []).extend(extra)


def _collect_user_rails(params: Dict[str, Any]) -> Dict[str, float]:
    out: Dict[str, float] = {}
    for where, section in (
        ('params.rails', _params_section(params, 'rails')),
        ('params.extra.rails', _params_section(_params_section(params, 'extra'), 'rails')),
    ):
        for name in section:
            volts = _param_number(section, name, where)
            if volts is None:
                raise InputError(f'{where}.{name}: expected a number, got None')
            out[str(name)] = volts
    return out


def kicad_to_design(sch: Schematic, params: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    '''Convert a parsed schematic into the SmokeCheck design JSON schema.

    Values that cannot be inferred from a schematic (load current, thermal
    resistance, capacitor ESR, IO voltage domains) come from the optional
    params dictionary.  The returned dict may contain a ``notes`` list that
    explains what was skipped and why.
    '''
    if params is None:
        params = {}
    if not isinstance(params, dict):
        raise InputError(f'params must be a JSON object, got {type(params).__name__}')
    user_rails = _collect_user_rails(params)
    notes: List[str] = []
    rails = _collect_rails(sch, notes)
    if user_rails:
        rails.update(user_rails)
        notes = [
            n for n in notes
            if not any(n.startswith(f'power net {name!r} has no recognisable voltage') for name in user_rails)
        ]
    ambient = _param_number(params, 'ambient_c', 'params')
    if ambient is None:
        ambient = 25.0
    ldos, blocked = _collect_ldos(sch, rails, params, notes)
    design: Dict[str, Any] = {
        'name': sch.path.stem,
        'description': f'Extracted from {sch.path.name}',
        'ambient_c': ambient,
        'rails': rails,
        'ldos': ldos,
        'i2c_buses': _collect_i2c(sch, rails, params, notes),
        'usb_c_ports': _collect_usbc(sch, params, notes),
        'capacitors': _collect_capacitors(sch, rails, params, notes),
        'io_links': [],
    }
    if blocked:
        design['incomplete'] = blocked
    _merge_extra(design, params)
    if notes:
        design['notes'] = notes
    return design


def load_kicad_design(path: Any, params_path: Any = None) -> Dict[str, Any]:
    '''Load a `.kicad_sch` file and convert it to a design dict.'''
    params: Dict[str, Any] = {}
    if params_path is not None:
        try:
            raw = read_json_file(params_path)
        except FileNotFoundError as exc:
            raise InputError(f'{params_path}: params file not found') from exc
        if not isinstance(raw, dict):
            raise InputError(f'{params_path}: params root must be a JSON object')
        params = raw
    return kicad_to_design(load_schematic(path), params)
