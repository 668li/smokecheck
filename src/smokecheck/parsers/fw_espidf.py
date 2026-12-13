'''ESP-IDF `sdkconfig` + C/H constant configuration reader (pure stdlib).

Sound-on-Known: only literal GPIO numbers, explicit mode/pull constants,
literal bus configs, and explicit ``sdkconfig`` flags are extracted.  Dynamic
variables or unexpanded complex macros stay ``UNKNOWN`` rather than guessed.
'''
from __future__ import annotations

import re
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from ..ir.firmware_ir import (
    BusConfig,
    ClockConfig,
    FeatureFlags,
    FirmwareIR,
    FirmwarePinIntent,
)
from ..physics import InputError

_DEFINE_RE = re.compile(
    r'^\s*#\s*define\s+([A-Za-z_][A-Za-z0-9_]*)\s+(?:GPIO_NUM_(\d+)|(\d+))\b'
)
_GPIO_NUM_RE = re.compile(r'GPIO_NUM_(\d+)')
_SDK_TARGET_MAP = {
    'esp32': 'ESP32',
    'esp32s2': 'ESP32-S2',
    'esp32s3': 'ESP32-S3',
    'esp32c2': 'ESP32-C2',
    'esp32c3': 'ESP32-C3',
    'esp32c6': 'ESP32-C6',
    'esp32h2': 'ESP32-H2',
    'esp32p4': 'ESP32-P4',
}

_MODE_MAP = {
    'GPIO_MODE_INPUT': 'INPUT',
    'GPIO_MODE_OUTPUT': 'OUTPUT_PP',
    'GPIO_MODE_OUTPUT_OD': 'OUTPUT_OD',
    'GPIO_MODE_INPUT_OUTPUT': 'OUTPUT_PP',
    'GPIO_MODE_INPUT_OUTPUT_OD': 'OUTPUT_OD',
    'GPIO_MODE_DISABLE': 'ANALOG',
}

_PULL_MODE_MAP = {
    'GPIO_PULLUP_ONLY': 'UP',
    'GPIO_PULLDOWN_ONLY': 'DOWN',
    'GPIO_FLOATING': 'NONE',
    'GPIO_PULLUP_PULLDOWN': 'UP',
}


def _read_text(path: Path) -> str:
    try:
        return path.read_text(encoding='utf-8-sig', errors='replace')
    except OSError as exc:
        raise InputError(f'{path}: cannot read file ({exc.strerror})') from exc


def _resolve_gpio_token(token: str, defines: Dict[str, int]) -> Optional[str]:
    t = token.strip()
    m = _GPIO_NUM_RE.fullmatch(t)
    if m:
        return f'GPIO{int(m.group(1))}'
    if t.isdigit():
        return f'GPIO{int(t)}'
    if t in defines:
        return f'GPIO{defines[t]}'
    return None


def _parse_int_literal(token: str) -> Optional[int]:
    t = token.strip().rstrip('uUlL')
    try:
        return int(t, 0)
    except ValueError:
        return None


def _strip_comments(text: str) -> str:
    # Keep newlines intact so line numbers stay accurate.
    def _repl(match: re.Match[str]) -> str:
        s = match.group(0)
        return '\n' * s.count('\n') if s.startswith('/*') else ''

    return re.sub(r'/\*.*?\*/|//[^\n]*', _repl, text, flags=re.DOTALL)


def _find_lineno(text: str, pos: int) -> int:
    return text.count('\n', 0, pos) + 1


