'''STM32CubeMX `.ioc` reader (pure stdlib).

A `.ioc` file is a flat ``Key=Value`` property list written by CubeMX.  This
parser reads the subset that states firmware *intent* for pins, buses and the
external clock.  Anything it cannot map literally is left ``UNKNOWN``.
'''
from __future__ import annotations

import re
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from ..ir.firmware_ir import BusConfig, ClockConfig, FirmwareIR, FirmwarePinIntent
from ..physics import InputError

_PIN_RE = re.compile(r'^(P[A-Z]\d+)(?:-[A-Za-z0-9_]+)?$')
_PERIPH_RE = re.compile(r'^(I2C\d+|SPI\d+|QUADSPI\d*|OCTOSPI\d*|SDMMC\d*)$')
_I2C_SPEED = {'I2C_Standard': 100000, 'I2C_Fast': 400000, 'I2C_FastPlus': 1000000}
_PULL_MAP = {'GPIO_PULLUP': 'UP', 'GPIO_PULLDOWN': 'DOWN', 'GPIO_NOPULL': 'NONE'}
_ANALOG_RE = re.compile(r'^(?:ADC\d*|ADCx|COMP\d*|OPAMP\d*|DAC\d*_OUT\d*)')
_GPIO_RE = re.compile(r'^GPIO_(Input|Output|Analog)$')

# CubeMX pin signal name -> (bus type, role)
_QSPI_ROLES = {
    'QUADSPI_CLK': 'clk', 'QUADSPI_BK1_IO0': 'io0', 'QUADSPI_BK1_IO1': 'io1',
    'QUADSPI_BK1_IO2': 'io2', 'QUADSPI_BK1_IO3': 'io3', 'QUADSPI_BK1_NCS': 'cs',
    'QUADSPI_BK2_IO0': 'io0', 'QUADSPI_BK2_IO1': 'io1', 'QUADSPI_BK2_IO2': 'io2',
    'QUADSPI_BK2_IO3': 'io3', 'QUADSPI_BK2_NCS': 'cs', 'OCTOSPI_CLK': 'clk',
    'OCTOSPI_BK1_IO0': 'io0', 'OCTOSPI_BK1_IO1': 'io1', 'OCTOSPI_BK1_IO2': 'io2',
    'OCTOSPI_BK1_IO3': 'io3', 'OCTOSPI_BK1_NCS': 'cs', 'OCTOSPI_BK2_NCS': 'cs',
}
_SPI_ROLES = ('SCK', 'MISO', 'MOSI', 'NSS')


def _read_settings(p: Path) -> Dict[str, Tuple[str, int]]:
    '''Return ``{key: (value, lineno)}``; the last occurrence wins.'''
    try:
        text = p.read_text(encoding='utf-8-sig')
    except FileNotFoundError as exc:
        raise InputError(f'{p}: file not found') from exc
    except IsADirectoryError as exc:
        raise InputError(f'{p}: is a directory') from exc
    except UnicodeDecodeError as exc:
        raise InputError(f'{p}: file is not valid UTF-8 ({exc.reason})') from exc
    except OSError as exc:
        raise InputError(f'{p}: cannot read file ({exc.strerror})') from exc
    settings: Dict[str, Tuple[str, int]] = {}
    for lineno, raw in enumerate(text.splitlines(), start=1):
        line = raw.strip()
        if not line or line.startswith('#') or '=' not in line:
            continue
        key, _, value = line.partition('=')
        key = key.strip()
        if key:
            settings[key] = (value.strip(), lineno)
    return settings


def _loc(name: str, lineno: int) -> str:
    return f'{name}:{lineno}'


def _pin_signal(settings: Dict[str, Tuple[str, int]], pin: str) -> Tuple[str, int]:
    entry = settings.get(f'{pin}.Signal')
    return (entry[0], entry[1]) if entry else ('', 0)


