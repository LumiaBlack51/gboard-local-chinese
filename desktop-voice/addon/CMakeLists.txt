cmake_minimum_required(VERSION 3.16)
project(LocalVoice VERSION 0.1.0 LANGUAGES CXX)

find_package(Fcitx5Core 5.1 REQUIRED)
# Ubuntu dev packages hard-code /usr/include even in a private sysroot.
if(LOCALVOICE_HEADERS)
    foreach(part IN ITEMS Core Config Utils)
        set_target_properties(Fcitx5::${part} PROPERTIES
            INTERFACE_INCLUDE_DIRECTORIES "${LOCALVOICE_HEADERS}/${part}")
    endforeach()
endif()
add_library(localvoice MODULE localvoice.cpp)
target_compile_features(localvoice PRIVATE cxx_std_17)
target_compile_options(localvoice PRIVATE -Wall -Wextra -Wpedantic)
target_link_libraries(localvoice PRIVATE Fcitx5::Core)
set_target_properties(localvoice PROPERTIES SKIP_BUILD_RPATH ON)

# Fcitx adds the .so suffix. A user-local module needs an absolute library path.
set(LIBRARY "${CMAKE_CURRENT_BINARY_DIR}/liblocalvoice")
configure_file(localvoice.conf.in localvoice.conf @ONLY)
install(TARGETS localvoice LIBRARY DESTINATION lib)
install(CODE "
    set(LIBRARY \"\${CMAKE_INSTALL_PREFIX}/lib/liblocalvoice\")
    configure_file(\"${CMAKE_CURRENT_SOURCE_DIR}/localvoice.conf.in\"
        \"\$ENV{DESTDIR}\${CMAKE_INSTALL_PREFIX}/share/fcitx5/addon/localvoice.conf\" @ONLY)
")
