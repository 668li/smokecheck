#!/usr/bin/env python3
"""Compile offline silicon JSON packs for SmokeCheck.

Sources (already checked out locally; never fetched by this script):

* ``stm32-data-generated`` -- generated chip data for the whole STM32 range.
  https://github.com/embassy-rs/stm32-data-generated
* ``ESPPinoutWebsite`` -- Espressif GPIO function/strapping dataset.
  https://github.com/FelixKunzJr/ESPPinoutWebsite

The generated packs are stored in ``src/smokecheck/silicon_db/packs`` and are
loaded at runtime by ``smokecheck.silicon_db``.  Everything here is pure Python
standard library and deterministic: sorted inputs, stable vocabulary indices,
compact separators and no timestamps.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

STM32_DATA_GENERATED_COMMIT = "221dba40f6d5509fa925d4cb63c1e4217d9c9e01"
STM32_DATA_COMMIT = "04b67cd3cc78934b7bdf53f51db7400fe9655042"
ESP_PINOUT_COMMIT = "9c616c2afbeddfb6ad465b81458ae9578c4c3656"

STM32_DATA_GENERATED_URL = "https://github.com/embassy-rs/stm32-data-generated"
STM32_DATA_URL = "https://github.com/embassy-rs/stm32-data"
ESP_PINOUT_URL = "https://github.com/FelixKunzJr/ESPPinoutWebsite"

ESP_UPSTREAM_GPIO_DATA = (
    "https://github.com/espressif/esp-gpio-tool "
    "@ a1bcdb2fe2edc50c9c88e5506dc2a841d9888dd4"
)

DEFAULT_STM32_DIR = Path(
    r"D:\tmp\smokecheck-v1\silicon-src\stm32-data-generated\data\chips"
)
DEFAULT_ESP_GPIO_FILE = Path(
    r"D:\tmp\smokecheck-v1\silicon-src\ESPPinoutWebsite"
    r"\src\data\chips\espressifGpio.ts"
)
DEFAULT_OUT_DIR = (
    Path(__file__).resolve().parents[1] / "src" / "smokecheck" / "silicon_db" / "packs"
)

MAX_PACK_BYTES = 4 * 1024 * 1024  # hard budget for the whole packs directory

# The task-required minimum STM32 family coverage.  The build also emits every
# other family present upstream (F2, H5, L1, U0, ...); this is a superset.
REQUIRED_STM32_FAMILIES = {
    "STM32F0",
    "STM32F1",
    "STM32F3",
    "STM32F4",
    "STM32F7",
    "STM32G0",
    "STM32G4",
    "STM32H7",
    "STM32L0",
    "STM32L4",
    "STM32U5",
    "STM32WB",
    "STM32WL",
    "STM32C0",
}

# Classic SPI-flash bus pads.  These are the signal names Espressif documents
# for the in-package flash; `_DIFF`/`SPI2*`/`FSPI*` generic IO functions are
# deliberately not treated as flash-reserved.
ESP_FLASH_BUS_FNS = {
    "SPICLK",
    "SPIQ",
    "SPID",
    "SPIHD",
    "SPIWP",
    "SPICS0",
    "SPICS1",
}

ESP_CHIP_META = {
    "esp32": ("ESP32", "ESP32"),
    "esp32s2": ("ESP32-S2", "ESP32-S2"),
    "esp32s3": ("ESP32-S3", "ESP32-S3"),
    "esp32c2": ("ESP32-C2", "ESP32-C2"),
    "esp32c3": ("ESP32-C3", "ESP32-C3"),
    "esp32c6": ("ESP32-C6", "ESP32-C6"),
    "esp32h2": ("ESP32-H2", "ESP32-H2"),
    "esp32p4": ("ESP32-P4", "ESP32-P4"),
}

_NON_ALNUM = re.compile(r"[^A-Za-z0-9]+")
_ADC_PERIPHERAL = re.compile(r"^ADC(\d+)$")
_ESP_ADC_FN = re.compile(r"^ADC([12])_CH\d+$")


# ---------------------------------------------------------------------------
# STM32 extraction
# ---------------------------------------------------------------------------


def _stm32_extract_chip(doc: dict) -> dict:
    """Extract only pin/AF/ADC/package information from one chip JSON."""
    core = doc["cores"][0]
    table: dict[str, dict] = {
        pin["name"]: {"af": {}, "adc": set()} for pin in core.get("pins", [])
    }
    for peripheral in core.get("peripherals", []):
        peripheral_name = peripheral.get("name", "")
        adc_match = _ADC_PERIPHERAL.match(peripheral_name)
        adc_unit = int(adc_match.group(1)) if adc_match else None
        for attachment in peripheral.get("pins", []):
            pin_name = attachment.get("pin")
            if pin_name not in table:
                continue
            signal = attachment.get("signal", "")
            if adc_unit is not None:
                if signal:
                    table[pin_name]["adc"].add(f"ADC{adc_unit}_{signal}")
                continue
            token = f"{peripheral_name}_{signal}" if signal else peripheral_name
            af = attachment.get("af")
            table[pin_name]["af"][token] = -1 if af is None else int(af)

    for pin_name in table:
        table[pin_name]["adc"] = sorted(table[pin_name]["adc"])
        table[pin_name]["af"] = dict(sorted(table[pin_name]["af"].items()))
    return table


def _stm32_extract_packages(doc: dict, gpio_names: set[str]) -> list:
    """Return ``[(package_name, [(position, pin_name), ...]), ...]``.

    A package pin can carry several GPIO names in a handful of WLCSP/odd
    packages; every distinct (position, GPIO) pair is kept so package-pin
    lookup can find all of them.
    """
    packages = []
    for package in doc.get("packages", []):
        layout = []
        for pin in package.get("pins", []):
            position = str(pin.get("position", ""))
            seen = set()
            for signal in pin.get("signals", []):
                if signal in gpio_names and signal not in seen:
                    seen.add(signal)
                    layout.append((position, signal))
        packages.append((package.get("name", ""), layout))
    return packages


def _family_slug(family: str) -> str:
    slug = family.lower().replace("+", "plus")
    if slug.startswith("stm32"):
        slug = slug[len("stm32") :]
    slug = _NON_ALNUM.sub("_", slug).strip("_")
    return slug


def _build_stm32_family_pack(family: str, chips: list[dict]) -> dict:
    extracted = []
    all_pins: set[str] = set()
    all_signals: set[str] = set()
    all_channels: set[str] = set()
    for doc in chips:
        table = _stm32_extract_chip(doc)
        packages = _stm32_extract_packages(doc, set(table))
        extracted.append((doc, table, packages))
        all_pins.update(table)
        for pin in table.values():
            all_signals.update(pin["af"])
            all_channels.update(pin["adc"])

    pins_vocab = sorted(all_pins)
    signals_vocab = sorted(all_signals)
    channels_vocab = sorted(all_channels)
    pin_index = {name: i for i, name in enumerate(pins_vocab)}
    signal_index = {name: i for i, name in enumerate(signals_vocab)}
    channel_index = {name: i for i, name in enumerate(channels_vocab)}

    tables: dict[str, list] = {}
    table_ids: dict[str, str] = {}
    layouts: dict[str, list] = {}
    layout_ids: dict[str, str] = {}
    chips_out: dict[str, list] = {}

    for doc, table, packages in extracted:
        pin_names = sorted(table)
        pin_list = [pin_index[name] for name in pin_names]
        data_list = []
        for name in pin_names:
            pin = table[name]
            if not pin["af"] and not pin["adc"]:
                continue
            af_flat: list[int] = []
            for signal in sorted(pin["af"]):
                af_flat.append(signal_index[signal])
                af_flat.append(pin["af"][signal])
            data_list.append(
                [pin_index[name], af_flat, [channel_index[c] for c in pin["adc"]]]
            )
        table_blob = json.dumps([pin_list, data_list], separators=(",", ":"))
        table_id = table_ids.get(table_blob)
        if table_id is None:
            table_id = f"t{len(table_ids)}"
            table_ids[table_blob] = table_id
            tables[table_id] = [pin_list, data_list]

        package_entries = []
        for package_name, layout in packages:
            encoded_layout = [
                [position, pin_index[signal]] for position, signal in layout
            ]
            layout_blob = json.dumps(encoded_layout, separators=(",", ":"))
            layout_id = layout_ids.get(layout_blob)
            if layout_id is None:
                layout_id = f"l{len(layout_ids)}"
                layout_ids[layout_blob] = layout_id
                layouts[layout_id] = encoded_layout
            package_entries.append([package_name, layout_id])

        chips_out[doc["name"]] = [table_id, package_entries]

    return {
        "schema": "smokecheck-silicon-pack/1",
        "kind": "stm32",
        "vendor": "STMicroelectronics",
        "family": family,
        "vdd_nominal_v": 3.3,
        "vdd_max_v": 3.6,
        "source_repo": STM32_DATA_GENERATED_URL,
        "source_license": "Apache-2.0",
        "source_commit": STM32_DATA_GENERATED_COMMIT,
        "defaults": {
            "io_structure": None,
            "five_v_tolerant": None,
            "input_only": False,
            "strapping": None,
            "boot_constraint": None,
            "flash_reserved": False,
            "max_v": None,
        },
        "signals": signals_vocab,
        "channels": channels_vocab,
        "pins": pins_vocab,
        "tables": tables,
        "layouts": layouts,
        "chips": chips_out,
    }


# ---------------------------------------------------------------------------
# Minimal JS object reader (for espressifGpio.ts)
# ---------------------------------------------------------------------------


def _strip_js_comments(text: str) -> str:
    """Remove // and /* */ comments while preserving string contents."""
    out = []
    i = 0
    length = len(text)
    in_string = False
    quote = ""
    while i < length:
        char = text[i]
        if in_string:
            out.append(char)
            if char == "\\" and i + 1 < length:
                out.append(text[i + 1])
                i += 2
                continue
            if char == quote:
                in_string = False
            i += 1
            continue
        if char in ('"', "'", "`"):
            in_string = True
            quote = char
            out.append(char)
            i += 1
            continue
        if char == "/" and i + 1 < length and text[i + 1] == "/":
            while i < length and text[i] not in "\r\n":
                i += 1
            continue
        if char == "/" and i + 1 < length and text[i + 1] == "*":
            end = text.find("*/", i + 2)
            i = length if end < 0 else end + 2
            continue
        out.append(char)
        i += 1
    return "".join(out)


