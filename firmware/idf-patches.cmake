# Corrects the faults in ESP-IDF 6.0.2 that the power button ran into, in the
# ESP-IDF folder itself. The Mini's build does the same with the same patches.
file(GLOB patches ${CMAKE_CURRENT_LIST_DIR}/../jetkvm-mini/patches/esp-idf-6.0.2-*.patch)
foreach(patch ${patches})
    execute_process(COMMAND git -C $ENV{IDF_PATH} apply --reverse --check ${patch}
                    RESULT_VARIABLE missing OUTPUT_QUIET ERROR_QUIET)
    if(missing)
        execute_process(COMMAND git -C $ENV{IDF_PATH} apply ${patch} RESULT_VARIABLE failed)
        if(failed)
            message(FATAL_ERROR "This needs ESP-IDF 6.0.2: ${patch} does not fit")
        endif()
    endif()
endforeach()
