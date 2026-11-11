# The following lines of boilerplate have to be in your project's
# CMakeLists in this exact order for cmake to work correctly
cmake_minimum_required(VERSION 3.16)

# 功率屏是独立固件，但要复用主工程已经下载好的 LVGL 9.6 组件。
# 指向"组件目录的父目录"：IDF 会扫描其中的 lvgl__lvgl 子目录当组件，
# 这样完全离线也能 configure，不用再向组件仓库拉 202MB。
set(EXTRA_COMPONENT_DIRS "${CMAKE_CURRENT_LIST_DIR}/../firmware/managed_components")

include($ENV{IDF_PATH}/tools/cmake/project.cmake)
project(power-board)