def _matching(text: str, start: int, open_char: str, close_char: str) -> int:
    depth = 0
    i = start
    in_string = False
    quote = ""
    while i < len(text):
        char = text[i]
        if in_string:
            if char == "\\":
                i += 2
                continue
            if char == quote:
                in_string = False
            i += 1
            continue
        if char in ('"', "'", "`"):
            in_string = True
            quote = char
        elif char == open_char:
            depth += 1
        elif char == close_char:
            depth -= 1
            if depth == 0:
                return i
        i += 1
    raise ValueError(f"unbalanced {open_char}{close_char} at {start}")


class _JsReader:
    """Tiny reader for the JSON-like object literal in espressifGpio.ts."""

    def __init__(self, text: str):
        self.text = text

    def skip_ws(self, index: int) -> int:
        while index < len(self.text) and self.text[index].isspace():
            index += 1
        return index

    def value(self, index: int):
        index = self.skip_ws(index)
        if index >= len(self.text):
            raise ValueError("unexpected end of JS input")
        char = self.text[index]
        if char == "{":
            end = _matching(self.text, index, "{", "}")
            return self.object(index, end), end + 1
        if char == "[":
            end = _matching(self.text, index, "[", "]")
            return json.loads(self.text[index : end + 1]), end + 1
        if char in ('"', "'", "`"):
            end = self._string_end(index)
            raw = self.text[index : end + 1]
            if char == '"':
                return json.loads(raw), end + 1
            return raw[1:-1], end + 1
        start = index
        while index < len(self.text) and self.text[index] not in ",}] \t\r\n":
            index += 1
        token = self.text[start:index]
        if token == "true":
            return True, index
        if token == "false":
            return False, index
        if token == "null":
            return None, index
        return json.loads(token), index

    def _string_end(self, start: int) -> int:
        quote = self.text[start]
        i = start + 1
        while i < len(self.text):
            if self.text[i] == "\\":
                i += 2
                continue
            if self.text[i] == quote:
                return i
            i += 1
        raise ValueError("unterminated JS string")

    def object(self, start: int, end: int) -> dict:
        result = {}
        i = start + 1
        while True:
            i = self.skip_ws(i)
            if i >= end:
                break
            if self.text[i] == ",":
                i += 1
                continue
            if self.text[i] in ('"', "'", "`"):
                key_end = self._string_end(i)
                key = self.text[i + 1 : key_end]
                if self.text[i] == '"':
                    key = json.loads(self.text[i : key_end + 1])
                i = key_end + 1
            else:
                key_start = i
                while i < end and self.text[i] != ":":
                    i += 1
                key = self.text[key_start:i].strip()
            i = self.skip_ws(i)
            if i >= end or self.text[i] != ":":
                raise ValueError(f"expected ':' after JS object key {key!r}")
            i += 1
            value, i = self.value(i)
            result[key] = value
        return result


