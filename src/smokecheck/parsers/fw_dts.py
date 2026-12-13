'''Devicetree source (`.dts` / `.dtsi` / `.overlay`) reader (pure stdlib).

A small hand-written tokenizer and recursive-descent parser reads the
properties needed for pin intent: ``pinctrl`` groups, ``status``, bus
``clock-frequency`` / ``spi-max-frequency``, ``reg`` addresses of I2C
children and GPIO regulator controls.  Macros such as ``DT_FREQ_M(8)`` are
evaluated only when they are the well-known frequency helpers; everything
else stays unevaluated and is reported as unknown.
'''
from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple, Union

from ..ir.firmware_ir import BusConfig, ClockConfig, FeatureFlags, FirmwareIR, FirmwarePinIntent
from ..physics import InputError

Token = Tuple[str, str, int]  # (kind, text, line); kind in name/string/int/punct


@dataclass
class Node:
    label: str = ''
    name: str = ''
    props: Dict[str, List[str]] = field(default_factory=dict)
    prop_lines: Dict[str, int] = field(default_factory=dict)
    children: List['Node'] = field(default_factory=list)
    line: int = 0
    ref: str = ''  # set when the node body came from ``&label { ... }``


_NUM_RE = re.compile(r'0[xX][0-9a-fA-F]+|\d+')
_NAME_RE = re.compile(r'[A-Za-z_][A-Za-z0-9_\-,.+#@]*')
_SKIP_RE = re.compile(r'[\s]+')


def _tokenize(text: str) -> List[Token]:
    tokens: List[Token] = []
    line = 1
    pos = 0
    n = len(text)
    while pos < n:
        ch = text[pos]
        if ch == '\n':
            line += 1
            pos += 1
            continue
        if ch in ' \t\r':
            pos += 1
            continue
        if text.startswith('//', pos):
            end = text.find('\n', pos)
            pos = n if end < 0 else end
            continue
        if text.startswith('/*', pos):
            end = text.find('*/', pos + 2)
            if end < 0:
                raise InputError(f'devicetree: unterminated comment at line {line}')
            line += text.count('\n', pos, end)
            pos = end + 2
            continue
        if ch in '{};<>:=,()+-*':
            tokens.append(('punct', ch, line))
            pos += 1
            continue
        if ch == '&':
            if text.startswith('&{', pos):
                end = text.find('}', pos + 2)
                if end < 0 or '\n' in text[pos:end]:
                    raise InputError(f'devicetree: unterminated path reference at line {line}')
                tokens.append(('ref', text[pos + 2:end].strip(), line))
                pos = end + 1
                continue
            match = re.compile(r'&[A-Za-z_][A-Za-z0-9_\-]*').match(text, pos)
            if match is None:
                raise InputError(f'devicetree: expected label reference after & at line {line}')
            tokens.append(('ref', match.group(0)[1:], line))
            pos = match.end()
            continue
        if ch == '"':
            end = pos + 1
            parts: List[str] = []
            while end < n and text[end] != '"':
                if text[end] == '\\' and end + 1 < n:
                    parts.append(text[end + 1])
                    end += 2
                    continue
                if text[end] == '\n':
                    raise InputError(f'devicetree: unterminated string at line {line}')
                parts.append(text[end])
                end += 1
            if end >= n:
                raise InputError(f'devicetree: unterminated string at line {line}')
            tokens.append(('string', ''.join(parts), line))
            pos = end + 1
            continue
        if ch == "'":
            end = text.find("'", pos + 1)
            if end < 0 or end == pos + 1:
                raise InputError(f'devicetree: unterminated character literal at line {line}')
            tokens.append(('string', text[pos + 1:end], line))
            pos = end + 1
            continue
        if ch == '/' and text.startswith('/dts-v1/', pos):
            pos += len('/dts-v1/')
            continue
        if ch == '/' and text.startswith('/include/', pos):
            pos += len('/include/')
            continue
        if ch == '/' and text.startswith('/memreserve/', pos):
            # /memreserve/ <addr> <size>; the two cells follow as normal tokens.
            pos += len('/memreserve/')
            continue
        if ch == '/':
            tokens.append(('punct', '/', line))
            pos += 1
            continue
        match = _NUM_RE.match(text, pos)
        if match and ch.isdigit():
            tokens.append(('int', match.group(0), line))
            pos = match.end()
            continue
        match = _NAME_RE.match(text, pos)
        if match:
            word = match.group(0)
            if word in ('/delete-node/', '/delete-property/'):
                pos = match.end()
                continue
            tokens.append(('name', word, line))
            pos = match.end()
            continue
        raise InputError(f'devicetree: unexpected character {ch!r} at line {line}')
    return tokens


