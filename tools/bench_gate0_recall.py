#!/usr/bin/env python3
"""Real-board fault-injection recall benchmark across Gate 0 GitHub projects.

Reads real STM32 and ESP32 repositories from ``D:/tmp/smokecheck-v1/gate0-repos``
strictly read-only, constructs in-memory ``BoardIR``/``FirmwareIR`` clones,
injects concrete cross-layer bugs covering all 9 SmokeCheck rules (3 real-board
cases per rule = 27 fault injections), and reports exact per-rule and overall
recall for both deterministic rules and the 4-state SMT engine.
"""

from __future__ import annotations

import argparse
import json
import sys
from dataclasses import replace
from pathlib import Path
from typing import Any, Callable, Dict, List, Tuple

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT / 'src') not in sys.path:
    sys.path.insert(0, str(REPO_ROOT / 'src'))
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from smokecheck.ir.board_ir import BoardIR, McuIR, PinElectricalContext, PowerSwitchIR
from smokecheck.ir.firmware_ir import (
    BusConfig,
    ClockConfig,
    FeatureFlags,
    FirmwareIR,
    FirmwarePinIntent,
)
from smokecheck.parsers.kicad_pcb import find_sibling_bom, find_sibling_pcb
from smokecheck.silicon_db.loader import get_silicon_db
from smokecheck.verifiers import run_cross_rules, solve_4state_contracts
from tools.eval_gate0_coverify import _pick_fw_target, find_root_schematics


def _clone_board(board: BoardIR, ctx_pin: str, mutator: Callable[[PinElectricalContext], PinElectricalContext],
                 *, switches: List[PowerSwitchIR] | None = None,
                 rails: Dict[str, float] | None = None) -> BoardIR:
    mcu0 = board.mcus[0]
    base_ctx = mcu0.pin_contexts[ctx_pin]
    new_ctx = mutator(base_ctx)
    new_contexts = dict(mcu0.pin_contexts)
    for k, v in list(new_contexts.items()):
        if v is base_ctx or v.pin_name == base_ctx.pin_name:
            new_contexts[k] = new_ctx
    new_mcu = replace(mcu0, pin_contexts=new_contexts)
    return replace(
        board,
        mcus=[new_mcu] + list(board.mcus[1:]),
        power_switches=switches if switches is not None else list(board.power_switches),
        rails=rails if rails is not None else dict(board.rails),
    )


def _clone_fw(fw: FirmwareIR, *, pins: Dict[str, FirmwarePinIntent] | None = None,
              buses: List[BusConfig] | None = None,
              clock: ClockConfig | None = None,
              features: FeatureFlags | None = None) -> FirmwareIR:
    return replace(
        fw,
        pins=dict(fw.pins) if pins is None else pins,
        buses=list(fw.buses) if buses is None else buses,
        clock=clock if clock is not None else fw.clock,
        features=features if features is not None else fw.features,
    )