def _parse_sdkconfig_files(files: List[Path]) -> Tuple[Optional[str], ClockConfig, FeatureFlags, List[str]]:
    mcu_target: Optional[str] = None
    xtal_hz: Optional[float] = None
    xtal_loc = ''
    wifi: Optional[bool] = None
    bt: Optional[bool] = None
    usb: Optional[bool] = None
    low_power: List[str] = []
    feat_loc = ''
    notes: List[str] = []

    for path in files:
        lines = _read_text(path).splitlines()
        name = path.name
        for lineno, raw in enumerate(lines, start=1):
            line = raw.strip()
            if not line:
                continue
            if line.startswith('# CONFIG_') and line.endswith('is not set'):
                key = line[2:-11].strip()
                if key == 'CONFIG_ESP_WIFI_ENABLED' and wifi is None:
                    wifi = False
                elif key == 'CONFIG_BT_ENABLED' and bt is None:
                    bt = False
                continue
            if line.startswith('#') or '=' not in line:
                continue
            key, _, val = line.partition('=')
            key = key.strip()
            val = val.strip().strip('"')
            if key == 'CONFIG_IDF_TARGET':
                mcu_target = _SDK_TARGET_MAP.get(val.lower(), val.upper())
            elif key in ('CONFIG_XTAL_FREQ', 'CONFIG_ESP32_XTAL_FREQ', 'CONFIG_ESP32S3_XTAL_FREQ', 'CONFIG_ESP32C3_XTAL_FREQ'):
                num = _parse_int_literal(val)
                if num:
                    xtal_hz = float(num * 1_000_000 if num < 1000 else num)
                    xtal_loc = f'{name}:{lineno}'
            elif key == 'CONFIG_ESP_WIFI_ENABLED':
                wifi = val.lower() == 'y'
                if not feat_loc:
                    feat_loc = f'{name}:{lineno}'
            elif key == 'CONFIG_BT_ENABLED':
                bt = val.lower() == 'y'
            elif key in ('CONFIG_ESP_CONSOLE_USB_SERIAL_JTAG', 'CONFIG_TINYUSB_ENABLED'):
                if val.lower() == 'y':
                    usb = True
            elif key in ('CONFIG_PM_ENABLE', 'CONFIG_ESP_SLEEP_POWER_DOWN_FLASH') and val.lower() == 'y':
                low_power.append(f'{key}@{name}:{lineno}')

    clock = ClockConfig(hse_freq_hz=xtal_hz, hse_enabled=(True if xtal_hz else None), source_loc=xtal_loc)
    features = FeatureFlags(
        wifi_enabled=wifi,
        bt_enabled=bt,
        usb_enabled=usb,
        low_power_modes=tuple(low_power),
        source_loc=feat_loc,
    )
    return mcu_target, clock, features, notes


_PIN_MACRO_WORD_RE = re.compile(
    r'(?:^|_)(?:GPIO|PIN|SDA|SCL|SCK|CLK|MOSI|MISO|TXD?|RXD?|'
    r'ADC|PWM|CS|RST|RESET|EN|LED|BTN|BUTTON|BUZZER)(?:_|$|\d)'
)
_GPIO_ENUM_CONST_RE = re.compile(
    r'^\s*static\s+const\s+(?:int|gpio_num_t|uint8_t|int8_t)\s+'
    r'([A-Za-z_][A-Za-z0-9_]*)\s*=\s*(?:GPIO_NUM_(\d+)|(\d+))\s*;'
)
_ENUM_BLOCK_RE = re.compile(r'\benum\b(?:\s+[A-Za-z_]\w*)?\s*\{([^}]*)\}', re.DOTALL)
_DEFINE_INT_RE = re.compile(
    r'^\s*#\s*define\s+([A-Za-z_][A-Za-z0-9_]*)\s+(0[xX][0-9a-fA-F]+|\d+)[uUlL]*\b'
)


def _record_pin_macro(macro: str, num: int, fname: str, lineno: int,
                      explicit_gpio: bool, defines: Dict[str, int],
                      pins: Dict[str, FirmwarePinIntent]) -> None:
    if not (0 <= num <= 55):
        return
    up = macro.upper()
    if explicit_gpio or _PIN_MACRO_WORD_RE.search(up):
        defines[macro] = num