class _Parser:
    def __init__(self, tokens: List[Token]) -> None:
        self.tokens = tokens
        self.pos = 0
        self.root = Node(name='/', line=1)
        self.overlays: List[Tuple[str, Node]] = []

    def peek(self) -> Optional[Token]:
        return self.tokens[self.pos] if self.pos < len(self.tokens) else None

    def take(self) -> Token:
        tok = self.tokens[self.pos]
        self.pos += 1
        return tok

    def expect(self, kind: str, text: str) -> Token:
        tok = self.peek()
        if tok is None or tok[0] != kind or tok[1] != text:
            got = 'end of file' if tok is None else f'{tok[0]} {tok[1]!r}'
            raise InputError(f'devicetree: expected {text!r} at line '
                             f'{tok[2] if tok else "?"}, got {got}')
        return self.take()

    def parse(self) -> None:
        while self.peek() is not None:
            tok = self.peek()
            if tok[0] == 'ref':
                self.take()
                label = tok[1]
                body = self.parse_body()
                body.ref = label
                self.overlays.append((label, body))
            elif tok[1] == '/':
                self.take()
                self.merge(self.root, self.parse_body())
            elif tok[0] == 'punct' and tok[1] == ';':
                # Stray semicolon after a skipped directive such as /dts-v1/;
                self.take()
            else:
                # Top-level directives such as /dts-v1/ are already skipped; a
                # stray token means the file is not devicetree source.
                raise InputError(f'devicetree: unexpected {tok[1]!r} at line {tok[2]}')

    def parse_body(self) -> Node:
        self.expect('punct', '{')
        node = Node(line=self.tokens[self.pos - 1][2])
        while True:
            tok = self.peek()
            if tok is None:
                raise InputError(f'devicetree: unterminated node opened at line {node.line}')
            if tok[0] == 'punct' and tok[1] == '}':
                self.take()
                self.expect('punct', ';')
                return node
            if tok[0] in ('name', 'ref'):
                self.take()
                nxt = self.peek()
                label = ''
                if tok[0] == 'name' and nxt is not None and nxt[1] == ':' and nxt[0] == 'punct':
                    label = tok[1]
                    self.take()
                    nxt = self.peek()
                    tok = self.take()
                    if not (tok[0] in ('name', 'ref')):
                        raise InputError(f'devicetree: expected a node name after label '
                                         f'{label!r} at line {nxt[2] if nxt else "?"}')
                    nxt = self.peek()
                if nxt is not None and nxt[0] == 'punct' and nxt[1] == '{':
                    child = self.parse_body()
                    if tok[0] == 'ref':
                        child.ref = tok[1]
                    else:
                        name = tok[1]
                        if not label:
                            label, name = self._label_and_name(tok[1])
                        child.label = label
                        child.name = name
                    node.children.append(child)
                    continue
                self._parse_property(node, tok)
                continue
            raise InputError(f'devicetree: unexpected {tok[1]!r} at line {tok[2]}')

    def _label_and_name(self, word: str) -> Tuple[str, str]:
        if ':' in word:
            label, _, name = word.partition(':')
            return label, name
        return '', word

    def merge(self, target: Node, source: Node) -> None:
        for key, value in source.props.items():
            target.props[key] = value
            target.prop_lines[key] = source.prop_lines[key]
        for child in source.children:
            existing = next((c for c in target.children
                             if c.name == child.name and (c.ref or child.ref) == (child.ref or c.ref)), None)
            if existing is not None:
                self.merge(existing, child)
            else:
                target.children.append(child)

    def _parse_property(self, node: Node, name_tok: Token) -> None:
        key = name_tok[1]
        line = name_tok[2]
        nxt = self.peek()
        if nxt is not None and nxt[0] == 'punct' and nxt[1] == ';':
            # Boolean property without a value, e.g. ``bias-disable;``.
            self.take()
            node.props[key] = ['true']
            node.prop_lines[key] = line
            return
        self.expect('punct', '=')
        values: List[str] = []
        while True:
            tok = self.peek()
            if tok is None:
                raise InputError(f'devicetree: property {key!r} has no value (line {line})')
            if tok[0] == 'punct' and tok[1] == '<':
                self.take()
                values.extend(self._parse_cells(line))
            elif tok[0] == 'punct' and tok[1] == '{':
                values.extend(self._parse_bytes(line))
            elif tok[0] in ('string', 'int', 'name', 'ref'):
                self.take()
                values.append(tok[1] if tok[0] != 'ref' else f'&{tok[1]}')
            else:
                break
            nxt = self.peek()
            # ``a = <1>, <2>`` is a comma separated list; keep reading.
            if nxt is None or nxt[1] != ',':
                break
            self.take()
        self.expect('punct', ';')
        node.props[key] = values
        node.prop_lines[key] = line

    def _parse_cells(self, line: int) -> List[str]:
        out: List[str] = []
        while True:
            tok = self.peek()
            if tok is None:
                raise InputError(f'devicetree: unterminated "<" cell list at line {line}')
            if tok[0] == 'punct' and tok[1] == '>':
                self.take()
                return out
            self.take()
            if tok[0] == 'ref':
                out.append(f'&{tok[1]}')
            elif tok[0] == 'name' and self.peek() is not None and self.peek()[1] == '(':
                # Function-like macro: keep the raw call, e.g. DT_FREQ_M(8)
                # or (4 * 1000000).
                self.take()
                args: List[str] = []
                while self.peek() is not None and self.peek()[1] != ')':
                    args.append(self.take()[1])
                self.expect('punct', ')')
                out.append(f'{tok[1]}({",".join(args)})')
            elif tok[0] == 'punct' and tok[1] == ',':
                out.append(',')
            else:
                out.append(tok[1])
        return out

    def _parse_bytes(self, line: int) -> List[str]:
        self.take()
        depth = 1
        while depth:
            tok = self.peek()
            if tok is None:
                raise InputError(f'devicetree: unterminated byte string at line {line}')
            self.take()
            if tok[0] == 'punct' and tok[1] == '{':
                depth += 1
            elif tok[0] == 'punct' and tok[1] == '}':
                depth -= 1
        return ['[bytes]']


