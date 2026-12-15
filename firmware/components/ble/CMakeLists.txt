idf_component_register(SRCS "mr_ble.c"
                       INCLUDE_DIRS "include"
                       PRIV_REQUIRES bt nvs_flash ble_proto chunkbuf capture esp_app_format esp_timer)
