'''KiCad board (`.kicad_pcb`) and BOM metadata reader for SmokeCheck.

Only the footprint metadata needed to decide whether a part is really fitted
is extracted: reference, value, footprint name, DNP / exclude-from-BOM flags
and the common supplier part-number properties (LCSC, MPN, rating).

Both layout generations are understood:

* KiCad 8/9 boards: ``(footprint ... (property "Reference" "R1" ...))``
* KiCad 5/6/7 boards: ``(footprint ... (fp_text reference "R1" ...))``
  (KiCad 5 writes ``(module ...)`` instead of ``(footprint ...)``.)
'''
from __future__ import annotations

import csv
import io
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence

from ..kicad_parser import KicadParseError, parse_sexpr
from ..physics import InputError

BOM_MARK = chr(0xFEFF)


@dataclass
class PcbFootprintMeta:
    reference: str
    value: str
    footprint: str
    is_dnp: bool
    dnp_source: Optional[str]
    lcsc: Optional[str]
    mpn: Optional[str]
    rating: Optional[str]
    exclude_from_bom: bool


_LCSC_KEYS = ('lcsc', 'lcsc part', 'lcsc part number', 'supplier part', 'jlcpcb part')
_MPN_KEYS = ('mpn', 'partnumber', 'manufacturer part', 'manufacturer part number',
             'manufacturer_part_number', 'mfr no', 'mfr no.', 'mfr part no', 'mfr. part no.')
_RATING_KEYS = ('rating', 'voltage', 'voltage rating', 'power rating', 'current rating')
_DNP_TOKEN_RE = re.compile(r'(?<![A-Za-z0-9])(?:DNP|DNI|NM)(?![A-Za-z0-9])', re.IGNORECASE)
_REF_SPLIT_RE = re.compile(r'\s*[,;]\s*|\s+')
_REF_RANGE_RE = re.compile(r'^([A-Za-z]+)\s*(\d+)\s*[-\u2013]\s*(?:\1)?\s*(\d+)$')


def _norm_key(key: str) -> str:
    return re.sub(r'[\s_\-./]+', ' ', key.strip().lower())


def _children(node: Sequence[Any], tag: str) -> List[List[Any]]:
    return [ch for ch in node[1:] if isinstance(ch, list) and ch and ch[0] == tag]


def _field(props: Dict[str, str], keys: Sequence[str]) -> Optional[str]:
    for key in keys:
        value = props.get(key)
        if value is not None and value.strip():
            return value.strip()
    return None


def _attr_flags(node: Sequence[Any]) -> set[str]:
    return {str(a).lower() for a in node[1:] if not isinstance(a, list)}


def _flag_text(value: Optional[str]) -> Optional[bool]:
    '''Interpret a boolean-ish property value; ``None`` when not a flag.'''
    if value is None:
        return None
    text = value.strip().lower()
    if text == '':
        return True
    if text in ('yes', 'y', 'true', '1'):
        return True
    if text in ('no', 'n', 'false', '0'):
        return False
    return None


def _footprint_meta(node: Sequence[Any]) -> PcbFootprintMeta:
    footprint_name = str(node[1])
    reference = ''
    value = ''
    props: Dict[str, str] = {}
    for prop in _children(node, 'property'):
        if len(prop) > 2 and not isinstance(prop[1], list) and not isinstance(prop[2], list):
            props[_norm_key(str(prop[1]))] = str(prop[2])
    for text_node in _children(node, 'fp_text'):
        if len(text_node) > 2 and not isinstance(text_node[2], list):
            if text_node[1] == 'reference':
                reference = str(text_node[2])
            elif text_node[1] == 'value':
                value = str(text_node[2])
    reference = props.get('reference', reference)
    value = props.get('value', value)

    attr_flags: set[str] = set()
    for attr_node in _children(node, 'attr'):
        attr_flags |= _attr_flags(attr_node)

    exclude_from_bom = 'exclude_from_bom' in attr_flags
    dnp_flag = 'dnp' in attr_flags
    dnp_source: Optional[str] = 'pcb_attr_dnp' if dnp_flag else None
    value_is_dnp = bool(_DNP_TOKEN_RE.search(value))

    # KiCad 8/9 may mirror the flags as properties. An empty value means "set".
    for key in ('dnp', 'exclude from bom', 'exclude_from_bom'):
        if key not in props:
            continue
        flag = _flag_text(props[key])
        if flag is None:
            continue
        if 'dnp' == key:
            if flag:
                dnp_flag = True
                dnp_source = 'pcb_property_dnp'
            else:
                dnp_flag = False
                dnp_source = None
        else:
            exclude_from_bom = exclude_from_bom or flag

    # A part that is explicitly kept out of the BOM and whose value says DNP
    # is not fitted; either fact alone is not enough.
    if not dnp_flag and exclude_from_bom and value_is_dnp:
        dnp_flag = True
        dnp_source = 'pcb_property_dnp'
    return PcbFootprintMeta(
        reference=reference,
        value=value,
        footprint=footprint_name,
        is_dnp=dnp_flag,
        dnp_source=dnp_source,
        lcsc=_field(props, _LCSC_KEYS),
        mpn=_field(props, _MPN_KEYS),
        rating=_field(props, _RATING_KEYS),
        exclude_from_bom=exclude_from_bom,
    )


