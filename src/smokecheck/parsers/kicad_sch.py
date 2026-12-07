"""Multi-page (hierarchical) KiCad schematic assembly.

This module is used by :func:`smokecheck.kicad_parser.load_schematic` when the
root sheet contains ``(sheet ...)`` blocks.  It recursively loads child
``.kicad_sch`` files, resolves per-instance reference designators, and merges
nets with KiCad's scoping rules:

* ``(label ...)`` is strictly sheet-local.  The same local label name on two
  sheets is two different nets unless a hierarchical pin, a global label or a
  power symbol connects them.
* ``(global_label ...)`` and power symbols (``power:*`` / ``#PWR*``) connect
  across the whole design.
* A parent ``(sheet ... (pin "FOO" ...))`` connects to the child sheet's
  ``(hierarchical_label "FOO")``.

The module intentionally depends on ``kicad_parser`` for the low-level
S-expression model; it is imported lazily from ``load_schematic`` to keep that
dependency one-way.
"""

from __future__ import annotations

import copy
import math
import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

from .. import kicad_parser as kp


@dataclass
class SheetInfo:
    """One child sheet instance in the assembled hierarchy."""

    name: str
    filename: str
    uuid: str
    path: str
    parent_path: Optional[str]
    depth: int


@dataclass
class _Link:
    parent: "_Instance"
    block: kp.SheetBlock
    child: "_Instance"


@dataclass
class _Instance:
    parsed: kp.ParsedSheet
    index: int
    sheet_path: str
    uuid_path: str
    depth: int
    symbols: List[kp.Symbol] = field(default_factory=list)
    uf: Any = None
    root_sources: Dict[Any, Dict[str, set]] = field(default_factory=dict)
    children: List[_Link] = field(default_factory=list)
    parent: Optional[_Link] = None


class _GlobalUnion:
    """Small union-find over (instance index, local net root) keys."""

    def __init__(self) -> None:
        self.parent: Dict[Any, Any] = {}

    def find(self, key: Any) -> Any:
        parent = self.parent
        if key not in parent:
            parent[key] = key
            return key
        root = key
        while parent[root] != root:
            root = parent[root]
        while parent[key] != root:
            nxt = parent[key]
            parent[key] = root
            key = nxt
        return root

    def union(self, a: Any, b: Any) -> None:
        root_a, root_b = self.find(a), self.find(b)
        if root_a != root_b:
            self.parent[root_b] = root_a


def _canonical(path: Path) -> str:
    try:
        resolved = path.resolve()
    except OSError:
        resolved = Path(os.path.abspath(str(path)))
    return os.path.normcase(str(resolved))


def _normalized_instance_path(value: str) -> str:
    text = str(value).replace('\\', '/').strip()
    text = re.sub(r'/+', '/', text)
    if len(text) > 1:
        text = text.rstrip('/')
    return text.lower()


def _resolve_instance_reference(symbol: kp.Symbol, uuid_path: str, depth: int) -> Optional[str]:
    """Resolve a reference designator from ``(instances (path ...))`` data."""
    entries = list(getattr(symbol, 'instances', ()) or ())
    if not entries:
        return None
    norm = _normalized_instance_path(uuid_path)
    candidates = {norm}
    if depth == 0:
        candidates.add('/')
    for path, reference in entries:
        if _normalized_instance_path(path) in candidates:
            return reference
    # Some exporters shorten the root prefix; match on the final sheet UUID.
    last = norm.rsplit('/', 1)[-1]
    tail = [reference for path, reference in entries
            if _normalized_instance_path(path).rsplit('/', 1)[-1] == last]
    if len(tail) == 1:
        return tail[0]
    if len(entries) == 1:
        return entries[0][1]
    suffix = [reference for path, reference in entries
              if _normalized_instance_path(path).endswith(norm)
              or norm.endswith(_normalized_instance_path(path))]
    if len(suffix) == 1:
        return suffix[0]
    return None


def _instantiate_symbols(instance: _Instance) -> List[kp.Symbol]:
    symbols = copy.deepcopy(instance.parsed.symbols)
    for symbol in symbols:
        reference = _resolve_instance_reference(symbol, instance.uuid_path, instance.depth)
        if reference:
            symbol.reference = reference
        symbol.sheet_path = instance.sheet_path
    return symbols


