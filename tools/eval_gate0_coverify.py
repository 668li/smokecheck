#!/usr/bin/env python3
"""End-to-end `smokecheck coverify --smt` evaluation across real Gate 0 repos.

True root schematic selection: excludes `.kicad_sch` files that are referenced
via `(sheet ... (property "Sheetfile" "..."))` by another schematic in the same
repository so hierarchical projects are always evaluated from their root sheet.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT / 'src') not in sys.path:
    sys.path.insert(0, str(REPO_ROOT / 'src'))

from smokecheck.parsers.kicad_pcb import find_sibling_bom, find_sibling_pcb
from smokecheck.physics import InputError
from smokecheck.report_coverify import render_coverify_report, write_coverify_report
from smokecheck.verifiers import run_coverify_with_context


_SHEETFILE_RE = re.compile(r'\(property\s+"Sheetfile"\s+"([^"]+)"', re.IGNORECASE)


def find_root_schematics(repo_dir: Path) -> list[Path]:
    schs = sorted(
        p for p in repo_dir.rglob('*.kicad_sch')
        if p.is_file() and p.read_text(encoding='utf-8', errors='ignore').lstrip('\ufeff \t\r\n').startswith('(kicad_sch')
    )
    non_arch = [
        p for p in schs
        if not any(part.lower() in ('archiv', 'archive', 'archived') for part in p.relative_to(repo_dir).parts)
    ]
    if non_arch:
        schs = non_arch
    referenced: set[Path] = set()
    for p in schs:
        txt = p.read_text(encoding='utf-8', errors='ignore')
        for m in _SHEETFILE_RE.finditer(txt):
            target = (p.parent / m.group(1)).resolve()
            referenced.add(target)
    roots = [p for p in schs if p.resolve() not in referenced]
    if not roots:
        roots = schs
    iocs = [p for p in repo_dir.rglob('*.ioc') if p.is_file() and '.git' not in p.parts]
    ioc_stems = {p.stem.lower() for p in iocs} | {p.parent.name.lower() for p in iocs}
    # Prefer hierarchical root schematics and schematics with a matching firmware stem/subproject.
    has_sheet = {
        p: bool(re.search(r'\(sheet\s', p.read_text(encoding='utf-8', errors='ignore')))
        for p in roots
    }
    roots.sort(key=lambda p: (
        0 if (p.stem.lower() in ioc_stems or p.parent.name.lower() in ioc_stems) else 1,
        0 if has_sheet[p] else 1,
        len(p.parts),
        len(p.name),
    ))
    return roots


def _pick_fw_target(repo_dir: Path, sch: Path) -> Path:
    """Pick the most specific firmware path for ``sch`` (avoids mixing monorepo subprojects)."""
    iocs = sorted(
        p for p in repo_dir.rglob('*.ioc')
        if p.is_file() and '.git' not in p.parts
        and not any(part.lower() in ('archiv', 'archive', 'archived') for part in p.relative_to(repo_dir).parts)
    )
    if len(iocs) >= 1:
        same_dir = [p for p in iocs if sch.parent in p.parents or p.parent == sch.parent]
        if len(same_dir) == 1:
            return same_dir[0]
        stem_match = [p for p in iocs if p.stem.lower() in sch.stem.lower() or sch.stem.lower() in p.stem.lower()]
        if stem_match:
            return stem_match[0]
        if len(iocs) > 1:
            fw_named = [p for p in iocs if p.name.lower() == 'firmware.ioc']
            return fw_named[0] if fw_named else iocs[0]
    return repo_dir


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument('--repos-dir', default='D:/tmp/smokecheck-v1/gate0-repos')
    ap.add_argument('--reports-dir', default='D:/tmp/smokecheck-v1/reports')
    ap.add_argument('--out-json', default='D:/tmp/smokecheck-v1/gate0-coverify-eval.json')
    args = ap.parse_args()

    repos_root = Path(args.repos_dir)
    reports_dir = Path(args.reports_dir)
    reports_dir.mkdir(parents=True, exist_ok=True)

    results: list[dict[str, Any]] = []
    crashes = 0
    html_written = 0

    for repo_dir in sorted(p for p in repos_root.iterdir() if p.is_dir()):
        roots = find_root_schematics(repo_dir)
        # Try root schematic(s); pick the one with MCUs detected if multiple boards exist in one repo.
        best_payload: dict[str, Any] | None = None
        for sch in roots[:4]:
            pcb = find_sibling_pcb(sch) or next(iter(sorted(repo_dir.rglob('*.kicad_pcb'))), None)
            bom = find_sibling_bom(sch)
            fw_target = _pick_fw_target(repo_dir, sch)
            try:
                res, board, fw = run_coverify_with_context(
                    sch,
                    fw_target,
                    pcb_path=pcb,
                    bom_path=bom,
                    smt=True,
                    smt_backend='auto',
                )
            except InputError as exc:
                cand = {
                    'repo': repo_dir.name,
                    'schematic': str(sch.relative_to(repo_dir)),
                    'status': 'UNSUPPORTED_INPUT',
                    'error': str(exc),
                    'sheet_count': 0,
                    'mcus': [],
                    'pcb_enriched': False,
                    'smt_backend': 'none',
                    'findings': [],
                    'incomplete': [],
                }
                if best_payload is None:
                    best_payload = cand
                continue
            except Exception as exc:
                crashes += 1
                best_payload = {
                    'repo': repo_dir.name,
                    'schematic': str(sch.relative_to(repo_dir)),
                    'status': 'CRASH',
                    'error': f'{type(exc).__name__}: {exc}',
                    'findings': [],
                }
                break

            cand = {
                'repo': repo_dir.name,
                'schematic': str(sch.relative_to(repo_dir)),
                'status': res.status,
                'sheet_count': board.sheet_count,
                'mcus': [
                    {
                        'ref': m.ref,
                        'value': m.value,
                        'silicon': m.silicon_spec.part_number if m.silicon_spec else None,
                        'pin_count': len(m.pin_contexts),
                    }
                    for m in board.mcus
                ],
                'fw_kind': fw.source_kind,
                'fw_pins': len(fw.pins),
                'fw_buses': len(fw.buses),
                'pcb_enriched': board.pcb_enriched,
                'smt_backend': res.smt_backend,
                'smoke_count': res.smoke_count,
                'warn_count': res.warn_count,
                'incomplete': res.incomplete,
                'findings': [f.to_dict() for f in res.findings],
            }
            if best_payload is None or (len(cand['mcus']) > len(best_payload.get('mcus', []))) or (
                len(cand['findings']) > len(best_payload.get('findings', []))
            ):
                best_payload = cand
                best_objs = (res, board, fw)
                if cand['mcus']:
                    # keep scanning only if no silicon match yet
                    if any(m['silicon'] for m in cand['mcus']):
                        break

        if best_payload is not None:
            results.append(best_payload)
            if best_payload.get('status') in ('PASS', 'FAIL') and (html_written < 4 or best_payload.get('findings')):
                try:
                    res_o, board_o, fw_o = best_objs
                    html_txt = render_coverify_report(
                        res_o, board=board_o, fw=fw_o, fw_path=repo_dir, title=repo_dir.name.replace('__', '/')
                    )
                    write_coverify_report(reports_dir / f'{repo_dir.name}.html', html_txt)
                    html_written += 1
                except Exception:
                    pass

    out_path = Path(args.out_json)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps({'crashes': crashes, 'repos': results}, indent=2, ensure_ascii=False), encoding='utf-8')

    print(f'Evaluated {len(results)} repos, crashes={crashes}, html_reports={html_written}')
    for r in results:
        mcus = ', '.join(f"{m['value']}->{m['silicon']}" for m in r.get('mcus', [])) or 'none'
        print(f"  {r['repo']:44s} | {r['status']:17s} | sh={r.get('sheet_count',0):2d} | mcu=[{mcus}] | F={len(r.get('findings',[]))}")
        for f in r.get('findings', []):
            print(f"     -> [{f['severity']}] {f['rule']} @ {f['component_id']}.{f['pin_name']} ({f['net_name']}): {f['message']}")
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
