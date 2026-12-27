idf_component_register(SRCS "pb_board.c" INCLUDE_DIRS "include"
                       PRIV_REQUIRES pb_proto bt nvs_flash esp_timer esp_driver_gpio)