def _read_text(path: Path) -> str:
    try:
        text = path.read_text(encoding='utf-8-sig')
    except FileNotFoundError as exc:
        raise InputError(f'{path}: board file not found') from exc
    except IsADirectoryError as exc:
        raise InputError(f'{path}: is a directory') from exc
    except UnicodeDecodeError as exc:
        raise InputError(f'{path}: file is not valid UTF-8 ({exc.reason})') from exc
    except OSError as exc:
        raise InputError(f'{path}: cannot read file ({exc.strerror})') from exc
    return text


def parse_kicad_pcb(path: Any) -> Dict[str, PcbFootprintMeta]:
    '''Load a `.kicad_pcb` file and return footprint metadata keyed by reference.

    Footprints without a reference (logos, mounting holes with no designator)
    are skipped.
    '''
    board_path = Path(path)
    if not board_path.exists():
        raise InputError(f'{board_path}: board file not found')
    text = _read_text(board_path)
    if not text.strip():
        raise InputError(f'{board_path}: empty board file')
    try:
        root_list = parse_sexpr(text)
    except KicadParseError as exc:
        raise InputError(f'{board_path}: {exc}') from exc
    if not root_list or not isinstance(root_list[0], list) or not root_list[0]:
        raise InputError(f'{board_path}: not an S-expression document')
    root = root_list[0]
    if root[0] != 'kicad_pcb':
        got = str(root[0]) if isinstance(root[0], str) else f'<{type(root[0]).__name__}>'
        raise InputError(f'{board_path}: expected a kicad_pcb root, got {got}')
    out: Dict[str, PcbFootprintMeta] = {}
    for node in root[1:]:
        if isinstance(node, list) and node and node[0] in ('footprint', 'module') \
                and len(node) > 1 and not isinstance(node[1], list):
            meta = _footprint_meta(node)
            if meta.reference:
                out[meta.reference] = meta
    return out


_DNP_HEADER_RE = re.compile(r'(?i)^\s*(dnp|populate|fitted|do not populate|do_not_populate|'
                           r'dnp\?|assembly|assemble|populated|placement)\s*$')
_REF_HEADER_RE = re.compile(r'(?i)^(designators?|references?|refs?|parts?|component\s*id|'
                           r'components?|reference\s*designators?|designator)$')
_VALUE_HEADER_RE = re.compile(r'(?i)^(comment|value|values|part\s*name|description|part)$')
_FOOTPRINT_HEADER_RE = re.compile(r'(?i)^(footprints?|package|case)$')
_LCSC_HEADER_RE = re.compile(r'(?i)^(lcsc|lcsc\s*part|lcsc\s*part\s*number|jlcpcb\s*part.*|'
                            r'supplier\s*part.*|supplier\s*part\s*number)$')
_MPN_HEADER_RE = re.compile(r'(?i)^(mpn|part\s*number|partnumber|manufacturer[_\s]*part.*|mfr[_\s]*no\.?|'
                           r'manufacturer\s*part\s*number|manufacturer\s*name)$')
_RATING_HEADER_RE = re.compile(r'(?i)^(rating|voltage|voltage\s*rating)$')
_BOM_FILENAME_RE = re.compile(r'(?i)bom')


def _split_refs(cell: str) -> List[str]:
    refs: List[str] = []
    for token in _REF_SPLIT_RE.split(cell.strip()):
        if not token:
            continue
        match = _REF_RANGE_RE.match(token)
        if match:
            prefix, first, last = match.group(1), int(match.group(2)), int(match.group(3))
            width = len(match.group(2))
            if 0 <= last - first <= 500:
                for number in range(first, last + 1):
                    refs.append(f'{prefix}{number:0{width}d}')
            continue
        refs.append(token)
    return refs


def _detect_dialect(text: str) -> str:
    sample = text.splitlines()[0] if text else ''
    for delimiter in ('\t', ';', ','):
        if delimiter in sample:
            return delimiter
    return ','


