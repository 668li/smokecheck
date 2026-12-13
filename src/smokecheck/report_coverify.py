"""Dual-column zero-dependency interactive HTML report for SmokeCheck coverify.

Left pane: Hardware schematic topology, voltage-domain SVG, and MCU pin cards.
Right pane: Firmware source lines (with line numbers) and parsed pin intents.
Clicking any finding card, hardware pin, or firmware location highlights and
scrolls the paired cross-layer artifact into view.  Zero external URLs.
"""
from __future__ import annotations

import html
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence

from . import __version__
from .ir.findings import CoVerifyResult, CrossLayerFinding

_SEV_ORDER = {'SMOKE': 0, 'WARN': 1}
_STATES = ('Reset', 'Boot', 'Active', 'Sleep')


def _e(value: Any) -> str:
    return html.escape(str(value), quote=True)


def _domain_svg(result: CoVerifyResult, board: Any) -> str:
    rails: Dict[str, float] = {}
    if board is not None and getattr(board, 'rails', None):
        rails = {str(k): float(v) for k, v in board.rails.items()}
    elif isinstance(result.board_summary, dict) and isinstance(result.board_summary.get('rails'), dict):
        rails = {str(k): float(v) for k, v in result.board_summary['rails'].items()}

    mcus = list(getattr(board, 'mcus', []) or []) if board is not None else []
    switches = list(getattr(board, 'power_switches', []) or []) if board is not None else []

    if not rails and not mcus:
        return '<div class="empty-box">No rail or MCU topology available.</div>'

    smoke_nets = {f.net_name for f in result.findings if f.severity == 'SMOKE' and f.net_name}
    smoke_pins = {f.pin_name for f in result.findings if f.severity == 'SMOKE' and f.pin_name}

    width = 640
    row_h = 54
    items = sorted(rails.items(), key=lambda kv: (-kv[1], kv[0]))[:8]
    height = max(120, 48 + max(len(items), len(mcus), 1) * row_h)

    svg: List[str] = [
        f'<svg class="domain-svg" viewBox="0 0 {width} {height}" role="img" '
        'aria-label="Hardware voltage domains and MCU boundary" xmlns="http://www.w3.org/2000/svg">',
        '<defs><marker id="cv-arrow" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="6" '
        'markerHeight="6" orient="auto"><path d="M 0 0 L 10 5 L 0 10 z" fill="currentColor"/></marker></defs>',
    ]
    for idx, (name, volts) in enumerate(items):
        y = 26 + idx * row_h
        is_bad = name in smoke_nets
        cls = 'svg-rail svg-smoke' if is_bad else 'svg-rail'
        svg.append(
            f'<g class="{cls}" transform="translate(20,{y})">'
            '<rect width="200" height="36" rx="8"/>'
            f'<text x="12" y="23" class="svg-label">{_e(name)} ({volts:g}V)</text>'
            '</g>'
        )
        svg.append(
            f'<line x1="220" y1="{y + 18}" x2="355" y2="62" class="svg-wire" marker-end="url(#cv-arrow)"/>'
        )

    mcu_label = 'MCU'
    if mcus:
        mcu_label = f'{mcus[0].ref}: {mcus[0].value or "MCU"}'
    elif isinstance(result.firmware_summary, dict) and result.firmware_summary.get('mcu_target'):
        mcu_label = str(result.firmware_summary['mcu_target'])
    mcu_cls = 'svg-mcu svg-smoke' if smoke_pins else 'svg-mcu'
    svg.append(
        f'<g class="{mcu_cls}" transform="translate(360,26)">'
        '<rect width="250" height="72" rx="12"/>'
        f'<text x="125" y="32" text-anchor="middle" class="svg-mcu-title">{_e(mcu_label)}</text>'
        f'<text x="125" y="53" text-anchor="middle" class="svg-mcu-sub">'
        f'{len(smoke_pins)} flagged pins · {len(switches)} switched rails</text>'
        '</g>'
    )
    for idx, sw in enumerate(switches[:3]):
        sy = 114 + idx * 42
        svg.append(
            f'<g class="svg-switch" transform="translate(360,{sy})">'
            '<rect width="250" height="32" rx="8"/>'
            f'<text x="12" y="21" class="svg-label">{_e(sw.regulator_ref)} EN:{_e(sw.en_net or "?")} → {_e(sw.out_rail or "?")}</text>'
            '</g>'
        )
    svg.append('</svg>')
    return ''.join(svg)


