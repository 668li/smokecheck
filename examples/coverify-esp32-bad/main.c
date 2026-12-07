#define QSPI_CLK_PIN GPIO_NUM_12
#define QSPI_D3_PIN  GPIO_NUM_13

void app_main(void) {
    spi_bus_config_t qspi = {
        .sclk_io_num = QSPI_CLK_PIN,
        .quadhd_io_num = QSPI_D3_PIN,
    };
    gpio_set_direction(GPIO_NUM_0, GPIO_MODE_INPUT);
}