def parse_bom_csv(path: Any) -> Dict[str, PcbFootprintMeta]:
    '''Load a BOM CSV and return one entry per reference designator.

    The delimiter (comma / semicolon / tab) is detected from the header
    line.  A cell may hold several references (``"R1, R2, R3"`` or
    ``"R1-R3"``); each designator gets its own entry.  A ``DNP`` style
    column marks parts that are not fitted.
    '''
    bom_path = Path(path)
    if not bom_path.exists():
        raise InputError(f'{bom_path}: BOM file not found')
    text = _read_text(bom_path)
    if not text.strip():
        raise InputError(f'{bom_path}: empty BOM file')
    dialect = _detect_dialect(text)
    rows = list(csv.reader(io.StringIO(text), delimiter=dialect))
    rows = [row for row in rows if any(cell.strip() for cell in row)]
    if not rows:
        raise InputError(f'{bom_path}: empty BOM file')
    header_row = 0
    for index, row in enumerate(rows[:30]):
        normalized = [_norm_key(cell) for cell in row]
        if any(_REF_HEADER_RE.match(cell) for cell in normalized):
            header_row = index
            break
    else:
        raise InputError(f'{bom_path}: no header row with a reference/designator column')
    header = [_norm_key(cell) for cell in rows[header_row]]
    col_ref = next(i for i, cell in enumerate(header) if _REF_HEADER_RE.match(cell))
    col_value = next((i for i, cell in enumerate(header) if _VALUE_HEADER_RE.match(cell)), None)
    col_fp = next((i for i, cell in enumerate(header) if _FOOTPRINT_HEADER_RE.match(cell)), None)
    col_lcsc = next((i for i, cell in enumerate(header) if _LCSC_HEADER_RE.match(cell)), None)
    col_mpn = next((i for i, cell in enumerate(header) if _MPN_HEADER_RE.match(cell)), None)
    col_rating = next((i for i, cell in enumerate(header) if _RATING_HEADER_RE.match(cell)), None)
    col_dnp = next((i for i, cell in enumerate(header) if _DNP_HEADER_RE.match(cell)), None)
    out: Dict[str, PcbFootprintMeta] = {}
    for row in rows[header_row + 1:]:
        def cell_at(index: Optional[int]) -> str:
            if index is None or index >= len(row):
                return ''
            return row[index].strip()
        ref_cell = cell_at(col_ref)
        if not ref_cell:
            continue
        value = cell_at(col_value)
        dnp_cell = cell_at(col_dnp)
        dnp_text = dnp_cell.lower()
        if col_dnp is None:
            is_dnp = False
        elif _DNP_HEADER_RE.match(header[col_dnp]) and header[col_dnp] in ('dnp', 'do not populate', 'do_not_populate', 'dnp?'):
            is_dnp = dnp_text in ('yes', 'y', 'true', '1', 'x', 'dnp', 'dni', 'nm',
                                  'checked', 'do not populate', 'not fitted', 'not populated')
        else:
            # "Populate" / "Fitted" / "Assembly" columns state the positive fact:
            # an explicit "no" means the part is not fitted.
            positive_absent = dnp_text in ('no', 'n', 'false', '0', 'dnp', 'not fitted', 'not populated')
            is_dnp = bool(dnp_text) and positive_absent
        value_says_dnp = bool(_DNP_TOKEN_RE.search(value)) or bool(_DNP_TOKEN_RE.search(ref_cell))
        if not is_dnp and value_says_dnp:
            is_dnp = True
        refs = _split_refs(ref_cell)
        if not refs:
            continue
        for ref in refs:
            out[ref] = PcbFootprintMeta(
                reference=ref,
                value=value,
                footprint=cell_at(col_fp),
                is_dnp=is_dnp,
                dnp_source='bom_column' if dnp_cell else ('bom_value' if value_says_dnp else None),
                lcsc=cell_at(col_lcsc) or None,
                mpn=cell_at(col_mpn) or None,
                rating=cell_at(col_rating) or None,
                exclude_from_bom=is_dnp,
            )
    return out


def find_sibling_pcb(sch_path: Any) -> Optional[Path]:
    '''Return the `.kicad_pcb` next to a schematic, if exactly one exists.'''
    sch = Path(sch_path)
    folder = sch.parent if str(sch) else Path.cwd()
    if not folder.is_dir():
        return None
    boards = sorted(p for p in folder.glob('*.kicad_pcb') if p.is_file())
    return boards[0] if len(boards) == 1 else None


def find_sibling_bom(sch_path: Any) -> Optional[Path]:
    '''Return the BOM CSV next to a schematic, if one uniquely matches.'''
    folder = Path(sch_path).parent
    if not folder.is_dir():
        return None
    cands = sorted(p for p in folder.glob('*.csv') if p.is_file() and _BOM_FILENAME_RE.search(p.stem))
    if len(cands) == 1:
        return cands[0]
    # A lone CSV next to the schematic is the BOM when nothing else matches.
    all_csv = sorted(p for p in folder.glob('*.csv') if p.is_file())
    return all_csv[0] if len(cands) == 0 and len(all_csv) == 1 else None
