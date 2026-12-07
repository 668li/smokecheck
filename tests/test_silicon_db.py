"""Tests for the offline Silicon DB (STM32 + ESP32) and SiliconIR."""

from __future__ import annotations

import ast
import sys
import unittest
from pathlib import Path

from tests.support import SRC

if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from smokecheck.silicon_db import PACK_DIR, SiliconDB, get_silicon_db, lookup_chip


class SiliconDBTests(unittest.TestCase):
    def test_packs_compact_and_present(self) -> None:
        json_files = list(PACK_DIR.glob('*.json'))
        self.assertGreaterEqual(len(json_files), 15)
        total_bytes = sum(p.stat().st_size for p in json_files)
        self.assertLessEqual(total_bytes, 4 * 1024 * 1024)
        self.assertTrue((PACK_DIR / 'index.json').is_file())
        self.assertTrue((PACK_DIR / 'esp32_pack.json').is_file())

    def test_stm32_fuzzy_lookup_and_af(self) -> None:
        for mpn, expected_part in (
            ('STM32F405RGT6', 'STM32F405RG'),
            ('STM32F405RGT6TR', 'STM32F405RG'),
            ('STM32F405RGTx', 'STM32F405RG'),
            ('STM32F103C8T6', 'STM32F103C8'),
            ('STM32G431CBU6', 'STM32G431CB'),
            ('STM32H743VIT6', 'STM32H743VI'),
            ('STM32H7B0VBT6', 'STM32H7B0VB'),
            ('STM32L432KCU6', 'STM32L432KC'),
        ):
            chip = lookup_chip(mpn)
            self.assertIsNotNone(chip, f'failed to resolve {mpn}')
            assert chip is not None
            self.assertEqual(chip.part_number, expected_part)
            self.assertEqual(chip.vendor, 'STMicroelectronics')

        f405 = lookup_chip('STM32F405RGT6')
        assert f405 is not None
        self.assertTrue(f405.supports_af('PB6', 'I2C1_SCL'))
        self.assertFalse(f405.supports_af('PB6', 'SPI1_MOSI'))
        pa0 = f405.get_pin('PA0')
        self.assertIsNotNone(pa0)
        assert pa0 is not None
        self.assertEqual(pa0.adc_unit, 1)
        self.assertIn('ADC1_IN0', pa0.adc_channels)
        # No fabricated 5V-tolerance flags when upstream omits IO structure.
        self.assertIsNone(f405.is_5v_tolerant('PA0'))
        self.assertIsNone(f405.is_5v_tolerant('PB6'))
        # Package pin designator lookup works too.
        self.assertIsNotNone(f405.get_pin('58'))

    def test_esp32_fuzzy_lookup_and_constraints(self) -> None:
        for mod, expected_part in (
            ('ESP32-WROOM-32E', 'ESP32'),
            ('ESP32-WROVER-E', 'ESP32'),
            ('ESP32-S3-WROOM-1-N16R8', 'ESP32-S3'),
            ('ESP32-S3-MINI-1', 'ESP32-S3'),
            ('ESP32-C3-MINI-1', 'ESP32-C3'),
            ('ESP32-C6-WROOM-1', 'ESP32-C6'),
            ('ESP32-S2-WROVER', 'ESP32-S2'),
            ('ESP32-H2', 'ESP32-H2'),
        ):
            chip = lookup_chip(mod)
            self.assertIsNotNone(chip, f'failed to resolve {mod}')
            assert chip is not None
            self.assertEqual(chip.part_number, expected_part)
            self.assertEqual(chip.vdd_max_v, 3.6)

        esp32 = lookup_chip('ESP32-WROOM-32E')
        assert esp32 is not None
        self.assertIs(esp32.is_5v_tolerant('GPIO4'), False)
        self.assertIs(esp32.is_5v_tolerant('IO4'), False)

        gpio0 = esp32.get_pin('GPIO0')
        assert gpio0 is not None
        self.assertIsNotNone(gpio0.strapping)
        self.assertEqual(gpio0.adc_unit, 2)

        gpio12 = esp32.get_pin('GPIO12')
        assert gpio12 is not None
        self.assertIsNotNone(gpio12.strapping)
        self.assertEqual(gpio12.adc_unit, 2)

        gpio34 = esp32.get_pin('GPIO34')
        assert gpio34 is not None
        self.assertTrue(gpio34.input_only)
        self.assertEqual(gpio34.adc_unit, 1)

        gpio6 = esp32.get_pin('GPIO6')
        assert gpio6 is not None
        self.assertTrue(gpio6.flash_reserved)

    def test_unknown_chip_returns_none(self) -> None:
        db = SiliconDB()
        for unknown in ('', 'ATmega328P', 'RP2040', 'ESP32-C5-X', 'NONEXISTENT_MCU'):
            self.assertIsNone(db.lookup_chip(unknown))

    def test_stdlib_only_imports(self) -> None:
        stdlib = sys.stdlib_module_names
        for rel in (
            'smokecheck/ir/__init__.py',
            'smokecheck/ir/silicon_ir.py',
            'smokecheck/silicon_db/__init__.py',
            'smokecheck/silicon_db/loader.py',
        ):
            src = (SRC / rel).read_text(encoding='utf-8')
            tree = ast.parse(src, filename=rel)
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    for alias in node.names:
                        top = alias.name.split('.')[0]
                        self.assertIn(top, stdlib, f'{rel} imports non-stdlib {top}')
                elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
                    top = node.module.split('.')[0]
                    if top != 'smokecheck':
                        self.assertIn(top, stdlib, f'{rel} imports non-stdlib {top}')


if __name__ == '__main__':
    unittest.main()
