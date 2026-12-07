'''Vendor-neutral firmware "pin intent" intermediate representation (pure stdlib).

The IR describes what the firmware *intends* to do with MCU pins, buses and
clocks.  It is filled by the Tier-1 firmware parsers (``fw_ioc``, ``fw_dts``,
``fw_espidf``) and merged by ``fw_loader``.

Sound-on-Known: every optional field is ``None`` / ``'UNKNOWN'`` unless the
source states it literally.  A parser must never guess a value that the
firmware source does not carry.
'''
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Optional


PIN_MODES = ('INPUT', 'OUTPUT_PP', 'OUTPUT_OD', 'AF_PP', 'AF_OD', 'ANALOG', 'UNKNOWN')
PIN_PULLS = ('NONE', 'UP', 'DOWN', 'UNKNOWN')
ACTIVE_POLARITIES = ('HIGH', 'LOW', 'UNKNOWN')
BUS_TYPES = ('I2C', 'SPI', 'QSPI', 'SDIO', 'UART', 'CAN', 'USB')


@dataclass
class FirmwarePinIntent:
    '''What the firmware does with one MCU pin.

    ``pin_name`` is the MCU port pin in vendor-neutral upper-case form, such
    as ``PA11`` (STM32) or ``GPIO22`` (ESP32).
    ``mode`` is one of ``PIN_MODES``; ``pull`` is one of ``PIN_PULLS``.
    '''
    pin_name: str
    source_loc: str
    mode: str = 'UNKNOWN'
    pull: str = 'UNKNOWN'
    af_peripheral: Optional[str] = None
    active_polarity: str = 'UNKNOWN'
    power_ctrl_rail: Optional[str] = None
    sleep_mode: Optional[str] = None
    sleep_level: Optional[str] = None
    bus_name: Optional[str] = None


@dataclass
class BusConfig:
    '''One peripheral bus instance and the pins it claims.

    ``pins`` maps a role (``scl``, ``sda``, ``sck``, ``mosi``, ``miso``,
    ``cs``, ...) to a pin name.
    '''
    bus_type: str
    instance: str
    pins: dict[str, str]
    speed_hz: Optional[int] = None
    i2c_targets_7bit: tuple[int, ...] = ()
    source_loc: str = ''
    mode_flags: tuple[str, ...] = ()


@dataclass
class ClockConfig:
    hse_freq_hz: Optional[float] = None
    hse_enabled: Optional[bool] = None
    source_loc: str = ''


@dataclass
class FeatureFlags:
    wifi_enabled: Optional[bool] = None
    bt_enabled: Optional[bool] = None
    usb_enabled: Optional[bool] = None
    low_power_modes: tuple[str, ...] = ()
    source_loc: str = ''


@dataclass
class FirmwareIR:
    source_kind: str
    source_files: tuple[str, ...]
    mcu_target: Optional[str] = None
    pins: dict[str, FirmwarePinIntent] = field(default_factory=dict)
    buses: list[BusConfig] = field(default_factory=list)
    clock: ClockConfig = field(default_factory=ClockConfig)
    features: FeatureFlags = field(default_factory=FeatureFlags)
    notes: list[str] = field(default_factory=list)
