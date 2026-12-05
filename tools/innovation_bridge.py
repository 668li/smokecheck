#!/usr/bin/env python3
'''D:\\smokecheck <-> D:\\创新 read-only reconciliation bridge.

Reads the innovation pipeline state (state.json + 04-交付推进清单.md) and compares it
against this repository's real git HEAD / NOW.md, so the planning repo and the delivery
repo can "run together" without hand-copied numbers drifting apart.

Read-only by design: this tool never writes to D:\\创新.

Exit codes: 0=consistent, 1=drift detected, 2=input/environment error.
'''
from __future__ import annotations

import argparse
import datetime as dt
import json
import re
import subprocess
import sys
from pathlib import Path

if hasattr(sys.stdout, 'reconfigure'):
    try:
        sys.stdout.reconfigure(encoding='utf-8', errors='replace')
        sys.stderr.reconfigure(encoding='utf-8', errors='replace')
    except Exception:
        pass

DEFAULT_CONTEST = '选题-GenHacks-20261203'
_CONTEST_PARENT = ('训练场', '08-深度选题管道')
_STATUS_RE = re.compile(r'\[( |~|x|X)\]')


def _hex_tokens(text: str) -> set[str]:
    '''Collect git-like short SHAs (7..40 hex chars, must contain a letter).'''
    found: set[str] = set()
    for raw in re.findall(r'\b[0-9a-f]{7,40}\b', text):
        if re.search(r'[a-f]', raw):
            found.add(raw)
    return found


def load_state(contest_dir: Path) -> tuple[dict, list[str]]:
    path = contest_dir / 'state.json'
    if not path.exists():
        return {}, [f'缺少 state.json: {path}']
    try:
        return json.loads(path.read_text(encoding='utf-8')), []
    except Exception as exc:  # noqa: BLE001 - report any parse failure to the user
        return {}, [f'state.json 解析失败: {exc}']


def parse_registry(path: Path) -> dict:
    if not path.exists():
        return {'rows': [], 'heads': set(), 'exists': False}
    text = path.read_text(encoding='utf-8', errors='replace')
    rows = []
    for line in text.splitlines():
        stripped = line.strip()
        if stripped.startswith('|') and _STATUS_RE.search(stripped):
            mark = _STATUS_RE.search(stripped).group(1)
            rows.append({'mark': mark, 'line': stripped})
    return {'rows': rows, 'heads': _hex_tokens(text), 'exists': True}


def parse_now_head(path: Path) -> str | None:
    if not path.exists():
        return None
    for line in path.read_text(encoding='utf-8', errors='replace').splitlines():
        if '当前 HEAD' in line:
            m = re.search(r'([0-9a-f]{7,40})', line)
            if m:
                return m.group(1)
    return None


def git_info(repo_root: Path) -> dict | None:
    def run(*args: str) -> subprocess.CompletedProcess:
        return subprocess.run(
            ['git', '-C', str(repo_root), *args],
            capture_output=True, text=True, encoding='utf-8', errors='replace')

    head = run('rev-parse', '--short', 'HEAD')
    if head.returncode != 0:
        return None
    branch = run('rev-parse', '--abbrev-ref', 'HEAD')
    status = run('status', '--porcelain')
    return {
        'head': head.stdout.strip(),
        'branch': branch.stdout.strip(),
        'dirty': bool(status.stdout.strip()),
    }


def _is_ancestor_or_self(repo_root: Path, maybe_ancestor: str, tip: str) -> bool:
    if tip.startswith(maybe_ancestor) or maybe_ancestor.startswith(tip):
        return True
    try:
        proc = subprocess.run(
            ['git', '-C', str(repo_root), 'merge-base', '--is-ancestor', maybe_ancestor, tip],
            capture_output=True, text=True, encoding='utf-8', errors='replace')
    except Exception:
        return False
    return proc.returncode == 0


