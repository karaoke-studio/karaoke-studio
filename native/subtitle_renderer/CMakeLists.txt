cmake_minimum_required(VERSION 3.24)

project(krok_subtitle_renderer LANGUAGES CXX)

set(CMAKE_CXX_STANDARD 20)
set(CMAKE_CXX_STANDARD_REQUIRED ON)
set(CMAKE_CXX_EXTENSIONS OFF)

# Emit compile_commands.json so VS Code IntelliSense picks up the exact Qt
# include flags instead of relying on a hand-maintained c_cpp_properties path.
set(CMAKE_EXPORT_COMPILE_COMMANDS ON)

option(KROK_BUILD_SKIA "Build the independent Skia renderer foundation" OFF)
option(KROK_BUILD_SKIA_SIDECAR "Build the experimental Skia subtitle protocol executable" OFF)
if(KROK_BUILD_SKIA_SIDECAR)
    if(NOT KROK_BUILD_SKIA)
        message(FATAL_ERROR "KROK_BUILD_SKIA_SIDECAR requires KROK_BUILD_SKIA")
    endif()
    set(KROK_BUILD_SCENE_ADAPTER ON)
endif()
option(KROK_BUILD_SCENE_ADAPTER "Build Qt/IR value projection without a renderer dependency" OFF)
option(KROK_BUILD_SKIA_PREVIEW "Build the Qt Quick Skia preview module (needs KROK_BUILD_SKIA and Qt 6.11.0)" OFF)
if(KROK_BUILD_SKIA_PREVIEW AND NOT KROK_BUILD_SKIA)
    message(FATAL_ERROR "KROK_BUILD_SKIA_PREVIEW requires KROK_BUILD_SKIA")
endif()
if(KROK_BUILD_SCENE_ADAPTER)
    find_package(Qt6 6.11.0 EXACT REQUIRED COMPONENTS Core Gui)
endif()
if(KROK_BUILD_SKIA_PREVIEW)
    # The host process runs PyQt6's Qt runtime; the module must match it exactly.
    find_package(Qt6 6.11.0 EXACT REQUIRED COMPONENTS Core Concurrent Gui GuiPrivate Qml Quick)
    set(KROK_BUILD_SCENE_ADAPTER ON)
    set(CMAKE_POSITION_INDEPENDENT_CODE ON)
endif()
include(cmake/SubtitleScene.cmake)
if(KROK_BUILD_SKIA)
    include(cmake/SkiaRenderer.cmake)
endif()
if(KROK_BUILD_SKIA_SIDECAR OR KROK_BUILD_SKIA_PREVIEW)
    include(cmake/SkiaSceneInput.cmake)
endif()
if(KROK_BUILD_SKIA_PREVIEW)
    include(cmake/SkiaPreview.cmake)
endif()
if(KROK_BUILD_SKIA_SIDECAR)
    include(cmake/SkiaSidecar.cmake)
endif()
# The Direct2D sidecar is retired. Windows packages still ship a placeholder under
# its name because Updaters installed before the retirement require the file in a
# full package (docs/auto_update.md §8.2).
if(WIN32 AND KROK_BUILD_SKIA_SIDECAR)
    add_executable(krok_subtitle_renderer src/retired/direct2d_placeholder.cpp)
    # Static runtime: the placeholder must start without the app-local VC++ DLLs.
    set_property(TARGET krok_subtitle_renderer PROPERTY MSVC_RUNTIME_LIBRARY "MultiThreaded")
endif()
