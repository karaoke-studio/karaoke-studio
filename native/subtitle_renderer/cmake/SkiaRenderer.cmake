# Deliberately independent of Qt and the legacy sidecar's private include tree.
set(KROK_SKIA_GPU_API "none" CACHE STRING "none, vulkan, or metal")
set_property(CACHE KROK_SKIA_GPU_API PROPERTY STRINGS none vulkan metal)
foreach(required KROK_SKIA_SOURCE KROK_SKIA_LIB_DIR KROK_SKIA_FINGERPRINT)
    if(NOT DEFINED ${required} OR "${${required}}" STREQUAL "")
        message(FATAL_ERROR "${required} is required; use scripts/build_skia_renderer.py")
    endif()
endforeach()
if(NOT KROK_SKIA_GPU_API MATCHES "^(none|vulkan|metal)$")
    message(FATAL_ERROR "Unknown KROK_SKIA_GPU_API")
endif()

if((APPLE AND KROK_SKIA_GPU_API STREQUAL "vulkan") OR
   (NOT APPLE AND KROK_SKIA_GPU_API STREQUAL "metal"))
    message(FATAL_ERROR "Windows/Linux require native Vulkan; macOS requires native Metal")
endif()
if(MSVC)
    set(CMAKE_MSVC_RUNTIME_LIBRARY "MultiThreadedDLL")
    add_compile_options(/utf-8 /EHsc)
endif()

# These complete_static_lib archives include their own pinned codec/font dependencies.
# Never glob *.lib: unrelated GN test libraries must not enter the product link.
foreach(library skia skshaper skunicode_core skunicode_icu)
    add_library(krok_${library} STATIC IMPORTED)
    set(archive "${KROK_SKIA_LIB_DIR}/${CMAKE_STATIC_LIBRARY_PREFIX}${library}${CMAKE_STATIC_LIBRARY_SUFFIX}")
    if(NOT EXISTS "${archive}")
        message(FATAL_ERROR "Missing pinned Skia archive: ${archive}")
    endif()
    set_target_properties(krok_${library} PROPERTIES IMPORTED_LOCATION "${archive}")
endforeach()
add_library(subtitle_skia_core STATIC src/skia/core/validation_scene.cpp src/skia/core/motion_probe.cpp
            src/skia/core/prepared_scene.cpp src/skia/core/solid_outline.cpp src/skia/core/wipe_group.cpp
            src/skia/core/particle_ring.cpp src/skia/core/audio_visualizer.cpp
            src/skia/core/visualizer_kit.cpp
            src/skia/core/visualizer_elements.cpp
            src/skia/core/visualizer_player.cpp
            src/skia/core/visualizer_player_art.cpp
            src/skia/core/visualizer_motion.cpp
            src/skia/core/visualizer_scenery.cpp
            src/skia/core/visualizer_neon_ring.cpp
            src/skia/core/visualizer_neon_pulse.cpp
            src/skia/core/visualizer_ridge_pulse.cpp
            src/skia/core/visualizer_tunnel_pulse.cpp
            src/skia/core/visualizer_dust_pulse.cpp
            src/skia/core/visualizer_dot_pulse.cpp
            src/skia/core/visualizer_radar_pulse.cpp
            src/skia/core/visualizer_dot_wave.cpp
            src/skia/core/visualizer_led_equalizer.cpp
            src/skia/core/visualizer_particle_halo.cpp
            src/skia/core/visualizer_audio_tunnel.cpp
            src/skia/core/visualizer_hud_radar.cpp
            src/skia/core/visualizer_twin_wave.cpp
            src/skia/core/visualizer_bar_ring.cpp
            src/skia/core/visualizer_star_clock.cpp
            src/skia/core/visualizer_clock_brass.cpp
            src/skia/core/visualizer_clock_neon.cpp
            src/skia/core/visualizer_beat_cookie.cpp
            src/skia/core/visualizer_song_info.cpp
            src/skia/core/prepared_line.cpp src/skia/core/role_ornaments.cpp
            src/skia/core/singing_energy.cpp
            src/skia/core/noise_transition.cpp src/skia/core/visual_exit.cpp
            src/skia/core/bell_echo.cpp src/skia/core/character_motion.cpp
            src/skia/core/character_starlight.cpp src/skia/core/character_candle.cpp
            src/skia/core/signal_transition.cpp
            src/skia/core/reconstruction.cpp
            src/skia/core/dimension_slash.cpp
            src/skia/core/sword_motion.cpp src/skia/core/sword_cuts.cpp
            src/skia/core/sword_elements.cpp src/skia/core/sword_trails.cpp
            src/skia/core/optical_transitions.cpp
            src/skia/core/light_transitions.cpp
            src/skia/core/paper_transitions.cpp
            src/skia/core/mist_transitions.cpp
            src/skia/core/glyph_burst.cpp
            src/skia/core/glyph_morph.cpp
            src/skia/core/kinetic_cells.cpp src/skia/core/senko_hanabi.cpp
            src/skia/core/shape_signal.cpp src/effects/signal_state.cpp
            src/skia/core/signal_paths.cpp thirdparty/clipper2/src/clipper.engine.cpp
            src/skia/core/volume_signal.cpp
            src/skia/core/subtitle_gradient.cpp
            src/skia/core/scanline_feather.cpp src/skia/core/scanline_shape.cpp
            src/skia/core/scanline_image.cpp src/skia/core/static_glow.cpp
            src/skia/core/post_filter.cpp src/skia/core/surface_material.cpp
            src/skia/core/bitmap_guide.cpp src/skia/core/line_band.cpp src/skia/core/line_band_effects.cpp)