def _pin_intent(settings: Dict[str, Tuple[str, int]], raw_pin: str, name: str,
                canonical_pin: Optional[str] = None) -> Optional[FirmwarePinIntent]:
    pin = canonical_pin or raw_pin
    signal, signal_line = _pin_signal(settings, raw_pin)
    if not signal:
        return None
    loc = _loc(name, signal_line)
    pull_entry = settings.get(f'{raw_pin}.GPIO_PuPd')
    pull = _PULL_MAP.get(pull_entry[0], 'UNKNOWN') if pull_entry else 'UNKNOWN'
    mode_default = settings.get(f'{raw_pin}.GPIO_ModeDefaultOutputPP', ('', 0))[0]
    pin_mode = settings.get(f'{raw_pin}.Mode', ('', 0))[0]
    intent = FirmwarePinIntent(
        pin_name=pin,
        source_loc=loc,
        mode='UNKNOWN',
        pull=pull,
        af_peripheral=None,
    )
    gpio = _GPIO_RE.match(signal)
    if gpio:
        if gpio.group(1) == 'Input':
            intent.mode = 'INPUT'
        elif gpio.group(1) == 'Analog':
            intent.mode = 'ANALOG'
        else:
            intent.mode = 'OUTPUT_OD' if mode_default == 'GPIO_MODE_OUTPUT_OD' else 'OUTPUT_PP'
    elif _ANALOG_RE.match(signal):
        intent.mode = 'ANALOG'
        intent.af_peripheral = signal
    else:
        up = signal.upper()
        if up.startswith('GPXTI'):
            intent.mode = 'INPUT'
            return intent
        sai_slave_in = False
        if up.startswith('SAI') and 'SLAVE' in pin_mode.upper():
            if '_SCK_' in up or '_FS_' in up:
                sai_slave_in = True
            elif '_SD_' in up:
                # SAIx_SD_A -> block SAIx_A
                blk = f'{up.split("_", 1)[0]}_{up.rsplit("_", 1)[-1]}'
                sai_slave_in = any(
                    k.startswith(f'Dma.{blk}.') and k.endswith('.Direction')
                    and v[0] == 'DMA_PERIPH_TO_MEMORY'
                    for k, v in settings.items()
                )
        if re.match(r'^I2C\d+_(?:SCL|SDA|SMBA)$', up):
            intent.mode = 'AF_OD'
        elif up.startswith(('DEBUG_', 'SYS_JT', 'SYS_SW', 'TRACE')):
            intent.mode = 'UNKNOWN'
        elif sai_slave_in or re.search(r'(?:_RX|_MISO|_CTS|_SD_B|_DIN|_DATA_IN|_ULPI_CK|_IN\d*)$', up):
            intent.mode = 'INPUT'
        else:
            intent.mode = 'AF_PP'
        intent.af_peripheral = signal
    return intent


def _bus_of_signal(signal: str) -> Optional[Tuple[str, str, str]]:
    '''Return ``(instance, bus_type, role)`` for a peripheral signal name.'''
    match = re.match(r'^(I2C\d+)_(SCL|SDA|SMBA)$', signal)
    if match:
        return match.group(1), 'I2C', match.group(2).lower()
    match = re.match(r'^(SPI\d+)_(SCK|MISO|MOSI|NSS)$', signal)
    if match:
        role = 'cs' if match.group(2) == 'NSS' else match.group(2).lower()
        return match.group(1), 'SPI', role
    if signal in _QSPI_ROLES:
        match = re.match(r'^(QUADSPI\d*|OCTOSPI\d*)_', signal)
        instance = match.group(1) if match else signal.split('_')[0]
        return instance, 'QSPI', _QSPI_ROLES[signal]
    match = re.match(r'^(SDMMC\d*)_(CK|CMD|D0|D1|D2|D3|D4|D5|D6|D7)$', signal)
    if match:
        return match.group(1), 'SDIO', match.group(2).lower()
    return None