def _read_espressif_gpio(path: Path) -> dict:
    text = _strip_js_comments(path.read_text(encoding="utf-8"))
    marker = "ESPRESSIF_GPIO"
    marker_index = text.find(marker)
    if marker_index < 0:
        raise ValueError(f"{path}: ESPRESSIF_GPIO export not found")
    brace = text.find("{", marker_index)
    if brace < 0:
        raise ValueError(f"{path}: ESPRESSIF_GPIO object not found")
    end = _matching(text, brace, "{", "}")
    reader = _JsReader(text)
    data = reader.object(brace, end)
    if not isinstance(data, dict) or not data:
        raise ValueError(f"{path}: ESPRESSIF_GPIO parsed to an empty object")
    return data


def _esp_pin_entry(number: str, raw: dict) -> dict:
    fns = [str(fn) for fn in raw.get("fns", [])]
    adc_channels = [fn for fn in fns if _ESP_ADC_FN.match(fn)]
    adc_units = [int(_ESP_ADC_FN.match(fn).group(1)) for fn in adc_channels]
    af_map = {
        fn: "" for fn in fns if not _ESP_ADC_FN.match(fn)
    }
    entry: dict = {"name": f"GPIO{number}"}
    if adc_channels:
        entry["adc_channels"] = adc_channels
        entry["adc_unit"] = min(adc_units)
    if af_map:
        entry["af_map"] = dict(sorted(af_map.items()))
    strapping = raw.get("strap")
    if strapping:
        entry["strapping"] = str(strapping)
    boot_constraint = raw.get("atReset")
    if boot_constraint:
        entry["boot_constraint"] = str(boot_constraint)
    if raw.get("inputOnly"):
        entry["input_only"] = True
    domain = str(raw.get("domain", ""))
    if any(fn in ESP_FLASH_BUS_FNS for fn in fns) or (
        not fns and domain == "VDD_SPI"
    ):
        # The second clause catches pads such as ESP32-C6 GPIO27, which sit
        # on the SPI-flash power domain and expose no alternate function.
        entry["flash_reserved"] = True
    return entry


