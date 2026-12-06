'''Single-file zero-dependency HTML report for SmokeCheck.

The output is one self-contained ``.html`` file: inline CSS, inline SVG and
a few lines of vanilla JavaScript.  It never loads external fonts, scripts or
styles, so it works offline and inside air-gapped labs.
'''
from __future__ import annotations

import html
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

from . import __version__
from .ldo_spec import LdoResult
from .physics import AuditResult, Finding

_SEV_ORDER = {'SMOKE': 0, 'WARN': 1}


def _e(value: Any) -> str:
    return html.escape(str(value), quote=True)


def _num(value: Any, default: float = 0.0) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def _rail_label(names: Iterable[str], voltage: float) -> str:
    items = list(dict.fromkeys(str(n) for n in names))
    return ' / '.join(items) if items else f'{voltage:g} V'


def _power_tree_svg(design: Dict[str, Any], findings: Sequence[Finding]) -> str:
    rails = design.get('rails') if isinstance(design.get('rails'), dict) else {}
    ldos = design.get('ldos') if isinstance(design.get('ldos'), list) else []

    by_voltage: Dict[float, List[str]] = {}
    for name, value in rails.items():
        volts = round(_num(value, 0.0), 3)
        by_voltage.setdefault(volts, []).append(str(name))
    for ldo in ldos:
        if not isinstance(ldo, dict):
            continue
        for key in ('vin_v', 'vout_v'):
            if ldo.get(key) is not None:
                volts = round(_num(ldo.get(key)), 3)
                by_voltage.setdefault(volts, [])
    voltages = sorted(by_voltage, reverse=True)
    if not voltages:
        return ('<div class="empty-tree">No power rails detected in this design. '
                'The findings below are still valid.</div>')
    if len(voltages) == 1:
        volts = voltages[0]
        label = _rail_label(by_voltage.get(volts, []), volts)
        return (
            '<div class="rail-row">'
            f'<div class="rail-node"><span class="rail-voltage">{volts:g} V</span>'
            f'<span class="rail-name">{_e(label)}</span></div>'
            '</div>'
        )

    width = 860
    row_h = 118
    top = 52
    height = top * 2 + row_h * (len(voltages) - 1)
    pos: Dict[float, Tuple[float, float]] = {}
    for idx, volts in enumerate(voltages):
        pos[volts] = (width / 2, top + idx * row_h)

    smoke_ids = {f.component_id for f in findings if f.severity == 'SMOKE'}
    warn_ids = {f.component_id for f in findings if f.severity == 'WARN'}
    caps = design.get('capacitors') if isinstance(design.get('capacitors'), list) else []
    smoke_rails = {
        str(c.get('rail')) for c in caps
        if isinstance(c, dict) and str(c.get('id')) in smoke_ids and c.get('rail')
    }

    parts: List[str] = [
        f'<svg class="power-tree" viewBox="0 0 {width} {height}" role="img" '
        f'aria-label="Power tree diagram" xmlns="http://www.w3.org/2000/svg">',
        '<defs><marker id="arrow" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="7" '
        'markerHeight="7" orient="auto-start-reverse"><path d="M 0 0 L 10 5 L 0 10 z" '
        'fill="currentColor"/></marker></defs>',
    ]
    # Edges first so the nodes sit on top.
    for ldo in ldos:
        if not isinstance(ldo, dict):
            continue
        vin = round(_num(ldo.get('vin_v')), 3)
        vout = round(_num(ldo.get('vout_v')), 3)
        if vin not in pos or vout not in pos or vin == vout:
            continue
        x1, y1 = pos[vin]
        x2, y2 = pos[vout]
        mid_y = (y1 + y2) / 2
        cls = 'edge'
        if str(ldo.get('id')) in smoke_ids:
            cls += ' edge-smoke'
        elif str(ldo.get('id')) in warn_ids:
            cls += ' edge-warn'
        path = f'M {x1:.1f} {y1 + 26:.1f} C {x1:.1f} {mid_y:.1f}, {x2:.1f} {mid_y:.1f}, {x2:.1f} {y2 - 26:.1f}'
        label = f"{ldo.get('id', 'LDO')} {ldo.get('part', '')}".strip()
        parts.append(f'<path class="{cls}" d="{path}" marker-end="url(#arrow)"/>')
        lx, ly = (x1 + x2) / 2 + 18, mid_y
        parts.append(f'<text class="edge-label" x="{lx:.1f}" y="{ly:.1f}">{_e(label)}</text>')
    for volts in voltages:
        x, y = pos[volts]
        names = by_voltage.get(volts, [])
        label = _rail_label(names, volts)
        cls = 'node'
        if label in smoke_ids or any(str(n) in smoke_rails or str(n) in smoke_ids for n in names):
            cls += ' node-smoke'
        parts.append(
            f'<g class="{cls}" transform="translate({x:.1f},{y:.1f})">'
            f'<rect x="-128" y="-26" width="256" height="52" rx="12"/>'
            f'<text class="node-volts" x="0" y="-3">{volts:g} V</text>'
            f'<text class="node-name" x="0" y="17">{_e(label)}</text>'
            f'</g>'
        )
    parts.append('</svg>')
    return ''.join(parts)