def _pin_cards_html(result: CoVerifyResult, board: Any) -> str:
    by_pin: Dict[str, List[CrossLayerFinding]] = {}
    for f in result.findings:
        by_pin.setdefault(f.pin_name, []).append(f)

    cards: List[str] = []
    if board is not None and getattr(board, 'mcus', None):
        seen_ctx = set()
        for mcu in board.mcus:
            for ctx in mcu.pin_contexts.values():
                key = (ctx.mcu_ref, ctx.pin_name)
                if key in seen_ctx:
                    continue
                seen_ctx.add(key)
                matched = by_pin.get(ctx.pin_name, [])
                if not matched and ctx.ext_pullup_ohm is None and ctx.shunt_cap_pf is None \
                        and ctx.divider_voltage_v is None and ctx.crystal_freq_hz is None \
                        and not ctx.controls_rail_en and ctx.hardware_i2c_addr_7bit is None:
                    continue
                sev = 'NONE'
                if any(f.severity == 'SMOKE' for f in matched):
                    sev = 'SMOKE'
                elif matched:
                    sev = 'WARN'
                fw_locs = sorted({f.fw_loc for f in matched if f.fw_loc})
                badges: List[str] = []
                if ctx.vdd_domain_v is not None:
                    badges.append(f'<span class="tag">VDD {ctx.vdd_domain_v:g}V</span>')
                if ctx.ext_pullup_ohm is not None:
                    rv = f'@{ctx.ext_pullup_rail_v:g}V' if ctx.ext_pullup_rail_v is not None else ''
                    badges.append(f'<span class="tag">PU {ctx.ext_pullup_ohm:g}Ω{rv}</span>')
                if ctx.ext_pulldown_ohm is not None:
                    badges.append(f'<span class="tag">PD {ctx.ext_pulldown_ohm:g}Ω</span>')
                if ctx.shunt_cap_pf is not None:
                    badges.append(f'<span class="tag">C {ctx.shunt_cap_pf:g}pF</span>')
                if ctx.hardware_i2c_addr_7bit is not None:
                    badges.append(f'<span class="tag">I2C 0x{ctx.hardware_i2c_addr_7bit:02X}</span>')
                if ctx.crystal_freq_hz is not None:
                    tag_dnp = ' (DNP)' if ctx.crystal_dnp else ''
                    badges.append(f'<span class="tag">XTAL {ctx.crystal_freq_hz / 1e6:g}MHz{tag_dnp}</span>')
                if ctx.controls_rail_en:
                    badges.append(f'<span class="tag">EN→{_e(ctx.controlled_rail_name or "?")}</span>')
                cls = f'pin-card pin-{sev.lower()}' if sev != 'NONE' else 'pin-card'
                cards.append(
                    f'<div class="{cls}" data-pin="{_e(ctx.pin_name)}" '
                    f'data-fwlocs="{_e("|".join(fw_locs))}" data-sev="{_e(sev)}">'
                    f'<div class="pin-head"><strong>{_e(ctx.mcu_ref)}.{_e(ctx.pin_name)}</strong>'
                    f'<span class="net-chip">{_e(ctx.net_name or "unconnected")}</span></div>'
                    f'<div class="tag-row">{"".join(badges)}</div>'
                    '</div>'
                )
    if not cards and result.findings:
        for f in result.findings:
            cards.append(
                f'<div class="pin-card pin-{_e(f.severity.lower())}" data-pin="{_e(f.pin_name)}" '
                f'data-fwlocs="{_e(f.fw_loc)}" data-sev="{_e(f.severity)}">'
                f'<div class="pin-head"><strong>{_e(f.component_id)}.{_e(f.pin_name)}</strong>'
                f'<span class="net-chip">{_e(f.net_name)}</span></div>'
                f'<div class="tag-row"><span class="tag">{_e(f.hw_loc)}</span></div>'
                '</div>'
            )
    if not cards:
        return '<div class="empty-box">No active cross-layer pins flagged or extracted.</div>'
    return ''.join(cards)