def _walk(node: Node):
    yield node
    for child in node.children:
        yield from _walk(child)


def _resolve_ref(root: Node, label: str) -> Optional[Node]:
    for node in _walk(root):
        if node.label == label or node.ref == label:
            return node
    return None


def _apply_overlays(root: Node, overlays: List[Tuple[str, Node]]) -> None:
    for label, body in overlays:
        target = _resolve_ref(root, label)
        if target is None:
            # A label the file does not define (it lives in an included
            # .dtsi): keep the body under a synthetic node so its
            # properties are still visible.
            holder = Node(name=f'&{label}', line=body.line, ref=label)
            holder.props = dict(body.props)
            holder.prop_lines = dict(body.prop_lines)
            holder.children = list(body.children)
            root.children.append(holder)
            continue
        parser = _Parser([])
        parser.merge(target, body)


_FREQ_MACROS = {
    'DT_FREQ_M': 1_000_000, 'DT_FREQ_K': 1_000,
}


def _int_value(text: str) -> Optional[int]:
    try:
        return int(text, 0)
    except (TypeError, ValueError):
        return None


def _freq_value(cells: List[str]) -> Optional[int]:
    '''Evaluate a ``clock-frequency`` style single cell; ``None`` if unknown.'''
    if len(cells) != 1:
        return None
    cell = cells[0]
    match = re.fullmatch(r'(DT_FREQ_[MK])\((\d+)\)', cell)
    if match:
        return int(match.group(2)) * _FREQ_MACROS[match.group(1)]
    match = re.fullmatch(r'\((\d+)\s*\*\s*(\d+)\)', cell)
    if match:
        return int(match.group(1)) * int(match.group(2))
    return _int_value(cell)


_ROLE_BY_SUFFIX = {
    'scl': 'scl', 'sda': 'sda', 'sck': 'sck', 'miso': 'miso', 'mosi': 'mosi',
    'cs': 'cs', 'nss': 'cs', 'clk': 'clk', 'cmd': 'cmd', 'd0': 'd0', 'd1': 'd1',
    'd2': 'd2', 'd3': 'd3', 'io0': 'io0', 'io1': 'io1', 'io2': 'io2', 'io3': 'io3',
}
_BUS_TYPE_BY_COMPAT = (
    ('i2c', 'I2C'), ('spi', 'SPI'), ('qspi', 'QSPI'), ('spi-nor', 'QSPI'),
    ('sdio', 'SDIO'), ('sdhci', 'SDIO'), ('mmci', 'SDIO'), ('serial', 'UART'),
    ('can', 'CAN'), ('usb', 'USB'),
)


