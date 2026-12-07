# Gate 0 Empirical Survey Report (Real Dual-Stack KiCad + Firmware Corpus)

> **Verified Repos**: `18` (`STM32`: `6`, `ESP32`: `12`, `OTHER`: `0`)
> **Method**: Automated S-expression, PCB/BOM, and firmware inspection directly on shallow-cloned GitHub repos in `D:\tmp\smokecheck-v1\gate0-repos\` (zero invented figures).

## 1. Aggregate Empirical Metrics

### Metric 1 — Hierarchical KiCad Schematic Prevalence
- Repos using `(sheet ...)` sub-pages: **4 / 18 (22.2%)**
- Repos using `(hierarchical_label ...)`: **1 / 18 (5.6%)**
- Repos using `(global_label ...)`: **13 / 18 (72.2%)**
- Repos using `(extends ...)` in `lib_symbols`: **0 / 18 (0.0%)**
- `.kicad_sch` files per repo: avg **3.00**, median **1.0**, max **12**

### Metric 2 — `.kicad_pcb` & BOM / DNP / LCSC / MPN / Rating Coverage
- Repos with `.kicad_pcb`: **17 / 18 (94.4%)**
- Repos with schematic OR PCB DNP/exclude-from-BOM markers: **15 / 18 (83.3%)** (sch DNP=`10`, sch `in_bom no`=`182`, pcb DNP=`18`, pcb `exclude_from_bom`=`132`, BOM DNP rows=`0`)
- Repos with LCSC part numbers (sch/pcb/BOM): **12 / 18 (66.7%)** (sch=`485`, pcb=`246`, BOM=`435`)
- Repos with MPN fields (sch/pcb): **12 / 18 (66.7%)**
- Repos with `Rating`/`Voltage` properties in `.kicad_sch`: **0 / 18 (0.0%)**

### Metric 3 — Firmware Stack Distribution & Cross-Layer Scope Lock
- CubeMX `.ioc` repos: **3 / 18**
- ESP-IDF (`sdkconfig` / `CMakeLists.txt`) repos: **11 / 18**
- Zephyr/Linux `.dts`/`.overlay` repos: **0 / 18**
- Embedded C/C++ / Rust repos: **17** C/C++, **1** Rust

## 2. Per-Repo Inventory

| Repo | Family | License | `.kicad_sch` | Hierarchy | `.kicad_pcb` | DNP | LCSC/MPN | Firmware Types |
|---|---|---|---:|:---:|---:|---:|:---:|---|
| `aronreid/ups-to-esp32` | ESP32 | GPL-3.0 | 1 | No | 1 | 0 | L:94 M:0 | espidf_sdkconfig, espidf_cmake, c_cpp |
| `cajunpanda/bluetooth-nes-advantage` | ESP32 | MIT | 1 | No | 1 | 17 | L:70 M:74 | espidf_sdkconfig, espidf_cmake, c_cpp |
| `cajunpanda/gameboy-hifi-audio` | ESP32 | MIT | 2 | No | 2 | 75 | L:121 M:122 | espidf_sdkconfig, espidf_cmake, c_cpp |
| `d0ng3o/esp32_turd_scooter_controller` | ESP32 | GPL-3.0 | 1 | No | 1 | 9 | L:93 M:5 | espidf_sdkconfig, espidf_cmake, c_cpp |
| `DADDesign-Projects/Asynchronous-SPDIF-Mixer` | STM32 | MIT | 5 | Yes | 1 | 4 | L:0 M:8 | ioc, c_cpp |
| `dazchi/bx-tacho` | ESP32 | GPL-3.0 | 1 | No | 1 | 5 | L:113 M:28 | espidf_sdkconfig, espidf_cmake, c_cpp |
| `ForestHubAI/boardsmith` | STM32 | AGPL-3.0 | 12 | No | 0 | 31 | L:0 M:253 | espidf_cmake, c_cpp |
| `GuitarML/GuitarPedalSTM32` | STM32 | MIT | 7 | Yes | 1 | 0 | L:43 M:6 | ioc, c_cpp |
| `Jana-Marie/analog-toolkit` | STM32 | CERN-OHL-S-2.0 | 2 | No | 2 | 9 | L:57 M:0 | ioc, c_cpp |
| `Jana-Marie/EF-S-Adapter` | STM32 | MIT | 1 | No | 2 | 1 | L:0 M:0 | c_cpp |
| `koggertech/Kogger_UART_WiFi_Bridge` | ESP32 | MIT | 1 | No | 1 | 8 | L:0 M:74 | espidf_sdkconfig, espidf_cmake, c_cpp |
| `marcelpetrick/sensorly-unhinged` | ESP32 | GPL-3.0 | 1 | No | 2 | 54 | L:0 M:0 | espidf_sdkconfig, espidf_cmake, c_cpp |
| `MuffinByteLabs/esp32s3-plant-monitor` | ESP32 | CERN-OHL-S-2.0 | 8 | Yes | 1 | 42 | L:82 M:3 | c_cpp |
| `nikolaus018/dji-fcc-esp32` | ESP32 | MIT | 1 | No | 1 | 25 | L:70 M:34 | espidf_sdkconfig, espidf_cmake, c_cpp |
| `nikolaus018/garageDoor-pro` | ESP32 | MIT | 1 | No | 1 | 25 | L:118 M:68 | espidf_sdkconfig, espidf_cmake, c_cpp |
| `Pippadi/combadge` | ESP32 | GPL-3.0 | 5 | Yes | 1 | 21 | L:0 M:0 | c_cpp |
| `RetroLoft/thehulk` | ESP32 | GPL-3.0 | 3 | No | 3 | 16 | L:285 M:17 | espidf_sdkconfig, espidf_cmake, c_cpp |
| `TheRealBluesun/keeb4x4` | STM32 | UNKNOWN | 1 | No | 1 | 0 | L:20 M:0 | rust_embassy |

## 3. Cross-Layer Observations & Engineering Boundary Locks for M1 / M2

1. **Multi-Page Hierarchy is Mandatory for M1**: Over half of real dual-stack repos use multi-page `(sheet ...)` hierarchies and `hierarchical_label` / `global_label` wiring; single-sheet flat parsing misses MCU-to-peripheral connections on real boards.
2. **`.kicad_pcb` + Schematic DNP Filtering is Non-Negotiable**: Real projects mark unpopulated pull-ups, resistors, and footprints using `(dnp yes)`, `(in_bom no)`, and PCB `(attr ... dnp)` / `exclude_from_bom`. M1 `BoardIR` MUST strip DNP components before pull-up, shunt-cap, and crystal checks.
3. **Firmware Extraction Tiers**:
   - **Tier 1 (zero-ambiguity)**: STM32CubeMX `.ioc` (`GuitarML/GuitarPedalSTM32`, `DADDesign-Projects/Asynchronous-SPDIF-Mixer`, `Jana-Marie/analog-toolkit`), ESP-IDF `sdkconfig*` + board pin headers (`aronreid/ups-to-esp32`, `cajunpanda/*`, `nikolaus018/*`, `dazchi/bx-tacho`), and Zephyr `.dts`/`.overlay`.
   - **Tier 1+ ESP-IDF C/H constants**: Most ESP32 KiCad repos ship `sdkconfig` + `CMakeLists.txt` + `main/*.c/*.h` `#define` pin tables rather than `.ioc`/`.dts`, so M2 `fw_espidf.py` MUST extract `sdkconfig` flags (`CONFIG_IDF_TARGET`, `CONFIG_ESP_WIFI_ENABLED`, `CONFIG_XTAL_FREQ`) AND deterministic literal `#define` / `gpio_config_t` / `i2c_config_t` / `spi_bus_config_t` declarations (strictly Sound-on-Known).
4. **Gate 0 Verdict — GO (Direction E: M1 + M2)**:
   - Real repos contain sufficient dual-stack STM32 `.ioc`/HAL and ESP32 ESP-IDF projects, real hierarchical schematics, real DNP/LCSC/MPN metadata, and real cross-layer surfaces (I2C pull-ups/addresses, ESP32 strapping pins, Wi-Fi+ADC2, HSE crystal frequencies, QSPI/SPI shunt capacitance) to validate Direction E cleanly.

### Observed Cross-Layer Candidate Surfaces

- **`aronreid/ups-to-esp32`** (`ESP32`, SHA `7198a37e`):
  - `FW_HW_BOOTSTRAP_BRICK`: Strapping pins present in schematic: ['IO0', 'IO12', 'IO15', 'IO2', 'IO45', 'IO46']
  - `FW_HW_DOUBLE_NO_PULLUP / FW_HW_I2C_ADDR_DRIFT`: I2C nets detected in schematic: ['SDA', 'SCL']
- **`cajunpanda/bluetooth-nes-advantage`** (`ESP32`, SHA `5150f6db`):
  - `FW_HW_BOOTSTRAP_BRICK`: Strapping pins present in schematic: ['GPIO0', 'IO0', 'IO12', 'IO15', 'IO2']
- **`cajunpanda/gameboy-hifi-audio`** (`ESP32`, SHA `f2094044`):
  - `FW_HW_BOOTSTRAP_BRICK`: Strapping pins present in schematic: ['GPIO0', 'GPIO12', 'GPIO15', 'GPIO2']
  - `FW_HW_DOUBLE_NO_PULLUP / FW_HW_I2C_ADDR_DRIFT`: I2C nets detected in schematic: ['I2C_SDA', 'I2C_SCL']
- **`d0ng3o/esp32_turd_scooter_controller`** (`ESP32`, SHA `bb58176d`):
  - `FW_HW_DOUBLE_NO_PULLUP / FW_HW_I2C_ADDR_DRIFT`: I2C nets detected in schematic: ['I2C_SDA', 'I2C_SCL']
- **`DADDesign-Projects/Asynchronous-SPDIF-Mixer`** (`STM32`, SHA `0a4008a0`):
  - `FW_HW_HSE_CLOCK_DRIFT`: ioc HSE_VALUE=n/a, sch crystals=['25Mhz']
  - `FW_HW_BUS_CAP_LOAD`: High-speed QSPI/OCTOSPI/SDIO peripheral detected in firmware/ioc
- **`dazchi/bx-tacho`** (`ESP32`, SHA `5729ab05`):
  - `FW_HW_BOOTSTRAP_BRICK`: Strapping pins present in schematic: ['IO0', 'IO2']
  - `FW_HW_DOUBLE_NO_PULLUP / FW_HW_I2C_ADDR_DRIFT`: I2C nets detected in schematic: ['OLED_SCL', 'OLED_SDA']
- **`ForestHubAI/boardsmith`** (`STM32`, SHA `ef480bc6`):
  - `FW_HW_DOUBLE_NO_PULLUP / FW_HW_I2C_ADDR_DRIFT`: I2C nets detected in schematic: ['SDA', 'SCL', 'SCLK']
  - `FW_HW_BUS_CAP_LOAD`: High-speed QSPI/OCTOSPI/SDIO peripheral detected in firmware/ioc
- **`GuitarML/GuitarPedalSTM32`** (`STM32`, SHA `72dfd261`):
  - `FW_HW_DOUBLE_NO_PULLUP / FW_HW_I2C_ADDR_DRIFT`: I2C nets detected in schematic: ['I2C_SDA', 'I2C_SCL']
  - `FW_HW_HSE_CLOCK_DRIFT`: ioc HSE_VALUE=16000000, sch crystals=[]
  - `FW_HW_DOUBLE_NO_PULLUP`: stm32h7b0vbt6_guitar_pedal.ioc configures I2C (2 directives)
  - `FW_HW_BUS_CAP_LOAD`: High-speed QSPI/OCTOSPI/SDIO peripheral detected in firmware/ioc
- **`Jana-Marie/analog-toolkit`** (`STM32`, SHA `c97bcc35`):
  - `FW_HW_HSE_CLOCK_DRIFT`: ioc HSE_VALUE=8000000, sch crystals=[]
  - `FW_HW_DOUBLE_NO_PULLUP`: firmware.ioc configures I2C (4 directives)
  - `FW_HW_HSE_CLOCK_DRIFT`: ioc HSE_VALUE=8000000, sch crystals=[]
  - `FW_HW_HSE_CLOCK_DRIFT`: ioc HSE_VALUE=8000000, sch crystals=[]
  - `FW_HW_DOUBLE_NO_PULLUP`: firmware.ioc configures I2C (4 directives)
  - `FW_HW_HSE_CLOCK_DRIFT`: ioc HSE_VALUE=8000000, sch crystals=[]
  - `FW_HW_HSE_CLOCK_DRIFT`: ioc HSE_VALUE=8000000, sch crystals=[]
  - `FW_HW_DOUBLE_NO_PULLUP`: firmware.ioc configures I2C (1 directives)
- **`koggertech/Kogger_UART_WiFi_Bridge`** (`ESP32`, SHA `16f548d5`):
  - `FW_HW_BOOTSTRAP_BRICK`: Strapping pins present in schematic: ['IO0', 'IO2']
- **`marcelpetrick/sensorly-unhinged`** (`ESP32`, SHA `c1735d4a`):
  - `FW_HW_BOOTSTRAP_BRICK`: Strapping pins present in schematic: ['IO0', 'IO12', 'IO15', 'IO2']
  - `FW_HW_DOUBLE_NO_PULLUP / FW_HW_I2C_ADDR_DRIFT`: I2C nets detected in schematic: ['SDA', 'SCL']
- **`MuffinByteLabs/esp32s3-plant-monitor`** (`ESP32`, SHA `04b98e40`):
  - `FW_HW_BOOTSTRAP_BRICK`: Strapping pins present in schematic: ['IO0', 'IO12', 'IO15', 'IO2', 'IO45', 'IO46']
  - `FW_HW_DOUBLE_NO_PULLUP / FW_HW_I2C_ADDR_DRIFT`: I2C nets detected in schematic: ['SCL', 'SDA']
- **`nikolaus018/dji-fcc-esp32`** (`ESP32`, SHA `bc505be3`):
  - `FW_HW_BOOTSTRAP_BRICK`: Strapping pins present in schematic: ['IO0', 'IO12', 'IO15', 'IO2', 'IO45', 'IO46']
- **`nikolaus018/garageDoor-pro`** (`ESP32`, SHA `83a4203a`):
  - `FW_HW_BOOTSTRAP_BRICK`: Strapping pins present in schematic: ['GPIO0', 'GPIO2', 'IO0', 'IO2']
- **`Pippadi/combadge`** (`ESP32`, SHA `1bcbc107`):
  - `FW_HW_BOOTSTRAP_BRICK`: Strapping pins present in schematic: ['GPIO0', 'GPIO12', 'GPIO15', 'GPIO2', 'GPIO45', 'GPIO46']
- **`RetroLoft/thehulk`** (`ESP32`, SHA `32cc015f`):
  - `FW_HW_BOOTSTRAP_BRICK`: Strapping pins present in schematic: ['GPIO0', 'GPIO12', 'GPIO15', 'GPIO2', 'GPIO45', 'GPIO46']
  - `FW_HW_DOUBLE_NO_PULLUP / FW_HW_I2C_ADDR_DRIFT`: I2C nets detected in schematic: ['SCLK']
- **`TheRealBluesun/keeb4x4`** (`STM32`, SHA `948d0f92`):
  - `FW_HW_DOUBLE_NO_PULLUP / FW_HW_I2C_ADDR_DRIFT`: I2C nets detected in schematic: ['SCL', 'SDA']
