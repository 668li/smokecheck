"""Tests for optional Tree-sitter multi-language AST firmware extractor."""
from __future__ import annotations

import sys
import unittest
from pathlib import Path
from unittest import mock

from tests.support import SRC, TmpMixin

if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from smokecheck.parsers.fw_ast import has_tree_sitter, parse_firmware_ast  # noqa: E402
from smokecheck.parsers.fw_loader import load_firmware  # noqa: E402
from smokecheck.physics import InputError  # noqa: E402

HAVE_TREE_SITTER = has_tree_sitter()


class TreeSitterAstTests(TmpMixin, unittest.TestCase):
    def test_missing_tree_sitter_graceful_fallback(self) -> None:
        self.write('main.c', 'int main() { return 0; }\n')
        with mock.patch.dict(sys.modules, {'tree_sitter': None}):
            self.assertFalse(has_tree_sitter())
            self.assertIsNone(parse_firmware_ast(self.tmp))
            with self.assertRaises(InputError):
                parse_firmware_ast(self.tmp, require_tree_sitter=True)

    @unittest.skipUnless(HAVE_TREE_SITTER, 'tree-sitter not installed')
    def test_stm32_hal_c_extraction(self) -> None:
        (self.tmp / 'Src').mkdir()
        self.write(
            'Src/main.c',
            '#include "stm32f0xx_hal.h"\n'
            '#define IMU_ADDR 0x68\n'
            'void MX_GPIO_Init(void) {\n'
            '  GPIO_InitTypeDef GPIO_InitStruct = {0};\n'
            '  GPIO_InitStruct.Pin = GPIO_PIN_5 | GPIO_PIN_7;\n'
            '  GPIO_InitStruct.Mode = GPIO_MODE_OUTPUT_OD;\n'
            '  GPIO_InitStruct.Pull = GPIO_PULLUP;\n'
            '  HAL_GPIO_Init(GPIOA, &GPIO_InitStruct);\n'
            '  GPIO_InitStruct.Pin = GPIO_PIN_6;\n'
            '  GPIO_InitStruct.Mode = GPIO_MODE_AF_OD;\n'
            '  GPIO_InitStruct.Pull = GPIO_NOPULL;\n'
            '  GPIO_InitStruct.Alternate = GPIO_AF4_I2C1;\n'
            '  HAL_GPIO_Init(GPIOB, &GPIO_InitStruct);\n'
            '}\n'
            'void read_imu(I2C_HandleTypeDef *hi2c) {\n'
            '  uint8_t buf[2];\n'
            '  HAL_I2C_Master_Receive(hi2c, IMU_ADDR << 1, buf, 2, 100);\n'
            '  HAL_PWR_EnterSTOPMode(0, 0);\n'
            '}\n',
        )
        ir = load_firmware(self.tmp)
        self.assertEqual(ir.source_kind, 'stm32-hal-ast')
        self.assertEqual(ir.pins['PA5'].mode, 'OUTPUT_OD')
        self.assertEqual(ir.pins['PA5'].pull, 'UP')
        self.assertEqual(ir.pins['PA7'].mode, 'OUTPUT_OD')
        self.assertEqual(ir.pins['PB6'].mode, 'AF_OD')
        self.assertEqual(ir.pins['PB6'].af_peripheral, 'I2C1')
        self.assertTrue(ir.features.low_power_modes)

    @unittest.skipUnless(HAVE_TREE_SITTER, 'tree-sitter not installed')
    def test_espidf_cpp_casts_and_bitmask(self) -> None:
        (self.tmp / 'main').mkdir()
        self.write(
            'main/app_main.cpp',
            '#include "driver/gpio.h"\n'
            '#define LED_RED 19\n'
            '#define LED_GREEN 21\n'
            'enum { NOT_A_PIN = (1 << 3), AFTER_SHIFT };\n'
            'static inline void led_set(int pin, bool on) { gpio_set_level((gpio_num_t)pin, on ? 0 : 1); }\n'
            'extern "C" void app_main(void) {\n'
            '  gpio_config_t io = {};\n'
            '  io.mode = GPIO_MODE_OUTPUT;\n'
            '  io.pin_bit_mask = (1ULL << LED_RED) | (1ULL << LED_GREEN);\n'
            '  gpio_config(&io);\n'
            '  gpio_set_level((gpio_num_t)LED_RED, 1);\n'
            '}\n',
        )
        ir = load_firmware(self.tmp)
        self.assertEqual(ir.pins['GPIO19'].mode, 'OUTPUT_PP')
        self.assertEqual(ir.pins['GPIO21'].mode, 'OUTPUT_PP')
        self.assertNotIn('GPIO9', ir.pins)

    @unittest.skipUnless(HAVE_TREE_SITTER, 'tree-sitter not installed')
    def test_arduino_ino_and_helper_wrapper(self) -> None:
        self.write('config.h', '#define PIN_SDA 38\n#define PIN_SCL 39\n#define PIN_ADC_SOIL 1\n#define PIN_EN 21\n')
        self.write(
            'plant.ino',
            '#include "config.h"\n'
            'void adcConfigure(int pin) { analogRead(pin); }\n'
            'void setup() {\n'
            '  pinMode(PIN_EN, INPUT);\n'
            '  Wire.begin(PIN_SDA, PIN_SCL, 400000UL);\n'
            '  Wire.beginTransmission(0x76);\n'
            '  adcConfigure(PIN_ADC_SOIL);\n'
            '}\n',
        )
        ir = parse_firmware_ast(self.tmp)
        self.assertIsNotNone(ir)
        self.assertEqual(ir.source_kind, 'arduino-ast')
        self.assertEqual(ir.pins['GPIO21'].mode, 'INPUT')
        self.assertEqual(ir.pins['GPIO1'].mode, 'ANALOG')
        self.assertEqual(ir.pins['GPIO38'].mode, 'AF_OD')
        i2c = next(b for b in ir.buses if b.bus_type == 'I2C')
        self.assertEqual(i2c.speed_hz, 400000)
        self.assertEqual(i2c.i2c_targets_7bit, (0x76,))

    @unittest.skipUnless(HAVE_TREE_SITTER, 'tree-sitter not installed')
    def test_rust_embassy_extraction(self) -> None:
        (self.tmp / 'src').mkdir()
        self.write(
            'src/main.rs',
            'use embassy_stm32::gpio::{Input, Level, Output, Pull, Speed};\n'
            'fn main() {\n'
            '  let mut config = embassy_stm32::Config::default();\n'
            '  config.rcc.hse = Some(embassy_stm32::rcc::Hse { freq: mhz(8), mode: HseMode::Oscillator });\n'
            '  let cs = Output::new(p.PA10, Level::High, Speed::Low);\n'
            '  let btn = Input::new(p.PB12, Pull::Up);\n'
            '  let spi = Spi::new(p.SPI1, p.PA5, p.PB5, p.PB4, NoDma, NoDma, Config::default());\n'
            '}\n',
        )
        ir = load_firmware(self.tmp)
        self.assertEqual(ir.source_kind, 'rust-embassy-ast')
        self.assertEqual(ir.pins['PA10'].mode, 'OUTPUT_PP')
        self.assertEqual(ir.pins['PA10'].active_polarity, 'HIGH')
        self.assertEqual(ir.pins['PB12'].mode, 'INPUT')
        self.assertEqual(ir.pins['PB12'].pull, 'UP')
        self.assertEqual(ir.pins['PA5'].af_peripheral, 'SPI1_SCK')
        self.assertEqual(ir.pins['PB4'].mode, 'INPUT')
        self.assertTrue(ir.clock.hse_enabled)
        self.assertEqual(ir.clock.hse_freq_hz, 8_000_000.0)

    @unittest.skipUnless(HAVE_TREE_SITTER, 'tree-sitter not installed')
    def test_subproject_constant_isolation_and_archive_skip(self) -> None:
        for d in (
            'firmware/Main processor/include',
            'firmware/Main processor/src',
            'firmware/Heat controller/include',
            'firmware/Heat controller/src',
            'archiv/V0.1',
        ):
            (self.tmp / d).mkdir(parents=True, exist_ok=True)
        self.write('firmware/Main processor/platformio.ini', '[env:esp32]\n')
        self.write('firmware/Main processor/include/config.h', '#define PIN_HEAT_INT 35\n')
        self.write('firmware/Main processor/src/main.cpp', '#include "driver/gpio.h"\nvoid app_main() {}\n')
        self.write('firmware/Heat controller/platformio.ini', '[env:samd21]\n')
        self.write('firmware/Heat controller/include/config.h', '#define PIN_HEAT_INT (4u)\n')
        self.write(
            'firmware/Heat controller/src/WireMinion.cpp',
            '#include <Arduino.h>\nvoid init_w() { pinMode(PIN_HEAT_INT, OUTPUT); }\n',
        )
        self.write('archiv/V0.1/old.ino', 'void setup() { pinMode(21, OUTPUT); }\n')
        ir = parse_firmware_ast(self.tmp)
        self.assertIsNotNone(ir)
        self.assertIn('GPIO4', ir.pins)
        self.assertNotIn('GPIO35', ir.pins)
        self.assertNotIn('GPIO21', ir.pins)

    @unittest.skipUnless(HAVE_TREE_SITTER, 'tree-sitter not installed')
    def test_hal_struct_reuse_no_alternate_leak_and_rust_mut_prefix(self) -> None:
        (self.tmp / 'Src').mkdir()
        self.write(
            'Src/gpio.c',
            '#include "stm32f4xx_hal.h"\n'
            'void init(void) {\n'
            '  GPIO_InitTypeDef s = {0};\n'
            '  s.Pin = GPIO_PIN_6;\n'
            '  s.Mode = GPIO_MODE_AF_OD;\n'
            '  s.Alternate = GPIO_AF4_I2C1;\n'
            '  HAL_GPIO_Init(GPIOB, &s);\n'
            '  s.Pin = GPIO_PIN_5;\n'
            '  s.Mode = GPIO_MODE_OUTPUT_PP;\n'
            '  HAL_GPIO_Init(GPIOA, &s);\n'
            '}\n',
        )
        ir_c = parse_firmware_ast(self.tmp / 'Src')
        self.assertIsNotNone(ir_c)
        self.assertEqual(ir_c.pins['PB6'].af_peripheral, 'I2C1')
        self.assertIsNone(ir_c.pins['PA5'].af_peripheral)

        (self.tmp / 'rs').mkdir()
        self.write(
            'rs/main.rs',
            'fn main() {\n'
            '  let mut miso = p.PB4;\n'
            '  let tx = p.PA9;\n'
            '  let spi = Spi::new(p.SPI1, p.PA5, tx, miso, NoDma, NoDma, Config::default());\n'
            '}\n',
        )
        ir_rs = parse_firmware_ast(self.tmp / 'rs')
        self.assertIsNotNone(ir_rs)
        self.assertIn('PB4', ir_rs.pins)
        self.assertIn('PA9', ir_rs.pins)


if __name__ == '__main__':
    unittest.main()