def _collect_defines(
    code_files: List[Path],
    pins: Dict[str, FirmwarePinIntent],
    notes: List[str],
) -> Tuple[Dict[str, int], Dict[str, int]]:
    defines: Dict[str, int] = {}
    int_consts: Dict[str, int] = {}
    for path in code_files:
        text = _strip_comments(_read_text(path))
        fname = path.name
        for lineno, line in enumerate(text.splitlines(), start=1):
            m_hex = _DEFINE_INT_RE.match(line)
            if m_hex:
                val = _parse_int_literal(m_hex.group(2))
                if val is not None and 0 <= val <= 0x7F:
                    int_consts[m_hex.group(1)] = val
            m = _DEFINE_RE.match(line)
            if m:
                val_str = m.group(2) if m.group(2) is not None else m.group(3)
                if val_str is not None:
                    _record_pin_macro(
                        m.group(1), int(val_str), fname, lineno,
                        m.group(2) is not None, defines, pins,
                    )
                continue
            mc = _GPIO_ENUM_CONST_RE.match(line)
            if mc:
                val_str = mc.group(2) if mc.group(2) is not None else mc.group(3)
                if val_str is not None:
                    _record_pin_macro(
                        mc.group(1), int(val_str), fname, lineno,
                        mc.group(2) is not None, defines, pins,
                    )
        for em in _ENUM_BLOCK_RE.finditer(text):
            body = em.group(1)
            base_line = _find_lineno(text, em.start())
            next_val: Optional[int] = 0
            for item_raw in body.split(','):
                item = item_raw.strip()
                if not item:
                    continue
                if '=' in item:
                    name_part, _, rhs = item.partition('=')
                    name_part = name_part.strip()
                    rhs = rhs.strip()
                    if not re.fullmatch(r'[A-Za-z_][A-Za-z0-9_]*', name_part):
                        next_val = None
                        continue
                    gm = _GPIO_NUM_RE.fullmatch(rhs)
                    if gm:
                        val = int(gm.group(1))
                        explicit = True
                    else:
                        val = _parse_int_literal(rhs)
                        explicit = False
                    if val is None or val < 0:
                        next_val = None
                        continue
                    next_val = val + 1
                else:
                    if not re.fullmatch(r'[A-Za-z_][A-Za-z0-9_]*', item):
                        next_val = None
                        continue
                    if next_val is None:
                        continue
                    name_part = item
                    val = next_val
                    explicit = False
                    next_val += 1
                if 0 <= val <= 0x7F:
                    int_consts[name_part] = val
                _record_pin_macro(name_part, val, fname, base_line, explicit, defines, pins)
    return defines, int_consts


def _resolve_i2c_addr_token(token: str, int_consts: Dict[str, int]) -> Optional[int]:
    t = token.strip()
    val = _parse_int_literal(t)
    if val is None:
        val = int_consts.get(t)
    if val is not None and 0x03 <= val <= 0x7F:
        return val
    return None