def _first(node: Node, key: str) -> Optional[str]:
    values = node.props.get(key)
    return values[0] if values else None


def _bus_type_of(node: Node) -> Optional[str]:
    compat = ' '.join(node.props.get('compatible', []))
    for needle, bus_type in _BUS_TYPE_BY_COMPAT:
        if needle in compat:
            return bus_type
    name = node.name.split('@')[0]
    if re.search(r'i2c', name, re.I):
        return 'I2C'
    if re.search(r'qspi|octospi', name, re.I):
        return 'QSPI'
    if re.search(r'spi', name, re.I):
        return 'SPI'
    if re.search(r'sdmmc|sdio|sdhci', name, re.I):
        return 'SDIO'
    if re.search(r'uart|usart|serial', name, re.I):
        return 'UART'
    if re.search(r'can', name, re.I):
        return 'CAN'
    return None


def _pinctrl_groups(node: Node) -> List[Node]:
    '''Direct child nodes that describe one pin each (``scl_pb6 { ... }``).'''
    return [child for child in node.children
            if child.name and ('pinmux' in child.props or 'bias-pull-up' in child.props
                               or 'bias-pull-down' in child.props or 'bias-disable' in child.props
                               or 'drive-open-drain' in child.props or 'drive-push-pull' in child.props)]


_PIN_IN_NAME_RE = re.compile(r'(?i)(?:^|[_-])(p[a-z]\d+|gpio(?:_num)?\d+)$')


def _pin_and_role(name: str) -> Tuple[str, str]:
    '''Split ``scl_pb6`` into ``('PB6', 'scl')``; the role may be empty.'''
    match = _PIN_IN_NAME_RE.search(name)
    if not match:
        return '', ''
    pin = re.sub(r'^GPIO_NUM_', 'GPIO', match.group(1).upper())
    role = name[:match.start()].strip('_-').lower()
    if role not in _ROLE_BY_SUFFIX:
        # ``qspi_clk_pb2`` / ``i2c1_scl_pb6``: the peripheral prefix is not a role.
        for token in reversed(role.split('_')):
            if token in _ROLE_BY_SUFFIX:
                role = token
                break
    return pin, role


def _pin_flags(node: Node) -> Tuple[str, str, str]:
    '''Return ``(mode, pull, drive)`` read literally from a pinctrl node.'''
    pull = 'UNKNOWN'
    if 'bias-pull-up' in node.props:
        pull = 'UP'
    elif 'bias-pull-down' in node.props:
        pull = 'DOWN'
    elif 'bias-disable' in node.props:
        pull = 'NONE'
    drive = ''
    mode = 'UNKNOWN'
    is_af = 'pinmux' in node.props
    if 'drive-open-drain' in node.props:
        drive = 'open-drain'
        mode = 'AF_OD' if is_af else 'OUTPUT_OD'
    elif 'drive-push-pull' in node.props:
        drive = 'push-pull'
        mode = 'AF_PP' if is_af else 'OUTPUT_PP'
    return mode, pull, drive


def _bus_pins(node: Node, root: Node) -> Dict[str, str]:
    pins: Dict[str, str] = {}
    for group in _pinctrl_groups(node):
        pin, role = _pin_and_role(group.name)
        if pin and role in _ROLE_BY_SUFFIX:
            pins.setdefault(_ROLE_BY_SUFFIX[role], pin)
    # Nordic/Zephyr style: pinctrl-0 = <&i2c1_default>; the referenced node
    # holds the per-pin groups.
    for phandle in node.props.get('pinctrl-0', []):
        target = _resolve_ref(root, phandle.lstrip('&')) if phandle.startswith('&') else None
        if target is not None:
            # The phandle may name one pin group itself or a node holding them.
            groups = _pinctrl_groups(target) or [target]
            for group in groups:
                pin, role = _pin_and_role(group.name)
                if pin and role in _ROLE_BY_SUFFIX:
                    pins.setdefault(_ROLE_BY_SUFFIX[role], pin)
    return pins


