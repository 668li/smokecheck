import os
import sys
import tempfile
import unittest
from pathlib import Path

from tests.support import SRC

if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from smokecheck.ir.firmware_ir import FirmwareIR
from smokecheck.parsers.fw_dts import parse_dts
from smokecheck.parsers.fw_espidf import parse_espidf
from smokecheck.parsers.fw_ioc import parse_ioc
from smokecheck.parsers.fw_loader import load_firmware
from smokecheck.physics import InputError

GATE0 = Path(os.environ.get('SMOKECHECK_GATE0', r'D:\tmp\smokecheck-v1\gate0-repos'))


class TmpCase(unittest.TestCase):
    def setUp(self):
        self._td = tempfile.TemporaryDirectory()
        self.addCleanup(self._td.cleanup)
        self.tmp = Path(self._td.name)

    def write(self, rel: str, text: str) -> Path:
        path = self.tmp / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding='utf-8')
        return path


IOC_TEXT = '''\
#Mcu pairs and board used for testing
Mcu.Name=STM32H7B0VBTx
Mcu.UserName=STM32H7B0VBTx
PA3.Signal=GPIO_Input
PA3.GPIOParameters=GPIO_PuPd,GPIO_Label
PA3.GPIO_Label=SW1
PA3.GPIO_PuPd=GPIO_PULLUP
PB15.Signal=GPIO_Output
PB15.GPIO_ModeDefaultOutputPP=GPIO_MODE_OUTPUT_OD
PB15.GPIO_PuPd=GPIO_NOPULL
PB6.Signal=I2C1_SCL
PB7.Signal=I2C1_SDA
I2C1.I2C_Speed_Mode=I2C_Fast
PA5.Signal=ADCx_INP19
PC9.Signal=QUADSPI_BK1_IO0
PB2.Signal=QUADSPI_CLK
RCC.HSE_VALUE=16000000
RCC.HSEState=RCC_HSE_ON
'''


class IocTests(TmpCase):
    def test_pins_buses_clock(self):
        path = self.write('board.ioc', IOC_TEXT)
        ir = parse_ioc(path)
        self.assertEqual(ir.mcu_target, 'STM32H7B0VBTx')
        self.assertEqual(ir.source_kind, 'ioc')
        self.assertEqual(ir.pins['PA3'].mode, 'INPUT')
        self.assertEqual(ir.pins['PA3'].pull, 'UP')
        self.assertEqual(ir.pins['PB15'].mode, 'OUTPUT_OD')
        self.assertEqual(ir.pins['PB15'].pull, 'NONE')
        self.assertEqual(ir.pins['PA5'].mode, 'ANALOG')
        self.assertEqual(ir.pins['PB6'].mode, 'AF_OD')
        self.assertEqual(ir.pins['PB6'].af_peripheral, 'I2C1_SCL')
        i2c = next(b for b in ir.buses if b.bus_type == 'I2C')
        self.assertEqual(i2c.pins, {'scl': 'PB6', 'sda': 'PB7'})
        self.assertEqual(i2c.speed_hz, 400000)
        qspi = next(b for b in ir.buses if b.bus_type == 'QSPI')
        self.assertEqual(qspi.pins, {'io0': 'PC9', 'clk': 'PB2'})
        self.assertEqual(ir.clock.hse_freq_hz, 16000000.0)
        self.assertTrue(ir.clock.hse_enabled)

    def test_missing_file(self):
        with self.assertRaises(InputError):
            parse_ioc(self.tmp / 'nope.ioc')