find_package(Python3 REQUIRED COMPONENTS Interpreter)
set(ice_asset "${CMAKE_CURRENT_SOURCE_DIR}/../../krok_helper/assets/materials/flowing_ice.png")
set(ice_embed_script "${CMAKE_CURRENT_SOURCE_DIR}/../../scripts/skia_build/embed_material_asset.py")
set(ice_embed "${CMAKE_CURRENT_BINARY_DIR}/generated/flowing_ice_png.inc")
add_custom_command(OUTPUT "${ice_embed}"
    COMMAND "${Python3_EXECUTABLE}" "${ice_embed_script}" "${ice_asset}" "${ice_embed}"
    DEPENDS "${ice_asset}" "${ice_embed_script}" VERBATIM)
target_sources(subtitle_skia_core PRIVATE src/skia/core/material_texture.cpp "${ice_embed}")
target_include_directories(subtitle_skia_core PRIVATE "${CMAKE_CURRENT_BINARY_DIR}/generated")
target_sources(subtitle_skia_core PRIVATE src/skia/text/font_instance.cpp src/skia/text/shaped_cell.cpp src/skia/text/glyph_outline.cpp)
target_sources(subtitle_skia_core PRIVATE src/skia/text/fallback_ranges.cpp src/skia/text/mixed_cell.cpp)
target_sources(subtitle_skia_core PRIVATE src/skia/text/font_shaping.cpp)
target_include_directories(subtitle_skia_core PRIVATE "${KROK_SKIA_SOURCE}/third_party/externals/freetype/include")
target_include_directories(subtitle_skia_core PUBLIC src/skia "${KROK_SKIA_SOURCE}")
target_include_directories(subtitle_skia_core PRIVATE thirdparty/clipper2/include)
target_link_libraries(subtitle_skia_core PUBLIC krok_skshaper krok_skunicode_icu krok_skunicode_core krok_skia subtitle_scene)
target_compile_definitions(subtitle_skia_core PUBLIC SK_RELEASE)
# PathOps (Op/SkOpBuilder) is a GN source set that only enters the skia archive
# through a feature that needs it. On Windows XPS pulls it in; Linux and macOS
# build neither XPS nor PDF, so compile the same pinned sources here.
if(NOT WIN32)
    file(GLOB krok_skia_pathops_sources CONFIGURE_DEPENDS "${KROK_SKIA_SOURCE}/src/pathops/*.cpp")
    if(NOT krok_skia_pathops_sources)
        message(FATAL_ERROR "Missing pinned Skia PathOps sources in ${KROK_SKIA_SOURCE}/src/pathops")
    endif()
    add_library(krok_skia_pathops STATIC ${krok_skia_pathops_sources})
    target_include_directories(krok_skia_pathops PRIVATE "${KROK_SKIA_SOURCE}")
    target_compile_definitions(krok_skia_pathops PRIVATE SK_RELEASE)
    target_link_libraries(krok_skia_pathops PUBLIC krok_skia)
    target_link_libraries(subtitle_skia_core PUBLIC krok_skia_pathops)
endif()
krok_strict_float(subtitle_skia_core)
if(WIN32)
    target_link_libraries(subtitle_skia_core PUBLIC ole32 uuid)
    # Upstream's Windows ICU loader reads pinned data next to the executable.
    # Other platforms embed the same data in the locked ICU archive.
    configure_file("${KROK_SKIA_LIB_DIR}/icudtl.dat" "${CMAKE_CURRENT_BINARY_DIR}/icudtl.dat" COPYONLY)
elseif(APPLE)
    target_link_libraries(subtitle_skia_core PUBLIC "-framework CoreFoundation" "-framework CoreGraphics")
