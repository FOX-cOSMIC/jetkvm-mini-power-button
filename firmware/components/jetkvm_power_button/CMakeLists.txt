# The first dependency scan does not see the board variant (see jetkvm_c5_wifi),
# so both branches name the same components.
if(JETKVM_BOARD_VARIANT STREQUAL "wifi")
    set(_power_button_sources "jetkvm_power_button.c")
endif()
idf_component_register(SRCS ${_power_button_sources} INCLUDE_DIRS "include"
    REQUIRES pb_client PRIV_REQUIRES jetkvm_c5_wifi nvs_flash esp_hw_support esp_timer heap mbedtls)
