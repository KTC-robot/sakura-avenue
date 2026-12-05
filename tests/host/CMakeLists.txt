cmake_minimum_required(VERSION 3.19)
project(sakura_host LANGUAGES C CXX)
set(CMAKE_CXX_STANDARD 17)
find_package(Python3 REQUIRED COMPONENTS Interpreter)
execute_process(COMMAND ${Python3_EXECUTABLE} ${CMAKE_CURRENT_SOURCE_DIR}/generate_vectors.py
 ${CMAKE_CURRENT_SOURCE_DIR}/../../protocol/golden_vectors.json ${CMAKE_CURRENT_BINARY_DIR}/vectors.hpp
 COMMAND_ERROR_IS_FATAL ANY)

# ESP32-C5(pioarduino 55.03 / ESP-IDF 5.5)に同梱のmbedTLSと同じ版を使う。
include(FetchContent)
FetchContent_Declare(mbedtls
 URL https://github.com/Mbed-TLS/mbedtls/releases/download/mbedtls-3.6.6/mbedtls-3.6.6.tar.bz2
 URL_HASH SHA256=8fb65fae8dcae5840f793c0a334860a411f884cc537ea290ce1c52bb64ca007a
 DOWNLOAD_EXTRACT_TIMESTAMP TRUE)
set(ENABLE_PROGRAMS OFF CACHE BOOL "" FORCE)
set(ENABLE_TESTING OFF CACHE BOOL "" FORCE)
set(MBEDTLS_FATAL_WARNINGS OFF CACHE BOOL "" FORCE)
FetchContent_MakeAvailable(mbedtls)

set(P ${CMAKE_CURRENT_SOURCE_DIR}/../../platform)
add_library(sakura_core STATIC
 ${P}/control/speed_controller.cpp ${P}/control/drive_command.cpp ${P}/control/omni.cpp
 ${P}/control/safety.cpp ${P}/control/chassis.cpp ${P}/control/vehicle_config.cpp
 ${P}/device/c620.cpp ${P}/protocol/protocol.cpp ${P}/security/dtls_server.cpp
 ${P}/network/receiver.cpp ${P}/network/control_loop.cpp)
target_include_directories(sakura_core PUBLIC ${P})
target_link_libraries(sakura_core PUBLIC mbedtls)
target_compile_options(sakura_core PRIVATE -Wall -Wextra -Werror -UNDEBUG)

add_executable(control_tests test.cpp)
target_include_directories(control_tests PRIVATE ${CMAKE_CURRENT_BINARY_DIR})
target_link_libraries(control_tests PRIVATE sakura_core)
target_compile_options(control_tests PRIVATE -Wall -Wextra -Werror -UNDEBUG)

add_executable(security_tests security_test.cpp)
target_link_libraries(security_tests PRIVATE sakura_core)
target_compile_options(security_tests PRIVATE -Wall -Wextra -Werror -UNDEBUG)

# Pythonクライアントとの相互接続テスト用の受信側(localhostのUDP)。
add_executable(dtls_peer dtls_peer.cpp)
target_link_libraries(dtls_peer PRIVATE sakura_core)
target_compile_options(dtls_peer PRIVATE -Wall -Wextra -Werror)

enable_testing()
add_test(NAME control COMMAND control_tests)
add_test(NAME security COMMAND security_tests)
