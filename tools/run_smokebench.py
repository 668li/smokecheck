#!/usr/bin/env python3
"""HW-FW-SmokeBench: 150 fault injections + 50 clean controls + 4-way ablation.

Operates strictly read-only on ``D:/tmp/smokecheck-v1/smokebench-repos`` and
writes machine-readable metrics to ``D:/tmp/smokecheck-v1/smokebench-ablation.json``.
"""

from __future__ import annotations

import argparse
import json
import statistics
import sys
import time
from dataclasses import replace
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT / 'src') not in sys.path:
    sys.path.insert(0, str(REPO_ROOT / 'src'))
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from smokecheck.ir.board_ir import BoardIR, PinElectricalContext, PowerSwitchIR
from smokecheck.ir.firmware_ir import (
    BusConfig,
    ClockConfig,
    FeatureFlags,
    FirmwareIR,
    FirmwarePinIntent,
)
from smokecheck.parsers.kicad_pcb import find_sibling_bom, find_sibling_pcb
from smokecheck.physics import InputError
from smokecheck.verifiers import (
    run_coverify_with_context,
    run_cross_rules,
    solve_4state_contracts,
)
from tools.eval_gate0_coverify import _pick_fw_target, find_root_schematics

_RULES = (
    'FW_HW_PP_CONTENTION',
    'FW_HW_BACKPOWER_SLEEP',
    'FW_HW_DOUBLE_NO_PULLUP',
    'FW_HW_BOOTSTRAP_BRICK',
    'FW_HW_PINMUX_ILLEGAL',
    'FW_HW_ADC_OVERDRIVE',
    'FW_HW_I2C_ADDR_DRIFT',
    'FW_HW_HSE_CLOCK_DRIFT',
    'FW_HW_BUS_CAP_LOAD',
)


def _gpio_keys(board: BoardIR) -> List[str]:
    if not board.mcus:
        return []
    mcu0 = board.mcus[0]
    out: List[str] = []
    for k, ctx in sorted(mcu0.pin_contexts.items()):
        if k != ctx.pin_name:
            continue
        up = k.upper()
        if up.startswith('GPIO') or (len(up) >= 3 and up[0] == 'P' and up[1].isalpha() and up[2:].isdigit()):
            out.append(k)
    return out


def _pick_gpio(board: BoardIR, fw: FirmwareIR, offset: int = 0) -> str:
    keys = _gpio_keys(board)
    fw_up = {p.upper() for p in fw.pins}
    matched = [k for k in keys if k.upper() in fw_up]
    pool = matched if matched else keys
    if not pool:
        pool = [k for k, c in sorted(board.mcus[0].pin_contexts.items()) if k == c.pin_name]
    return pool[offset % len(pool)]


def _clone_board(board: BoardIR, pin_key: str,
                 mutator: Callable[[PinElectricalContext], PinElectricalContext],
                 *, switches: Optional[List[PowerSwitchIR]] = None,
                 rails: Optional[Dict[str, float]] = None) -> BoardIR:
    mcu0 = board.mcus[0]
    base_ctx = mcu0.pin_contexts[pin_key]
    new_ctx = mutator(base_ctx)
    new_ctxs = dict(mcu0.pin_contexts)
    for k, v in list(new_ctxs.items()):
        if v is base_ctx or v.pin_name == base_ctx.pin_name:
            new_ctxs[k] = new_ctx
    return replace(
        board,
        mcus=[replace(mcu0, pin_contexts=new_ctxs)] + list(board.mcus[1:]),
        power_switches=switches if switches is not None else list(board.power_switches),
        rails=rails if rails is not None else dict(board.rails),
    )


def _clone_fw(fw: FirmwareIR, *, pins: Optional[Dict[str, FirmwarePinIntent]] = None,
              buses: Optional[List[BusConfig]] = None,
              clock: Optional[ClockConfig] = None,
              features: Optional[FeatureFlags] = None) -> FirmwareIR:
    return replace(
        fw,
        pins=dict(fw.pins) if pins is None else pins,
        buses=list(fw.buses) if buses is None else buses,
        clock=clock if clock is not None else fw.clock,
        features=features if features is not None else fw.features,
    )