def _first_matched_gpio(board: BoardIR, fw: FirmwareIR) -> str:
    mcu0 = board.mcus[0]
    fw_up = {p.upper(): p for p in fw.pins}
    for key, ctx in sorted(mcu0.pin_contexts.items()):
        if key == ctx.pin_name and key.upper() in fw_up:
            return key
    for key, ctx in sorted(mcu0.pin_contexts.items()):
        if key == ctx.pin_name and ('GPIO' in key.upper() or key.upper().startswith('P')):
            return key
    return next(iter(mcu0.pin_contexts))


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument('--repos-dir', default='D:/tmp/smokecheck-v1/gate0-repos')
    ap.add_argument('--out-json', default='D:/tmp/smokecheck-v1/gate0-recall-bench.json')
    args = ap.parse_args()

    repos_root = Path(args.repos_dir)
    # Use genuine STM32 + ESP32 real boards spanning hierarchy, CubeMX .ioc, XIAO & ESP-IDF
    targets = [
        'GuitarML__GuitarPedalSTM32',
        'DADDesign-Projects__Asynchronous-SPDIF-Mixer',
        'Jana-Marie__analog-toolkit',
        'd0ng3o__esp32_turd_scooter_controller',
        'nikolaus018__dji-fcc-esp32',
        'dazchi__bx-tacho',
    ]

    loaded: Dict[str, Tuple[BoardIR, FirmwareIR]] = {}
    from smokecheck.verifiers import run_coverify_with_context
    for name in targets:
        repo = repos_root / name
        roots = find_root_schematics(repo)
        sch = roots[0]
        pcb = find_sibling_pcb(sch)
        bom = find_sibling_bom(sch)
        fw_path = _pick_fw_target(repo, sch)
        _res, board, fw = run_coverify_with_context(sch, fw_path, pcb_path=pcb, bom_path=bom)
        assert board.mcus and board.mcus[0].silicon_spec is not None, f'{name} failed to extract MCU/silicon'
        loaded[name] = (board, fw)

    cases: List[Tuple[str, str, BoardIR, FirmwareIR, bool]] = []
    db = get_silicon_db()

    # 1. FW_HW_PP_CONTENTION (3 cases)
    for idx, repo_name in enumerate(('GuitarML__GuitarPedalSTM32', 'dazchi__bx-tacho', 'nikolaus018__dji-fcc-esp32')):
        b0, f0 = loaded[repo_name]
        pin = _first_matched_gpio(b0, f0)
        b_inj = _clone_board(b0, pin, lambda c: replace(
            c, vdd_domain_v=3.3, ext_pullup_ohm=4700.0, ext_pullup_rail_v=5.0,
            ext_pullup_ref='R_INJ_5V', divider_voltage_v=None,
        ))
        pins = dict(f0.pins)
        pins[pin] = FirmwarePinIntent(pin_name=pin, source_loc='inj.c:10', mode='OUTPUT_PP', pull='NONE')
        cases.append(('FW_HW_PP_CONTENTION', f'{repo_name}:{pin}', b_inj, _clone_fw(f0, pins=pins), True))

    # 2. FW_HW_BACKPOWER_SLEEP (3 cases)
    for repo_name in ('GuitarML__GuitarPedalSTM32', 'DADDesign-Projects__Asynchronous-SPDIF-Mixer', 'd0ng3o__esp32_turd_scooter_controller'):
        b0, f0 = loaded[repo_name]
        gpio_keys = [
            k for k, c in sorted(b0.mcus[0].pin_contexts.items())
            if k == c.pin_name and (
                k.upper().startswith('GPIO')
                or (len(k) >= 3 and k[0].upper() == 'P' and k[1].isalpha() and k[2:].isdigit())
            )
        ]
        sig_pin = _first_matched_gpio(b0, f0)
        en_pin = next(k for k in gpio_keys if k != sig_pin)
        mcu0 = b0.mcus[0]
        new_ctx = dict(mcu0.pin_contexts)
        new_ctx[sig_pin] = replace(
            new_ctx[sig_pin], net_name='INJ_SENS_SIG', vdd_domain_v=3.3,
            series_r_ohm=None, connected_ic_pins=['U_INJ_SENS.VDD'],
            connected_ic_series_r={'U_INJ_SENS': 0.0},
        )
        new_ctx[en_pin] = replace(new_ctx[en_pin], net_name='INJ_PWR_EN')
        b_inj = replace(
            b0,
            mcus=[replace(mcu0, pin_contexts=new_ctx)],
            power_switches=[PowerSwitchIR(regulator_ref='U_INJ_SW', en_net='INJ_PWR_EN',
                                          out_rail='3V3_SENS_SW', out_voltage_v=3.3, load_ics=['U_INJ_SENS'])],
        )
        pins = dict(f0.pins)
        pins[sig_pin] = FirmwarePinIntent(pin_name=sig_pin, source_loc='inj.c:20', mode='OUTPUT_PP', sleep_mode='OUTPUT_PP')
        feat = replace(f0.features, low_power_modes=('esp_light_sleep',))
        cases.append(('FW_HW_BACKPOWER_SLEEP', f'{repo_name}:{sig_pin}', b_inj, _clone_fw(f0, pins=pins, features=feat), True))

    # 3. FW_HW_DOUBLE_NO_PULLUP (3 cases)
    for repo_name in ('GuitarML__GuitarPedalSTM32', 'dazchi__bx-tacho', 'nikolaus018__dji-fcc-esp32'):
        b0, f0 = loaded[repo_name]
        pin = _first_matched_gpio(b0, f0)
        b_inj = _clone_board(b0, pin, lambda c: replace(
            c, net_name='INJ_I2C_SDA', ext_pullup_ohm=None, ext_pullup_rail_v=None,
            connected_ic_pins=['U_INJ.SDA'],
        ))
        pins = dict(f0.pins)
        pins[pin] = FirmwarePinIntent(pin_name=pin, source_loc='inj.c:30', mode='AF_OD', pull='NONE', af_peripheral='I2C_SDA')
        cases.append(('FW_HW_DOUBLE_NO_PULLUP', f'{repo_name}:{pin}', b_inj, _clone_fw(f0, pins=pins), False))

    # 4. FW_HW_BOOTSTRAP_BRICK (3 cases: STM32 BOOT0, ESP32-C3 GPIO9, ESP32-S3 GPIO46/GPIO0)
    # 4a: GuitarML STM32 BOOT0 hard-wired pull-up
    b_g, f_g = loaded['GuitarML__GuitarPedalSTM32']
    mcu_g = b_g.mcus[0]
    ctx_g = dict(mcu_g.pin_contexts)
    ctx_g['BOOT0'] = PinElectricalContext(
        mcu_ref=mcu_g.ref, pin_name='BOOT0', pin_number='94', net_name='INJ_BOOT0',
        vdd_domain_v=3.3, ext_pullup_ohm=10000.0, ext_pullup_rail_v=3.3, ext_pullup_ref='R_INJ_B0',
    )
    cases.append(('FW_HW_BOOTSTRAP_BRICK', 'GuitarML:BOOT0', replace(b_g, mcus=[replace(mcu_g, pin_contexts=ctx_g)]), f_g, True))
    # 4b: dazchi ESP32-C3 GPIO9 pulled LOW
    b_d, f_d = loaded['dazchi__bx-tacho']
    cases.append(('FW_HW_BOOTSTRAP_BRICK', 'dazchi:GPIO9', _clone_board(
        b_d, 'GPIO9', lambda c: replace(c, ext_pulldown_ohm=10000.0, ext_pulldown_ref='R_INJ_PD')
    ), f_d, True))
    # 4c: dji-fcc-esp32 ESP32-S3 GPIO0 pulled LOW
    b_n, f_n = loaded['nikolaus018__dji-fcc-esp32']
    cases.append(('FW_HW_BOOTSTRAP_BRICK', 'dji-fcc:GPIO0', _clone_board(
        b_n, 'GPIO0', lambda c: replace(c, ext_pulldown_ohm=10000.0, ext_pulldown_ref='R_INJ_PD')
    ), f_n, True))

    # 5. FW_HW_PINMUX_ILLEGAL (3 cases: STM32 wrong AF, ESP32 Wi-Fi+ADC2, ESP32-C3 net tied to GND driven PP)
    b_g, f_g = loaded['GuitarML__GuitarPedalSTM32']
    pins_g = dict(f_g.pins)
    pins_g['PA3'] = FirmwarePinIntent(pin_name='PA3', source_loc='inj.ioc:50', mode='AF_PP', af_peripheral='SPI6_MOSI_NONEXISTENT')
    cases.append(('FW_HW_PINMUX_ILLEGAL', 'GuitarML:PA3_bad_AF', b_g, _clone_fw(f_g, pins=pins_g), False))

    b_n, f_n = loaded['nikolaus018__dji-fcc-esp32']
    adc2_pin = next(k for k, c in b_n.mcus[0].pin_contexts.items()
                    if b_n.mcus[0].silicon_spec.get_pin(k) is not None
                    and getattr(b_n.mcus[0].silicon_spec.get_pin(k), 'adc_unit', None) == 2)
    pins_n = dict(f_n.pins)
    pins_n[adc2_pin] = FirmwarePinIntent(pin_name=adc2_pin, source_loc='inj.c:51', mode='ANALOG')
    cases.append(('FW_HW_PINMUX_ILLEGAL', f'dji-fcc:{adc2_pin}_wifi_adc2', b_n,
                  _clone_fw(f_n, pins=pins_n, features=replace(f_n.features, wifi_enabled=True)), False))

    b_d, f_d = loaded['dazchi__bx-tacho']
    pin_d = _first_matched_gpio(b_d, f_d)
    b_d_gnd = _clone_board(b_d, pin_d, lambda c: replace(c, net_name='GND'))
    pins_d = dict(f_d.pins)
    pins_d[pin_d] = FirmwarePinIntent(pin_name=pin_d, source_loc='inj.c:52', mode='OUTPUT_PP')
    cases.append(('FW_HW_PINMUX_ILLEGAL', f'dazchi:{pin_d}_gnd_tie', b_d_gnd, _clone_fw(f_d, pins=pins_d), False))

    # 6. FW_HW_ADC_OVERDRIVE (3 cases: direct +5V tie, divider > 3.6V, output driving divider)
    b_g, f_g = loaded['GuitarML__GuitarPedalSTM32']
    pin_g = _first_matched_gpio(b_g, f_g)
    rails_5 = dict(b_g.rails)
    rails_5['+5V'] = 5.0
    b_g_adc = _clone_board(b_g, pin_g, lambda c: replace(c, net_name='+5V', divider_voltage_v=None), rails=rails_5)
    pins_g_adc = dict(f_g.pins)
    pins_g_adc[pin_g] = FirmwarePinIntent(pin_name=pin_g, source_loc='inj.ioc:60', mode='ANALOG', af_peripheral='ADC1_IN1')
    cases.append(('FW_HW_ADC_OVERDRIVE', f'GuitarML:{pin_g}_direct_5V', b_g_adc, _clone_fw(f_g, pins=pins_g_adc), False))

    b_d, f_d = loaded['dazchi__bx-tacho']
    pin_d = _first_matched_gpio(b_d, f_d)
    b_d_div = _clone_board(b_d, pin_d, lambda c: replace(
        c, net_name='INJ_VBAT_DIV', vdd_domain_v=None, divider_voltage_v=4.8,
        divider_source_v=12.0, divider_top_r_ohm=15000.0, divider_bot_r_ohm=10000.0,
    ))
    pins_d_div = dict(f_d.pins)
    pins_d_div[pin_d] = FirmwarePinIntent(pin_name=pin_d, source_loc='inj.c:61', mode='ANALOG')
    cases.append(('FW_HW_ADC_OVERDRIVE', f'dazchi:{pin_d}_div_4.8V', b_d_div, _clone_fw(f_d, pins=pins_d_div), False))

    b_s, f_s = loaded['d0ng3o__esp32_turd_scooter_controller']
    pin_s = _first_matched_gpio(b_s, f_s)
    b_s_div = _clone_board(b_s, pin_s, lambda c: replace(c, divider_voltage_v=2.1))
    pins_s_div = dict(f_s.pins)
    pins_s_div[pin_s] = FirmwarePinIntent(pin_name=pin_s, source_loc='inj.c:62', mode='OUTPUT_PP')
    cases.append(('FW_HW_ADC_OVERDRIVE', f'scooter:{pin_s}_pp_on_div', b_s_div, _clone_fw(f_s, pins=pins_s_div), False))

    # 7. FW_HW_I2C_ADDR_DRIFT (3 cases: 0x69 vs 0x68, 0x77 vs 0x76, 8-bit shifted 0xEC vs 0x76)
    for repo_name, hw_addr, fw_targets in (
        ('d0ng3o__esp32_turd_scooter_controller', 0x69, (0x68,)),
        ('Jana-Marie__analog-toolkit', 0x77, (0x76,)),
        ('GuitarML__GuitarPedalSTM32', 0x76, (0xEC,)),
    ):
        b0, f0 = loaded[repo_name]
        pin = _first_matched_gpio(b0, f0)
        b_inj = _clone_board(b0, pin, lambda c, ha=hw_addr: replace(
            c, ext_pullup_ohm=4700.0, ext_pullup_rail_v=3.3,
            hardware_i2c_addr_7bit=ha, hardware_i2c_sensor='U_INJ_SENS',
            hardware_i2c_sensors=[(ha, 'U_INJ_SENS')],
        ))
        pins = dict(f0.pins)
        pins[pin] = FirmwarePinIntent(pin_name=pin, source_loc='inj.c:70', mode='AF_OD', bus_name='INJ_I2C')
        buses = [BusConfig(bus_type='I2C', instance='INJ_I2C', pins={'sda': pin}, speed_hz=400000, i2c_targets_7bit=fw_targets)]
        cases.append(('FW_HW_I2C_ADDR_DRIFT', f'{repo_name}:0x{hw_addr:02x}', b_inj, _clone_fw(f0, pins=pins, buses=buses), False))

    # 8. FW_HW_HSE_CLOCK_DRIFT (3 cases: 25MHz vs 16MHz, 8MHz vs 25MHz, missing xtal with HSE enabled)
    b_g, f_g = loaded['GuitarML__GuitarPedalSTM32']
    cases.append(('FW_HW_HSE_CLOCK_DRIFT', 'GuitarML:HSE_25M_vs_16M', b_g,
                  _clone_fw(f_g, clock=ClockConfig(hse_freq_hz=25_000_000.0, hse_enabled=True, source_loc='inj.ioc:80')), False))

    b_m, f_m = loaded['DADDesign-Projects__Asynchronous-SPDIF-Mixer']
    cases.append(('FW_HW_HSE_CLOCK_DRIFT', 'DADDesign:HSE_8M_vs_25M', b_m,
                  _clone_fw(f_m, clock=ClockConfig(hse_freq_hz=8_000_000.0, hse_enabled=True, source_loc='inj.ioc:81')), False))

    b_a, f_a = loaded['Jana-Marie__analog-toolkit']
    cases.append(('FW_HW_HSE_CLOCK_DRIFT', 'analog-toolkit:HSE_no_xtal', b_a,
                  _clone_fw(f_a, clock=ClockConfig(hse_freq_hz=12_000_000.0, hse_enabled=True, source_loc='inj.ioc:82')), False))

    # 9. FW_HW_BUS_CAP_LOAD (3 cases: 400kHz I2C + 470pF, 40MHz QSPI + 100pF, 20MHz SPI + 220pF)
    b_g, f_g = loaded['GuitarML__GuitarPedalSTM32']
    pin_g = _first_matched_gpio(b_g, f_g)
    b_cap_i2c = _clone_board(b_g, pin_g, lambda c: replace(c, ext_pullup_ohm=2200.0, ext_pullup_rail_v=3.3, shunt_cap_pf=470.0))
    buses_i2c = [BusConfig(bus_type='I2C', instance='INJ_I2C', pins={'sda': pin_g}, speed_hz=400_000)]
    cases.append(('FW_HW_BUS_CAP_LOAD', f'GuitarML:{pin_g}_i2c_470pF', b_cap_i2c, _clone_fw(f_g, buses=buses_i2c), False))

    b_n, f_n = loaded['nikolaus018__dji-fcc-esp32']
    pin_n = _first_matched_gpio(b_n, f_n)
    b_cap_qspi = _clone_board(b_n, pin_n, lambda c: replace(c, shunt_cap_pf=100.0))
    buses_qspi = [BusConfig(bus_type='QSPI', instance='INJ_QSPI', pins={'clk': pin_n}, speed_hz=40_000_000)]
    cases.append(('FW_HW_BUS_CAP_LOAD', f'dji-fcc:{pin_n}_qspi_100pF', b_cap_qspi, _clone_fw(f_n, buses=buses_qspi), False))

    b_d, f_d = loaded['dazchi__bx-tacho']
    pin_d = _first_matched_gpio(b_d, f_d)
    b_cap_spi = _clone_board(b_d, pin_d, lambda c: replace(c, shunt_cap_pf=220.0))
    buses_spi = [BusConfig(bus_type='SPI', instance='INJ_SPI', pins={'sck': pin_d}, speed_hz=20_000_000)]
    cases.append(('FW_HW_BUS_CAP_LOAD', f'dazchi:{pin_d}_spi_220pF', b_cap_spi, _clone_fw(f_d, buses=buses_spi), False))

    per_rule: Dict[str, Dict[str, int]] = {}
    smt_total = 0
    smt_hits = 0
    det_hits = 0
    details: List[Dict[str, Any]] = []

    for rule, label, b_inj, f_inj, check_smt in cases:
        stat = per_rule.setdefault(rule, {'total': 0, 'det_hit': 0, 'smt_total': 0, 'smt_hit': 0})
        stat['total'] += 1
        res = run_cross_rules(b_inj, f_inj)
        found_rules = [f.rule for f in res.findings]
        hit = rule in found_rules
        if hit:
            stat['det_hit'] += 1
            det_hits += 1
        smt_ok = None
        if check_smt:
            stat['smt_total'] += 1
            smt_total += 1
            smt_res, backend = solve_4state_contracts(b_inj, f_inj, backend='auto')
            smt_ok = rule in [f.rule for f in smt_res]
            if smt_ok:
                stat['smt_hit'] += 1
                smt_hits += 1
        details.append({
            'rule': rule,
            'case': label,
            'det_hit': hit,
            'smt_hit': smt_ok,
            'rules_emitted': found_rules,
        })

    out_path = Path(args.out_json)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    summary = {
        'total_injected': len(cases),
        'det_hits': det_hits,
        'det_recall': det_hits / len(cases),
        'smt_total': smt_total,
        'smt_hits': smt_hits,
        'smt_recall': (smt_hits / smt_total) if smt_total else 1.0,
        'per_rule': per_rule,
        'cases': details,
    }
    out_path.write_text(json.dumps(summary, indent=2), encoding='utf-8')

    print(f'Injected Fault Recall: {det_hits}/{len(cases)} ({summary["det_recall"]*100:.1f}%) | SMT 4-state: {smt_hits}/{smt_total} ({summary["smt_recall"]*100:.1f}%)')
    for rule, s in per_rule.items():
        smt_str = f", smt={s['smt_hit']}/{s['smt_total']}" if s['smt_total'] else ''
        print(f'  {rule:24s} | det={s["det_hit"]}/{s["total"]}{smt_str}')
    return 0 if det_hits == len(cases) and smt_hits == smt_total else 1


if __name__ == '__main__':
    raise SystemExit(main())