class DtsAndEspIdfTests(TmpCase):
    def test_dts_i2c_hse_pinctrl(self):
        dts = self.write(
            'board.overlay',
            '''/dts-v1/;
/ {
  soc {
    pinctrl: pin-controller {
      i2c1_scl_pb6: i2c1_scl_pb6 {
        pinmux = <STM32_PINMUX('B', 6, AF4)>;
        bias-pull-up;
        drive-open-drain;
      };
      i2c1_sda_pb7: i2c1_sda_pb7 {
        pinmux = <STM32_PINMUX('B', 7, AF4)>;
        bias-disable;
        drive-open-drain;
      };
    };
  };
};
&clk_hse {
  clock-frequency = <DT_FREQ_M(8)>;
  status = "okay";
};
&i2c1 {
  pinctrl-0 = <&i2c1_scl_pb6 &i2c1_sda_pb7>;
  clock-frequency = <400000>;
  status = "okay";
  imu@68 {
    reg = <0x68>;
    status = "okay";
  };
};
''',
        )
        ir = parse_dts(dts)
        self.assertEqual(ir.clock.hse_freq_hz, 8_000_000.0)
        self.assertEqual(ir.pins['PB6'].pull, 'UP')
        self.assertEqual(ir.pins['PB7'].pull, 'NONE')
        self.assertEqual(ir.pins['PB6'].mode, 'AF_OD')
        self.assertEqual(len(ir.buses), 1)
        self.assertEqual(ir.buses[0].i2c_targets_7bit, (0x68,))

    def test_espidf_sdkconfig_and_c_defines(self):
        self.write(
            'sdkconfig.defaults',
            'CONFIG_IDF_TARGET="esp32s3"\n'
            'CONFIG_ESP_WIFI_ENABLED=y\n'
            'CONFIG_XTAL_FREQ=40\n',
        )
        self.write(
            'main/pins.h',
            '#define I2C_SDA_GPIO GPIO_NUM_8\n'
            '#define I2C_SCL_GPIO GPIO_NUM_9\n'
            '#define QSPI_CLK_PIN 12\n'
            '#define QSPI_D3_PIN 13\n',
        )
        self.write(
            'main/app.c',
            'i2c_config_t i2c_cfg = {\n'
            '  .sda_io_num = I2C_SDA_GPIO,\n'
            '  .scl_io_num = I2C_SCL_GPIO,\n'
            '  .sda_pullup_en = GPIO_PULLUP_DISABLE,\n'
            '  .scl_pullup_en = GPIO_PULLUP_DISABLE,\n'
            '  .master.clk_speed = 400000,\n'
            '};\n'
            'i2c_master_write_to_device(0, 0x69, buf, 1, 100);\n'
            'spi_bus_config_t qspi = { .sclk_io_num = QSPI_CLK_PIN, .quadhd_io_num = QSPI_D3_PIN };\n'
            'gpio_set_direction(GPIO_NUM_4, GPIO_MODE_OUTPUT);\n'
            'gpio_set_direction(runtime_var_pin, GPIO_MODE_OUTPUT);\n',
        )
        ir = load_firmware(self.tmp)
        self.assertEqual(ir.mcu_target, 'ESP32-S3')
        self.assertTrue(ir.features.wifi_enabled)
        self.assertEqual(ir.clock.hse_freq_hz, 40_000_000.0)
        self.assertEqual(ir.pins['GPIO4'].mode, 'OUTPUT_PP')
        self.assertEqual(ir.pins['GPIO8'].pull, 'NONE')
        i2c = next(b for b in ir.buses if b.bus_type == 'I2C')
        self.assertEqual(i2c.i2c_targets_7bit, (0x69,))
        qspi = next(b for b in ir.buses if b.bus_type == 'QSPI')
        self.assertEqual(qspi.pins['io3'], 'GPIO13')

    def test_gate0_real_firmware_no_crash(self):
        if not GATE0.is_dir():
            self.skipTest('Gate 0 repos not present')
        iocs = sorted(GATE0.rglob('*.ioc'))[:5]
        for p in iocs:
            ir = parse_ioc(p)
            self.assertIsInstance(ir, FirmwareIR)
        esp_dirs = [d for d in sorted(GATE0.iterdir()) if d.is_dir() and list(d.rglob('sdkconfig*'))][:4]
        for d in esp_dirs:
            ir = parse_espidf(d)
            self.assertIsInstance(ir, FirmwareIR)

    def test_dts_malformed_ref_non_utf8_ioc_hyphen_and_espidf_fixes(self):
        from smokecheck.parsers.fw_dts import parse_dts

        bad_dts = self.write('bad_ref.dts', '/dts-v1/;\n/ { foo = &; };\n')
        with self.assertRaises(InputError):
            parse_dts(bad_dts)

        raw_dts = self.tmp / 'bad_enc.dts'
        raw_dts.write_bytes(b'/dts-v1/;\n/* \xff\xfe */\n/ {};\n')
        with self.assertRaises(InputError):
            parse_dts(raw_dts)

        path_ref_dts = self.write('path_ref.dts', '/dts-v1/;\n/ { pinctrl = &{/soc/pinmux}; };\n')
        self.assertIsInstance(parse_dts(path_ref_dts), FirmwareIR)

        # CubeMX hyphenated pin keys
        ioc = self.write(
            'hyphen.ioc',
            'Mcu.UserName=STM32F405RGTx\n'
            'PH0-OSC_IN.Signal=RCC_OSC_IN\n'
            'PB8-BOOT0.Signal=GPIO_Input\n'
            'PB8-BOOT0.GPIO_PuPd=GPIO_NOPULL\n',
        )
        ir_ioc = parse_ioc(ioc)
        self.assertIn('PH0', ir_ioc.pins)
        self.assertIn('PB8', ir_ioc.pins)

        # Multi-file ESP-IDF I2C targets + MISO INPUT + .enable_internal_pullup
        esp_dir = self.tmp / 'esp_multi'
        (esp_dir / 'main').mkdir(parents=True)
        (esp_dir / 'sdkconfig').write_text('CONFIG_IDF_TARGET="esp32"\n', encoding='utf-8')
        (esp_dir / 'main' / 'main.c').write_text(
            'i2c_master_bus_config_t bus_cfg = {\n'
            '  .sda_io_num = GPIO_NUM_21,\n'
            '  .scl_io_num = GPIO_NUM_22,\n'
            '  .flags.enable_internal_pullup = true,\n'
            '};\n'
            'spi_bus_config_t spi_cfg = {\n'
            '  .sclk_io_num = GPIO_NUM_18,\n'
            '  .mosi_io_num = GPIO_NUM_23,\n'
            '  .miso_io_num = GPIO_NUM_34,\n'
            '};\n',
            encoding='utf-8',
        )
        (esp_dir / 'main' / 'imu.c').write_text(
            'void init_imu(void) { i2c_master_write_to_device(0, 0x68, buf, 1, 10); }\n',
            encoding='utf-8',
        )
        ir_esp = parse_espidf(esp_dir)
        self.assertEqual(ir_esp.pins['GPIO34'].mode, 'INPUT')
        self.assertEqual(ir_esp.pins['GPIO21'].pull, 'UP')
        i2c_bus = next(b for b in ir_esp.buses if b.bus_type == 'I2C')
        self.assertEqual(i2c_bus.i2c_targets_7bit, (0x68,))


if __name__ == '__main__':
    unittest.main()
