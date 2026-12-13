'''SmokeCheck command line interface.

Exit codes (all commands): 0 = PASS, 1 = FAIL, 2 = usage / input error.
'''
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional

from . import __version__
from .ldo_spec import LdoResult, verify_ldo_spec
from .physics import AuditResult, InputError, audit_design, load_and_audit, read_json_file
from .report_html import render_report, write_report


def _configure_stdio() -> None:
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, 'reconfigure', None)
        if reconfigure is not None:
            try:
                reconfigure(encoding='utf-8', errors='replace')
            except (ValueError, OSError):
                pass


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog='smokecheck',
        description='Catch the magic smoke before you order the PCB.',
    )
    parser.add_argument('--version', action='version', version=f'smokecheck {__version__}')
    sub = parser.add_subparsers(dest='command')

    audit = sub.add_parser('audit', help='run the 6 anti-smoke physics rules on a design')
    audit.add_argument('design', help='path to design JSON or .kicad_sch')
    audit.add_argument('--params', default=None,
                       help='optional JSON sidecar with LDO/IO operating conditions for .kicad_sch')
    audit.add_argument('--strict', action='store_true',
                       help='treat every WARN as a failure (exit 1)')
    audit.add_argument('--strict-derating', action='store_true',
                       help='treat capacitor derating WARN as SMOKE')
    audit.add_argument('--json', action='store_true', help='machine-readable JSON output')

    ldo = sub.add_parser('ldo', help='verify LDO DC/AC sweeps against a spec')
    ldo.add_argument('--spec', required=True, help='path to spec JSON')
    ldo.add_argument('--dc-csv', default=None, help='DC sweep CSV')
    ldo.add_argument('--ac-csv', default=None, help='AC Bode/PSRR sweep CSV')
    ldo.add_argument('--json', action='store_true', help='machine-readable JSON output')

    report = sub.add_parser('report', help='write a single-file interactive HTML report')
    report.add_argument('design', help='path to design JSON or .kicad_sch')
    report.add_argument('--out', default='smokecheck-report.html', help='output HTML path')
    report.add_argument('--params', default=None,
                        help='optional JSON sidecar with LDO/IO operating conditions for .kicad_sch')
    report.add_argument('--spec', default=None, help='optional LDO spec JSON to embed')
    report.add_argument('--dc-csv', default=None, help='optional LDO DC sweep CSV')
    report.add_argument('--ac-csv', default=None, help='optional LDO AC sweep CSV')
    report.add_argument('--title', default=None, help='report title')
    report.add_argument('--strict', action='store_true',
                        help='treat every WARN as a failure (exit 1)')
    report.add_argument('--strict-derating', action='store_true',
                        help='treat capacitor derating WARN as SMOKE')

    demo = sub.add_parser('demo', help='run the bundled examples')
    demo.add_argument('--json', action='store_true', help='machine-readable JSON output')

    cov = sub.add_parser('coverify', help='cross-layer KiCad schematic + firmware electrical verification')
    cov.add_argument('design', help='path to root .kicad_sch file')
    cov.add_argument('--fw', required=True, help='path to firmware file or project dir (.ioc, .dts, ESP-IDF)')
    cov.add_argument('--pcb', default=None, help='optional explicit .kicad_pcb path')
    cov.add_argument('--bom', default=None, help='optional explicit BOM CSV path')
    cov.add_argument('--mcu', default=None, help='override MCU part number in SiliconDB')
    cov.add_argument('--params', default=None, help='optional params JSON sidecar')
    cov.add_argument('--smt', action='store_true', help='enable 4-state (Reset/Boot/Active/Sleep) SMT solver')
    cov.add_argument('--smt-backend', default='auto', choices=('auto', 'z3', 'builtin'),
                     help='SMT solver backend (default: auto)')
    cov.add_argument('--strict', action='store_true', help='treat WARN as failure (exit 1)')
    cov.add_argument('--json', action='store_true', help='machine-readable JSON output')
    cov.add_argument('--html', default=None, help='write interactive dual-column HTML report to path')
    return parser


def _dump(obj: Any) -> str:
    return json.dumps(obj, ensure_ascii=False, indent=2)


# ---------------------------------------------------------------- formatting

def format_audit(path: Any, res: AuditResult) -> str:
    lines = [f'SmokeCheck audit: {path}']
    if not res.findings:
        lines.append('  no findings')
    for f in res.findings:
        lines.append(f'[{f.severity}] {f.rule} @ {f.component_id}')
        lines.append(f'    {f.message}')
        lines.append(f'    calc: {f.formula}')
        lines.append(f'    fix:  {f.fix}')
    mode = ''
    if res.strict:
        mode = ', strict'
    elif res.strict_derating:
        mode = ', strict-derating'
    if res.notes:
        lines.append('notes:')
        lines.extend(f'  - {note}' for note in res.notes)
    lines.append(f'Result: {res.status} ({res.smoke_count} SMOKE, {res.warn_count} WARN{mode})')
    return '\n'.join(lines)