def _build_esp32_pack(gpio_path: Path) -> dict:
    data = _read_espressif_gpio(gpio_path)
    chips = {}
    for key in sorted(data):
        if key not in ESP_CHIP_META:
            # Future-proofing: compile every key that is present and known.
            part_number = key.upper().replace("ESP32", "ESP32-", 1)
            family = part_number
        else:
            part_number, family = ESP_CHIP_META[key]
        raw_pins = data[key]
        pins = [
            _esp_pin_entry(str(number), raw_pins[number])
            for number in sorted(raw_pins, key=lambda value: int(value))
        ]
        chips[key] = {
            "part_number": part_number,
            "family": family,
            "pins": pins,
        }
    return {
        "schema": "smokecheck-silicon-pack/1",
        "kind": "esp32",
        "vendor": "Espressif Systems",
        "family": "ESP32",
        "vdd_nominal_v": 3.3,
        "vdd_max_v": 3.6,
        "source_repo": ESP_PINOUT_URL,
        "source_license": "MIT",
        "source_commit": ESP_PINOUT_COMMIT,
        "source_upstream_data": ESP_UPSTREAM_GPIO_DATA,
        "defaults": {
            "io_structure": None,
            "five_v_tolerant": False,
            "input_only": False,
            "strapping": None,
            "boot_constraint": None,
            "flash_reserved": False,
            "max_v": 3.6,
        },
        "chips": chips,
    }


# ---------------------------------------------------------------------------
# Index / driver
# ---------------------------------------------------------------------------


def _normalize_mpn(value: str) -> str:
    return _NON_ALNUM.sub("", value.upper())


def _dump(obj: dict) -> str:
    return json.dumps(obj, separators=(",", ":"), ensure_ascii=True)


