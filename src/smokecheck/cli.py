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
from .physics import AuditResult, InputError, load_and_audit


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

    audit = sub.add_parser('audit', help='run the 6 anti-smoke physics rules on a design JSON')
    audit.add_argument('design', help='path to design JSON')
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

    demo = sub.add_parser('demo', help='run the bundled examples')
    demo.add_argument('--json', action='store_true', help='machine-readable JSON output')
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
    res = load_and_audit(args.design, strict=args.strict, strict_derating=args.strict_derating)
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


def _find_examples() -> Path:
    for base in (Path(__file__).resolve().parents[2] / 'examples', Path.cwd() / 'examples'):
        if (base / 'smoke-board-bad.json').is_file():
            return base
    raise InputError('examples/ directory not found (run from a repository checkout)')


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
        return _cmd_demo(args)
    except (InputError, ValueError, OSError, OverflowError, RecursionError) as exc:
        msg = _describe(exc)
        print(f'smokecheck: error: {msg}', file=sys.stderr)
        if getattr(args, 'json', False):
            print(_dump({'status': 'ERROR', 'exit_code': 2, 'error': msg}))
        return 2


if __name__ == '__main__':
    raise SystemExit(main())