def _finding_card(f: Finding) -> str:
    sev = f.severity if f.severity in _SEV_ORDER else 'WARN'
    return (
        f'<article class="finding finding-{sev.lower()}" data-severity="{sev}">'
        f'<header class="finding-head">'
        f'<span class="badge badge-{sev.lower()}">{_e(sev)}</span>'
        f'<span class="rule-code">{_e(f.rule)}</span>'
        f'<span class="component-id">{_e(f.component_id)}</span>'
        f'</header>'
        f'<p class="finding-message">{_e(f.message)}</p>'
        f'<dl class="finding-detail">'
        f'<dt>Calculation</dt><dd><code>{_e(f.formula)}</code></dd>'
        f'<dt>Fix</dt><dd>{_e(f.fix)}</dd>'
        f'</dl>'
        f'</article>'
    )


def _ldo_table(result: LdoResult) -> str:
    rows: List[str] = []
    for m in result.metrics:
        status = 'PASS' if m.passed else 'FAIL'
        value = 'n/a' if m.value is None else f'{m.value:.6g}'
        rows.append(
            '<tr>'
            f'<td><span class="metric-{status.lower()}">{status}</span></td>'
            f'<td>{_e(m.name)}</td>'
            f'<td class="num">{_e(value)} {_e(m.unit)}</td>'
            f'<td class="num">{_e(m.op)} {m.limit:g} {_e(m.unit)}</td>'
            f'<td class="muted">{_e(m.detail)}</td>'
            '</tr>'
        )
    title = result.part_name or 'LDO'
    return (
        '<section class="ldo-block">'
        f'<h3>{_e(title)} <span class="ldo-status ldo-{result.status.lower()}">{_e(result.status)}</span></h3>'
        '<table class="metrics"><thead><tr><th></th><th>Metric</th><th>Measured</th>'
        '<th>Limit</th><th>Detail</th></tr></thead><tbody>'
        + ''.join(rows) + '</tbody></table></section>'
    )


def _notes_block(design: Dict[str, Any]) -> str:
    notes = design.get('notes')
    if not isinstance(notes, list) or not notes:
        return ''
    items = ''.join(f'<li>{_e(n)}</li>' for n in notes)
    return ('<details class="notes"><summary>Extraction notes '
            f'({len(notes)})</summary><ul>{items}</ul></details>')