def _load_fw_source_files(fw: Any, fw_root: Optional[Path]) -> List[tuple[str, List[str]]]:
    if fw_root is None or not fw_root.exists():
        return []
    files: List[Path] = []
    if fw_root.is_file():
        files = [fw_root]
    else:
        wanted = set(getattr(fw, 'source_files', ()) or ())
        for cand in sorted(fw_root.rglob('*')):
            if not cand.is_file() or '.git' in cand.parts or 'build' in cand.parts:
                continue
            if not wanted or cand.name in wanted:
                if cand.suffix.lower() in ('.ioc', '.dts', '.overlay', '.dtsi', '.c', '.h', '.cpp', '.hpp') \
                        or cand.name.startswith('sdkconfig'):
                    files.append(cand)
    out: List[tuple[str, List[str]]] = []
    for p in files[:24]:
        try:
            lines = p.read_text(encoding='utf-8', errors='replace').splitlines()[:250]
            out.append((p.name, lines))
        except OSError:
            continue
    return out


def _firmware_pane_html(result: CoVerifyResult, fw: Any, fw_root: Optional[Path]) -> str:
    by_loc: Dict[str, List[CrossLayerFinding]] = {}
    for f in result.findings:
        if f.fw_loc:
            by_loc.setdefault(f.fw_loc, []).append(f)

    sections: List[str] = []
    if fw is not None and getattr(fw, 'pins', None):
        chips: List[str] = []
        for pin_name, intent in sorted(fw.pins.items()):
            matched = by_loc.get(intent.source_loc, [])
            cls = 'intent-chip intent-smoke' if any(m.severity == 'SMOKE' for m in matched) else (
                'intent-chip intent-warn' if matched else 'intent-chip'
            )
            chips.append(
                f'<button type="button" class="{cls}" data-pin="{_e(pin_name)}" data-loc="{_e(intent.source_loc)}">'
                f'<b>{_e(pin_name)}</b> { _e(intent.mode) } / { _e(intent.pull) }'
                f'{(" · " + _e(intent.af_peripheral)) if intent.af_peripheral else ""}'
                f' <span class="loc-mini">@{_e(intent.source_loc)}</span></button>'
            )
        sections.append(f'<div class="intent-grid">{"".join(chips)}</div>')

    src_files = _load_fw_source_files(fw, fw_root)
    if src_files:
        for fname, lines in src_files:
            rows: List[str] = []
            for lineno, text in enumerate(lines, start=1):
                loc = f'{fname}:{lineno}'
                matched = by_loc.get(loc, [])
                row_cls = 'code-line'
                pins_str = '|'.join(sorted({m.pin_name for m in matched}))
                if any(m.severity == 'SMOKE' for m in matched):
                    row_cls += ' line-smoke'
                elif matched:
                    row_cls += ' line-warn'
                rows.append(
                    f'<div class="{row_cls}" data-loc="{_e(loc)}" data-pins="{_e(pins_str)}">'
                    f'<span class="ln">{lineno}</span><span class="src">{_e(text)}</span></div>'
                )
            sections.append(
                f'<div class="code-file"><div class="code-title">{_e(fname)}</div>'
                f'<div class="code-body">{"".join(rows)}</div></div>'
            )
    elif result.findings:
        rows = []
        for f in result.findings:
            rows.append(
                f'<div class="code-line line-{_e(f.severity.lower())}" data-loc="{_e(f.fw_loc)}" '
                f'data-pins="{_e(f.pin_name)}"><span class="ln">loc</span>'
                f'<span class="src">{_e(f.fw_loc)} — {_e(f.witness.fw_evidence)}</span></div>'
            )
        sections.append(f'<div class="code-file"><div class="code-title">Firmware Locations</div><div class="code-body">{"".join(rows)}</div></div>')
    elif not sections:
        sections.append('<div class="empty-box">No firmware directives parsed.</div>')

    return ''.join(sections)


