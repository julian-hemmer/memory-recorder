idf_component_register(SRCS "main.c"
                       INCLUDE_DIRS "."
                       REQUIRES led ble capture usb_console esp_psram esp_pm esp_hw_support esp_app_format)
