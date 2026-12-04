cmake_minimum_required(VERSION 3.16)
project(sidewalk_inspection LANGUAGES CXX)

set(CMAKE_CXX_STANDARD 20)
set(CMAKE_CXX_STANDARD_REQUIRED ON)
set(CMAKE_CXX_EXTENSIONS OFF)
add_compile_options(-Wall -Wextra -Wpedantic)

find_package(Threads REQUIRED)
find_package(OpenCV REQUIRED COMPONENTS core imgproc imgcodecs dnn)
find_package(ncnn CONFIG REQUIRED HINTS /home/admin/opt/ncnn/lib/cmake/ncnn)
find_library(WIRINGPI_LIBRARY wiringPi REQUIRED)
find_path(LIBGPS_INCLUDE_DIR gps.h REQUIRED)
find_library(LIBGPS_LIBRARY gps REQUIRED)
find_package(PkgConfig REQUIRED)
pkg_check_modules(MARIADB REQUIRED IMPORTED_TARGET libmariadb)
pkg_check_modules(MOSQUITTO REQUIRED IMPORTED_TARGET libmosquitto)

add_executable(sidewalk main.cpp camera.cpp detector.cpp event_storage.cpp)
target_include_directories(sidewalk PRIVATE ${LIBGPS_INCLUDE_DIR})
target_link_libraries(sidewalk PRIVATE ncnn ${OpenCV_LIBS}
    Threads::Threads ${LIBGPS_LIBRARY} PkgConfig::MARIADB PkgConfig::MOSQUITTO)

add_executable(sidewalk_gpio gpio_bridge.cpp)
target_link_libraries(sidewalk_gpio PRIVATE ${WIRINGPI_LIBRARY} Threads::Threads PkgConfig::MOSQUITTO)

set(overflow_model_dir models/overflowing-bin-yolov8n)
foreach(model_file model.ncnn.param model.ncnn.bin metadata.yaml)
    configure_file("${CMAKE_CURRENT_SOURCE_DIR}/${overflow_model_dir}/${model_file}"
                   "${CMAKE_CURRENT_BINARY_DIR}/${overflow_model_dir}/${model_file}" COPYONLY)
endforeach()

enable_testing()
add_executable(control_tests control_tests.cpp)
target_link_libraries(control_tests PRIVATE Threads::Threads)
add_test(NAME control_tests COMMAND control_tests)

add_executable(gps_reader gps_reader.cpp)
target_include_directories(gps_reader PRIVATE ${LIBGPS_INCLUDE_DIR})
target_link_libraries(gps_reader PRIVATE ${LIBGPS_LIBRARY})
