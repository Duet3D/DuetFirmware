# DuetFirmware: RepRapFirmware and the Duet3D libraries it shares with the other firmware projects.
#
# A build tree builds one board, DUET_BOARD. Each board has a preset (cmake --list-presets), which
# picks it and its MCU's toolchain file from cmake/toolchains:
#     cmake --preset Duet3_MB6HC
#     cmake --build --preset Duet3_MB6HC
# or, configuring and building in one step,
#     cmake --workflow --preset Duet3_MB6HC
# Each board's -debug preset builds it with debug symbols and reduced optimisation.

cmake_minimum_required(VERSION 3.25)

# The firmware's optimised builds keep their assertions (no NDEBUG), and Debug builds define DEBUG.
# Set before project() so these replace CMake's defaults instead of being initialised from them.
foreach(_lang C CXX ASM)
    set(CMAKE_${_lang}_FLAGS_RELEASE "-O2"             CACHE STRING "Flags used by the ${_lang} compiler during Release builds")
    set(CMAKE_${_lang}_FLAGS_DEBUG   "-Og -g3 -DDEBUG" CACHE STRING "Flags used by the ${_lang} compiler during Debug builds")
endforeach()

project(DuetFirmware C CXX)

if(NOT CMAKE_BUILD_TYPE)
    set(CMAKE_BUILD_TYPE Release CACHE STRING "Release or Debug" FORCE)
endif()

set(DUET_BOARD "" CACHE STRING "Board this build tree builds")
if(NOT DUET_BOARD OR NOT DEFINED DUET_MCU)
    message(FATAL_ERROR "Configure with a board's preset (cmake --list-presets)")
endif()

# The board decides how the libraries are built, so its definition comes first
include(src/RepRapFirmware/Boards.cmake)

add_subdirectory(lib)
add_subdirectory(src/RepRapFirmware)
