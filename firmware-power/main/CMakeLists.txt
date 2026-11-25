# 功率屏独立固件 —— 屏驱 + 取数 + 一张 LVGL 页面 + Vokie 语音上传。
# 没有 BLE / 审批 / 提问 / 待机 / 像素宠物，也不跑 component manager。
idf_component_register(
    SRCS
        "main.cpp"
        "board_display.cpp"
        "power_client.cpp"
        "power_view.cpp"
        "power_eyes.c"
        "ws_client.cpp"
        "vokie_voice.cpp"
        "battery.cpp"
        "font_cn_12.c"
        "font_cn_16.c"
        "font_cn_28.c"
        "font_cn_72.c"
    INCLUDE_DIRS "."
    REQUIRES
        esp_wifi
        esp_netif
        esp_http_client
        esp_event
        esp_timer
        esp_driver_spi
        esp_driver_gpio
        esp_driver_ledc
        esp_driver_i2s
        esp_ringbuf
        esp_lcd
        esp_adc
        nvs_flash
        lvgl__lvgl
)
