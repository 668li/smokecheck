"""Cross-layer verifiers and the ``run_coverify`` orchestrator.

The orchestrator ties together the schematic :class:`BoardIR`, the firmware
:class:`FirmwareIR` and the offline silicon database, then runs the nine
deterministic cross-layer rules and (optionally) the 4-state contract solver.
"""
from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path
from typing import Any, Dict, Optional

from ..ir.board_ir import extract_board_ir
from ..ir.findings import CoVerifyResult
from ..parsers.fw_loader import load_firmware
from ..parsers.kicad_pcb import (
    find_sibling_bom,
    find_sibling_pcb,
    parse_bom_csv,
    parse_kicad_pcb,
)
from ..physics import InputError
from ..silicon_db import get_silicon_db, lookup_chip
from .cross_rules import run_cross_rules
from .state_smt import solve_4state_contracts

__all__ = ['run_cross_rules', 'solve_4state_contracts', 'run_coverify', 'run_coverify_with_context']


def _load_params(params_path: Any) -> Optional[Dict[str, Any]]:
    if params_path is None:
        return None
    path = Path(params_path)
    try:
        text = path.read_text(encoding='utf-8')
    except OSError as exc:
        raise InputError(f'{path}: cannot read params file ({exc})') from exc
    try:
        data = json.loads(text)
    except json.JSONDecodeError as exc:
        raise InputError(f'{path}: invalid JSON ({exc.msg} at line {exc.lineno})') from exc
    if not isinstance(data, dict):
        raise InputError(f'{path}: params must be a JSON object')
    return data


def _resolve_override(board: Any, fw: Any, mcu: Optional[str]) -> Any:
    """Resolve the silicon spec used as an explicit override, if any."""
    if mcu:
        spec = lookup_chip(mcu)
        if spec is None:
            raise InputError(
                f'unknown MCU {mcu!r}: not present in the offline silicon database')
        return spec
    if all(getattr(item, 'silicon_spec', None) is None for item in board.mcus):
        target = getattr(fw, 'mcu_target', None)
        if target:
            return lookup_chip(target)
    return None


def _dedup_key(finding: Any) -> tuple:
    return (finding.rule, finding.pin_name, finding.net_name)


def run_coverify_with_context(
        sch_path: Any, fw_path: Any, *, pcb_path: Any = None,
        bom_path: Any = None, mcu: Optional[str] = None,
        params_path: Any = None, smt: bool = False,
        smt_backend: str = 'auto', strict: bool = False) -> tuple[CoVerifyResult, Any, Any]:
    """Run end-to-end co-verification and return ``(result, board_ir, fw_ir)``."""
    sch = Path(sch_path)
    if not sch.exists():
        raise InputError(f'{sch}: schematic path not found')

    notes: list[str] = []

    resolved_pcb = Path(pcb_path) if pcb_path is not None else find_sibling_pcb(sch)
    if pcb_path is None and resolved_pcb is not None:
        notes.append(f'auto-discovered PCB file: {resolved_pcb.name}')
    resolved_bom = Path(bom_path) if bom_path is not None else find_sibling_bom(sch)
    if bom_path is None and resolved_bom is not None:
        notes.append(f'auto-discovered BOM file: {resolved_bom.name}')

    pcb_meta = parse_kicad_pcb(resolved_pcb) if resolved_pcb is not None else None
    bom_meta = parse_bom_csv(resolved_bom) if resolved_bom is not None else None
    params = _load_params(params_path)

    db = get_silicon_db()
    board = extract_board_ir(sch, silicon_db=db, params=params,
                             pcb_meta=pcb_meta, bom_meta=bom_meta)
    fw = load_firmware(fw_path)

    override = _resolve_override(board, fw, mcu)
    if mcu:
        notes.append(f'user-selected MCU: {mcu}')

    result = run_cross_rules(board, fw, override, strict=strict)
    result.notes = notes + result.notes

    if smt:
        smt_findings, backend = solve_4state_contracts(
            board, fw, override, backend=smt_backend)
        result.smt_backend = backend
        result.notes.append(f'4-state solver backend: {backend}')

        by_key = {_dedup_key(finding): index
                  for index, finding in enumerate(result.findings)}
        for finding in smt_findings:
            key = _dedup_key(finding)
            index = by_key.get(key)
            if index is not None:
                original = result.findings[index]
                witness = replace(
                    original.witness,
                    state_assignment=dict(finding.witness.state_assignment),
                )
                result.findings[index] = replace(original, witness=witness)
                continue
            by_key[key] = len(result.findings)
            result.findings.append(finding)
        if result.findings:
            result.inconclusive = False

    return result, board, fw


def run_coverify(sch_path: Any, fw_path: Any, *, pcb_path: Any = None,
                 bom_path: Any = None, mcu: Optional[str] = None,
                 params_path: Any = None, smt: bool = False,
                 smt_backend: str = 'auto', strict: bool = False) -> CoVerifyResult:
    """Run end-to-end hardware / firmware / silicon co-verification.

    ``pcb_path`` / ``bom_path`` are auto-discovered next to the schematic when
    not supplied.  ``mcu`` overrides the silicon spec; otherwise each MCU's
    own :class:`SiliconChipSpec` (or the firmware target) is used.  With
    ``smt=True`` the 4-state contract solver runs and enriches the matching
    findings with concrete state assignments.
    """
    result, _board, _fw = run_coverify_with_context(
        sch_path,
        fw_path,
        pcb_path=pcb_path,
        bom_path=bom_path,
        mcu=mcu,
        params_path=params_path,
        smt=smt,
        smt_backend=smt_backend,
        strict=strict,
    )
    return result