def _assign_local_nets(instance: _Instance) -> Any:
    """Connectivity inside one sheet, including its parent-side sheet pins.

    Local, global and hierarchical labels are merged by text *within* the
    sheet, which is exactly KiCad's behaviour.  Cross-sheet scoping is applied
    later, on the resulting roots.
    """
    uf = kp._UnionFind()
    points: List[Tuple[float, float]] = []

    def add_point(x: float, y: float) -> Tuple[float, float]:
        key = kp._key(x, y)
        uf.add(key)
        points.append(key)
        return key

    for wire in instance.parsed.wires:
        a = add_point(wire.x1, wire.y1)
        b = add_point(wire.x2, wire.y2)
        uf.union(a, b)
    for symbol in instance.symbols:
        for pin in symbol.pins:
            add_point(pin.x, pin.y)
    for label in instance.parsed.labels:
        add_point(label.x, label.y)
    for jx, jy in instance.parsed.junctions:
        add_point(jx, jy)
    for block in instance.parsed.sheets:
        for pin in block.pins:
            add_point(pin.x, pin.y)

    candidates = kp._wire_lookup(instance.parsed.wires)
    for key in set(points):
        for wire in candidates(key[0], key[1]):
            if kp._on_segment(key[0], key[1], wire):
                uf.union(key, kp._key(wire.x1, wire.y1))
                uf.union(key, kp._key(wire.x2, wire.y2))

    # Same-named power symbols and labels are the same net inside a sheet.
    name_roots: Dict[str, Tuple[float, float]] = {}
    for symbol in instance.symbols:
        if not kp._is_power_symbol(symbol):
            continue
        net_name = symbol.value or symbol.lib_id.split(':', 1)[-1]
        if not net_name or not symbol.pins:
            continue
        root = uf.find(kp._key(symbol.pins[0].x, symbol.pins[0].y))
        if net_name in name_roots:
            uf.union(name_roots[net_name], root)
        else:
            name_roots[net_name] = root
    for label in instance.parsed.labels:
        root = uf.find(kp._key(label.x, label.y))
        if label.text in name_roots:
            uf.union(name_roots[label.text], root)
        else:
            name_roots[label.text] = root
    instance.uf = uf
    return uf


def _collect_root_sources(instance: _Instance) -> Dict[Any, Dict[str, set]]:
    """Map each local net root to the names attached to it."""
    uf = instance.uf
    sources: Dict[Any, Dict[str, set]] = {}

    def root_at(x: float, y: float) -> Any:
        return uf.find(kp._key(x, y))

    def add(root: Any, kind: str, text: str) -> None:
        if text:
            sources.setdefault(root, {}).setdefault(kind, set()).add(text)

    for symbol in instance.symbols:
        if not kp._is_power_symbol(symbol):
            continue
        net_name = symbol.value or symbol.lib_id.split(':', 1)[-1]
        if symbol.pins:
            add(root_at(symbol.pins[0].x, symbol.pins[0].y), 'power', net_name)
    for label in instance.parsed.labels:
        if label.kind == 'global_label':
            kind = 'global'
        elif label.kind == 'hierarchical_label':
            kind = 'hierarchical'
        else:
            kind = 'local'
        add(root_at(label.x, label.y), kind, label.text)
    # Parent-side sheet pins are only a fallback name source (priority 4):
    # in KiCad the wire or label on the parent names the net, not the pin.
    for block in instance.parsed.sheets:
        for pin in block.pins:
            add(root_at(pin.x, pin.y), 'sheet_pin', pin.name)
    instance.root_sources = sources
    return sources


def _note_duplicate_references(instances: List[_Instance], notes: List[str]) -> None:
    seen: Dict[str, str] = {}
    reported: set = set()
    for instance in instances:
        for symbol in instance.symbols:
            reference = symbol.reference
            if not reference or reference.startswith('#'):
                continue
            previous = seen.get(reference)
            if previous is None:
                seen[reference] = instance.sheet_path
            elif previous != instance.sheet_path and reference not in reported:
                reported.add(reference)
                notes.append(
                    f'UNSUPPORTED_HIERARCHY: duplicate reference {reference!r} used on '
                    f'sheets {previous!r} and {instance.sheet_path!r}; '
                    f'instance-specific references are missing'
                )


