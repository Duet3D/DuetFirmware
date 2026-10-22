# The libraries shared by the firmware projects. Each builds for DUET_MCU (set by the toolchain file)
# and documents its own options at the top of its CMakeLists.txt.

if(DUET_RTOS)
    add_subdirectory(FreeRTOS)
endif()
add_subdirectory(RRFLibraries)
add_subdirectory(CANlib)
add_subdirectory(CoreN2G)
add_subdirectory(LibTinyusb)
# LibMbedTls keeps upstream mbedTLS's own CMakeLists.txt at its root
add_subdirectory(LibMbedTls/duet)

# WiFiSocketServerRTOS is the firmware for the WiFi module; the main firmware only shares the
# definitions of the messages the two exchange.
add_library(WiFiSocketServerRTOS INTERFACE)
add_library(Duet::WiFiSocketServerRTOS ALIAS WiFiSocketServerRTOS)
target_include_directories(WiFiSocketServerRTOS INTERFACE WiFiSocketServerRTOS/src/include)
