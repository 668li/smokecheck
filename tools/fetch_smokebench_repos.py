#!/usr/bin/env python3
"""Fetch and curate 50 real open-source KiCad + firmware repos for HW-FW-SmokeBench.

Pure Python >=3.10 stdlib + ``git``. Reuses existing Gate 0 clones in
``D:/tmp/smokecheck-v1/gate0-repos`` and shallow-clones additional GitHub
dual-stack repositories into ``D:/tmp/smokecheck-v1/smokebench-repos`` while
writing an auditable provenance manifest (``docs/smokebench-manifest.json``).
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import stat
import subprocess
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple


_SEARCH_QUERIES = [
    'kicad stm32 firmware',
    'kicad esp32 firmware',
    'kicad_sch stm32',
    'kicad_sch esp32',
    'kicad embassy stm32 OR esp32',
    'kicad zephyr stm32 OR esp32',
    'kicad ioc stm32',
    'kicad esp32-s3 OR esp32-c3 firmware',
]

_SKIP_KEYWORDS = (
    'kikit', 'pcbdraw', 'interactivehtmlbom', 'kicadroutingtools', 'jlcpcb-tools',
    'mcp-server', 'tscircuit', 'kicad-library', 'kicad-footprints', 'kicad-symbols',
    'kicad-3d', 'footprint', 'symbol-lib', 'freerouting',
)


def _rmtree(path: Path) -> None:
    if not path.exists():
        return

    def _on_err(func: Any, p: str, _exc: Any) -> None:
        try:
            os.chmod(p, stat.S_IWRITE | stat.S_IREAD)
            func(p)
        except OSError:
            pass

    shutil.rmtree(path, onerror=_on_err)
    if path.exists() and os.name == 'nt':
        subprocess.run(['cmd', '/c', 'rd', '/s', '/q', str(path)], capture_output=True, timeout=20)


def _http_get_json(url: str) -> Dict[str, Any]:
    req = urllib.request.Request(
        url,
        headers={
            'User-Agent': 'SmokeCheck-HW-FW-Bench/1.0',
            'Accept': 'application/vnd.github+json',
        },
    )
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    with opener.open(req, timeout=20) as resp:
        return json.loads(resp.read().decode('utf-8'))


def _clean_env() -> Dict[str, str]:
    env = dict(os.environ)
    for k in ('http_proxy', 'https_proxy', 'all_proxy', 'HTTP_PROXY', 'HTTPS_PROXY', 'ALL_PROXY'):
        env.pop(k, None)
    return env


def _git(args: List[str], *, cwd: Optional[Path] = None, timeout: int = 45) -> Tuple[int, str]:
    proc: Optional[subprocess.Popen[str]] = None
    try:
        proc = subprocess.Popen(
            ['git'] + args,
            cwd=str(cwd) if cwd else None,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding='utf-8',
            errors='replace',
            env=_clean_env(),
        )
        out, err = proc.communicate(timeout=timeout)
        return proc.returncode or 0, (out + '\n' + err).strip()
    except subprocess.TimeoutExpired as exc:
        if proc is not None:
            if os.name == 'nt':
                subprocess.run(['taskkill', '/T', '/F', '/PID', str(proc.pid)], capture_output=True, timeout=15)
            else:
                proc.kill()
            try:
                proc.communicate(timeout=5)
            except Exception:
                pass
        return 1, f'timeout after {timeout}s: {exc}'
    except OSError as exc:
        return 1, str(exc)


def _is_dual_stack_repo(repo_dir: Path) -> Tuple[bool, str, int]:
    schs = [
        p for p in repo_dir.rglob('*.kicad_sch')
        if p.is_file() and '.git' not in p.parts
        and p.read_text(encoding='utf-8', errors='ignore').lstrip('\ufeff \t\r\n').startswith('(kicad_sch')
    ]
    if not schs:
        return False, 'none', 0

    has_ioc = any('.git' not in p.parts for p in repo_dir.rglob('*.ioc'))
    has_dts = any('.git' not in p.parts for p in list(repo_dir.rglob('*.dts')) + list(repo_dir.rglob('*.overlay')))
    has_sdk = any('.git' not in p.parts for p in repo_dir.rglob('sdkconfig*'))
    has_ino = any('.git' not in p.parts for p in repo_dir.rglob('*.ino'))
    has_rs = any('.git' not in p.parts and 'target' not in p.parts for p in repo_dir.rglob('*.rs'))
    c_srcs = [
        p for p in repo_dir.rglob('*')
        if p.is_file() and p.suffix.lower() in ('.c', '.cpp')
        and not any(part in p.parts for part in ('.git', 'build', 'Drivers', 'Middlewares', 'managed_components'))
    ]
    fw_kind = None
    if has_ioc:
        fw_kind = 'ioc'
    elif has_dts:
        fw_kind = 'dts'
    elif has_sdk:
        fw_kind = 'espidf'
    elif has_rs:
        for p in repo_dir.rglob('*.rs'):
            if 'target' in p.parts:
                continue
            txt = p.read_text(encoding='utf-8', errors='ignore')[:4096]
            if any(k in txt for k in ('embassy_stm32', 'embassy_rp', 'esp_hal', 'Output::new', 'Input::new')):
                fw_kind = 'rust'
                break
    if fw_kind is None and has_ino:
        fw_kind = 'arduino'
    if fw_kind is None and c_srcs:
        for p in c_srcs[:30]:
            txt = p.read_text(encoding='utf-8', errors='ignore')[:4096]
            if any(k in txt for k in ('HAL_GPIO_Init', 'gpio_config', 'gpio_set_direction', 'pinMode', 'Wire.begin')):
                fw_kind = 'c-hal'
                break
    if fw_kind is None:
        return False, 'none', len(schs)
    return True, fw_kind, len(schs)


def _repo_metadata(repo_dir: Path, url: str = '', lic: str = '', fw_kind: str = '', sch_count: int = 0) -> Dict[str, Any]:
    _rc, sha = _git(['-C', str(repo_dir), 'rev-parse', '--short', 'HEAD'], timeout=15)
    _rc2, origin = _git(['-C', str(repo_dir), 'remote', 'get-url', 'origin'], timeout=15)
    return {
        'name': repo_dir.name,
        'url': url or (origin.splitlines()[0].strip() if origin else ''),
        'commit': sha.splitlines()[0].strip() if sha else '',
        'license': lic or 'unknown',
        'fw_kind': fw_kind,
        'sch_count': sch_count,
    }


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument('--gate0-dir', default='D:/tmp/smokecheck-v1/gate0-repos')
    ap.add_argument('--out-dir', default='D:/tmp/smokecheck-v1/smokebench-repos')
    ap.add_argument('--manifest', default='D:/smokecheck/docs/smokebench-manifest.json')
    ap.add_argument('--target', type=int, default=50)
    args = ap.parse_args()

    gate0_dir = Path(args.gate0_dir)
    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)

    manifest: Dict[str, Dict[str, Any]] = {}

    # 1. Seed from existing verified Gate 0 repos (copy/junction cleanly)
    if gate0_dir.is_dir():
        for repo in sorted(p for p in gate0_dir.iterdir() if p.is_dir()):
            dst = out_dir / repo.name
            if not dst.exists():
                shutil.copytree(repo, dst, symlinks=True)
            ok, fw_kind, sch_n = _is_dual_stack_repo(dst)
            if ok:
                manifest[repo.name] = _repo_metadata(dst, fw_kind=fw_kind, sch_count=sch_n)

    # Also absorb any valid repos already in out_dir, and remove stale invalid dirs
    for repo in sorted(p for p in out_dir.iterdir() if p.is_dir()):
        if repo.name not in manifest:
            ok, fw_kind, sch_n = _is_dual_stack_repo(repo)
            if ok:
                manifest[repo.name] = _repo_metadata(repo, fw_kind=fw_kind, sch_count=sch_n)
            else:
                _rmtree(repo)

    print(f'Seeded {len(manifest)} repos; target={args.target}', flush=True)
    if len(manifest) >= args.target:
        Path(args.manifest).parent.mkdir(parents=True, exist_ok=True)
        Path(args.manifest).write_text(json.dumps(list(manifest.values())[:args.target], indent=2), encoding='utf-8')
        return 0

    # 2. Discover candidate GitHub repositories (permissive licenses first)
    candidates: List[Tuple[str, str, str]] = []
    seen_slugs = {name.replace('__', '/').lower() for name in manifest}

    for q in _SEARCH_QUERIES:
        if len(candidates) >= 240:
            break
        encoded = urllib.parse.quote(q)
        url = f'https://api.github.com/search/repositories?q={encoded}&sort=stars&order=desc&per_page=80'
        try:
            data = _http_get_json(url)
        except Exception as exc:
            print(f'Search error for {q!r}: {exc}', flush=True)
            time.sleep(6)
            continue
        for item in data.get('items', []):
            if item.get('archived') or item.get('fork') or item.get('size', 0) > 60_000:
                continue
            slug = item.get('full_name', '')
            desc = (item.get('description') or '').lower()
            if not slug or slug.lower() in seen_slugs:
                continue
            if any(kw in slug.lower() or kw in desc for kw in _SKIP_KEYWORDS):
                continue
            seen_slugs.add(slug.lower())
            lic = (item.get('license') or {}).get('spdx_id') or 'NOASSERTION'
            clone_url = item.get('clone_url') or f'https://github.com/{slug}.git'
            candidates.append((slug, clone_url, lic))
        time.sleep(2.0)

    def _lic_rank(item: Tuple[str, str, str]) -> int:
        lic = item[2].upper()
        if lic in ('MIT', 'APACHE-2.0', 'BSD-2-CLAUSE', 'BSD-3-CLAUSE', 'ISC', 'UNLICENSE', 'CERN-OHL-P-2.0', 'CERN-OHL-S-2.0'):
            return 0
        if 'GPL' in lic or 'MPL' in lic:
            return 1
        return 2

    candidates.sort(key=_lic_rank)
    print(f'Discovered {len(candidates)} candidate GitHub repos; cloning dual-stack subset...', flush=True)

    for slug, clone_url, lic in candidates:
        if len(manifest) >= args.target:
            break
        folder = slug.replace('/', '__')
        dst = out_dir / folder
        if not dst.exists():
            rc, msg = _git(['clone', '--depth', '1', '--filter=blob:limit=2m', clone_url, str(dst)], timeout=45)
            if rc != 0:
                _rmtree(dst)
                continue
        ok, fw_kind, sch_n = _is_dual_stack_repo(dst)
        if not ok:
            _rmtree(dst)
            continue
        manifest[folder] = _repo_metadata(dst, url=f'https://github.com/{slug}', lic=lic, fw_kind=fw_kind, sch_count=sch_n)
        print(f'  [{len(manifest):2d}/{args.target}] + {slug} ({fw_kind}, sch={sch_n}, lic={lic})', flush=True)

    entries = list(manifest.values())[:args.target]
    Path(args.manifest).parent.mkdir(parents=True, exist_ok=True)
    Path(args.manifest).write_text(json.dumps(entries, indent=2), encoding='utf-8')
    print(f'Final curated SmokeBench corpus: {len(entries)}/{args.target} repos saved to {args.manifest}')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