def _finding_card(f: CrossLayerFinding, idx: int) -> str:
    sev = f.severity if f.severity in _SEV_ORDER else 'WARN'
    state_rows: List[str] = []
    if f.witness.state_assignment:
        for state in _STATES:
            if state in f.witness.state_assignment:
                state_rows.append(
                    f'<tr><th>{_e(state)}</th><td><code>{_e(f.witness.state_assignment[state])}</code></td></tr>'
                )
        for k, v in f.witness.state_assignment.items():
            if k not in _STATES:
                state_rows.append(f'<tr><th>{_e(k)}</th><td><code>{_e(v)}</code></td></tr>')
    state_html = (
        f'<table class="state-table"><tbody>{"".join(state_rows)}</tbody></table>'
        if state_rows else '<p class="muted">4-state SMT witness not attached (run with <code>--smt</code>).</p>'
    )
    return (
        f'<article class="finding finding-{sev.lower()}" data-severity="{sev}" '
        f'data-pin="{_e(f.pin_name)}" data-loc="{_e(f.fw_loc)}" data-idx="{idx}">'
        '<header class="finding-head">'
        f'<span class="badge badge-{sev.lower()}">{_e(sev)}</span>'
        f'<span class="rule-code">{_e(f.rule)}</span>'
        f'<span class="pin-pill">{_e(f.component_id)}.{_e(f.pin_name)} ({_e(f.net_name)})</span>'
        '</header>'
        f'<p class="finding-message">{_e(f.message)}</p>'
        '<div class="loc-bar">'
        f'<span><b>HW:</b> <code>{_e(f.hw_loc)}</code></span>'
        f'<span><b>FW:</b> <code>{_e(f.fw_loc)}</code></span>'
        f'<span><b>Silicon:</b> <code>{_e(f.silicon_fact)}</code></span>'
        '</div>'
        '<details class="witness-box">'
        '<summary>Proof Witness, Formula &amp; Minimal Fix</summary>'
        '<dl class="finding-detail">'
        f'<dt>HW Evidence</dt><dd>{_e(f.witness.hw_evidence)}</dd>'
        f'<dt>FW Evidence</dt><dd>{_e(f.witness.fw_evidence)}</dd>'
        f'<dt>Silicon Fact</dt><dd>{_e(f.witness.silicon_evidence)}</dd>'
        f'<dt>Formula</dt><dd><code>{_e(f.formula)}</code></dd>'
        f'<dt>Calculation</dt><dd><code>{_e(f.witness.calculation or f.formula)}</code></dd>'
        f'<dt>Minimal Fix</dt><dd class="fix-patch">{_e(f.fix)}</dd>'
        '</dl>'
        f'<div class="state-wrap"><strong>4-State Assignment</strong>{state_html}</div>'
        '</details>'
        '</article>'
    )