else()
    find_package(Threads REQUIRED)
    target_link_libraries(subtitle_skia_core PUBLIC Threads::Threads ${CMAKE_DL_LIBS})
endif()

add_library(subtitle_skia_raster STATIC src/skia/raster/raster_surface.cpp)
target_link_libraries(subtitle_skia_raster PUBLIC subtitle_skia_core)
krok_strict_float(subtitle_skia_raster)
add_executable(krok_skia_raster_smoke src/skia/validation/smoke_main.cpp src/skia/validation/artifacts.cpp)
target_link_libraries(krok_skia_raster_smoke PRIVATE subtitle_skia_raster)
target_compile_definitions(krok_skia_raster_smoke PRIVATE KROK_SKIA_FINGERPRINT="${KROK_SKIA_FINGERPRINT}")

if(NOT KROK_SKIA_GPU_API STREQUAL "none")
    add_library(subtitle_skia_gpu STATIC src/skia/gpu/gpu_surface.cpp)
    target_link_libraries(subtitle_skia_gpu PUBLIC subtitle_skia_core)
    target_compile_definitions(subtitle_skia_gpu PUBLIC SK_GANESH)
    krok_strict_float(subtitle_skia_gpu)
    if(KROK_SKIA_GPU_API STREQUAL "vulkan")
        target_sources(subtitle_skia_gpu PRIVATE src/skia/gpu/vulkan_session.cpp src/skia/gpu/vulkan_loader.cpp
                       src/skia/gpu/vulkan_borrowed.cpp)
        # Public: vulkan_borrowed.h exposes Vulkan handle types to the host bridge, and nobody
        # may link the loader statically (it is opened at run time or provided by the host).
        target_include_directories(subtitle_skia_gpu PUBLIC "${KROK_SKIA_SOURCE}/third_party/externals/vulkan-headers/include")
        target_compile_definitions(subtitle_skia_gpu PUBLIC VK_NO_PROTOTYPES PRIVATE SK_VULKAN)
    else()
        enable_language(OBJCXX)
        target_sources(subtitle_skia_gpu PRIVATE src/skia/gpu/metal_session.mm src/skia/gpu/metal_borrowed.mm)
        target_compile_options(subtitle_skia_gpu PRIVATE "$<$<COMPILE_LANGUAGE:OBJCXX>:-fobjc-arc>")
        target_link_libraries(subtitle_skia_gpu PRIVATE "-framework Metal" "-framework Foundation")
        # Positive control proving MTL_DEBUG_LAYER is really active in a test environment.
        add_executable(krok_metal_validation_probe src/skia/validation/metal_validation_probe.mm)
        target_compile_options(krok_metal_validation_probe PRIVATE -fobjc-arc)
        target_link_libraries(krok_metal_validation_probe PRIVATE "-framework Metal" "-framework Foundation")
    endif()
    add_executable(krok_skia_gpu_smoke src/skia/validation/smoke_main.cpp src/skia/validation/artifacts.cpp)
    target_compile_definitions(krok_skia_gpu_smoke PRIVATE KROK_SKIA_GPU_SMOKE KROK_SKIA_FINGERPRINT="${KROK_SKIA_FINGERPRINT}")
    target_link_libraries(krok_skia_gpu_smoke PRIVATE subtitle_skia_gpu)
endif()

add_library(subtitle_skia_scene_input STATIC src/backends/skia/scene_input.cpp)
target_link_libraries(subtitle_skia_scene_input PUBLIC subtitle_skia_core)
krok_strict_float(subtitle_skia_scene_input)

add_library(subtitle_skia_backend STATIC src/backends/skia/skia_backend.cpp)
target_link_libraries(subtitle_skia_backend PUBLIC subtitle_skia_raster subtitle_session_runtime)
target_link_libraries(subtitle_skia_backend PRIVATE subtitle_skia_scene_input)
krok_strict_float(subtitle_skia_backend)
if(TARGET subtitle_skia_gpu)
    target_link_libraries(subtitle_skia_backend PUBLIC subtitle_skia_gpu)
    target_compile_definitions(subtitle_skia_backend PRIVATE KROK_SKIA_GPU_ENABLED)
endif()
if(KROK_BUILD_NATIVE_TESTS)
    add_executable(subtitle_skia_backend_tests tests/skia_backend_tests.cpp)
    target_link_libraries(subtitle_skia_backend_tests PRIVATE subtitle_skia_backend)
    add_test(NAME subtitle_skia_backend_tests COMMAND subtitle_skia_backend_tests)
    set_tests_properties(subtitle_skia_backend_tests PROPERTIES TIMEOUT 60)
endif()
