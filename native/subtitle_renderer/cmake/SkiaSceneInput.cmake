# Project canonical IR into Skia input for both the sidecar and the Quick host.
add_library(subtitle_skia_ir STATIC
    src/scene/skia_ir_contract.cpp src/scene/skia_ir_projection.cpp
    src/scene/skia_lower_projection.cpp src/scene/skia_particle_projection.cpp
    src/scene/skia_text_projection.cpp src/scene/skia_resource_cache.cpp
    src/backends/skia/skia_scene_state.cpp
    src/backends/skia/resolved_input.cpp src/backends/skia/resolved_wipe.cpp
    src/backends/skia/resolved_sources.cpp src/backends/skia/resolved_role_paints.cpp src/backends/skia/resolved_role_effects.cpp
    src/backends/skia/resolved_signal.cpp src/backends/skia/resolved_line_band.cpp
    src/backends/skia/resolved_glyph.cpp src/backends/skia/resolved_bitmap_guide.cpp src/backends/skia/resolved_particles.cpp
    src/backends/skia/resolved_ruby.cpp src/backends/skia/image_fill_cache.cpp
    src/backends/skia/resolved_visualizer.cpp
    src/backends/text_semantics.cpp
    src/protocol/render_config_parser.cpp src/protocol/json_value.cpp)
target_link_libraries(subtitle_skia_ir PUBLIC subtitle_skia_scene_input Qt6::Core
                                       PRIVATE subtitle_scene_adapter Qt6::Gui)
krok_strict_float(subtitle_skia_ir)
if(KROK_BUILD_NATIVE_TESTS)
    add_executable(subtitle_skia_resource_cache_tests tests/skia_resource_cache_tests.cpp)
    target_link_libraries(subtitle_skia_resource_cache_tests PRIVATE subtitle_skia_ir)
    add_test(NAME subtitle_skia_resource_cache_tests COMMAND subtitle_skia_resource_cache_tests)
    set_tests_properties(subtitle_skia_resource_cache_tests PROPERTIES TIMEOUT 30)
    if(WIN32)
        # Windows has no rpath: without Qt's bin directory the loader blocks
        # on a missing-DLL error dialog until the ctest timeout.
        set_tests_properties(subtitle_skia_resource_cache_tests PROPERTIES
            ENVIRONMENT_MODIFICATION "PATH=path_list_prepend:$<TARGET_FILE_DIR:Qt6::Core>")
    endif()
endif()