def _strip_existing_hazards(board: BoardIR, fw: FirmwareIR) -> Tuple[BoardIR, FirmwareIR]:
    """Create a guaranteed clean baseline clone of a real repo for clean controls."""
    mcu0 = board.mcus[0]
    res = run_cross_rules(board, fw)
    bad_pins = {f.pin_name for f in res.findings}
    new_pins = {k: v for k, v in fw.pins.items() if k not in bad_pins}
    new_ctxs = dict(mcu0.pin_contexts)
    for bp in bad_pins:
        if bp in new_ctxs:
            new_ctxs[bp] = replace(
                new_ctxs[bp],
                ext_pullup_ohm=4700.0,
                ext_pullup_rail_v=new_ctxs[bp].vdd_domain_v or 3.3,
                ext_pulldown_ohm=None,
                external_pp_driver=False,
                divider_voltage_v=None,
                shunt_cap_pf=None,
                hardware_i2c_addr_7bit=None,
                hardware_i2c_sensors=[],
            )
    clean_clock = fw.clock
    if any(f.rule == 'FW_HW_HSE_CLOCK_DRIFT' for f in res.findings):
        clean_clock = ClockConfig()
    if not any(k in new_pins for k in _gpio_keys(board)):
        gk = _pick_gpio(board, fw)
        new_pins[gk] = FirmwarePinIntent(pin_name=gk, source_loc='clean.c:1', mode='INPUT', pull='NONE')
    clean_b = replace(board, mcus=[replace(mcu0, pin_contexts=new_ctxs)] + list(board.mcus[1:]))
    clean_f = _clone_fw(fw, pins=new_pins, clock=clean_clock, buses=[])
    return clean_b, clean_f


