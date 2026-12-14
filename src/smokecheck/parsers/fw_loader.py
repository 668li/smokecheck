'''Auto-detecting firmware IR loader (pure stdlib).'''
from __future__ import annotations

from dataclasses import replace
from pathlib import Path
import re
from typing import Any, List, Optional, Sequence

from ..ir.firmware_ir import ClockConfig, FeatureFlags, FirmwareIR
from ..physics import InputError
from .fw_ast import parse_firmware_ast
from .fw_dts import parse_dts
from .fw_espidf import parse_espidf
from .fw_ioc import parse_ioc

_ESPIDF_MARKER_RE = re.compile(
    r'\b(?:'
    r'GPIO_NUM_\d+|gpio_config_t|gpio_set_direction|gpio_set_level|'
    r'i2c_config_t|i2c_master_bus_config_t|i2c_device_config_t|'
    r'spi_bus_config_t|esp_wifi_(?:init|start|connect)|'
    r'esp_(?:deep|light)_sleep_start|ADC_UNIT_2|adc_oneshot_unit_init_cfg_t'
    r')\b|driver/(?:gpio|i2c|i2c_master|spi_master|adc)\.h|esp_adc/adc_oneshot\.h|esp_err\.h'
)


def _looks_like_espidf_sources(c_files: Sequence[Path]) -> bool:
    candidates = [
        path for path in c_files
        if 'managed_components' not in path.parts
        and not path.name.lower().startswith(('cmsis_', 'core_cm', 'system_stm32', 'stm32'))
    ]
    for path in candidates[:60]:
        try:
            text = path.read_text(encoding='utf-8-sig', errors='ignore')
        except OSError:
            continue
        if _ESPIDF_MARKER_RE.search(text):
            return True
    return False


def _merge_firmware_irs(irs: List[FirmwareIR]) -> FirmwareIR:
    if len(irs) == 1:
        return irs[0]
    kinds = sorted({ir.source_kind for ir in irs})
    source_files: List[str] = []
    pins = {}
    buses = []
    notes = []
    mcu_target: Optional[str] = None
    clock = ClockConfig()
    features = FeatureFlags()

    for ir in irs:
        source_files.extend(ir.source_files)
        if mcu_target is None and ir.mcu_target:
            mcu_target = ir.mcu_target
        for pin_name, intent in ir.pins.items():
            if pin_name not in pins:
                pins[pin_name] = replace(intent)
            else:
                cur = pins[pin_name]
                if cur.mode == 'UNKNOWN' and intent.mode != 'UNKNOWN':
                    cur.mode = intent.mode
                    cur.source_loc = intent.source_loc
                if cur.pull == 'UNKNOWN' and intent.pull != 'UNKNOWN':
                    cur.pull = intent.pull
                if cur.af_peripheral is None and intent.af_peripheral is not None:
                    cur.af_peripheral = intent.af_peripheral
                if cur.bus_name is None and intent.bus_name is not None:
                    cur.bus_name = intent.bus_name
                if cur.active_polarity == 'UNKNOWN' and intent.active_polarity != 'UNKNOWN':
                    cur.active_polarity = intent.active_polarity
                if cur.sleep_mode is None and intent.sleep_mode is not None:
                    cur.sleep_mode = intent.sleep_mode
                if cur.sleep_level is None and intent.sleep_level is not None:
                    cur.sleep_level = intent.sleep_level
                if cur.power_ctrl_rail is None and intent.power_ctrl_rail is not None:
                    cur.power_ctrl_rail = intent.power_ctrl_rail
        for bus in ir.buses:
            bkey = (bus.bus_type, tuple(sorted(bus.pins.items())))
            existing = next((b for b in buses if (b.bus_type, tuple(sorted(b.pins.items()))) == bkey), None)
            if existing is None:
                buses.append(replace(bus, pins=dict(bus.pins)))
            else:
                if existing.speed_hz is None and bus.speed_hz is not None:
                    existing.speed_hz = bus.speed_hz
                if not existing.i2c_targets_7bit and bus.i2c_targets_7bit:
                    existing.i2c_targets_7bit = bus.i2c_targets_7bit
                if bus.mode_flags:
                    existing.mode_flags = tuple(dict.fromkeys(list(existing.mode_flags) + list(bus.mode_flags)))
        if clock.hse_freq_hz is None and ir.clock.hse_freq_hz is not None:
            clock.hse_freq_hz = ir.clock.hse_freq_hz
            clock.source_loc = ir.clock.source_loc
        if clock.hse_enabled is None and ir.clock.hse_enabled is not None:
            clock.hse_enabled = ir.clock.hse_enabled
        if features.wifi_enabled is None and ir.features.wifi_enabled is not None:
            features.wifi_enabled = ir.features.wifi_enabled
            features.source_loc = features.source_loc or ir.features.source_loc
        if features.bt_enabled is None and ir.features.bt_enabled is not None:
            features.bt_enabled = ir.features.bt_enabled
        if features.usb_enabled is None and ir.features.usb_enabled is not None:
            features.usb_enabled = ir.features.usb_enabled
        if ir.features.low_power_modes:
            features.low_power_modes = tuple(dict.fromkeys(
                list(features.low_power_modes) + list(ir.features.low_power_modes)
            ))
        notes.extend(ir.notes)

    return FirmwareIR(
        source_kind='+'.join(kinds) if kinds else 'unknown',
        source_files=tuple(dict.fromkeys(source_files)),
        mcu_target=mcu_target,
        pins=pins,
        buses=buses,
        clock=clock,
        features=features,
        notes=notes,
    )