def build(
    stm32_dir: Path = DEFAULT_STM32_DIR,
    esp_gpio_file: Path = DEFAULT_ESP_GPIO_FILE,
    out_dir: Path = DEFAULT_OUT_DIR,
) -> dict:
    stm32_dir = Path(stm32_dir)
    esp_gpio_file = Path(esp_gpio_file)
    out_dir = Path(out_dir)

    chip_files = sorted(stm32_dir.glob("*.json"))
    if not chip_files:
        raise SystemExit(f"no STM32 chip JSON files found in {stm32_dir}")

    by_family: dict[str, list[dict]] = {}
    for chip_file in chip_files:
        with chip_file.open("r", encoding="utf-8") as handle:
            doc = json.load(handle)
        by_family.setdefault(doc["family"], []).append(doc)

    missing = REQUIRED_STM32_FAMILIES - set(by_family)
    if missing:
        raise SystemExit(
            "required STM32 families missing from source: "
            + ", ".join(sorted(missing))
        )

    files: dict[str, str] = {}
    pack_meta: dict[str, dict] = {}
    parts: dict[str, list[str]] = {}

    for family in sorted(by_family):
        docs = sorted(by_family[family], key=lambda doc: doc["name"])
        pack = _build_stm32_family_pack(family, docs)
        filename = f"stm32_{_family_slug(family)}.json"
        files[filename] = _dump(pack)
        pack_meta[filename] = {
            "vendor": pack["vendor"],
            "family": family,
            "kind": "stm32",
            "source_commit": pack["source_commit"],
            "source_license": pack["source_license"],
        }
        for doc in docs:
            parts[_normalize_mpn(doc["name"])] = [filename, doc["name"]]

    esp_pack = _build_esp32_pack(esp_gpio_file)
    esp_filename = "esp32_pack.json"
    files[esp_filename] = _dump(esp_pack)
    pack_meta[esp_filename] = {
        "vendor": esp_pack["vendor"],
        "family": esp_pack["family"],
        "kind": "esp32",
        "source_commit": esp_pack["source_commit"],
        "source_license": esp_pack["source_license"],
    }
    for key, chip in esp_pack["chips"].items():
        parts[_normalize_mpn(chip["part_number"])] = [esp_filename, key]

    index = {
        "schema": "smokecheck-silicon-index/1",
        "sources": {
            "stm32-data-generated": {
                "url": STM32_DATA_GENERATED_URL,
                "commit": STM32_DATA_GENERATED_COMMIT,
                "derived_from": STM32_DATA_URL,
                "derived_from_commit": STM32_DATA_COMMIT,
                "license": "Apache-2.0",
            },
            "ESPPinoutWebsite": {
                "url": ESP_PINOUT_URL,
                "commit": ESP_PINOUT_COMMIT,
                "license": "MIT",
                "upstream_gpio_dataset": ESP_UPSTREAM_GPIO_DATA,
            },
        },
        "packs": dict(sorted(pack_meta.items())),
        "parts": {key: parts[key] for key in sorted(parts)},
    }
    files["index.json"] = _dump(index)

    total_bytes = sum(len(blob.encode("utf-8")) for blob in files.values())
    if total_bytes > MAX_PACK_BYTES:
        raise SystemExit(
            f"silicon packs are {total_bytes} bytes, above the "
            f"{MAX_PACK_BYTES} byte budget"
        )

    out_dir.mkdir(parents=True, exist_ok=True)
    for filename, blob in files.items():
        (out_dir / filename).write_text(blob, encoding="utf-8", newline="")
    # Remove stale JSON packs from previous builds so the directory reflects
    # exactly what this source tree produced.
    for stale in sorted(out_dir.glob("*.json")):
        if stale.name not in files:
            stale.unlink()

    return {
        "files": len(files),
        "chips": len(parts),
        "bytes": total_bytes,
        "out_dir": str(out_dir),
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--stm32-dir", type=Path, default=DEFAULT_STM32_DIR)
    parser.add_argument("--esp-gpio-file", type=Path, default=DEFAULT_ESP_GPIO_FILE)
    parser.add_argument("--out-dir", type=Path, default=DEFAULT_OUT_DIR)
    args = parser.parse_args(argv)

    summary = build(args.stm32_dir, args.esp_gpio_file, args.out_dir)
    print(
        "wrote {files} JSON files / {chips} chips to {out_dir} ({mib:.2f} MiB)".format(
            files=summary["files"],
            chips=summary["chips"],
            out_dir=summary["out_dir"],
            mib=summary["bytes"] / (1024 * 1024),
        )
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
