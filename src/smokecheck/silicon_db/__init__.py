"""Offline silicon database: STM32 and ESP32 pin/AF/ADC packs.

Usage::

    from smokecheck.silicon_db import lookup_chip
    chip = lookup_chip("STM32F405RGT6")
    chip.get_pin("PB6")             # -> SiliconPinSpec
    chip.supports_af("PB6", "I2C1_SCL")
"""

from ..ir.silicon_ir import SiliconChipSpec, SiliconPinSpec
from .loader import (
    ESP32_PACK_FILE,
    PACK_DIR,
    SiliconDB,
    get_silicon_db,
    lookup_chip,
    normalize_mpn,
)

__all__ = [
    "ESP32_PACK_FILE",
    "PACK_DIR",
    "SiliconChipSpec",
    "SiliconDB",
    "SiliconPinSpec",
    "get_silicon_db",
    "lookup_chip",
    "normalize_mpn",
]