def _fmt_val(value: Optional[float]) -> str:
    return 'n/a' if value is None else f'{value:.4g}'


def format_ldo(res: LdoResult) -> str:
    title = res.part_name or 'LDO'
    lines = [f'SmokeCheck LDO spec: {title} (Vout_nom={res.vout_nom_v:g}V)']
    for m in res.metrics:
        status = 'PASS' if m.passed else 'FAIL'
        lines.append(
            f'  {status}  {m.name:<20} {_fmt_val(m.value):>10} {m.unit:<6} '
            f'{m.op} {m.limit:g} {m.unit}  ({m.detail})')
    lines.append(f'Result: {res.status} ({sum(1 for m in res.metrics if m.passed)}/{len(res.metrics)} metrics passed)')
    return '\n'.join(lines)


# ---------------------------------------------------------------- commands

def _cmd_audit(args: argparse.Namespace) -> int:
    if args.params is not None and Path(args.design).suffix.lower() != '.kicad_sch':
        raise InputError('--params is only supported for .kicad_sch designs')
    res = load_and_audit(args.design, strict=args.strict, strict_derating=args.strict_derating,
                         params=args.params)
    if args.json:
        data = res.to_dict()
        data['design'] = str(args.design)
        print(_dump(data))
    else:
        print(format_audit(args.design, res))
    return res.exit_code


def _cmd_ldo(args: argparse.Namespace) -> int:
    res = verify_ldo_spec(args.spec, args.dc_csv, args.ac_csv)
    if args.json:
        print(_dump(res.to_dict()))
    else:
        print(format_ldo(res))
    return res.exit_code


def _load_design(path: Any, params: Any = None) -> Dict[str, Any]:
    p = Path(path)
    if p.suffix.lower() == '.kicad_sch':
        from .kicad_parser import load_kicad_design
        return load_kicad_design(p, params_path=params)
    if params is not None:
        raise InputError('--params is only supported for .kicad_sch designs')
    data = read_json_file(p)
    if not isinstance(data, dict):
        raise InputError(f'{path}: design root must be a JSON object')
    return data


def _cmd_report(args: argparse.Namespace) -> int:
    if not args.spec and (args.dc_csv or args.ac_csv):
        raise InputError('--dc-csv/--ac-csv require --spec')
    design = _load_design(args.design, args.params)
    audit = audit_design(design, strict=args.strict, strict_derating=args.strict_derating)
    ldo_results: List[LdoResult] = []
    if args.spec:
        ldo_results.append(verify_ldo_spec(args.spec, args.dc_csv, args.ac_csv))
    html = render_report(design, audit, ldo_results, title=args.title)
    write_report(args.out, html)
    smoke = sum(1 for f in audit.findings if f.severity == 'SMOKE')
    warn = sum(1 for f in audit.findings if f.severity == 'WARN')
    summary = f'{smoke} SMOKE, {warn} WARN'
    if ldo_results:
        ldo_fail = sum(1 for r in ldo_results if r.exit_code != 0)
        summary += f', {ldo_fail}/{len(ldo_results)} LDO FAIL'
    print(f'SmokeCheck report: {args.out} ({summary})')
    if audit.exit_code != 0 or any(r.exit_code != 0 for r in ldo_results):
        return 1
    return 0


def _find_examples() -> Path:
    for base in (
        Path(__file__).resolve().parent / 'examples',
        Path(__file__).resolve().parents[2] / 'examples',
        Path.cwd() / 'examples',
    ):
        if (base / 'smoke-board-bad.json').is_file():
            return base
    raise InputError('examples/ directory not found (reinstall the package or run from a repository checkout)')