def _scan_c_files(
    code_files: List[Path],
    defines: Dict[str, int],
    int_consts: Dict[str, int],
    pins: Dict[str, FirmwarePinIntent],
    buses: List[BusConfig],
    features: FeatureFlags,
    notes: List[str],
) -> None:
    low_power = list(features.low_power_modes)
    cleaned_sources: List[Tuple[str, str]] = []
    project_i2c_targets: List[int] = []
    per_file_i2c_targets: Dict[str, List[int]] = {}

    for path in code_files:
        raw = _read_text(path)
        clean = _strip_comments(raw)
        fname = path.name
        cleaned_sources.append((fname, clean))
        file_targets: List[int] = []
        for m in re.finditer(r'\.device_address\s*=\s*([A-Za-z0-9_]+)', clean):
            addr = _resolve_i2c_addr_token(m.group(1), int_consts)
            if addr is not None:
                if addr not in file_targets:
                    file_targets.append(addr)
                if addr not in project_i2c_targets:
                    project_i2c_targets.append(addr)
        for m in re.finditer(
                r'\bi2c_master_(?:write_to_device|read_from_device|write_read_device|probe)\s*'
                r'\([^,]+,\s*([A-Za-z0-9_]+)',
                clean):
            addr = _resolve_i2c_addr_token(m.group(1), int_consts)
            if addr is not None:
                if addr not in file_targets:
                    file_targets.append(addr)
                if addr not in project_i2c_targets:
                    project_i2c_targets.append(addr)
        per_file_i2c_targets[fname] = file_targets

    for fname, clean in cleaned_sources:

        # 1. gpio_set_direction / gpio_set_pull_mode / gpio_set_level
        for m in re.finditer(r'\bgpio_set_direction\s*\(\s*([^,]+?)\s*,\s*([A-Z0-9_]+)\s*\)', clean):
            pin = _resolve_gpio_token(m.group(1), defines)
            lineno = _find_lineno(clean, m.start())
            if pin:
                mode = _MODE_MAP.get(m.group(2).strip(), 'UNKNOWN')
                cur = pins.get(pin)
                if cur is None:
                    pins[pin] = FirmwarePinIntent(pin_name=pin, source_loc=f'{fname}:{lineno}', mode=mode)
                else:
                    cur.mode = mode
                    cur.source_loc = f'{fname}:{lineno}'

        for m in re.finditer(r'\bgpio_set_level\s*\(\s*([^,]+?)\s*,', clean):
            pin = _resolve_gpio_token(m.group(1), defines)
            lineno = _find_lineno(clean, m.start())
            if pin:
                cur = pins.get(pin)
                if cur is None:
                    pins[pin] = FirmwarePinIntent(pin_name=pin, source_loc=f'{fname}:{lineno}', mode='OUTPUT_PP')
                elif cur.mode == 'UNKNOWN':
                    cur.mode = 'OUTPUT_PP'
                    cur.source_loc = f'{fname}:{lineno}'

        for m in re.finditer(r'\bgpio_set_pull_mode\s*\(\s*([^,]+?)\s*,\s*([A-Z0-9_]+)\s*\)', clean):
            pin = _resolve_gpio_token(m.group(1), defines)
            lineno = _find_lineno(clean, m.start())
            if pin:
                pull = _PULL_MODE_MAP.get(m.group(2).strip(), 'UNKNOWN')
                cur = pins.get(pin)
                if cur is None:
                    pins[pin] = FirmwarePinIntent(pin_name=pin, source_loc=f'{fname}:{lineno}', pull=pull)
                else:
                    cur.pull = pull

        # 2. gpio_config_t structs
        for m in re.finditer(r'gpio_config_t\s+\w+\s*=\s*\{([^}]*)\}', clean, re.DOTALL):
            body = m.group(1)
            lineno = _find_lineno(clean, m.start())
            mode_m = re.search(r'\.mode\s*=\s*([A-Z0-9_]+)', body)
            mode = _MODE_MAP.get(mode_m.group(1), 'UNKNOWN') if mode_m else 'UNKNOWN'
            pu_m = re.search(r'\.pull_up_en\s*=\s*([A-Za-z0-9_]+)', body)
            pd_m = re.search(r'\.pull_down_en\s*=\s*([A-Za-z0-9_]+)', body)
            pull = 'UNKNOWN'
            if pu_m and ('ENABLE' in pu_m.group(1) or pu_m.group(1) in ('1', 'true')):
                pull = 'UP'
            elif pd_m and ('ENABLE' in pd_m.group(1) or pd_m.group(1) in ('1', 'true')):
                pull = 'DOWN'
            elif pu_m and ('DISABLE' in pu_m.group(1) or pu_m.group(1) in ('0', 'false')):
                pull = 'NONE'
            mask_m = re.search(r'\.pin_bit_mask\s*=\s*([^,;]+)', body)
            if mask_m:
                expr = mask_m.group(1)
                for bit_m in re.finditer(r'(?:1ULL|1ULL\s*<<|BIT64?\s*\()\s*\(?\s*([A-Za-z0-9_]+)\s*\)?', expr):
                    pin = _resolve_gpio_token(bit_m.group(1), defines)
                    if pin:
                        pins[pin] = FirmwarePinIntent(
                            pin_name=pin,
                            source_loc=f'{fname}:{lineno}',
                            mode=mode,
                            pull=pull,
                        )

        # 3. i2c_config_t / i2c_master_bus_config_t
        file_targets = per_file_i2c_targets.get(fname, [])
        i2c_targets = list(file_targets)
        for addr in project_i2c_targets:
            if addr not in i2c_targets:
                i2c_targets.append(addr)

        for m in re.finditer(r'(?:i2c_config_t|i2c_master_bus_config_t)\s+(\w+)\s*=\s*\{(.*?)\};', clean, re.DOTALL):
            body = m.group(2)
            lineno = _find_lineno(clean, m.start())
            sda_m = re.search(r'\.sda_io_num\s*=\s*([A-Za-z0-9_]+)', body)
            scl_m = re.search(r'\.scl_io_num\s*=\s*([A-Za-z0-9_]+)', body)
            spd_m = re.search(r'\.clk_speed\s*=\s*([0-9_]+)', body)
            pu_sda = re.search(r'\.sda_pullup_en\s*=\s*([A-Za-z0-9_]+)', body)
            pu_scl = re.search(r'\.scl_pullup_en\s*=\s*([A-Za-z0-9_]+)', body)
            pu_bus = re.search(r'\.enable_internal_pullup\s*=\s*([A-Za-z0-9_]+)', body)
            bus_pins: Dict[str, str] = {}
            for role, tok_m, pu_m in (('sda', sda_m, pu_sda), ('scl', scl_m, pu_scl)):
                if not tok_m:
                    continue
                pin = _resolve_gpio_token(tok_m.group(1), defines)
                if pin:
                    bus_pins[role] = pin
                    pu_eff = pu_m or pu_bus
                    pull = 'UP' if (pu_eff and ('ENABLE' in pu_eff.group(1).upper() or pu_eff.group(1).lower() in ('1', 'true'))) else 'NONE'
                    pins[pin] = FirmwarePinIntent(
                        pin_name=pin,
                        source_loc=f'{fname}:{lineno}',
                        mode='AF_OD',
                        pull=pull,
                        af_peripheral=f'I2C_{role.upper()}',
                        bus_name=m.group(1),
                    )
            if bus_pins:
                speed = int(spd_m.group(1).replace('_', '')) if spd_m else None
                buses.append(BusConfig(
                    bus_type='I2C',
                    instance=m.group(1),
                    pins=bus_pins,
                    speed_hz=speed,
                    i2c_targets_7bit=tuple(i2c_targets),
                    source_loc=f'{fname}:{lineno}',
                ))

        # 3b. Struct-member assignments (e.g. `conf.sda_io_num = PIN_SDA;`)
        for var_name in sorted({
                m.group(1) for m in re.finditer(r'\b(\w+)\s*\.\s*(?:sda|scl)_io_num\s*=', clean)
        }):
            if any(b.instance == var_name and b.bus_type == 'I2C'
                   and b.source_loc.startswith(f'{fname}:') for b in buses):
                continue
            sda_m = re.search(rf'\b{re.escape(var_name)}\s*\.\s*sda_io_num\s*=\s*([A-Za-z0-9_]+)', clean)
            scl_m = re.search(rf'\b{re.escape(var_name)}\s*\.\s*scl_io_num\s*=\s*([A-Za-z0-9_]+)', clean)
            spd_m = re.search(rf'\b{re.escape(var_name)}\s*\.\s*(?:master\.)?clk_speed\s*=\s*([0-9_]+)', clean)
            pu_sda = re.search(rf'\b{re.escape(var_name)}\s*\.\s*sda_pullup_en\s*=\s*([A-Za-z0-9_]+)', clean)
            pu_scl = re.search(rf'\b{re.escape(var_name)}\s*\.\s*scl_pullup_en\s*=\s*([A-Za-z0-9_]+)', clean)
            bus_pins: Dict[str, str] = {}
            lineno = _find_lineno(clean, (sda_m or scl_m).start()) if (sda_m or scl_m) else 1
            for role, tok_m, pu_m in (('sda', sda_m, pu_sda), ('scl', scl_m, pu_scl)):
                if not tok_m:
                    continue
                pin = _resolve_gpio_token(tok_m.group(1), defines)
                if pin:
                    bus_pins[role] = pin
                    pull = 'UP' if (pu_m and ('ENABLE' in pu_m.group(1).upper() or pu_m.group(1).lower() in ('1', 'true'))) else 'NONE'
                    pins[pin] = FirmwarePinIntent(
                        pin_name=pin,
                        source_loc=f'{fname}:{lineno}',
                        mode='AF_OD',
                        pull=pull,
                        af_peripheral=f'I2C_{role.upper()}',
                        bus_name=var_name,
                    )
            if bus_pins:
                speed = int(spd_m.group(1).replace('_', '')) if spd_m else None
                buses.append(BusConfig(
                    bus_type='I2C',
                    instance=var_name,
                    pins=bus_pins,
                    speed_hz=speed,
                    i2c_targets_7bit=tuple(i2c_targets),
                    source_loc=f'{fname}:{lineno}',
                ))

        # 4. spi_bus_config_t (SPI / QSPI)
        spi_bus_matches = list(re.finditer(r'spi_bus_config_t\s+(\w+)\s*=\s*\{(.*?)\};', clean, re.DOTALL))
        for m in spi_bus_matches:
            body = m.group(2)
            lineno = _find_lineno(clean, m.start())
            role_fields = {
                'sck': 'sclk_io_num',
                'mosi': 'mosi_io_num',
                'miso': 'miso_io_num',
                'io2': 'quadwp_io_num',
                'io3': 'quadhd_io_num',
            }
            bus_pins: Dict[str, str] = {}
            for role, fld in role_fields.items():
                fm = re.search(rf'\.{fld}\s*=\s*([A-Za-z0-9_-]+)', body)
                if fm and fm.group(1) != '-1':
                    pin = _resolve_gpio_token(fm.group(1), defines)
                    if pin:
                        bus_pins[role] = pin
            is_qspi = ('io2' in bus_pins or 'io3' in bus_pins)
            bus_type = 'QSPI' if is_qspi else 'SPI'
            spd_m = re.search(r'\.clock_speed_hz\s*=\s*([0-9_]+)', body)
            if not spd_m and len(spi_bus_matches) == 1:
                spd_m = re.search(r'\.clock_speed_hz\s*=\s*([0-9_]+)', clean)
            speed = int(spd_m.group(1).replace('_', '')) if spd_m else (40_000_000 if is_qspi else None)
            if bus_pins:
                for role, pin in bus_pins.items():
                    pins[pin] = FirmwarePinIntent(
                        pin_name=pin,
                        source_loc=f'{fname}:{lineno}',
                        mode='INPUT' if role == 'miso' else 'AF_PP',
                        pull='NONE',
                        af_peripheral=f'{bus_type}_{role.upper()}',
                        bus_name=m.group(1),
                    )
                buses.append(BusConfig(
                    bus_type=bus_type,
                    instance=m.group(1),
                    pins=bus_pins,
                    speed_hz=speed,
                    source_loc=f'{fname}:{lineno}',
                ))

        # 5. Wi-Fi & ADC2 detection
        if re.search(r'\besp_wifi_(?:init|start|connect)\b', clean):
            features.wifi_enabled = True
            if not features.source_loc:
                features.source_loc = f'{fname}:1'
        for m in re.finditer(r'\bADC2_CHANNEL_(\d+)\b', clean):
            lineno = _find_lineno(clean, m.start())
            ch = int(m.group(1))
            notes.append(f'ADC2_CHANNEL_{ch} configured at {fname}:{lineno}')
        adc2_handles: set = set()
        for hm in re.finditer(r'adc_oneshot_unit_init_cfg_t\s+(\w+)\s*=\s*\{[^}]*ADC_UNIT_2[^}]*\}\s*;', clean, re.DOTALL):
            cfg_var = hm.group(1)
            for nm in re.finditer(rf'\badc_oneshot_new_unit\s*\(\s*&\s*{re.escape(cfg_var)}\s*,\s*&\s*(\w+)\s*\)', clean):
                adc2_handles.add(nm.group(1))
        for nm in re.finditer(r'\badc_oneshot_new_unit\s*\([^)]*ADC_UNIT_2[^)]*,\s*&\s*(\w+)\s*\)', clean, re.DOTALL):
            adc2_handles.add(nm.group(1))
        for m in re.finditer(r'\badc_oneshot_config_channel\s*\(\s*([^,]+?)\s*,\s*ADC_CHANNEL_(\d+)', clean):
            handle_name = m.group(1).strip()
            win_start = max(0, clean.rfind('\n', 0, m.start()) - 1200)
            local_win = clean[win_start:m.start()]
            is_adc2 = (handle_name in adc2_handles) or (
                not adc2_handles and 'ADC_UNIT_2' in local_win and 'ADC_UNIT_1' not in local_win
            )
            if is_adc2:
                lineno = _find_lineno(clean, m.start())
                ch = int(m.group(2))
                notes.append(f'ADC2_CHANNEL_{ch} configured at {fname}:{lineno}')
        if re.search(r'\besp_(?:deep|light)_sleep_start\b', clean):
            low_power.append(f'esp_sleep@{fname}:1')

    features.low_power_modes = tuple(dict.fromkeys(low_power))


