idf_component_register(SRCS "mr_console.c"
                       INCLUDE_DIRS "include"
                       PRIV_REQUIRES capture dumpfmt esp_driver_usb_serial_jtag log)
