"""Vendor-neutral silicon pin/chip intermediate representation.

This module is deliberately tiny and dependency-free (Python >= 3.10 standard
library only).  It is the runtime contract shared by the offline silicon packs
and the rest of SmokeCheck.

Semantics worth knowing:

* ``SiliconPinSpec.five_v_tolerant`` is a tri-state value.  ``True``/``False``
  are only set when the upstream source states the IO structure explicitly;
  ``None`` means "not known from the current source", never "not tolerant".
* ``SiliconPinSpec.af_map`` maps a canonical peripheral signal name (for STM32
  this is ``"<PERIPHERAL>_<SIGNAL>"`` such as ``"I2C1_SCL"``) to the alternate
  function number as a string.  An empty string means the pin/signal
  association is known but the source does not provide an AF number (for
  example STM32F1 remap-style parts).  ESP32 entries use function names such
  as ``"SPICLK"`` with an empty string because Espressif pads do not expose
  numbered AF selectors.
* ``SiliconPinSpec.adc_channels`` contains fully qualified channel tokens,
  e.g. ``"ADC1_IN0"`` for STM32 or ``"ADC1_CH6"`` for ESP32.  This keeps the
  unit visible even on pins that are routed to multiple ADC units.
* ``SiliconPinSpec.adc_unit`` is the lowest ADC unit number that can reach the
  pin, or ``None`` when the pin has no ADC capability.
* ``SiliconPinSpec.package_pins`` contains every package pin designator
  (``"58"``, ``"A1"``, ...) that bonds this signal out across the packages
  covered by the chip.  The same signal can legitimately appear on different
  designators in different packages.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Optional


def _normalize_name(value: str) -> str:
    """Upper-case and strip surrounding whitespace from a pin name."""
    return value.strip().upper()


def _normalize_package_pin(value: str) -> str:
    """Normalize a package pin designator without changing its meaning."""
    return value.strip().upper()


def _signal_key_candidates(value: str) -> tuple[str, ...]:
    """Return normalized spellings to try for a peripheral signal name.

    Signal names in the packs use underscores (``I2C1_SCL``) and may contain a
    trailing ``+``/``-`` (``USB_D+``), so hyphens are preserved.  Only
    separators that cannot appear in the canonical names are rewritten.
    """
    raw = value.strip().upper()
    if not raw:
        return ()
    candidates = [raw]
    rewritten = raw.replace(":", "_").replace(".", "_").replace(" ", "_")
    rewritten = "_".join(part for part in rewritten.split("_") if part)
    if rewritten and rewritten not in candidates:
        candidates.append(rewritten)
    return tuple(candidates)


def _adc_unit_from_channels(channels: tuple[str, ...]) -> Optional[int]:
    """Derive the lowest ADC unit number from ``ADC<n>_...`` channel tokens."""
    units: list[int] = []
    for channel in channels:
        token = channel.upper()
        if not token.startswith("ADC"):
            continue
        rest = token[3:]
        unit_text, sep, _ = rest.partition("_")
        if sep and unit_text.isdigit():
            units.append(int(unit_text))
    return min(units) if units else None


@dataclass(frozen=True)
class SiliconPinSpec:
    """One bondable/GPIO signal on a silicon die.

    All fields are plain data.  The ``af_map`` dictionary is intentionally
    exposed as a regular ``dict`` so callers can inspect it cheaply; the
    dataclass itself is frozen (attribute reassignment is rejected).
    """

    name: str
    package_pins: tuple[str, ...] = ()
    io_structure: Optional[str] = None
    five_v_tolerant: Optional[bool] = None
    input_only: bool = False
    adc_channels: tuple[str, ...] = ()
    adc_unit: Optional[int] = None
    af_map: dict[str, str] = field(default_factory=dict)
    strapping: Optional[str] = None
    boot_constraint: Optional[str] = None
    flash_reserved: bool = False
    max_v: Optional[float] = None

    def af_number(self, peripheral_signal: str) -> Optional[str]:
        """Return the AF number for ``peripheral_signal``, or ``None``.

        An empty string means the association is known but no AF number is
        published by the source.  ``None`` means the signal is not mapped on
        this pin at all.  ADC channel tokens are accepted as well.
        """
        for candidate in _signal_key_candidates(peripheral_signal):
            if candidate in self.af_map:
                return self.af_map[candidate]
        for candidate in _signal_key_candidates(peripheral_signal):
            for key, value in self.af_map.items():
                if key.upper() == candidate:
                    return value
        for candidate in _signal_key_candidates(peripheral_signal):
            for channel in self.adc_channels:
                if channel.upper() == candidate:
                    return ""
        return None


@dataclass(frozen=True)
class SiliconChipSpec:
    """A normalized chip/pin database entry."""

    part_number: str
    family: str
    vendor: str
    vdd_nominal_v: float
    vdd_max_v: float
    pins: dict[str, SiliconPinSpec]
    source_license: str
    source_commit: str

    # -- lookup helpers ---------------------------------------------------

    def _pin_by_name(self, needle: str) -> Optional[SiliconPinSpec]:
        if not needle:
            return None
        direct = self.pins.get(needle)
        if direct is not None:
            return direct
        upper = _normalize_name(needle)
        # Case-insensitive signal-name lookup (PA9, pa9, Gpio4, ...).
        for name in sorted(self.pins):
            if name.upper() == upper:
                return self.pins[name]
        # Allow the common "IO4" spelling to mean "GPIO4" (ESP32 family).
        if upper.startswith("IO") and upper[2:].isdigit():
            alias = "GPIO" + upper[2:]
            alias_spec = self.pins.get(alias)
            if alias_spec is not None:
                return alias_spec
        return None

    def _pin_by_package_pin(self, needle: str) -> Optional[SiliconPinSpec]:
        numeric = needle.isdigit()
        numeric_needle = int(needle) if numeric else None
        # Iterate sorted names for deterministic conflict resolution when a
        # designator is shared by multiple pins/packages (rare; mostly WLCSP
        # packages that bond several GPIO names to one ball).
        for name in sorted(self.pins):
            spec = self.pins[name]
            for position in spec.package_pins:
                if position == needle:
                    return spec
                if numeric and position.isdigit() and int(position) == numeric_needle:
                    return spec
        return None

    def get_pin(self, pin_name_or_num: str) -> Optional[SiliconPinSpec]:
        """Find a pin by signal name or by package pin designator.

        Accepted spellings include ``PA9``, ``PB6``, ``GPIO4``, ``IO4`` and
        package designators such as ``"58"`` or ``"A1"``.  Returns ``None``
        for unknown pins and for package pins that are not GPIO signals (for
        example ``VDD``), because no :class:`SiliconPinSpec` exists for them.
        """
        if not isinstance(pin_name_or_num, str):
            return None
        needle = pin_name_or_num.strip()
        if not needle:
            return None
        by_name = self._pin_by_name(needle)
        if by_name is not None:
            return by_name
        return self._pin_by_package_pin(_normalize_package_pin(needle))

    def supports_af(self, pin_name: str, peripheral_signal: str) -> Optional[bool]:
        """Whether ``pin_name`` exposes ``peripheral_signal``.

        Returns ``None`` when the pin itself is unknown.  ADC channel tokens
        (``"ADC1_IN0"`` / ``"ADC1_CH6"``) are considered supported when they
        are present in :attr:`SiliconPinSpec.adc_channels`.
        """
        pin = self.get_pin(pin_name)
        if pin is None:
            return None
        if not isinstance(peripheral_signal, str):
            return False
        if pin.af_number(peripheral_signal) is not None:
            return True
        return False

    def is_5v_tolerant(self, pin_name: str) -> Optional[bool]:
        """Return the tri-state 5 V tolerance flag for ``pin_name``.

        ``None`` means the upstream source does not document the IO
        structure, or the pin is unknown.
        """
        pin = self.get_pin(pin_name)
        if pin is None:
            return None
        return pin.five_v_tolerant


__all__ = [
    "SiliconChipSpec",
    "SiliconPinSpec",
    "_adc_unit_from_channels",
]