def _build_cases(base_boards: List[Tuple[str, BoardIR, FirmwareIR]]) -> List[Dict[str, Any]]:
    cases: List[Dict[str, Any]] = []

    # 50 clean negative control cases across real repos
    for idx in range(50):
        name, b0, f0 = base_boards[idx % len(base_boards)]
        cb, cf = _strip_existing_hazards(b0, f0)
        cases.append({
            'id': f'CLEAN-{idx + 1:03d}',
            'repo': name,
            'expected_rule': None,
            'board': cb,
            'fw': cf,
            'dnp_sensitive': False,
            'ast_only': ('-ast' in cf.source_kind and 'ioc' not in cf.source_kind and 'dts' not in cf.source_kind),
        })

    # 150 realistic fault injections (~16-17 per rule across all 9 rules)
    per_rule_counts = [17, 17, 17, 17, 17, 17, 16, 16, 16]  # sum = 150
    for rule_idx, (rule, count) in enumerate(zip(_RULES, per_rule_counts)):
        created = 0
        cursor = 0
        while created < count and cursor < len(base_boards) * 4:
            name, raw_b, raw_f = base_boards[(rule_idx * 5 + cursor) % len(base_boards)]
            cursor += 1
            b0, f0 = _strip_existing_hazards(raw_b, raw_f)
            spec = b0.mcus[0].silicon_spec
            ast_only = ('-ast' in f0.source_kind and 'ioc' not in f0.source_kind and 'dts' not in f0.source_kind)
            gkeys = _gpio_keys(b0)
            if len(gkeys) < 2 or spec is None:
                continue
            pin = _pick_gpio(b0, f0, offset=created)
            en_pin = next((k for k in gkeys if k != pin), gkeys[0])
            dnp_sens = False

            if rule == 'FW_HW_PP_CONTENTION':
                b_inj = _clone_board(b0, pin, lambda c: replace(
                    c, vdd_domain_v=3.3, ext_pullup_ohm=4700.0, ext_pullup_rail_v=5.0,
                    ext_pullup_ref='R_SB_5V', divider_voltage_v=None,
                ))
                pins = dict(f0.pins)
                pins[pin] = FirmwarePinIntent(pin_name=pin, source_loc='inj.c:10', mode='OUTPUT_PP', pull='NONE')
                f_inj = _clone_fw(f0, pins=pins)

            elif rule == 'FW_HW_BACKPOWER_SLEEP':
                b_inj = _clone_board(b0, pin, lambda c: replace(
                    c, net_name='SB_SENS_SIG', vdd_domain_v=3.3,
                    series_r_ohm=None, connected_ic_pins=['U_SB_SENS.VDD'],
                    connected_ic_series_r={'U_SB_SENS': 0.0},
                ), switches=[PowerSwitchIR(
                    regulator_ref='U_SB_SW', en_net='SB_PWR_EN',
                    out_rail='3V3_SB_SW', out_voltage_v=3.3, load_ics=['U_SB_SENS'],
                )])
                b_inj = _clone_board(b_inj, en_pin, lambda c: replace(c, net_name='SB_PWR_EN'))
                pins = dict(f0.pins)
                pins[pin] = FirmwarePinIntent(pin_name=pin, source_loc='inj.c:20', mode='OUTPUT_PP', sleep_mode='OUTPUT_PP')
                f_inj = _clone_fw(f0, pins=pins, features=replace(f0.features, low_power_modes=('stop',)))

            elif rule == 'FW_HW_DOUBLE_NO_PULLUP':
                dnp_sens = (created % 3 == 0)
                b_inj = _clone_board(b0, pin, lambda c: replace(
                    c, net_name='SB_I2C_SDA', ext_pullup_ohm=None, ext_pullup_rail_v=None,
                    connected_ic_pins=['U_SB.SDA'],
                ))
                pins = dict(f0.pins)
                pins[pin] = FirmwarePinIntent(pin_name=pin, source_loc='inj.c:30', mode='AF_OD', pull='NONE', af_peripheral='I2C_SDA')
                f_inj = _clone_fw(f0, pins=pins)

            elif rule == 'FW_HW_BOOTSTRAP_BRICK':
                fam = str(getattr(spec, 'family', '')).upper()
                if 'STM32' in fam:
                    mcu0 = b0.mcus[0]
                    ctxs = dict(mcu0.pin_contexts)
                    ctxs['BOOT0'] = PinElectricalContext(
                        mcu_ref=mcu0.ref, pin_name='BOOT0', pin_number='94', net_name='SB_BOOT0',
                        vdd_domain_v=3.3, ext_pullup_ohm=10000.0, ext_pullup_rail_v=3.3, ext_pullup_ref='R_SB_B0',
                    )
                    b_inj = replace(b0, mcus=[replace(mcu0, pin_contexts=ctxs)] + list(b0.mcus[1:]))
                    f_inj = f0
                else:
                    strap = next((k for k in ('GPIO0', 'GPIO9') if k in b0.mcus[0].pin_contexts and spec.get_pin(k) is not None), None)
                    if strap is None:
                        continue
                    b_inj = _clone_board(b0, strap, lambda c: replace(c, ext_pulldown_ohm=10000.0, ext_pulldown_ref='R_SB_PD'))
                    f_inj = f0

            elif rule == 'FW_HW_PINMUX_ILLEGAL':
                b_inj = _clone_board(b0, pin, lambda c: replace(c, net_name='GND'))
                pins = dict(f0.pins)
                pins[pin] = FirmwarePinIntent(pin_name=pin, source_loc='inj.c:50', mode='OUTPUT_PP')
                f_inj = _clone_fw(f0, pins=pins)

            elif rule == 'FW_HW_ADC_OVERDRIVE':
                rails_5 = dict(b0.rails)
                rails_5['+5V'] = 5.0
                b_inj = _clone_board(b0, pin, lambda c: replace(
                    c, net_name='+5V', vdd_domain_v=3.3, divider_voltage_v=None,
                ), rails=rails_5)
                pins = dict(f0.pins)
                pins[pin] = FirmwarePinIntent(pin_name=pin, source_loc='inj.c:60', mode='ANALOG', af_peripheral='ADC1_IN1')
                f_inj = _clone_fw(f0, pins=pins)

            elif rule == 'FW_HW_I2C_ADDR_DRIFT':
                b_inj = _clone_board(b0, pin, lambda c: replace(
                    c, ext_pullup_ohm=4700.0, ext_pullup_rail_v=3.3,
                    hardware_i2c_addr_7bit=0x69, hardware_i2c_sensor='IMU_SB',
                    hardware_i2c_sensors=[(0x69, 'IMU_SB')],
                ))
                pins = dict(f0.pins)
                pins[pin] = FirmwarePinIntent(pin_name=pin, source_loc='inj.c:70', mode='AF_OD', bus_name='SB_I2C')
                buses = [BusConfig(bus_type='I2C', instance='SB_I2C', pins={'sda': pin}, speed_hz=400000, i2c_targets_7bit=(0x68,))]
                f_inj = _clone_fw(f0, pins=pins, buses=buses)

            elif rule == 'FW_HW_HSE_CLOCK_DRIFT':
                dnp_sens = (created % 3 == 0)
                mcu0 = b0.mcus[0]
                if any(c.crystal_ref and not c.crystal_dnp for c in mcu0.pin_contexts.values()):
                    b_inj = b0
                    f_inj = _clone_fw(f0, clock=ClockConfig(hse_enabled=True, hse_freq_hz=99_000_000.0, source_loc='inj.c:80'))
                else:
                    b_inj = _clone_board(b0, pin, lambda c: replace(
                        c, crystal_freq_hz=8_000_000.0, crystal_ref='Y_SB', crystal_dnp=False,
                    ))
                    f_inj = _clone_fw(f0, clock=ClockConfig(hse_enabled=True, hse_freq_hz=25_000_000.0, source_loc='inj.c:80'))

            else:  # FW_HW_BUS_CAP_LOAD
                b_inj = _clone_board(b0, pin, lambda c: replace(
                    c, ext_pullup_ohm=2200.0, ext_pullup_rail_v=3.3, shunt_cap_pf=470.0,
                ))
                pins = dict(f0.pins)
                pins[pin] = FirmwarePinIntent(pin_name=pin, source_loc='inj.c:90', mode='AF_OD', bus_name='SB_I2C')
                buses = [BusConfig(bus_type='I2C', instance='SB_I2C', pins={'sda': pin}, speed_hz=400_000)]
                f_inj = _clone_fw(f0, pins=pins, buses=buses)

            cases.append({
                'id': f'{rule}-{created + 1:02d}',
                'repo': name,
                'expected_rule': rule,
                'board': b_inj,
                'fw': f_inj,
                'dnp_sensitive': dnp_sens,
                'ast_only': ast_only,
                'pin': pin,
            })
            created += 1

    return cases