def _reg_address(node: Node) -> Optional[int]:
    cells = node.props.get('reg')
    if not cells:
        return None
    return _int_value(cells[0])


def _status_ok(node: Node) -> bool:
    status = _first(node, 'status')
    return status is None or status in ('okay', 'ok', 'enabled')


def _hse_clock(root: Node, name: str) -> Tuple[ClockConfig, List[str]]:
    clock = ClockConfig()
    notes: List[str] = []
    for node in _walk(root):
        label = node.label or node.ref
        compat = ' '.join(node.props.get('compatible', []))
        is_hse = label in ('clk_hse', 'hse', 'clk_hse_bypass', 'hse_osc') or 'fixed-clock' in compat
        if not is_hse:
            continue
        freq = _freq_value(node.props.get('clock-frequency', []))
        line = node.prop_lines.get('clock-frequency')
        if label.startswith('clk_hse') or label in ('hse', 'hse_osc'):
            if freq is not None:
                clock.hse_freq_hz = float(freq)
                if line is not None:
                    clock.source_loc = f'{name}:{line}'
            else:
                notes.append(f'{label}: clock-frequency is not a literal; HSE frequency unknown')
            if 'status' in node.props and node.prop_lines['status']:
                clock.hse_enabled = _status_ok(node)
                if clock.source_loc == '':
                    clock.source_loc = f"{name}:{node.prop_lines['status']}"
    return clock, notes


def _bus_instance(node: Node) -> str:
    base = node.name.split('@')[0]
    return (node.label or node.ref or base).upper()


def parse_dts(path: Any) -> FirmwareIR:
    '''Parse a devicetree source / overlay file into a :class:`FirmwareIR`.'''
    p = Path(path)
    if not p.exists():
        raise InputError(f'{p}: file not found')
    try:
        text = p.read_text(encoding='utf-8-sig')
    except UnicodeDecodeError as exc:
        raise InputError(f'{p}: file is not valid UTF-8 ({exc.reason})') from exc
    except OSError as exc:
        raise InputError(f'{p}: cannot read file ({exc.strerror})') from exc
    name = p.name
    try:
        tokens = _tokenize(text)
        parser = _Parser(tokens)
        parser.parse()
        root = parser.root
        _apply_overlays(root, parser.overlays)
    except InputError as exc:
        raise InputError(f'{p}: {exc}') from exc
    notes: List[str] = []
    pins: Dict[str, FirmwarePinIntent] = {}
    buses: List[BusConfig] = []
    features = FeatureFlags()

    for node in _walk(root):
        bus_type = _bus_type_of(node) if node is not root else None
        if bus_type is not None and _status_ok(node):
            bus_pins = _bus_pins(node, root)
            if not bus_pins:
                continue
            bus = BusConfig(
                bus_type=bus_type,
                instance=_bus_instance(node),
                pins=bus_pins,
                source_loc=f'{name}:{node.line}',
            )
            speed_key = 'spi-max-frequency' if bus_type in ('SPI', 'QSPI') else 'clock-frequency'
            if speed_key in node.props:
                bus.speed_hz = _freq_value(node.props[speed_key])
                if bus.speed_hz is None:
                    notes.append(f'{node.name}: {speed_key} is not a literal; speed unknown')
            for child in node.children:
                addr = _reg_address(child)
                if addr is not None and _status_ok(child):
                    bus.i2c_targets_7bit = bus.i2c_targets_7bit + (addr,)
            buses.append(bus)

        if node is not root:
            for group in _pinctrl_groups(node):
                pin, role = _pin_and_role(group.name)
                if not pin:
                    continue
                mode, pull, _drive = _pin_flags(group)
                pins.setdefault(pin, FirmwarePinIntent(
                    pin_name=pin,
                    source_loc=f'{name}:{group.line}',
                    mode=mode,
                    pull=pull,
                ))

    clock, clock_notes = _hse_clock(root, name)
    notes.extend(clock_notes)

    low_power: List[str] = []
    for node in _walk(root):
        if node.name in ('cpu0', 'cpu') and 'cpu-idle-states' in node.props:
            low_power.append(f'cpu-idle-states@{node.line}')
    features.low_power_modes = tuple(low_power)
    return FirmwareIR(
        source_kind='dts',
        source_files=(name,),
        pins=pins,
        buses=buses,
        clock=clock,
        features=features,
        notes=notes,
    )
