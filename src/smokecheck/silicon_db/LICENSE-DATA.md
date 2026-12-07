# Silicon data pack licenses and provenance

The JSON files in `packs/` are **generated offline data**, not hand-written
SmokeCheck source. They are compiled by `tools/build_silicon_db.py` from the
pinned upstream checkouts listed below. No network access is performed at
build time or at runtime.

## Upstream sources

| Pack family | Source repository | Commit | License |
| --- | --- | --- | --- |
| STM32 | https://github.com/embassy-rs/stm32-data-generated | `221dba40f6d5509fa925d4cb63c1e4217d9c9e01` | Apache-2.0 |
| STM32 (generator/license reference) | https://github.com/embassy-rs/stm32-data | `04b67cd3cc78934b7bdf53f51db7400fe9655042` | Apache-2.0 / MIT (dual) |
| ESP32 | https://github.com/FelixKunzJr/ESPPinoutWebsite | `9c616c2afbeddfb6ad465b81458ae9578c4c3656` | MIT |

`stm32-data-generated` is the generated-output repository for `stm32-data`.
Its chip JSON files are produced from the STM32 device data maintained by the
Embassy project under Apache-2.0. The generated repository itself does not
carry a separate license file; the generator repository ships
`LICENSE-APACHE` and `LICENSE-MIT`.

`ESPPinoutWebsite/src/data/chips/espressifGpio.ts` is distributed under the
repository's MIT license. Its file header states that it is auto-generated
from Espressif's `esp-gpio-tool` dataset at commit
`a1bcdb2fe2edc50c9c88e5506dc2a841d9888dd4`
(https://github.com/espressif/esp-gpio-tool, Apache-2.0). The ESP32 GPIO
function/strapping facts therefore ultimately come from Espressif's public
dataset; the MIT-licensed repackaging in ESPPinoutWebsite is what this
project reads.

## What the compiler extracts

### STM32 (`stm32_<family>.json`)

* `name`, `family`, package names and package pin `position` -> `signals`
  mappings from each `data/chips/<CHIP>.json`.
* GPIO pin names from `cores[0].pins`.
* Peripheral/pin attachments from `cores[0].peripherals`:
  * non-ADC peripheral signals become `af_map["<PERIPHERAL>_<SIGNAL>"]`;
    the AF selector is stored when upstream provides one, otherwise the value
    is an empty string (STM32F1-style remap parts do not publish numbered AFs);
  * `ADC1`..`ADC5` attachments become `adc_channels` tokens such as
    `ADC1_IN0` or, on H7, `ADC1_INP16` / `ADC1_INN16`.
* `adc_unit` is derived as the **lowest** ADC unit number present on a pin
  (pins commonly reach several ADC units on STM32).
* A pin that is bonded out in several packages collects all package pin
  designators in `package_pins` (for example, `PA4` can be `"12"` in the
  LQFP48 package and `"E5"` in the WLCSP48 package of one chip).

No FT/TTa/TC IO-structure flags exist in `stm32-data-generated`. Therefore:

* `io_structure` is `null`;
* `five_v_tolerant` is `null` (unknown), **never** fabricated as `true`;
* `max_v` is `null` (unknown);
* `input_only` is `false` for all STM32 GPIO entries;
* `strapping`, `boot_constraint` and `flash_reserved` are null/false because
  this source does not encode STM32 boot-strapping metadata.

`vdd_nominal_v = 3.3` and `vdd_max_v = 3.6` are family-level I/O supply
figures used by the covered STM32 MCU families, not per-pin
characterization. They are metadata defaults, not a substitute for a
datasheet.

### ESP32 (`esp32_pack.json`)

Every key present in `espressifGpio.ts` is compiled (currently `esp32`,
`esp32c2`, `esp32c3`, `esp32c6`, `esp32h2`, `esp32p4`, `esp32s2`,
`esp32s3`).

* `fns` -> `af_map` (non-ADC functions, empty AF string) and
  `adc_channels` (`ADC1_CH*` / `ADC2_CH*`).
* `adc_unit` is parsed from the ADC channel token (1 or 2).
* `strap` -> `strapping`; `atReset` -> `boot_constraint`.
* `inputOnly` -> `input_only`.
* `flash_reserved` is set for the classic in-package SPI flash bus function
  names (`SPICLK`, `SPIQ`, `SPID`, `SPIHD`, `SPIWP`, `SPICS0`, `SPICS1`) and
  for pads that expose no functions while sitting on the `VDD_SPI` domain.
  Generic `FSPI*`/`SPI2*`/`*_DIFF` IO-mux functions are not treated as flash
  reservations.
* All ESP32-family pads are modeled as `vdd_nominal_v = 3.3`,
  `vdd_max_v = 3.6`, `max_v = 3.6`, `five_v_tolerant = false`.
* `io_structure` is `null` (the source does not characterize pad structure).

ESP32 module names (for example `ESP32-S3-WROOM-1-N16R8`) are resolved to the
underlying chip family by prefix; module-level package pinouts are not part of
the current packs, so ESP32 pins expose an empty `package_pins` tuple.

## Encoding and determinism

`tools/build_silicon_db.py`:

* reads all chip JSON files in sorted order;
* builds per-family vocabularies for pin names, signal names and ADC channel
  names, and deduplicates identical pin/AF tables and package layouts;
* writes compact JSON (`separators=(',', ':')`) with stable index IDs;
* embeds the exact upstream commit SHA in every pack and in `index.json`;
* enforces a 4 MiB hard budget for the whole `packs/` directory.

The packs currently total about 3 MiB for 1,778 STM32 chips and 8 ESP32
family datasets.

Regenerate with:

```text
python -X utf8 tools/build_silicon_db.py
```

The default input paths are the verified local checkouts under
`D:\tmp\smokecheck-v1\silicon-src\`; `--stm32-dir`, `--esp-gpio-file` and
`--out-dir` override them.

## Trademarks

STM32 and STM32 product names are trademarks or registered trademarks of
STMicroelectronics. ESP32, ESP32-S2, ESP32-S3, ESP32-C2, ESP32-C3, ESP32-C6,
ESP32-H2 and ESP32-P4 are trademarks of Espressif Systems. This project is not
affiliated with or endorsed by either company.