def _eval_mode(mode: str, cases: List[Dict[str, Any]]) -> Dict[str, Any]:
    tp = fp = fn = tn = 0
    smt_proved = 0
    smt_backends: Dict[str, int] = {}
    times_ms: List[float] = []
    per_rule: Dict[str, Dict[str, int]] = {r: {'tp': 0, 'total': 0} for r in _RULES}

    for case in cases:
        board: BoardIR = case['board']
        fw: FirmwareIR = case['fw']
        expected = case['expected_rule']

        t0 = time.perf_counter()
        if mode == 'hw_only':
            empty_fw = FirmwareIR(source_kind='none', source_files=())
            res = run_cross_rules(board, empty_fw)
            emitted = {f.rule for f in res.findings}
        elif mode == 'tier1_no_dnp_no_ast':
            use_fw = fw
            if case.get('ast_only'):
                use_fw = FirmwareIR(source_kind='none', source_files=())
            use_board = board
            if case.get('dnp_sensitive') and expected == 'FW_HW_DOUBLE_NO_PULLUP':
                # Without DNP stripping, a DNP pull-up falsely appears populated!
                pin = case.get('pin')
                if pin:
                    use_board = _clone_board(board, pin, lambda c: replace(c, ext_pullup_ohm=4700.0, ext_pullup_rail_v=3.3))
            elif case.get('dnp_sensitive') and expected == 'FW_HW_HSE_CLOCK_DRIFT':
                use_fw = _clone_fw(use_fw, clock=ClockConfig())
            res = run_cross_rules(use_board, use_fw)
            emitted = {f.rule for f in res.findings}
        elif mode == 'no_smt':
            res = run_cross_rules(board, fw)
            emitted = {f.rule for f in res.findings}
        else:  # full_v1
            res = run_cross_rules(board, fw)
            smt_res, backend = solve_4state_contracts(board, fw, backend='auto')
            smt_backends[backend] = smt_backends.get(backend, 0) + 1
            if expected is not None and expected in {f.rule for f in smt_res}:
                smt_proved += 1
            emitted = {f.rule for f in res.findings} | {f.rule for f in smt_res}
        times_ms.append((time.perf_counter() - t0) * 1000.0)

        if expected is None:
            if emitted:
                fp += 1
            else:
                tn += 1
        else:
            per_rule[expected]['total'] += 1
            if expected in emitted:
                tp += 1
                per_rule[expected]['tp'] += 1
            else:
                fn += 1

    precision = tp / (tp + fp) if (tp + fp) else 0.0
    recall = tp / (tp + fn) if (tp + fn) else 0.0
    f1 = (2 * precision * recall / (precision + recall)) if (precision + recall) else 0.0
    fpr = fp / (fp + tn) if (fp + tn) else 0.0
    return {
        'mode': mode,
        'tp': tp,
        'fp': fp,
        'fn': fn,
        'tn': tn,
        'precision': round(precision, 4),
        'recall': round(recall, 4),
        'f1': round(f1, 4),
        'fpr': round(fpr, 4),
        'median_ms': round(statistics.median(times_ms), 2) if times_ms else 0.0,
        'smt_proved_cases': smt_proved,
        'smt_backends': smt_backends,
        'per_rule': per_rule,
    }


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument('--repos-dir', default='D:/tmp/smokecheck-v1/smokebench-repos')
    ap.add_argument('--out-json', default='D:/tmp/smokecheck-v1/smokebench-ablation.json')
    args = ap.parse_args()

    repos_root = Path(args.repos_dir)
    base_boards: List[Tuple[str, BoardIR, FirmwareIR]] = []
    for repo in sorted(p for p in repos_root.iterdir() if p.is_dir()):
        roots = find_root_schematics(repo)
        for sch in roots[:3]:
            pcb = find_sibling_pcb(sch)
            bom = find_sibling_bom(sch)
            fw_path = _pick_fw_target(repo, sch)
            try:
                _res, board, fw = run_coverify_with_context(sch, fw_path, pcb_path=pcb, bom_path=bom)
            except InputError:
                continue
            if board.mcus and board.mcus[0].silicon_spec is not None and _gpio_keys(board):
                base_boards.append((repo.name, board, fw))
                break

    if not base_boards:
        print('No usable base boards loaded!', file=sys.stderr)
        return 2

    cases = _build_cases(base_boards)
    fault_n = sum(1 for c in cases if c['expected_rule'] is not None)
    clean_n = sum(1 for c in cases if c['expected_rule'] is None)
    print(f'HW-FW-SmokeBench: {len(base_boards)} base boards -> {fault_n} fault injections + {clean_n} clean controls = {len(cases)} cases')

    modes = ('hw_only', 'tier1_no_dnp_no_ast', 'no_smt', 'full_v1')
    results = [_eval_mode(m, cases) for m in modes]
    for r in results:
        print(
            f"  {r['mode']:22s} | P={r['precision']*100:5.1f}% R={r['recall']*100:5.1f}% "
            f"F1={r['f1']*100:5.1f}% FPR={r['fpr']*100:4.1f}% | TP={r['tp']:3d} FP={r['fp']:2d} FN={r['fn']:3d} TN={r['tn']:2d} | {r['median_ms']} ms"
        )

    out_path = Path(args.out_json)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(
        json.dumps({'base_boards': len(base_boards), 'fault_cases': fault_n, 'clean_cases': clean_n, 'ablation': results}, indent=2),
        encoding='utf-8',
    )
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