def load_firmware(path: Any) -> FirmwareIR:
    '''Load a single firmware file or auto-detect all supported configs in a dir.'''
    p = Path(path)
    if not p.exists():
        raise InputError(f'{p}: firmware path not found')
    if p.is_file():
        suffix = p.suffix.lower()
        if suffix == '.ioc':
            return parse_ioc(p)
        if suffix in ('.dts', '.overlay', '.dtsi'):
            return parse_dts(p)
        if p.name.startswith('sdkconfig'):
            return parse_espidf(p)
        if suffix in ('.c', '.h', '.cpp', '.hpp', '.ino', '.rs'):
            irs_file: List[FirmwareIR] = []
            if suffix in ('.c', '.h', '.cpp', '.hpp') and _looks_like_espidf_sources([p]):
                irs_file.append(parse_espidf(p))
            ast_ir = parse_firmware_ast(p)
            if ast_ir is not None:
                irs_file.append(ast_ir)
            if irs_file:
                return _merge_firmware_irs(irs_file)
            raise InputError(f'{p}: no firmware configuration extracted')
        raise InputError(f'{p}: unsupported firmware file type')

    irs: List[FirmwareIR] = []
    skip_rel = {'.git', 'build', 'archiv', 'archive', 'archived'}
    iocs = sorted(
        f for f in p.rglob('*.ioc')
        if f.is_file() and not any(part.lower() in skip_rel for part in f.relative_to(p).parts)
    )
    dtss = sorted(
        f for f in (list(p.rglob('*.dts')) + list(p.rglob('*.overlay')))
        if f.is_file() and not any(part.lower() in skip_rel for part in f.relative_to(p).parts)
    )
    sdks = sorted(
        f for f in p.rglob('sdkconfig*')
        if f.is_file() and not any(part.lower() in skip_rel for part in f.relative_to(p).parts)
    )
    c_files = sorted(
        f for f in p.rglob('*')
        if f.is_file() and f.suffix.lower() in ('.c', '.h', '.cpp', '.hpp', '.ino', '.rs')
        and not any(part.lower() in skip_rel for part in f.relative_to(p).parts)
    )

    for ioc in iocs:
        irs.append(parse_ioc(ioc))
    for dts in dtss:
        irs.append(parse_dts(dts))
    if sdks or (not iocs and not dtss and _looks_like_espidf_sources(c_files)):
        irs.append(parse_espidf(p))
    if not iocs and not dtss and c_files:
        ast_ir = parse_firmware_ast(p)
        if ast_ir is not None:
            irs.append(ast_ir)

    if not irs:
        raise InputError(f'{p}: no supported firmware files (.ioc, .dts/.overlay, sdkconfig, C/H) found')
    return _merge_firmware_irs(irs)