def _choose_net_names(group_sources: Dict[Any, List[Tuple[int, str, int, str]]]) -> Dict[Any, str]:
    """Pick one deterministic display name per global net group."""
    def order(group: Any) -> Tuple[Any, ...]:
        candidates = group_sources[group]
        priority = min((item[0] for item in candidates), default=9)
        inst_index, root = group
        return (priority, inst_index, root[0], root[1])

    names: Dict[Any, str] = {}
    used: set = set()
    anonymous = 1
    for group in sorted(group_sources, key=order):
        candidates = sorted(group_sources[group], key=lambda item: (item[0], item[1], item[2]))
        if candidates:
            base = candidates[0][1]
            name = base
            if name in used:
                hint = candidates[0][3].strip('/').replace('/', '_') or 'root'
                name = f'{base}@{hint}'
                suffix = 2
                while name in used:
                    name = f'{base}@{hint}#{suffix}'
                    suffix += 1
        else:
            while f'N${anonymous}' in used:
                anonymous += 1
            name = f'N${anonymous}'
            anonymous += 1
        used.add(name)
        names[group] = name
    return names


def build_hierarchical_schematic(
    root_parsed: kp.ParsedSheet,
    parse_file: Optional[Callable[[Any], kp.ParsedSheet]] = None,
) -> kp.Schematic:
    """Assemble a multi-page design from an already parsed root sheet.

    ``parse_file`` defaults to :func:`smokecheck.kicad_parser._parse_sheet_file`.
    """
    if parse_file is None:
        parse_file = kp._parse_sheet_file

    notes: List[str] = list(root_parsed.notes)
    instances: List[_Instance] = []
    links: List[_Link] = []

    root_uuid = (root_parsed.uuid or '').strip()
    root_uuid_path = '/' + root_uuid if root_uuid else '/'
    root = _Instance(root_parsed, 0, '/', root_uuid_path, 0)
    instances.append(root)

    def visit(instance: _Instance, stack: List[str]) -> None:
        instance.symbols = _instantiate_symbols(instance)
        _assign_local_nets(instance)
        _collect_root_sources(instance)
        if instance.parsed.has_bus:
            notes.append(
                f'UNSUPPORTED_HIERARCHY: bus/bus_entry found on sheet '
                f'{instance.sheet_path!r}; bus members are not expanded, so nets '
                f'touching MCUs may be incomplete'
            )
        for block in instance.parsed.sheets:
            filename = (block.filename or '').strip()
            if not filename:
                notes.append(
                    f'UNSUPPORTED_HIERARCHY: sheet {block.name!r} on '
                    f'{instance.sheet_path!r} has no Sheetfile property; skipped'
                )
                continue
            child_path = Path(filename)
            if not child_path.is_absolute():
                child_path = instance.parsed.path.parent / filename
            canonical = _canonical(child_path)
            if canonical in stack:
                notes.append(
                    f'UNSUPPORTED_HIERARCHY: sheet cycle detected at {child_path} '
                    f'(sheet {block.name!r}); not recursing'
                )
                continue
            if not child_path.exists():
                notes.append(
                    f'UNSUPPORTED_HIERARCHY: sheet {block.name!r} references missing '
                    f'file {filename!r}; skipped'
                )
                continue
            try:
                child_parsed = parse_file(child_path)
            except (kp.KicadParseError, OSError) as exc:
                notes.append(
                    f'UNSUPPORTED_HIERARCHY: could not load sheet {block.name!r} '
                    f'({filename!r}): {exc}; skipped'
                )
                continue
            notes.extend(child_parsed.notes)
            name = block.name or child_path.stem
            display = instance.sheet_path.rstrip('/') + '/' + name
            uuid_component = block.uuid or name
            uuid_path = instance.uuid_path.rstrip('/') + '/' + uuid_component
            child = _Instance(child_parsed, len(instances), display or '/', uuid_path,
                              instance.depth + 1)
            instances.append(child)
            link = _Link(instance, block, child)
            instance.children.append(link)
            child.parent = link
            links.append(link)
            stack.append(canonical)
            try:
                visit(child, stack)
            finally:
                stack.pop()

    visit(root, [_canonical(root_parsed.path)])

    _note_duplicate_references(instances, notes)

    # Merge global names: power symbols and global labels are global nets.
    global_union = _GlobalUnion()
    name_groups: Dict[str, List[Any]] = {}
    for instance in instances:
        for local_root, sources in instance.root_sources.items():
            group_key = (instance.index, local_root)
            for kind in ('power', 'global'):
                for name in sources.get(kind, ()):
                    name_groups.setdefault(name, []).append(group_key)
    for keys in name_groups.values():
        first = keys[0]
        for other in keys[1:]:
            global_union.union(first, other)

    # Parent sheet pin <-> child hierarchical label.
    for link in links:
        child = link.child
        child_hierarchical: Dict[str, List[Any]] = {}
        for local_root, sources in child.root_sources.items():
            for name in sources.get('hierarchical', ()):
                child_hierarchical.setdefault(name, []).append((child.index, local_root))
        for pin in link.block.pins:
            parent_key = (link.parent.index,
                          link.parent.uf.find(kp._key(pin.x, pin.y)))
            matches = child_hierarchical.get(pin.name, [])
            if not matches:
                notes.append(
                    f'UNSUPPORTED_HIERARCHY: sheet pin {pin.name!r} on '
                    f'{link.parent.sheet_path!r} has no matching '
                    f'hierarchical_label in {child.sheet_path!r}'
                )
                continue
            for child_key in matches:
                global_union.union(parent_key, child_key)

    # Collect name candidates per global group.
    group_sources: Dict[Any, List[Tuple[int, str, int, str]]] = {}
    checkpoints: List[Tuple[int, Tuple[float, float]]] = []

    def group_for(instance: _Instance, local_root: Any) -> Any:
        return global_union.find((instance.index, local_root))

    def add_group(instance: _Instance, local_root: Any) -> Any:
        group = group_for(instance, local_root)
        group_sources.setdefault(group, [])
        return group

    for instance in instances:
        for local_root, sources in instance.root_sources.items():
            group = add_group(instance, local_root)
            bucket = group_sources[group]
            for kind, priority in (('power', 0), ('global', 1), ('hierarchical', 2),
                                   ('local', 3), ('sheet_pin', 4)):
                for name in sources.get(kind, ()):
                    bucket.append((priority, name, instance.index, instance.sheet_path))
        for symbol in instance.symbols:
            for pin in symbol.pins:
                key = kp._key(pin.x, pin.y)
                checkpoints.append((instance.index, key))
                add_group(instance, instance.uf.find(key))

    names = _choose_net_names(group_sources)

    all_symbols: List[kp.Symbol] = []
    all_wires: List[kp.Wire] = []
    all_labels: List[kp.Label] = []
    all_junctions: List[Tuple[float, float]] = []
    power_nets: Dict[str, float] = {}
    sheet_infos: List[SheetInfo] = []

    for instance in instances:
        for symbol in instance.symbols:
            for pin in symbol.pins:
                group = group_for(instance, instance.uf.find(kp._key(pin.x, pin.y)))
                pin.net = names.get(group)
        for label in instance.parsed.labels:
            group = group_for(instance, instance.uf.find(kp._key(label.x, label.y)))
            label.net = names.get(group)
        all_symbols.extend(instance.symbols)
        all_wires.extend(instance.parsed.wires)
        all_labels.extend(instance.parsed.labels)
        all_junctions.extend(instance.parsed.junctions)
        for name, voltage in instance.parsed.power_nets.items():
            existing = power_nets.get(name)
            if existing is None or (not math.isfinite(existing) and math.isfinite(voltage)):
                power_nets[name] = voltage
        if instance is not root and instance.parent is not None:
            block = instance.parent.block
            sheet_infos.append(SheetInfo(
                name=block.name,
                filename=block.filename,
                uuid=block.uuid,
                path=instance.uuid_path,
                parent_path=instance.parent.parent.uuid_path,
                depth=instance.depth,
            ))

    return kp.Schematic(
        root_parsed.path,
        root_parsed.version,
        root_parsed.generator,
        all_symbols,
        all_wires,
        all_labels,
        all_junctions,
        power_nets,
        sheet_count=len(instances),
        hierarchy_notes=notes,
        sheets=sheet_infos,
        is_hierarchical=True,
    )


def load_hierarchical_schematic(path: Any) -> kp.Schematic:
    """Parse ``path`` and assemble its full sheet hierarchy."""
    return build_hierarchical_schematic(kp._parse_sheet_file(path), kp._parse_sheet_file)


__all__ = [
    "SheetInfo",
    "build_hierarchical_schematic",
    "load_hierarchical_schematic",
]