def _collect_bus(buses: Dict[str, BusConfig], settings: Dict[str, Tuple[str, int]],
                 name: str, instance: str, bus_type: str) -> None:
    bus = buses[instance]
    if bus_type == 'I2C':
        mode = settings.get(f'{instance}.I2C_Speed_Mode')
        if mode:
            bus.speed_hz = _I2C_SPEED.get(mode[0])
            bus.mode_flags = bus.mode_flags + (mode[0],)
        if bus.speed_hz is None:
            timing = settings.get(f'{instance}.Timing')
            if timing:
                # A raw TIMING register depends on the kernel clock, which the
                # .ioc does not pin down; the number is not converted.
                bus.mode_flags = bus.mode_flags + (f'Timing={timing[0]}',)
    if bus_type == 'SPI':
        for key in (f'{instance}.BaudRatePrescaler', f'{instance}.Mode', f'{instance}.Direction',
                    f'{instance}.DataSize', f'{instance}.CLKPolarity', f'{instance}.CLKPhase'):
            entry = settings.get(key)
            if entry:
                bus.mode_flags = bus.mode_flags + (f'{key.split(".", 1)[1]}={entry[0]}',)


def parse_ioc(path: Any) -> FirmwareIR:
    '''Parse an STM32CubeMX `.ioc` file into a :class:`FirmwareIR`.'''
    p = Path(path)
    if not p.exists():
        raise InputError(f'{p}: file not found')
    name = p.name
    settings = _read_settings(p)
    notes: List[str] = []

    mcu: Optional[str] = None
    for key in ('Mcu.UserName', 'Mcu.Name'):
        entry = settings.get(key)
        if entry:
            mcu = entry[0]
            break
    if mcu is None:
        notes.append('Mcu.UserName / Mcu.Name not found; mcu_target unknown')

    pins: Dict[str, FirmwarePinIntent] = {}
    buses: Dict[str, BusConfig] = {}
    for key, (value, lineno) in sorted(settings.items(), key=lambda kv: kv[1][1]):
        raw_pin = key.split('.', 1)[0]
        pin_match = _PIN_RE.match(raw_pin)
        if not pin_match:
            continue
        pin = pin_match.group(1)
        if key == f'{raw_pin}.Signal':
            intent = _pin_intent(settings, raw_pin, name, canonical_pin=pin)
            if intent is not None:
                pins[pin] = intent
            bus_info = _bus_of_signal(value)
            if bus_info is not None:
                instance, bus_type, role = bus_info
                bus = buses.setdefault(instance, BusConfig(
                    bus_type=bus_type, instance=instance, pins={},
                    source_loc=_loc(name, lineno)))
                bus.pins[role] = pin
                if intent is not None:
                    intent.bus_name = instance
    for instance in sorted(buses):
        _collect_bus(buses, settings, name, instance, buses[instance].bus_type)

    clock = ClockConfig()
    hse = settings.get('RCC.HSE_VALUE')
    if hse:
        try:
            clock.hse_freq_hz = float(int(hse[0], 0))
            clock.source_loc = _loc(name, hse[1])
        except ValueError:
            notes.append(f'RCC.HSE_VALUE={hse[0]!r} is not an integer; HSE frequency unknown')
    state = settings.get('RCC.HSEState')
    if state:
        clock.hse_enabled = state[0] not in ('RCC_HSE_OFF', '0', 'OFF')
        if not clock.source_loc:
            clock.source_loc = _loc(name, state[1])
    if clock.hse_enabled is None:
        hse_mode = next(
            ((k, ln) for k, (v, ln) in settings.items()
             if k.endswith('.Mode')
             and ('HSE-EXTERNAL-OSCILLATOR' in v.upper()
                  or 'HSE-EXTERNAL-CLOCK' in v.upper())),
            None,
        )
        pll_hse = next(
            ((k, settings[k][1]) for k in ('RCC.PLLSourceVirtual', 'RCC.SYSCLKSource')
             if k in settings and 'HSE' in settings[k][0].upper()),
            None,
        )
        hit = hse_mode or pll_hse
        if hit is not None:
            clock.hse_enabled = True
            if not clock.source_loc:
                clock.source_loc = _loc(name, hit[1])

    return FirmwareIR(
        source_kind='ioc',
        source_files=(name,),
        mcu_target=mcu,
        pins=pins,
        buses=[buses[k] for k in sorted(buses)],
        clock=clock,
        notes=notes,
    )