def render_coverify_report(
    result: CoVerifyResult,
    board: Any = None,
    fw: Any = None,
    *,
    title: Optional[str] = None,
    fw_path: Any = None,
) -> str:
    """Render a self-contained dual-column interactive HTML report."""
    board_name = title or (getattr(board, 'name', None) if board is not None else None) \
        or (result.board_summary.get('name') if isinstance(result.board_summary, dict) else None) \
        or 'SmokeCheck Co-Verify'
    findings = sorted(result.findings, key=lambda f: (_SEV_ORDER.get(f.severity, 9), f.rule, f.pin_name))
    empty_msg = (
        'Verification INCONCLUSIVE: 0 configured MCU/firmware pin pairs matched across layers.'
        if result.status == 'INCONCLUSIVE'
        else 'No cross-layer hazards detected. Board and firmware agree.'
    )
    cards_html = ''.join(_finding_card(f, idx) for idx, f in enumerate(findings)) \
        or f'<div class="empty-box">{empty_msg}</div>'

    fw_root = Path(fw_path) if fw_path is not None else None
    status = result.status
    status_cls = 'pass' if status == 'PASS' else ('warn' if status == 'INCONCLUSIVE' else 'fail')
    domain_svg = _domain_svg(result, board)
    pin_cards = _pin_cards_html(result, board)
    fw_pane = _firmware_pane_html(result, fw, fw_root)

    notes_items = ''.join(f'<li>{_e(n)}</li>' for n in (result.notes or []))
    notes_html = f'<details class="notes"><summary>Notes ({len(result.notes)})</summary><ul>{notes_items}</ul></details>' if notes_items else ''

    inc_items = ''.join(
        f'<li><code>{_e(item.get("component_id") or item.get("id") or "MCU")}</code>: {_e(item.get("detail") or item.get("reason") or item)}</li>'
        for item in (result.incomplete or [])
    )
    inc_html = f'<details class="notes"><summary>Incomplete / Unverified ({len(result.incomplete)})</summary><ul>{inc_items}</ul></details>' if inc_items else ''

    return f'''<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{_e(board_name)} - SmokeCheck Co-Verify</title>
<style>
:root {{
  --bg: #0b101b; --panel: #121a2b; --panel2: #0f1726; --border: #25324a;
  --text: #e5ecf6; --muted: #93a4bd; --smoke: #ef4444; --warn: #f59e0b;
  --pass: #22c55e; --accent: #38bdf8;
}}
* {{ box-sizing: border-box; }}
body {{ margin: 0; font-family: system-ui, -apple-system, Segoe UI, sans-serif; background: var(--bg); color: var(--text); line-height: 1.5; }}
.wrap {{ max-width: 1360px; margin: 0 auto; padding: 24px 20px 60px; }}
.top {{ display: flex; justify-content: space-between; align-items: baseline; border-bottom: 1px solid var(--border); padding-bottom: 14px; margin-bottom: 18px; }}
h1 {{ margin: 0; font-size: 24px; }}
.sub {{ color: var(--muted); font-size: 13px; margin-top: 4px; }}
.hero {{ display: grid; grid-template-columns: 1.6fr repeat(4, 1fr); gap: 12px; margin-bottom: 20px; }}
.card {{ background: var(--panel); border: 1px solid var(--border); border-radius: 12px; padding: 14px 16px; }}
.card .k {{ display: block; color: var(--muted); font-size: 11px; text-transform: uppercase; letter-spacing: .06em; }}
.card .v {{ display: block; font-size: 24px; font-weight: 700; margin-top: 4px; }}
.status-pass {{ border-color: rgba(34,197,94,.45); }} .status-pass .v {{ color: var(--pass); }}
.status-warn {{ border-color: rgba(245,158,11,.55); }} .status-warn .v {{ color: var(--warn); }}
.status-fail {{ border-color: rgba(239,68,68,.55); }} .status-fail .v {{ color: var(--smoke); }}
.c-smoke .v {{ color: var(--smoke); }} .c-warn .v {{ color: var(--warn); }}
.dual {{ display: grid; grid-template-columns: 1fr 1fr; gap: 16px; margin-bottom: 22px; }}
.pane {{ background: var(--panel); border: 1px solid var(--border); border-radius: 12px; padding: 14px; min-height: 300px; max-height: 540px; overflow: auto; }}
.pane h2 {{ margin: 0 0 12px; font-size: 16px; color: var(--accent); }}
.domain-svg {{ width: 100%; height: auto; margin-bottom: 12px; background: var(--panel2); border-radius: 8px; border: 1px solid var(--border); }}
.svg-rail rect {{ fill: #162238; stroke: #33486b; stroke-width: 1.4; }}
.svg-mcu rect {{ fill: #172742; stroke: var(--accent); stroke-width: 1.8; }}
.svg-switch rect {{ fill: #162033; stroke: #475569; stroke-width: 1.2; }}
.svg-smoke rect {{ stroke: var(--smoke) !important; fill: rgba(239,68,68,.12) !important; }}
.svg-label {{ fill: var(--text); font-size: 12px; font-family: ui-monospace, monospace; }}
.svg-mcu-title {{ fill: var(--text); font-size: 14px; font-weight: 700; }}
.svg-mcu-sub {{ fill: var(--muted); font-size: 11px; }}
.svg-wire {{ stroke: #4b6186; stroke-width: 1.5; color: #4b6186; }}
.pin-card {{ background: var(--panel2); border: 1px solid var(--border); border-radius: 8px; padding: 10px 12px; margin-bottom: 8px; cursor: pointer; transition: border-color .15s, box-shadow .15s; }}
.pin-smoke {{ border-left: 4px solid var(--smoke); }} .pin-warn {{ border-left: 4px solid var(--warn); }}
.pin-head {{ display: flex; justify-content: space-between; align-items: center; gap: 8px; }}
.net-chip {{ font-family: ui-monospace, monospace; font-size: 12px; color: var(--accent); }}
.tag-row {{ display: flex; flex-wrap: wrap; gap: 6px; margin-top: 6px; }}
.tag {{ background: #1a263c; border: 1px solid var(--border); border-radius: 99px; padding: 1px 8px; font-size: 11px; color: var(--muted); }}
.intent-grid {{ display: flex; flex-wrap: wrap; gap: 6px; margin-bottom: 12px; }}
.intent-chip {{ background: var(--panel2); color: var(--text); border: 1px solid var(--border); border-radius: 6px; padding: 5px 8px; font-size: 12px; cursor: pointer; font-family: ui-monospace, monospace; }}
.intent-smoke {{ border-color: var(--smoke); }} .intent-warn {{ border-color: var(--warn); }}
.loc-mini {{ color: var(--muted); font-size: 11px; }}
.code-file {{ border: 1px solid var(--border); border-radius: 8px; margin-bottom: 12px; overflow: hidden; }}
.code-title {{ background: #162238; padding: 6px 10px; font-size: 12px; font-family: ui-monospace, monospace; color: var(--accent); border-bottom: 1px solid var(--border); }}
.code-body {{ background: #0a0f18; font-family: ui-monospace, Consolas, monospace; font-size: 12px; overflow-x: auto; }}
.code-line {{ display: flex; gap: 10px; padding: 2px 10px; cursor: pointer; white-space: pre; }}
.code-line .ln {{ width: 38px; color: #566987; text-align: right; user-select: none; flex-shrink: 0; }}
.line-smoke {{ background: rgba(239,68,68,.16); border-left: 3px solid var(--smoke); }}
.line-warn {{ background: rgba(245,158,11,.13); border-left: 3px solid var(--warn); }}
.is-active {{ outline: 2px solid var(--accent) !important; background: rgba(56,189,248,.16) !important; }}
.filters {{ display: flex; gap: 8px; margin-bottom: 12px; }}
.filters button {{ background: var(--panel); color: var(--text); border: 1px solid var(--border); border-radius: 8px; padding: 6px 12px; cursor: pointer; }}
.filters button.active {{ border-color: var(--accent); color: var(--accent); font-weight: 700; }}
.finding {{ background: var(--panel); border: 1px solid var(--border); border-left: 4px solid var(--warn); border-radius: 10px; padding: 14px 16px; margin-bottom: 12px; cursor: pointer; }}
.finding-smoke {{ border-left-color: var(--smoke); }}
.finding-head {{ display: flex; flex-wrap: wrap; gap: 10px; align-items: center; margin-bottom: 6px; }}
.badge {{ padding: 2px 8px; border-radius: 99px; font-size: 11px; font-weight: 700; }}
.badge-smoke {{ background: rgba(239,68,68,.2); color: #fecaca; }}
.badge-warn {{ background: rgba(245,158,11,.2); color: #fde68a; }}
.rule-code {{ font-family: ui-monospace, monospace; font-weight: 700; }}
.pin-pill {{ color: var(--accent); font-family: ui-monospace, monospace; font-size: 13px; }}
.loc-bar {{ display: flex; flex-wrap: wrap; gap: 14px; font-size: 12px; color: var(--muted); margin-bottom: 8px; }}
.witness-box summary {{ cursor: pointer; color: var(--accent); font-size: 13px; }}
.finding-detail {{ display: grid; grid-template-columns: 120px 1fr; gap: 6px 12px; font-size: 13px; margin: 10px 0; }}
.finding-detail dt {{ color: var(--muted); }} .finding-detail dd {{ margin: 0; }}
.fix-patch {{ color: #86efac; }}
.state-table {{ width: 100%; border-collapse: collapse; font-size: 12px; margin-top: 6px; }}
.state-table th, .state-table td {{ text-align: left; padding: 4px 8px; border-bottom: 1px solid var(--border); }}
.empty-box {{ padding: 16px; color: var(--muted); background: var(--panel2); border-radius: 8px; }}
.notes {{ margin-top: 12px; background: var(--panel); border: 1px solid var(--border); border-radius: 10px; padding: 10px 14px; }}
@media (max-width: 960px) {{ .dual {{ grid-template-columns: 1fr; }} .hero {{ grid-template-columns: 1fr 1fr; }} }}
</style>
</head>
<body>
<div class="wrap">
  <header class="top">
    <div>
      <h1>{_e(board_name)}</h1>
      <div class="sub">Hardware-Firmware Cross-Layer Electrical Contract Verification</div>
    </div>
    <div class="sub">SmokeCheck v{_e(__version__)}</div>
  </header>

  <section class="hero">
    <div class="card status-{status_cls}"><span class="k">Result</span><span class="v">{status}</span></div>
    <div class="card c-smoke"><span class="k">SMOKE</span><span class="v">{result.smoke_count}</span></div>
    <div class="card c-warn"><span class="k">WARN</span><span class="v">{result.warn_count}</span></div>
    <div class="card"><span class="k">SMT Backend</span><span class="v">{_e(result.smt_backend)}</span></div>
    <div class="card"><span class="k">Incomplete</span><span class="v">{len(result.incomplete)}</span></div>
  </section>

  <section class="dual">
    <div class="pane" id="hw-pane">
      <h2>Hardware Topology &amp; MCU Pins</h2>
      {domain_svg}
      {pin_cards}
    </div>
    <div class="pane" id="fw-pane">
      <h2>Firmware Intent &amp; Source</h2>
      {fw_pane}
    </div>
  </section>

  <section>
    <h2>Cross-Layer Findings</h2>
    <div class="filters">
      <button type="button" class="active" data-filter="all">All ({len(findings)})</button>
      <button type="button" data-filter="SMOKE">SMOKE ({result.smoke_count})</button>
      <button type="button" data-filter="WARN">WARN ({result.warn_count})</button>
    </div>
    <div id="findings">{cards_html}</div>
    {notes_html}
    {inc_html}
  </section>
</div>
<script>
(function () {{
  function clearActive() {{
    document.querySelectorAll('.is-active').forEach(function (el) {{ el.classList.remove('is-active'); }});
  }}
  function focusPair(pin, loc) {{
    clearActive();
    if (pin) {{
      document.querySelectorAll('[data-pin]').forEach(function (el) {{
        if (el.getAttribute('data-pin') === pin) {{ el.classList.add('is-active'); }}
      }});
    }}
    if (loc) {{
      var first = null;
      document.querySelectorAll('[data-loc]').forEach(function (el) {{
        if (el.getAttribute('data-loc') === loc) {{
          el.classList.add('is-active');
          if (!first && el.classList.contains('code-line')) {{ first = el; }}
        }}
      }});
      if (first && first.scrollIntoView) {{ first.scrollIntoView({{ block: 'center', behavior: 'smooth' }}); }}
    }}
  }}
  document.querySelectorAll('#findings .finding').forEach(function (card) {{
    card.addEventListener('click', function () {{
      focusPair(card.getAttribute('data-pin'), card.getAttribute('data-loc'));
    }});
  }});
  document.querySelectorAll('.pin-card').forEach(function (card) {{
    card.addEventListener('click', function () {{
      var locs = (card.getAttribute('data-fwlocs') || '').split('|');
      focusPair(card.getAttribute('data-pin'), locs[0] || '');
    }});
  }});
  document.querySelectorAll('.intent-chip, .code-line').forEach(function (el) {{
    el.addEventListener('click', function () {{
      var pin = el.getAttribute('data-pin') || (el.getAttribute('data-pins') || '').split('|')[0];
      focusPair(pin, el.getAttribute('data-loc'));
    }});
  }});
  var buttons = document.querySelectorAll('.filters button');
  var cards = document.querySelectorAll('#findings .finding');
  buttons.forEach(function (btn) {{
    btn.addEventListener('click', function () {{
      buttons.forEach(function (b) {{ b.classList.remove('active'); }});
      btn.classList.add('active');
      var want = btn.getAttribute('data-filter');
      cards.forEach(function (c) {{
        c.style.display = (want === 'all' || c.getAttribute('data-severity') === want) ? '' : 'none';
      }});
    }});
  }});
}})();
</script>
</body>
</html>
'''


def write_coverify_report(path: Any, html_text: str) -> Path:
    """Write a dual-column coverify HTML report to disk as UTF-8."""
    out = Path(path)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(html_text, encoding='utf-8', newline='\n')
    return out


__all__ = ['render_coverify_report', 'write_coverify_report']