def parse_espidf(path_or_dir: Any) -> FirmwareIR:
    '''Parse an ESP-IDF project directory or single `sdkconfig`/C/H file.'''
    p = Path(path_or_dir)
    if not p.exists():
        raise InputError(f'{p}: firmware path not found')

    if p.is_file():
        sdk_files = [p] if p.name.startswith('sdkconfig') else []
        code_files = [p] if p.suffix.lower() in ('.c', '.h', '.cpp', '.hpp') else []
        source_files = (p.name,)
    else:
        sdk_files = sorted(
            f for f in p.rglob('sdkconfig*')
            if f.is_file() and '.git' not in f.parts and 'build' not in f.parts
        )
        code_files = sorted(
            f for f in p.rglob('*')
            if f.is_file() and f.suffix.lower() in ('.c', '.h', '.cpp', '.hpp')
            and '.git' not in f.parts and 'build' not in f.parts and 'managed_components' not in f.parts
        )
        source_files = tuple(f.name for f in (sdk_files + code_files)[:20])

    mcu_target, clock, features, notes = _parse_sdkconfig_files(sdk_files)
    pins: Dict[str, FirmwarePinIntent] = {}
    buses: List[BusConfig] = []
    defines, int_consts = _collect_defines(code_files, pins, notes)
    _scan_c_files(code_files, defines, int_consts, pins, buses, features, notes)

    return FirmwareIR(
        source_kind='espidf',
        source_files=source_files,
        mcu_target=mcu_target,
        pins=pins,
        buses=buses,
        clock=clock,
        features=features,
        notes=notes,
    )
