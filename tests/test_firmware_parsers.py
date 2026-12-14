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

    def test_exti_gpxti_and_ulpi_ck_are_inputs(self):
        path = self.write(
            'exti_ulpi.ioc',
            'Mcu.UserName=STM32H723ZGTx\n'
            'PB8.Signal=GPXTI8\n'
            'PB8.GPIO_PuPd=GPIO_PULLUP\n'
            'PA5.Signal=USB_OTG_HS_ULPI_CK\n',
        )
        ir = parse_ioc(path)
        self.assertEqual(ir.pins['PB8'].mode, 'INPUT')
        self.assertEqual(ir.pins['PB8'].pull, 'UP')
        self.assertIsNone(ir.pins['PB8'].af_peripheral)
        self.assertEqual(ir.pins['PA5'].mode, 'INPUT')
        self.assertEqual(ir.pins['PA5'].af_peripheral, 'USB_OTG_HS_ULPI_CK')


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

    def test_m25_cubemx_hse_sai_slave_espidf_v5_and_stm32_guard(self):
        ioc = self.write(
            'mixer.ioc',
            'Mcu.UserName=STM32H743VITx\n'
            'PH0-OSC_IN.Mode=HSE-External-Oscillator\n'
            'PH0-OSC_IN.Signal=RCC_OSC_IN\n'
            'RCC.HSE_VALUE=25000000\n'
            'RCC.PLLSourceVirtual=RCC_PLLSOURCE_HSE\n'
            'PD0.Mode=SAI_A_AsyncSlave\n'
            'PD0.Signal=SAI3_SCK_A\n'
            'PD7.Signal=SPDIFRX1_IN0\n',
        )
        ir_ioc = parse_ioc(ioc)
        self.assertTrue(ir_ioc.clock.hse_enabled)
        self.assertEqual(ir_ioc.clock.hse_freq_hz, 25_000_000.0)
        self.assertEqual(ir_ioc.pins['PD0'].mode, 'INPUT')
        self.assertEqual(ir_ioc.pins['PD7'].mode, 'INPUT')

        # Bare STM32 HAL C directory must NOT misroute to ESP-IDF
        stm_dir = self.tmp / 'stm32_bare'
        stm_dir.mkdir()
        (stm_dir / 'main.c').write_text('#include "stm32f0xx_hal.h"\n#define FOCUS_MAX 32\nint main(){return 0;}\n', encoding='utf-8')
        with self.assertRaises(InputError):
            load_firmware(stm_dir)

        # ESP-IDF v5 enum + symbolic I2C addr + gpio_set_level + ADC_UNIT_2
        v5_dir = self.tmp / 'esp_v5'
        (v5_dir / 'main').mkdir(parents=True)
        (v5_dir / 'sdkconfig.defaults').write_text('CONFIG_IDF_TARGET="esp32c6"\n', encoding='utf-8')
        (v5_dir / 'main' / 'main.c').write_text(
            '#include "driver/i2c_master.h"\n'
            '#include "esp_adc/adc_oneshot.h"\n'
            '#define BME280_ADDR 0x76\n'
            'enum { CHARGE_EN_PIN = 4, I2C_TIMEOUT_MS = 50 };\n'
            'i2c_device_config_t dev_cfg = { .device_address = BME280_ADDR };\n'
            'void app_main(void) {\n'
            '  esp_wifi_init(0);\n'
            '  gpio_set_level(CHARGE_EN_PIN, 0);\n'
            '  adc_oneshot_unit_init_cfg_t init = { .unit_id = ADC_UNIT_2 };\n'
            '  adc_oneshot_config_channel(h, ADC_CHANNEL_1, &c);\n'
            '}\n',
            encoding='utf-8',
        )
        v5_ir = load_firmware(v5_dir)
        self.assertEqual(v5_ir.pins['GPIO4'].mode, 'OUTPUT_PP')
        self.assertNotIn('GPIO50', v5_ir.pins)
        self.assertTrue(any('ADC2_CHANNEL_1 configured' in n for n in v5_ir.notes))

    def test_m25_redteam_enum_reset_unknown_pins_loader_and_adc1_isolation(self):
        # P0-1 + P0-2: unparseable enum expressions invalidate next_val; non-API enums do not inject UNKNOWN pins
        rt_dir = self.tmp / 'esp_rt'
        (rt_dir / 'Drivers').mkdir(parents=True)
        for idx in range(65):
            (rt_dir / 'Drivers' / f'stm32_hal_{idx:03d}.c').write_text('/* hal */\n', encoding='utf-8')
        (rt_dir / 'main').mkdir()
        (rt_dir / 'main' / 'a.c').write_text(
            '#include "driver/gpio.h"\n'
            'enum { NEG_PIN = -1, PIN_AFTER_NEG, SHIFT_CONST = (1 << 4), PIN_AFTER_SHIFT, LED_PIN };\n'
            'enum { P_W2_EMIT_QUERY_COMPLETE_EVENT = 0, MEDIA_SUSPENDING = 3, GOOD_PIN = 7 };\n'
            'void f1(void) {\n'
            '  conf.sda_io_num = GPIO_NUM_4;\n'
            '  conf.scl_io_num = GPIO_NUM_5;\n'
            '  gpio_set_level(PIN_AFTER_NEG, 1);\n'
            '  gpio_set_level(GOOD_PIN, 1);\n'
            '  adc_oneshot_unit_init_cfg_t c1 = { .unit_id = ADC_UNIT_1 };\n'
            '  adc_oneshot_new_unit(&c1, &h1);\n'
            '  adc_oneshot_config_channel(h1, ADC_CHANNEL_2, &ch);\n'
            '  adc_oneshot_unit_init_cfg_t c2 = { .unit_id = ADC_UNIT_2 };\n'
            '  adc_oneshot_new_unit(&c2, &h2);\n'
            '  adc_oneshot_config_channel(h2, ADC_CHANNEL_3, &ch);\n'
            '}\n',
            encoding='utf-8',
        )
        (rt_dir / 'main' / 'b.c').write_text(
            'void f2(void) {\n'
            '  conf.sda_io_num = GPIO_NUM_6;\n'
            '  conf.scl_io_num = GPIO_NUM_7;\n'
            '}\n',
            encoding='utf-8',
        )
        ir = load_firmware(rt_dir)  # P1-2: >60 stm32_* files skipped before checking main/a.c
        self.assertIn('GPIO7', ir.pins)
        self.assertNotIn('GPIO0', ir.pins)
        self.assertNotIn('GPIO3', ir.pins)  # MEDIA_SUSPENDING=3 must not leak into pins
        i2c_buses = [b for b in ir.buses if b.bus_type == 'I2C']
        self.assertEqual(len(i2c_buses), 2)  # P1-4: both a.c and b.c `conf` extracted
        self.assertFalse(any('ADC2_CHANNEL_2' in n for n in ir.notes))
        self.assertTrue(any('ADC2_CHANNEL_3' in n for n in ir.notes))


if __name__ == '__main__':
    unittest.main()