def render_report(design: Dict[str, Any], audit: AuditResult,
                  ldo_results: Sequence[LdoResult] = (),
                  title: Optional[str] = None) -> str:
    '''Render a complete standalone HTML report.'''
    if not isinstance(design, dict):
        raise ValueError('design must be a dict')
    board_name = str(design.get('name') or 'Untitled design')
    page_title = title or f'SmokeCheck report - {board_name}'
    findings = sorted(audit.findings, key=lambda f: (_SEV_ORDER.get(f.severity, 9), f.rule, f.component_id))
    cards = ''.join(_finding_card(f) for f in findings) or (
        '<div class="empty-findings"><strong>No findings.</strong> '
        'All deterministic checks passed.</div>')
    ldo_html = ''.join(_ldo_table(r) for r in ldo_results)
    ldo_section = f'<section class="section"><h2>LDO spec verification</h2>{ldo_html}</section>' if ldo_html else ''
    ldo_ok = all(result.exit_code == 0 for result in ldo_results)
    status = 'PASS' if audit.status == 'PASS' and ldo_ok else 'FAIL'
    status_cls = 'pass' if status == 'PASS' else 'fail'
    tree = _power_tree_svg(design, findings)
    description = design.get('description')
    subtitle = f'<p class="subtitle">{_e(description)}</p>' if description else ''
    return f'''<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{_e(page_title)}</title>
<style>
:root {{
  color-scheme: light dark;
  --bg: #f7f8fb; --panel: #ffffff; --ink: #16181d; --muted: #5b6573;
  --border: #dde2ea; --accent: #1a56db; --accent-soft: #e8efff;
  --smoke: #c81e1e; --smoke-soft: #fdecec; --warn: #a15c00; --warn-soft: #fff4df;
  --pass: #16794a; --pass-soft: #e7f7ef; --code-bg: #f1f3f6; --shadow: 0 1px 2px rgba(16,24,40,.06);
}}
@media (prefers-color-scheme: dark) {{
  :root {{
    --bg: #0f1115; --panel: #171a20; --ink: #e8eaf0; --muted: #98a2b3;
    --border: #2a303a; --accent: #7aa2ff; --accent-soft: #1b2a4d;
    --smoke: #ff7b7b; --smoke-soft: #3a1717; --warn: #ffc46b; --warn-soft: #3a2a10;
    --pass: #6ee7a8; --pass-soft: #123524; --code-bg: #11151b; --shadow: none;
  }}
}}
* {{ box-sizing: border-box; }}
body {{ margin: 0; background: var(--bg); color: var(--ink);
  font: 15px/1.55 ui-sans-serif, system-ui, -apple-system, "Segoe UI", Roboto, Arial, sans-serif; }}
.wrap {{ max-width: 1080px; margin: 0 auto; padding: 32px 20px 64px; }}
header.top {{ display: flex; flex-wrap: wrap; gap: 16px; align-items: flex-start; justify-content: space-between; }}
h1 {{ margin: 0; font-size: 28px; letter-spacing: -0.02em; }}
.subtitle {{ margin: 6px 0 0; color: var(--muted); }}
.version {{ color: var(--muted); font-size: 13px; }}
.hero {{ margin-top: 28px; display: grid; grid-template-columns: 1.4fr repeat(3, minmax(0, .6fr)); gap: 14px; }}
.status-card {{ background: var(--panel); border: 1px solid var(--border); border-radius: 16px;
  padding: 20px 22px; box-shadow: var(--shadow); display: flex; flex-direction: column; justify-content: center; }}
.status-card .label {{ color: var(--muted); font-size: 12px; text-transform: uppercase; letter-spacing: .08em; }}
.status-card .value {{ font-size: 34px; font-weight: 750; letter-spacing: -0.03em; }}
.status-card.pass .value {{ color: var(--pass); }}
.status-card.fail .value {{ color: var(--smoke); }}
.metric-card {{ background: var(--panel); border: 1px solid var(--border); border-radius: 16px;
  padding: 20px 22px; box-shadow: var(--shadow); }}
.metric-card .label {{ color: var(--muted); font-size: 12px; text-transform: uppercase; letter-spacing: .08em; }}
.metric-card .value {{ font-size: 30px; font-weight: 700; margin-top: 4px; }}
.metric-card.smoke .value {{ color: var(--smoke); }}
.metric-card.warn .value {{ color: var(--warn); }}
.section {{ margin-top: 34px; }}
.section h2 {{ font-size: 20px; letter-spacing: -0.01em; margin: 0 0 14px; }}
.tree-panel {{ background: var(--panel); border: 1px solid var(--border); border-radius: 16px;
  padding: 18px; box-shadow: var(--shadow); overflow-x: auto; }}
.power-tree {{ display: block; width: 100%; height: auto; min-width: 620px; }}
.node rect {{ fill: var(--panel); stroke: var(--accent); stroke-width: 2; }}
.node .node-volts {{ text-anchor: middle; font-size: 18px; font-weight: 750; fill: var(--ink); }}
.node .node-name {{ text-anchor: middle; font-size: 12px; fill: var(--muted); }}
.node-smoke rect {{ stroke: var(--smoke); stroke-width: 3; fill: var(--smoke-soft); animation: pulse 2.4s infinite; }}
.edge {{ fill: none; stroke: var(--accent); stroke-width: 2.4; color: var(--accent); }}
.edge-warn {{ stroke: var(--warn); color: var(--warn); }}
.edge-smoke {{ stroke: var(--smoke); color: var(--smoke); stroke-width: 3.2; animation: pulse 2.4s infinite; }}
.edge-label {{ fill: var(--muted); font-size: 12px; }}
@keyframes pulse {{ 0%,100% {{ opacity: 1; }} 50% {{ opacity: .55; }} }}
.rail-row {{ display: flex; justify-content: center; padding: 8px; }}
.rail-node {{ border: 1px solid var(--accent); border-radius: 14px; padding: 14px 28px; text-align: center; }}
.rail-voltage {{ display: block; font-size: 24px; font-weight: 750; }}
.rail-name {{ color: var(--muted); font-size: 13px; }}
.empty-tree {{ padding: 24px; text-align: center; color: var(--muted); }}
.filters {{ display: flex; gap: 8px; margin: 0 0 14px; flex-wrap: wrap; }}
.filters button {{ border: 1px solid var(--border); background: var(--panel); color: var(--ink);
  border-radius: 999px; padding: 7px 14px; cursor: pointer; font: inherit; }}
.filters button.active {{ background: var(--accent-soft); border-color: var(--accent); color: var(--accent); }}
.finding {{ background: var(--panel); border: 1px solid var(--border); border-left-width: 5px;
  border-radius: 12px; padding: 16px 18px; margin-bottom: 12px; box-shadow: var(--shadow); }}
.finding-smoke {{ border-left-color: var(--smoke); }}
.finding-warn {{ border-left-color: var(--warn); }}
.finding-head {{ display: flex; gap: 10px; align-items: center; flex-wrap: wrap; }}
.badge {{ border-radius: 999px; padding: 2px 9px; font-size: 11px; font-weight: 750; letter-spacing: .06em; }}
.badge-smoke {{ background: var(--smoke-soft); color: var(--smoke); }}
.badge-warn {{ background: var(--warn-soft); color: var(--warn); }}
.rule-code {{ font-family: ui-monospace, SFMono-Regular, Consolas, monospace; font-weight: 650; }}
.component-id {{ color: var(--muted); margin-left: auto; font-family: ui-monospace, SFMono-Regular, Consolas, monospace; }}
.finding-message {{ margin: 10px 0 8px; }}
.finding-detail {{ margin: 0; display: grid; grid-template-columns: 110px 1fr; gap: 4px 10px; }}
.finding-detail dt {{ color: var(--muted); font-size: 12px; text-transform: uppercase; letter-spacing: .05em; }}
.finding-detail dd {{ margin: 0; }}
code {{ background: var(--code-bg); border-radius: 6px; padding: 2px 6px; font-size: 13px;
  font-family: ui-monospace, SFMono-Regular, Consolas, monospace; }}
.empty-findings {{ background: var(--pass-soft); color: var(--pass); border-radius: 14px; padding: 28px; text-align: center; }}
.ldo-block {{ background: var(--panel); border: 1px solid var(--border); border-radius: 14px;
  padding: 16px 18px; margin-bottom: 14px; box-shadow: var(--shadow); }}
.ldo-block h3 {{ margin: 0 0 12px; font-size: 16px; display: flex; gap: 10px; align-items: center; }}
.ldo-status {{ font-size: 12px; border-radius: 999px; padding: 2px 9px; }}
.ldo-pass {{ background: var(--pass-soft); color: var(--pass); }}
.ldo-fail {{ background: var(--smoke-soft); color: var(--smoke); }}
table {{ width: 100%; border-collapse: collapse; font-size: 14px; }}
th {{ text-align: left; color: var(--muted); font-size: 12px; text-transform: uppercase; letter-spacing: .05em;
  padding: 8px 6px; border-bottom: 1px solid var(--border); }}
td {{ padding: 9px 6px; border-bottom: 1px solid var(--border); vertical-align: top; }}
tr:last-child td {{ border-bottom: 0; }}
.num {{ font-variant-numeric: tabular-nums; white-space: nowrap; }}
.muted {{ color: var(--muted); }}
.metric-pass {{ color: var(--pass); font-weight: 700; font-size: 12px; }}
.metric-fail {{ color: var(--smoke); font-weight: 700; font-size: 12px; }}
.notes {{ margin-top: 18px; background: var(--panel); border: 1px solid var(--border); border-radius: 12px; padding: 12px 16px; }}
.notes summary {{ cursor: pointer; color: var(--muted); }}
.notes ul {{ margin: 10px 0 0; padding-left: 20px; color: var(--muted); }}
footer {{ margin-top: 40px; color: var(--muted); font-size: 12px; text-align: center; }}
@media (max-width: 760px) {{
  .hero {{ grid-template-columns: 1fr 1fr; }}
  .status-card {{ grid-column: 1 / -1; }}
  .finding-detail {{ grid-template-columns: 1fr; }}
  .power-tree {{ min-width: 560px; }}
}}
</style>
</head>
<body>
<div class="wrap">
  <header class="top">
    <div>
      <h1>{_e(board_name)}</h1>
      {subtitle}
    </div>
    <div class="version">SmokeCheck v{_e(__version__)}</div>
  </header>

  <section class="hero" aria-label="Summary">
    <div class="status-card {status_cls}">
      <span class="label">Overall result</span>
      <span class="value">{status}</span>
    </div>
    <div class="metric-card smoke"><span class="label">SMOKE</span><span class="value">{audit.smoke_count}</span></div>
    <div class="metric-card warn"><span class="label">WARN</span><span class="value">{audit.warn_count}</span></div>
    <div class="metric-card"><span class="label">Findings</span><span class="value">{len(findings)}</span></div>
  </section>

  <section class="section">
    <h2>Power tree</h2>
    <div class="tree-panel">{tree}</div>
    {_notes_block(design)}
  </section>

  <section class="section">
    <h2>Physics findings</h2>
    <div class="filters">
      <button type="button" class="active" data-filter="all">All ({len(findings)})</button>
      <button type="button" data-filter="SMOKE">SMOKE ({audit.smoke_count})</button>
      <button type="button" data-filter="WARN">WARN ({audit.warn_count})</button>
    </div>
    <div id="findings">{cards}</div>
  </section>

  {ldo_section}

  <footer>SmokeCheck - catch the magic smoke before you order the PCB.</footer>
</div>
<script>
(function () {{
  var buttons = document.querySelectorAll('.filters button');
  var items = document.querySelectorAll('#findings .finding');
  buttons.forEach(function (btn) {{
    btn.addEventListener('click', function () {{
      buttons.forEach(function (b) {{ b.classList.remove('active'); }});
      btn.classList.add('active');
      var want = btn.getAttribute('data-filter');
      items.forEach(function (item) {{
        item.style.display = (want === 'all' || item.getAttribute('data-severity') === want) ? '' : 'none';
      }});
    }});
  }});
}})();
</script>
</body>
</html>
'''


def write_report(path: Any, html_text: str) -> None:
    '''Write a report to disk as UTF-8 (LF newlines).'''
    Path(path).write_text(html_text, encoding='utf-8', newline='\n')