def _cmd_demo(args: argparse.Namespace) -> int:
    ex = _find_examples()
    steps: List[Dict[str, Any]] = []
    bad = load_and_audit(ex / 'smoke-board-bad.json')
    steps.append({'name': 'audit smoke-board-bad.json', 'expected_exit': 1, 'exit_code': bad.exit_code,
                  'detail': f'{bad.smoke_count} SMOKE, {bad.warn_count} WARN',
                  'rules': sorted({f.rule for f in bad.findings})})
    good = load_and_audit(ex / 'clean-board-good.json', strict=True)
    steps.append({'name': 'audit clean-board-good.json --strict', 'expected_exit': 0,
                  'exit_code': good.exit_code, 'detail': f'{len(good.findings)} findings'})
    spec = ex / 'ldo_spec_target.json'
    lp = verify_ldo_spec(spec, ex / 'ldo_dc_pass.csv', ex / 'ldo_ac_pass.csv')
    steps.append({'name': 'ldo pass sweeps', 'expected_exit': 0, 'exit_code': lp.exit_code,
                  'detail': f'{sum(1 for m in lp.metrics if m.passed)}/{len(lp.metrics)} metrics passed'})
    lf = verify_ldo_spec(spec, ex / 'ldo_dc_fail.csv', ex / 'ldo_ac_fail.csv')
    steps.append({'name': 'ldo fail sweeps', 'expected_exit': 1, 'exit_code': lf.exit_code,
                  'detail': f'{sum(1 for m in lf.metrics if m.passed)}/{len(lf.metrics)} metrics passed'})
    ok = all(s['exit_code'] == s['expected_exit'] for s in steps)
    if args.json:
        print(_dump({'status': 'PASS' if ok else 'FAIL', 'exit_code': 0 if ok else 1, 'steps': steps}))
    else:
        print('SmokeCheck demo')
        for s in steps:
            mark = 'ok ' if s['exit_code'] == s['expected_exit'] else 'BAD'
            print(f"  [{mark}] {s['name']}: exit {s['exit_code']} (expected {s['expected_exit']}) - {s['detail']}")
        print('  rules caught on bad board: ' + ', '.join(steps[0]['rules']))
        for f in bad.findings:
            if f.rule == 'MAGIC_SMOKE_THERMAL' and f.severity == 'SMOKE':
                print('  e.g. ' + f.message)
                break
        print('Demo result: ' + ('PASS' if ok else 'FAIL'))
    return 0 if ok else 1


def format_coverify(path: Any, res: Any) -> str:
    lines = [f'SmokeCheck coverify: {path} (smt={res.smt_backend})']
    if not res.findings:
        lines.append('  no cross-layer findings')
    for f in res.findings:
        lines.append(f'[{f.severity}] {f.rule} @ {f.component_id}.{f.pin_name} ({f.net_name})')
        lines.append(f'    hw:  {f.hw_loc}  <->  fw: {f.fw_loc}')
        lines.append(f'    sil: {f.silicon_fact}')
        lines.append(f'    calc: {f.formula}')
        lines.append(f'    fix:  {f.fix}')
    mode = ', strict' if res.strict else ''
    if res.incomplete:
        lines.append(f'incomplete ({len(res.incomplete)}):')
        for item in res.incomplete:
            lines.append(f'  - {item.get("component_id", "MCU")}: {item.get("detail") or item.get("reason") or ""}')
    if res.notes:
        lines.append('notes:')
        lines.extend(f'  - {note}' for note in res.notes)
    matched_info = (f', matched_pins={res.matched_pin_count}'
                    if getattr(res, 'matched_pin_count', -1) >= 0 else '')
    lines.append(f'Result: {res.status} ({res.smoke_count} SMOKE, {res.warn_count} WARN{matched_info}{mode})')
    return '\n'.join(lines)


def _cmd_coverify(args: argparse.Namespace) -> int:
    from .verifiers import run_coverify_with_context
    res, board, fw = run_coverify_with_context(
        args.design,
        args.fw,
        pcb_path=args.pcb,
        bom_path=args.bom,
        mcu=args.mcu,
        params_path=args.params,
        smt=args.smt,
        smt_backend=args.smt_backend,
        strict=args.strict,
    )
    if args.html:
        from .report_coverify import render_coverify_report, write_coverify_report
        html_text = render_coverify_report(res, board=board, fw=fw, fw_path=args.fw)
        write_coverify_report(args.html, html_text)
    if args.json:
        data = res.to_dict()
        data['design'] = str(args.design)
        data['fw'] = str(args.fw)
        if args.html:
            data['html'] = str(args.html)
        print(_dump(data))
    else:
        print(format_coverify(args.design, res))
        if args.html:
            print(f'HTML report: {args.html}')
    return res.exit_code


def _describe(exc: BaseException) -> str:
    if isinstance(exc, OSError) and exc.strerror:
        return f'{exc.strerror}: {exc.filename}' if exc.filename else str(exc.strerror)
    return str(exc) or exc.__class__.__name__


def main(argv: Optional[List[str]] = None) -> int:
    _configure_stdio()
    parser = _build_parser()
    try:
        args = parser.parse_args(argv)
    except SystemExit as exc:
        code = exc.code
        if code is None:
            return 0
        return code if isinstance(code, int) else 2
    if args.command is None:
        parser.print_usage(sys.stderr)
        return 2
    try:
        if args.command == 'audit':
            return _cmd_audit(args)
        if args.command == 'ldo':
            return _cmd_ldo(args)
        if args.command == 'report':
            return _cmd_report(args)
        if args.command == 'coverify':
            return _cmd_coverify(args)
        return _cmd_demo(args)
    except (InputError, ValueError, OSError, OverflowError, RecursionError) as exc:
        msg = _describe(exc)
        print(f'smokecheck: error: {msg}', file=sys.stderr)
        if getattr(args, 'json', False):
            print(_dump({'status': 'ERROR', 'exit_code': 2, 'error': msg}))
        return 2


if __name__ == '__main__':
    raise SystemExit(main())