def build_report(innovation_root, contest: str, repo_root, git: dict | None = None) -> dict:
    innovation_root = Path(innovation_root)
    repo_root = Path(repo_root)
    contest_dir = innovation_root.joinpath(*_CONTEST_PARENT, contest)
    if not contest_dir.is_dir():
        return {
            'ok': False,
            'exit_code': 2,
            'checks': [{'name': '赛道目录', 'level': 'fail', 'detail': f'找不到 {contest_dir}'}],
            'summary': {},
        }

    checks: list[dict] = []
    state, errs = load_state(contest_dir)
    checks.extend({'name': 'state.json', 'level': 'fail', 'detail': e} for e in errs)

    if git is None:
        git = git_info(repo_root)

    reg = parse_registry(contest_dir / '04-交付推进清单.md')
    done = sum(1 for row in reg['rows'] if row['mark'] in ('x', 'X'))
    unfinished = sum(1 for row in reg['rows'] if row['mark'] in (' ', '~'))

    stage = state.get('stage', '?')
    approved = state.get('approved_topic', '') or ''
    checks.append({'name': '创新阶段', 'level': 'ok',
                   'detail': f"stage={stage} approved={approved or '未拍板'}"})
    if stage == 'S4' and not approved:
        checks.append({'name': 'S4 拍板', 'level': 'fail', 'detail': 'stage=S4 但 approved_topic 为空'})

    deadline = state.get('deadline', '')
    days: int | None = None
    if re.match(r'^\d{4}-\d{2}-\d{2}$', deadline or ''):
        try:
            days = (dt.date.fromisoformat(deadline) - dt.date.today()).days
        except ValueError:
            days = None
    reg_summary = f'登记表 完成 {done} / 未完成 {unfinished}'
    if days is None:
        checks.append({'name': '死线', 'level': 'warn', 'detail': f'无可解析死线（{deadline or "空"}）；{reg_summary}'})
    else:
        level = 'fail' if days < 0 else ('warn' if days < 7 and unfinished > 0 else 'ok')
        checks.append({'name': '死线', 'level': level, 'detail': f'{deadline} 剩 {days} 天；{reg_summary}'})
    if not reg['exists']:
        checks.append({'name': '交付清单', 'level': 'warn', 'detail': '找不到 04-交付推进清单.md'})

    if git is None:
        checks.append({'name': 'git', 'level': 'warn', 'detail': '无法读取 git HEAD（非仓库或未安装 git）'})
    else:
        checks.append({'name': 'git', 'level': 'ok',
                       'detail': f"HEAD={git['head']} branch={git['branch']} dirty={git['dirty']}"})
        now_head = parse_now_head(repo_root / 'NOW.md')
        if now_head is None:
            checks.append({'name': 'NOW.md HEAD', 'level': 'warn', 'detail': 'NOW.md 未声明「当前 HEAD」'})
        elif now_head == git['head']:
            checks.append({'name': 'NOW.md HEAD', 'level': 'ok',
                           'detail': f'NOW.md 与真实 HEAD 一致（{now_head}）'})
        elif _is_ancestor_or_self(repo_root, now_head, git['head']):
            checks.append({'name': 'NOW.md HEAD', 'level': 'warn',
                           'detail': f'NOW.md 落后于 HEAD（记录 {now_head}，当前 {git["head"]}），里程碑收口时刷新'})
        else:
            checks.append({'name': 'NOW.md HEAD', 'level': 'fail',
                           'detail': f'NOW.md 记录 {now_head} 既非当前 {git["head"]} 也非其历史祖先（疑似分叉/伪造）'})

    levels = [c['level'] for c in checks]
    exit_code = 1 if 'fail' in levels else 0
    summary = {
        'stage': stage,
        'approved': approved,
        'deadline': deadline,
        'days_left': days,
        'registry_done': done,
        'registry_unfinished': unfinished,
        'head': git['head'] if git else None,
    }
    return {'ok': exit_code == 0, 'exit_code': exit_code, 'checks': checks, 'summary': summary}


def format_report(report: dict) -> str:
    tag = {'ok': 'OK  ', 'warn': 'WARN', 'fail': 'FAIL'}
    lines = [f"[{tag.get(c['level'], '??')}] {c['name']}: {c['detail']}" for c in report['checks']]
    summary = report['summary']
    if summary:
        lines.append('')
        lines.append(
            f"结论: exit={report['exit_code']}  stage={summary.get('stage')}  "
            f"死线剩 {summary.get('days_left')} 天  HEAD={summary.get('head')}"
        )
    return '\n'.join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog='innovation_bridge',
        description='D:\\smokecheck <-> D:\\创新 只读对账（不修改创新侧任何文件）')
    parser.add_argument('--innovation-root', default=r'D:\创新', help='创新项目根目录')
    parser.add_argument('--contest', default=DEFAULT_CONTEST, help='赛道目录名')
    parser.add_argument('--repo-root', default=str(Path(__file__).resolve().parents[1]),
                        help='交付仓库根目录（默认本仓库）')
    parser.add_argument('--json', action='store_true', help='输出 JSON')
    args = parser.parse_args(argv)

    report = build_report(args.innovation_root, args.contest, args.repo_root)
    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        print(format_report(report))
    return report['exit_code']


if __name__ == '__main__':
    raise SystemExit(main())
