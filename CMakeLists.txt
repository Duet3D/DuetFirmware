# DuetFirmware: the Duet3D firmware projects - RepRapFirmware, Duet3Expansion, Duet3Bootloader and
# DuetIAP - and the libraries they share.
#
# A build tree builds one board, DUET_BOARD of the project DUET_PROJECT. Each board has a preset
# (cmake --list-presets), which picks them and the MCU's toolchain file from cmake/toolchains:
#     cmake --preset EXP3HC
#     cmake --build --preset EXP3HC
# or, configuring and building in one step,
#     cmake --workflow --preset EXP3HC
# Each board's -debug preset builds it with debug symbols and reduced optimisation.

cmake_minimum_required(VERSION 3.25)

# The firmware's optimised builds keep their assertions (no NDEBUG), and Debug builds define DEBUG.
# Set before project() so these replace CMake's defaults instead of being initialised from them.
foreach(_lang C CXX ASM)
    set(CMAKE_${_lang}_FLAGS_RELEASE "-O2"             CACHE STRING "Flags used by the ${_lang} compiler during Release builds")
    set(CMAKE_${_lang}_FLAGS_DEBUG   "-Og -g3 -DDEBUG" CACHE STRING "Flags used by the ${_lang} compiler during Debug builds")
endforeach()

project(DuetFirmware C CXX ASM)

if(NOT CMAKE_BUILD_TYPE)
    set(CMAKE_BUILD_TYPE Release CACHE STRING "Release or Debug" FORCE)
endif()

set(DUET_PROJECT "" CACHE STRING "Project this build tree builds: RepRapFirmware, Duet3Expansion, Duet3Bootloader or DuetIAP")
set(DUET_BOARD "" CACHE STRING "Board this build tree builds")
if(NOT DUET_PROJECT OR NOT DUET_BOARD OR NOT DEFINED DUET_MCU)
    message(FATAL_ERROR "Configure with a board's preset (cmake --list-presets)")
endif()

include(cmake/DuetFirmware.cmake)

# The board decides how the libraries are built, so its definition comes first
include(src/${DUET_PROJECT}/Boards.cmake)

add_subdirectory(lib)
add_subdirectory(src/${DUET_PROJECT})
