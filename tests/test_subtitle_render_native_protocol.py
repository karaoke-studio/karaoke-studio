from __future__ import annotations

import json
import os
from pathlib import Path
import stat
import sys
import textwrap
import time

import pytest

from krok_helper.subtitle_render.domain.models import (
    RubyAnnotation,
    Style,
    TimingChar,
    TimingLine,
    TimingTrack,
    TimingTrackMeta,
)
from krok_helper.subtitle_render.native.protocol import track_to_ir


def test_native_parsed_render_config_has_single_header_owner():
    main_source = Path("native/subtitle_renderer/src/main.cpp").read_text(
        encoding="utf-8"
    )
    config_source = Path(
        "native/subtitle_renderer/src/protocol/render_config.h"
    ).read_text(encoding="utf-8")
    router_source = Path(
        "native/subtitle_renderer/src/commands/command_router.cpp"
    ).read_text(encoding="utf-8")
    cmake_source = Path("native/subtitle_renderer/CMakeLists.txt").read_text(
        encoding="utf-8"
    )

    for type_name in (
        "TimingChar",
        "ResolvedLineLayout",
        "TimingLine",
        "RubyAnnotation",
        "PaintFillSpec",
        "ResolvedStyle",
        "RenderConfig",
    ):
        declaration = f"struct {type_name} {{"
        assert declaration in config_source
        assert declaration not in main_source
    assert '#include "protocol/render_config.h"' not in main_source
    assert '#include "../protocol/render_config.h"' in router_source
    assert "src/protocol/render_config.h" in cmake_source


def test_native_legacy_qt_render_types_have_single_header_owner():
    main_source = Path("native/subtitle_renderer/src/main.cpp").read_text(
        encoding="utf-8"
    )
    types_source = Path(
        "native/subtitle_renderer/src/backends/qt/qt_render_types.h"
    ).read_text(encoding="utf-8")
    range_commands_source = Path(
        "native/subtitle_renderer/src/commands/qt_range_commands.cpp"
    ).read_text(encoding="utf-8")
    cmake_source = Path("native/subtitle_renderer/CMakeLists.txt").read_text(
        encoding="utf-8"
    )

    for type_name in (
        "LineLayout",
        "LineDiagnostics",
        "DisplayLineRef",
        "RubyDiagnostics",
        "RubyLayerImage",
        "TextLayerImage",
        "RubyGroupInfo",
        "RubyUnitLayout",
        "LineCharTransition",
        "AnimationState",
        "ImageFillCacheEntry",
        "GlowBitmapCacheEntry",
        "TextLayerCacheEntry",
        "LayoutCacheEntry",
        "GlowBitmapCacheKeyParts",
        "GlowBitmapCacheMissDiagnostic",
        "GlowLayerImage",
        "GlowBitmapCacheStats",
        "TextLayerCacheStats",
        "LayoutCacheStats",
        "RenderDiagnostics",
        "RenderResult",
        "RangeFrameResult",
    ):
        declaration = f"struct {type_name} {{"
        assert declaration in types_source
        assert declaration not in main_source
    assert '#include "backends/qt/qt_render_types.h"' not in main_source
    assert '#include "../backends/qt/qt_render_types.h"' in range_commands_source
    assert "src/backends/qt/qt_render_types.h" in cmake_source


def test_native_gpu_preview_pool_hides_backend_and_protocol_details():
    main_source = Path("native/subtitle_renderer/src/main.cpp").read_text(
        encoding="utf-8"
    )
    header_source = Path(
        "native/subtitle_renderer/src/runtime/gpu_preview_worker_pool.h"
    ).read_text(encoding="utf-8")
    implementation_source = Path(
        "native/subtitle_renderer/src/runtime/gpu_preview_worker_pool.cpp"
    ).read_text(encoding="utf-8")
    lifecycle_commands_source = Path(
        "native/subtitle_renderer/src/commands/gpu_lifecycle_commands.cpp"
    ).read_text(encoding="utf-8")
    cmake_source = Path("native/subtitle_renderer/CMakeLists.txt").read_text(
        encoding="utf-8"
    )

    assert "class GpuPreviewWorkerPool {" in header_source
    assert "class GpuPreviewWorkerPool {" not in main_source
    assert '#include "runtime/gpu_preview_worker_pool.h"' not in main_source
    assert (
        '#include "../runtime/gpu_preview_worker_pool.h"'
        in lifecycle_commands_source
    )
    assert "Direct2DGpuBackend" not in header_source
    assert "json_protocol.h" not in implementation_source
    assert "writeJson(" not in implementation_source
    assert "Publish publish" in header_source
    assert "sharedResources, writeJson" not in main_source
    assert "configureGpuPreviewPool(" in lifecycle_commands_source
    assert "writeJson" in lifecycle_commands_source
    assert "src/runtime/gpu_preview_worker_pool.cpp" in cmake_source
    assert "src/runtime/gpu_preview_worker_pool.h" in cmake_source


def test_native_json_value_rules_have_single_protocol_owner():
    main_source = Path("native/subtitle_renderer/src/main.cpp").read_text(
        encoding="utf-8"
    )
    header_source = Path(
        "native/subtitle_renderer/src/protocol/json_value.h"
    ).read_text(encoding="utf-8")
    implementation_source = Path(
        "native/subtitle_renderer/src/protocol/json_value.cpp"
    ).read_text(encoding="utf-8")
    router_source = Path(
        "native/subtitle_renderer/src/commands/command_router.cpp"
    ).read_text(encoding="utf-8")
    cmake_source = Path("native/subtitle_renderer/CMakeLists.txt").read_text(
        encoding="utf-8"
    )

    for signature in (
        "QString stringValue(",
        "int intValue(",
        "std::vector<int> parseIntArray(",
    ):
        assert signature in header_source
        assert signature in implementation_source
        assert signature not in main_source
    assert '#include "protocol/json_value.h"' not in main_source
    assert '#include "../protocol/json_value.h"' in router_source
    assert "src/protocol/json_value.cpp" in cmake_source
    assert "src/protocol/json_value.h" in cmake_source


def test_native_render_config_parser_exposes_only_prepared_config_contract():
    main_source = Path("native/subtitle_renderer/src/main.cpp").read_text(
        encoding="utf-8"
    )
    header_source = Path(
        "native/subtitle_renderer/src/protocol/render_config_parser.h"
    ).read_text(encoding="utf-8")
    implementation_source = Path(
        "native/subtitle_renderer/src/protocol/render_config_parser.cpp"
    ).read_text(encoding="utf-8")
    frame_commands_source = Path(
        "native/subtitle_renderer/src/commands/qt_frame_commands.cpp"
    ).read_text(encoding="utf-8")
    cmake_source = Path("native/subtitle_renderer/CMakeLists.txt").read_text(
        encoding="utf-8"
    )

    for function_name in (
        "parseRenderConfig",
        "resolvedStyleFromTitle",
        "resolvedStyleKey",
        "resolvedStyleForLine",
        "resolvedStyleForCharacter",
    ):
        assert function_name in header_source
    for private_rule in (
        "supportedFillMode(",
        "paintFillSpec(",
        "applyScalarStyleOverrides(",
        "buildResolvedStyleCache(",
    ):
        assert private_rule in implementation_source
        assert private_rule not in main_source
        assert private_rule not in header_source
    assert '#include "protocol/render_config_parser.h"' not in main_source
    assert '#include "../protocol/render_config_parser.h"' in frame_commands_source
    assert "backends/" not in implementation_source
    assert "runtime/" not in implementation_source
    assert "src/protocol/render_config_parser.cpp" in cmake_source
    assert "src/protocol/render_config_parser.h" in cmake_source


def test_native_render_runtime_state_has_single_runtime_owner():
    main_source = Path("native/subtitle_renderer/src/main.cpp").read_text(
        encoding="utf-8"
    )
    runtime_source = Path(
        "native/subtitle_renderer/src/runtime/render_runtime.h"
    ).read_text(encoding="utf-8")
    runtime_implementation = Path(
        "native/subtitle_renderer/src/runtime/render_runtime.cpp"
    ).read_text(encoding="utf-8")
    gpu_runtime_implementation = Path(
        "native/subtitle_renderer/src/runtime/gpu_backend_runtime.cpp"
    ).read_text(encoding="utf-8")
    router_source = Path(
        "native/subtitle_renderer/src/commands/command_router.cpp"
    ).read_text(encoding="utf-8")
    cmake_source = Path("native/subtitle_renderer/CMakeLists.txt").read_text(
        encoding="utf-8"
    )

    assert "class GpuRuntimeState;" in runtime_source
    assert "struct GpuPreviewPoolCacheEntry {" in gpu_runtime_implementation
    assert "class RenderRuntime {" in runtime_source
    assert "struct GpuPreviewPoolCacheEntry {" not in main_source
    assert "struct GpuPreviewPoolCacheEntry {" not in runtime_source
    assert "class RenderRuntime {" not in main_source
    for owned_state in (
        "RenderJobRuntime jobs",
        "SharedFrameRingBuffer sharedFrames",
        "std::unique_ptr<GpuRuntimeState> gpu_",
    ):
        assert owned_state in runtime_source
    for hidden_gpu_state in (
        "hardwareBackend",
        "hardwarePreviewPool",
        "hardwarePreviewPoolCache",
    ):
        assert hidden_gpu_state in gpu_runtime_implementation
        assert hidden_gpu_state not in runtime_source
    for operation in (
        "generationCancelled",
        "cancelGeneration",
        "rememberRenderJob",
        "requestShutdown",
        "ensureSharedFrameRing",
        "writeSharedRgbaSlot",
        "writeSharedPackedRgbaSlot",
        "writeSharedBandSlot",
    ):
        assert f"RenderRuntime::{operation}" in runtime_implementation
    assert "runtime->jobs" not in main_source
    assert "runtime->sharedFrames" not in main_source
    assert "RenderJobRuntime jobs_" in runtime_source
    assert "SharedFrameRingBuffer sharedFrames_" in runtime_source
    assert '#include "runtime/render_runtime.h"' not in main_source
    assert '#include "../runtime/render_runtime.h"' in router_source
    assert "src/runtime/render_runtime.cpp" in cmake_source
    assert "src/runtime/render_runtime.h" in cmake_source


def test_native_gpu_backend_runtime_hides_direct2d_construction():
    main_source = Path("native/subtitle_renderer/src/main.cpp").read_text(
        encoding="utf-8"
    )
    header_source = Path(
        "native/subtitle_renderer/src/runtime/gpu_backend_runtime.h"
    ).read_text(encoding="utf-8")
    implementation_source = Path(
        "native/subtitle_renderer/src/runtime/gpu_backend_runtime.cpp"
    ).read_text(encoding="utf-8")
    frame_commands_source = Path(
        "native/subtitle_renderer/src/commands/gpu_frame_commands.cpp"
    ).read_text(encoding="utf-8")
    lifecycle_commands_source = Path(
        "native/subtitle_renderer/src/commands/gpu_lifecycle_commands.cpp"
    ).read_text(encoding="utf-8")
    cmake_source = Path("native/subtitle_renderer/CMakeLists.txt").read_text(
        encoding="utf-8"
    )
    render_runtime_header = Path(
        "native/subtitle_renderer/src/runtime/render_runtime.h"
    ).read_text(encoding="utf-8")

    assert "RenderBackend *ensureGpuBackend(" in header_source
    assert "GpuPreviewWorkerPool *gpuPreviewPool(" in header_source
    for operation in (
        "gpuConfigured(",
        "markGpuConfigured(",
        "clearGpuPreviewPoolCaches(",
        "resetGpuPreviewPool(",
        "configureGpuPreviewPool(",
    ):
        assert operation in header_source
        assert operation in implementation_source
    assert "RenderBackend *ensureGpuBackend(" not in main_source
    assert "GpuPreviewWorkerPool *gpuPreviewPool(" not in main_source
    assert "makeBackend(Direct2DOptions{" in implementation_source
    factory_source = Path("native/subtitle_renderer/src/backends/direct2d/d2d_backend_factory.cpp").read_text(encoding="utf-8")
    assert "std::make_unique<Direct2DGpuBackend>" in factory_source
    assert "Direct2DGpuBackend" not in implementation_source
    assert "Direct2DGpuBackend" not in header_source
    assert "Direct2DGpuBackend" not in main_source
    assert "QJsonObject" not in implementation_source
    assert "protocol/" not in implementation_source
    for direct_state in (
        "runtime->hardwareGpuConfigured",
        "runtime->warpGpuConfigured",
        "runtime->warpGpuPreviewPool.reset",
        "runtime->hardwareGpuPreviewPool.reset",
        "runtime->hardwareGpuPreviewPoolCache.clear",
        "runtime->warpGpuPreviewPoolCache.clear",
    ):
        assert direct_state not in frame_commands_source
        assert direct_state not in lifecycle_commands_source
    for pool_transaction_detail in (
        "hardwarePreviewPool",
        "hardwarePreviewPoolKey",
        "hardwarePreviewPoolCache",
        "poolCache.push_front",
        "pool->pause()",
        "pool->resume(",
    ):
        assert pool_transaction_detail in implementation_source
        assert pool_transaction_detail not in lifecycle_commands_source
    assert "class GpuRuntimeState;" in render_runtime_header
    assert "std::unique_ptr<GpuRuntimeState> gpu_;" in render_runtime_header
    for hidden_state in (
        "backendMutex",
        "hardwareBackend",
        "warpBackend",
        "hardwareConfigured",
        "warpConfigured",
        "hardwarePreviewPool",
        "warpPreviewPool",
        "hardwarePreviewPoolCache",
        "warpPreviewPoolCache",
    ):
        assert hidden_state in implementation_source
        assert hidden_state not in render_runtime_header
    assert '#include "runtime/gpu_backend_runtime.h"' not in main_source
    assert '#include "../runtime/gpu_backend_runtime.h"' in frame_commands_source
    assert "src/runtime/gpu_backend_runtime.cpp" in cmake_source
    assert "src/runtime/gpu_backend_runtime.h" in cmake_source


def test_native_signal_state_is_backend_independent_contract():
    header_source = Path(
        "native/subtitle_renderer/src/effects/signal_state.h"
    ).read_text(encoding="utf-8")
    implementation_source = Path(
        "native/subtitle_renderer/src/effects/signal_state.cpp"
    ).read_text(encoding="utf-8")
    forwarding_header = Path(
        "native/subtitle_renderer/src/backends/signal_state.h"
    ).read_text(encoding="utf-8")
    direct2d_source = Path(
        "native/subtitle_renderer/src/backends/direct2d/d2d_backend_render.cpp"
    ).read_text(encoding="utf-8")
    cmake_source = Path("native/subtitle_renderer/CMakeLists.txt").read_text(
        encoding="utf-8"
    )

    for contract in (
        "struct VolumeSignalGeometry",
        "struct VolumeSignalState",
        "struct ShapeSignalGeometry",
        "struct ShapeSignalState",
        "VolumeSignalGeometry volumeSignalGeometry(",
        "VolumeSignalState volumeSignalState(",
        "ShapeSignalGeometry shapeSignalGeometry(",
        "ShapeSignalState shapeSignalState(",
    ):
        assert contract in header_source
        assert contract not in direct2d_source
    for platform_detail in ("ID2D1", "DWRITE_", "Microsoft::WRL", "windows.h"):
        assert platform_detail not in header_source
        assert platform_detail not in implementation_source
    assert '#include "../signal_state.h"' in direct2d_source
    assert '#include "../effects/signal_state.h"' in forwarding_header
    assert "src/effects/signal_state.cpp" in cmake_source
    assert "src/effects/signal_state.h" in cmake_source


def test_native_text_semantics_is_backend_independent_contract():
    header_source = Path(
        "native/subtitle_renderer/src/backends/text_semantics.h"
    ).read_text(encoding="utf-8")
    implementation_source = Path(
        "native/subtitle_renderer/src/backends/text_semantics.cpp"
    ).read_text(encoding="utf-8")
    direct2d_source = Path(
        "native/subtitle_renderer/src/backends/direct2d/d2d_backend_configure.cpp"
    ).read_text(encoding="utf-8")
    cmake_source = Path("native/subtitle_renderer/CMakeLists.txt").read_text(
        encoding="utf-8"
    )

    for contract in (
        "bool isLatinText(",
        "bool rubyAutoCenterLayout(",
        "bool isWhitespaceText(",
        "bool verticalRotates(",
        "std::pair<float, float> verticalGlyphOffset(",
    ):
        assert contract in header_source
        assert contract in implementation_source
        assert contract not in direct2d_source
    for platform_detail in ("ID2D1", "DWRITE_", "Microsoft::WRL", "windows.h"):
        assert platform_detail not in header_source
        assert platform_detail not in implementation_source
    assert '#include "../text_semantics.h"' in direct2d_source
    assert "src/backends/text_semantics.cpp" in cmake_source
    assert "src/backends/text_semantics.h" in cmake_source


def test_native_direct2d_font_fallback_has_narrow_contract():
    """native 缺字回退/覆盖检查的窄接口契约（2026-10-11 更新）。

    更新原因（与 GPU 字体解析改造同批）：历史契约钉住的是「首个 glyph 判
    覆盖」（``validGlyphIndices``）+「写死 SimSun/JhengHei 候选链」；新口径
    要求按文本簇全串判覆盖，缺字回退改为「Python 决策族名（Qt 实测选字）
    → DirectWrite 系统字体回退（MapCharacters）」，两侧不再各维护候选链。
    """
    header_source = Path(
        "native/subtitle_renderer/src/backends/direct2d/d2d_font_fallback.h"
    ).read_text(encoding="utf-8")
    implementation_source = Path(
        "native/subtitle_renderer/src/backends/direct2d/d2d_font_fallback.cpp"
    ).read_text(encoding="utf-8")
    backend_source = Path(
        "native/subtitle_renderer/src/backends/direct2d/d2d_backend_configure.cpp"
    ).read_text(encoding="utf-8")
    cmake_source = Path("native/subtitle_renderer/CMakeLists.txt").read_text(
        encoding="utf-8"
    )

    assert "findFallbackFontFace(" in header_source
    assert "findFallbackFontFace(" in implementation_source
    assert "createFontFace(" in header_source
    assert "containsEmoji(" in header_source
    assert "glyphIndices(" in header_source
    # 覆盖检查按簇全串判定（std::wstring 版），首字形检查已下线。
    assert "textFullyCovered(" in header_source
    assert "validGlyphIndices" not in header_source
    assert "validGlyphIndices" not in implementation_source
    # 缺字回退：系统回退对象 + MapCharacters，且不再有「上一字符成功族」
    # 的历史偏置（成功族列表会改变后续字符的匹配优先级）。
    assert "IDWriteFontFallback" in header_source
    assert "MapCharacters" in implementation_source
    assert "successfulFamilies" not in header_source
    assert "successfulFamilies" not in implementation_source
    assert "unicodeScalars(" not in header_source
    assert '#include "d2d_font_fallback.h"' in backend_source
    # 回退候选族名不再写死在 native 侧（JhengHei 是历史链的末位哨兵）。
    assert "Microsoft JhengHei" not in implementation_source
    assert "Microsoft JhengHei" not in backend_source
    assert "src/backends/direct2d/d2d_font_fallback.cpp" in cmake_source
    assert "src/backends/direct2d/d2d_font_fallback.h" in cmake_source


def test_native_direct2d_paint_resources_hide_wic_and_brush_construction():
    header_source = Path(
        "native/subtitle_renderer/src/backends/direct2d/d2d_paint_resources.h"
    ).read_text(encoding="utf-8")
    implementation_source = Path(
        "native/subtitle_renderer/src/backends/direct2d/d2d_paint_resources.cpp"
    ).read_text(encoding="utf-8")
    configure_source = Path(
        "native/subtitle_renderer/src/backends/direct2d/d2d_backend_configure.cpp"
    ).read_text(encoding="utf-8")
    render_source = Path(
        "native/subtitle_renderer/src/backends/direct2d/d2d_backend_render.cpp"
    ).read_text(encoding="utf-8")
    backend_source = configure_source + render_source
    cmake_source = Path("native/subtitle_renderer/CMakeLists.txt").read_text(
        encoding="utf-8"
    )

    for contract in (
        "createPaintBrush(",
        "createNoiseMaskBrush(",
        "rubyPaintBounds(",
        "updatePaintBrush(",
        "loadWicBitmap(",
    ):
        assert contract in header_source
        assert contract in implementation_source
    for private_detail in (
        "IWICImagingFactory",
        "IWICBitmapDecoder",
        "IWICFormatConverter",
        "CreateGradientStopCollection",
        "CreateLinearGradientBrush",
        "CreateBitmapBrush",
    ):
        assert private_detail in implementation_source
        assert private_detail not in header_source
        assert private_detail not in backend_source
    assert '#include "d2d_paint_resources.h"' in backend_source
    assert "src/backends/direct2d/d2d_paint_resources.cpp" in cmake_source
    assert "src/backends/direct2d/d2d_paint_resources.h" in cmake_source


def test_native_direct2d_geometry_resources_hide_path_construction():
    header_source = Path(
        "native/subtitle_renderer/src/backends/direct2d/d2d_geometry_resources.h"
    ).read_text(encoding="utf-8")
    implementation_source = Path(
        "native/subtitle_renderer/src/backends/direct2d/d2d_geometry_resources.cpp"
    ).read_text(encoding="utf-8")
    configure_source = Path(
        "native/subtitle_renderer/src/backends/direct2d/d2d_backend_configure.cpp"
    ).read_text(encoding="utf-8")
    render_source = Path(
        "native/subtitle_renderer/src/backends/direct2d/d2d_backend_render.cpp"
    ).read_text(encoding="utf-8")
    backend_source = configure_source + render_source
    cmake_source = Path("native/subtitle_renderer/CMakeLists.txt").read_text(
        encoding="utf-8"
    )

    for contract in (
        "vectorGlyphGeometry(",
        "paintNeedsBodyProtection(",
        "outsideStrokeGeometry(",
        "widenedStrokeGeometry(",
    ):
        assert contract in header_source
        assert contract in implementation_source
    for private_detail in (
        "ID2D1Factory::CreatePathGeometry(vector glyph)",
        "Create protected body stroke style",
        "Subtract protected glyph body",
        "Create animated stroke style",
    ):
        assert private_detail in implementation_source
        assert private_detail not in header_source
        assert private_detail not in backend_source
    assert '#include "d2d_geometry_resources.h"' in backend_source
    assert "src/backends/direct2d/d2d_geometry_resources.cpp" in cmake_source
    assert "src/backends/direct2d/d2d_geometry_resources.h" in cmake_source


def test_native_direct2d_runtime_support_is_shared_low_level_contract():
    header_source = Path(
        "native/subtitle_renderer/src/backends/direct2d/d2d_runtime_support.h"
    ).read_text(encoding="utf-8")
    implementation_source = Path(
        "native/subtitle_renderer/src/backends/direct2d/d2d_runtime_support.cpp"
    ).read_text(encoding="utf-8")
    backend_source = Path(
        "native/subtitle_renderer/src/backends/direct2d/d2d_backend_render.cpp"
    ).read_text(encoding="utf-8")
    cmake_source = Path("native/subtitle_renderer/CMakeLists.txt").read_text(
        encoding="utf-8"
    )

    for contract in (
        "elapsedMs(",
        "steadyNowMs(",
        "environmentFlagEnabled(",
        "rectAreaPx(",
        "checkHr(",
        "unpremultiply(",
        "d2dColor(",
    ):
        assert contract in header_source
        assert contract in implementation_source
    assert "hresultText(" not in header_source
    assert "hresultText(" in implementation_source
    assert '#include "d2d_runtime_support.h"' in backend_source
    assert "std::string hresultText(" not in backend_source
    assert "src/backends/direct2d/d2d_runtime_support.cpp" in cmake_source
    assert "src/backends/direct2d/d2d_runtime_support.h" in cmake_source


def test_native_direct2d_backend_state_is_internal_only():
    public_header = Path(
        "native/subtitle_renderer/src/backends/direct2d/d2d_backend.h"
    ).read_text(encoding="utf-8")
    internal_header = Path(
        "native/subtitle_renderer/src/backends/direct2d/d2d_backend_internal.h"
    ).read_text(encoding="utf-8")
    backend_source = Path(
        "native/subtitle_renderer/src/backends/direct2d/d2d_backend.cpp"
    ).read_text(encoding="utf-8")
    cmake_source = Path("native/subtitle_renderer/CMakeLists.txt").read_text(
        encoding="utf-8"
    )

    assert "struct Impl;" in public_header
    assert "struct Direct2DGpuBackend::Impl {" in internal_header
    assert "struct Direct2DGpuBackend::Impl {" not in public_header
    assert "struct Direct2DGpuBackend::Impl {" not in backend_source
    for internal_state in (
        "struct CachedChar",
        "struct CachedRuby",
        "struct CachedLine",
        "struct CachedBrush",
        "struct RealizationTask",
        "glowScratchPool",
    ):
        assert internal_state in internal_header
        assert internal_state not in public_header
    assert '#include "d2d_backend_internal.h"' not in public_header
    assert '#include "d2d_backend_internal.h"' in backend_source
    assert "src/backends/direct2d/d2d_backend_internal.h" in cmake_source


def test_native_direct2d_configuration_is_separate_lifecycle_stage():
    public_header = Path(
        "native/subtitle_renderer/src/backends/direct2d/d2d_backend.h"
    ).read_text(encoding="utf-8")
    backend_source = Path(
        "native/subtitle_renderer/src/backends/direct2d/d2d_backend.cpp"
    ).read_text(encoding="utf-8")
    configure_source = Path(
        "native/subtitle_renderer/src/backends/direct2d/d2d_backend_configure.cpp"
    ).read_text(encoding="utf-8")
    cmake_source = Path("native/subtitle_renderer/CMakeLists.txt").read_text(
        encoding="utf-8"
    )

    assert "void configure(const RenderScene &scene) override;" in public_header
    assert "void Direct2DGpuBackend::configure(" in configure_source
    assert "void Direct2DGpuBackend::configure(" not in backend_source
    for dependency in (
        '"d2d_font_fallback.h"',
        '"d2d_geometry_resources.h"',
        '"d2d_paint_resources.h"',
        '"../text_semantics.h"',
    ):
        assert dependency in configure_source
    assert "renderFrameInternal(" not in configure_source
    assert "presentFrame(" not in configure_source
    assert "src/backends/direct2d/d2d_backend_configure.cpp" in cmake_source


def test_native_direct2d_opacity_layer_has_raii_contract():
    header_source = Path(
        "native/subtitle_renderer/src/backends/direct2d/d2d_opacity_layer.h"
    ).read_text(encoding="utf-8")
    implementation_source = Path(
        "native/subtitle_renderer/src/backends/direct2d/d2d_opacity_layer.cpp"
    ).read_text(encoding="utf-8")
    backend_source = Path(
        "native/subtitle_renderer/src/backends/direct2d/d2d_backend_render.cpp"
    ).read_text(encoding="utf-8")
    cmake_source = Path("native/subtitle_renderer/CMakeLists.txt").read_text(
        encoding="utf-8"
    )

    assert "class OpacityLayerScope" in header_source
    for operation in ("prepare(", "push()", "pop()", "prepared()"):
        assert operation in header_source
        assert f"OpacityLayerScope::{operation}" in implementation_source
    assert "class OpacityLayerScope" not in backend_source
    assert '#include "d2d_opacity_layer.h"' in backend_source
    assert "src/backends/direct2d/d2d_opacity_layer.cpp" in cmake_source
    assert "src/backends/direct2d/d2d_opacity_layer.h" in cmake_source


def test_native_direct2d_rendering_is_separate_lifecycle_stage():
    public_header = Path(
        "native/subtitle_renderer/src/backends/direct2d/d2d_backend.h"
    ).read_text(encoding="utf-8")
    backend_source = Path(
        "native/subtitle_renderer/src/backends/direct2d/d2d_backend.cpp"
    ).read_text(encoding="utf-8")
    configure_source = Path(
        "native/subtitle_renderer/src/backends/direct2d/d2d_backend_configure.cpp"
    ).read_text(encoding="utf-8")
    render_source = Path(
        "native/subtitle_renderer/src/backends/direct2d/d2d_backend_render.cpp"
    ).read_text(encoding="utf-8")
    cmake_source = Path("native/subtitle_renderer/CMakeLists.txt").read_text(
        encoding="utf-8"
    )

    assert "ProbeResult renderFrame(" in public_header
    assert "ProbeResult Direct2DGpuBackend::renderFrame(" in render_source
    assert "ProbeResult Direct2DGpuBackend::renderFrameInternal(" in render_source
    assert "NativePreviewResult Direct2DGpuBackend::presentFrame(" in render_source
    assert "void Direct2DGpuBackend::closeNativePreview(" in render_source
    for operation in (
        "Direct2DGpuBackend::renderFrame(",
        "Direct2DGpuBackend::renderFrameInternal(",
        "Direct2DGpuBackend::presentFrame(",
        "Direct2DGpuBackend::closeNativePreview(",
    ):
        assert operation not in backend_source
        assert operation not in configure_source
    assert "Direct2DGpuBackend::configure(" not in render_source
    assert '#include "d2d_backend_internal.h"' in render_source
    assert '#include "d2d_opacity_layer.h"' in render_source
    assert '#include "../signal_state.h"' in render_source
    assert "src/backends/direct2d/d2d_backend_render.cpp" in cmake_source
    for stage_dependency in (
        '"d2d_font_fallback.h"',
        '"d2d_geometry_resources.h"',
        '"d2d_opacity_layer.h"',
        '"d2d_paint_resources.h"',
        '"../signal_state.h"',
        '"../text_semantics.h"',
    ):
        assert stage_dependency not in backend_source


def test_native_render_model_breaks_protocol_backend_dependency_cycle():
    model_source = "\n".join(p.read_text(encoding="utf-8") for p in
                             Path("native/subtitle_renderer/src/model").glob("*.h"))
    backend_source = Path(
        "native/subtitle_renderer/src/backends/render_backend.h"
    ).read_text(encoding="utf-8")
    config_source = Path(
        "native/subtitle_renderer/src/protocol/render_config.h"
    ).read_text(encoding="utf-8")
    signal_source = Path(
        "native/subtitle_renderer/src/effects/signal_state.h"
    ).read_text(encoding="utf-8")
    cmake_source = Path("native/subtitle_renderer/CMakeLists.txt").read_text(
        encoding="utf-8"
    )

    for contract in (
        "struct BackendCaps",
        "struct ProbeResult",
        "struct TextStyle",
        "struct RenderScene",
        "struct BackendDiagnostics",
        "class BackendError",
    ):
        assert contract in model_source
        assert contract not in backend_source
    assert "class RenderBackend" in backend_source
    assert '#include "../model/render_scene.h"' in backend_source
    assert '#include "../model/text_line.h"' in config_source
    assert '#include "../model/text_style.h"' in signal_source
    assert "backends/" not in config_source
    for forbidden_dependency in (
        "commands/",
        "diagnostics/",
        "protocol/",
        "runtime/",
        "backends/",
    ):
        assert forbidden_dependency not in model_source
    assert "src/model/render_scene.h" in cmake_source


def test_native_qt_display_plan_hides_lane_and_section_algorithms():
    main_source = Path("native/subtitle_renderer/src/main.cpp").read_text(
        encoding="utf-8"
    )
    header_source = Path(
        "native/subtitle_renderer/src/backends/qt/qt_display_plan.h"
    ).read_text(encoding="utf-8")
    implementation_source = Path(
        "native/subtitle_renderer/src/backends/qt/qt_display_plan.cpp"
    ).read_text(encoding="utf-8")
    frame_renderer_source = Path(
        "native/subtitle_renderer/src/backends/qt/qt_frame_renderer.cpp"
    ).read_text(encoding="utf-8")
    cmake_source = Path("native/subtitle_renderer/CMakeLists.txt").read_text(
        encoding="utf-8"
    )

    public_declarations = {
        "lineText": "QString lineText(",
        "lineHasRoleLabels": "bool lineHasRoleLabels(",
        "lineStartMs": "int lineStartMs(",
        "lineEndMs": "int lineEndMs(",
        "visibleDisplayLines": "std::vector<DisplayLineRef> visibleDisplayLines(",
    }
    for operation, declaration in public_declarations.items():
        assert operation in header_source
        assert declaration not in main_source
    for private_rule in (
        "computeSectionIds(",
        "adjustSameLaneDisplayWindows(",
        "computeDisplayLines(",
        "effectiveLineProtectMs(",
    ):
        assert private_rule in implementation_source
        assert private_rule not in header_source
        assert private_rule not in main_source
    assert '#include "backends/qt/qt_display_plan.h"' not in main_source
    assert '#include "qt_display_plan.h"' in frame_renderer_source
    assert "protocol/json" not in implementation_source
    assert "runtime/" not in implementation_source
    assert "src/backends/qt/qt_display_plan.cpp" in cmake_source
    assert "src/backends/qt/qt_display_plan.h" in cmake_source


def test_native_qt_character_animation_hides_utopia_rules():
    main_source = Path("native/subtitle_renderer/src/main.cpp").read_text(
        encoding="utf-8"
    )
    header_source = Path(
        "native/subtitle_renderer/src/backends/qt/qt_character_animation.h"
    ).read_text(encoding="utf-8")
    implementation_source = Path(
        "native/subtitle_renderer/src/backends/qt/qt_character_animation.cpp"
    ).read_text(encoding="utf-8")
    projection_source = Path(
        "native/subtitle_renderer/src/backends/qt/gpu_scene_projection.cpp"
    ).read_text(encoding="utf-8")
    cmake_source = Path("native/subtitle_renderer/CMakeLists.txt").read_text(
        encoding="utf-8"
    )

    public_declarations = (
        "int charEndMs(",
        "std::vector<std::pair<int, int>> lineIntervals(",
        "double progressRatio(",
        "double characterFillRatio(",
        "int utopiaFollowingDoneTime(",
        "std::optional<LineCharTransition> lineCharTransitionContext(",
        "QTransform characterTransform(",
        "AnimationState transitionCharState(",
    )
    for declaration in public_declarations:
        assert declaration in header_source
        assert declaration not in main_source
    for private_rule in (
        "lineDisplayEndMs(",
        "nextValidCharIndex(",
        "isUtopiaWiping(",
        "utopiaWipeScale(",
        "utopiaKaraokeEnabled(",
    ):
        assert private_rule in implementation_source
        assert private_rule not in header_source
        assert private_rule not in main_source
    assert '#include "qt_display_plan.h"' in implementation_source
    assert "QPainter" not in implementation_source
    assert "runtime/" not in implementation_source
    assert '#include "backends/qt/qt_character_animation.h"' not in main_source
    assert '#include "qt_character_animation.h"' in projection_source
    assert "src/backends/qt/qt_character_animation.cpp" in cmake_source
    assert "src/backends/qt/qt_character_animation.h" in cmake_source


def test_native_qt_fill_brush_hides_image_cache_and_fill_rules():
    main_source = Path("native/subtitle_renderer/src/main.cpp").read_text(
        encoding="utf-8"
    )
    header_source = Path(
        "native/subtitle_renderer/src/backends/qt/qt_fill_brush.h"
    ).read_text(encoding="utf-8")
    implementation_source = Path(
        "native/subtitle_renderer/src/backends/qt/qt_fill_brush.cpp"
    ).read_text(encoding="utf-8")
    text_layer_source = Path(
        "native/subtitle_renderer/src/backends/qt/qt_text_layer.cpp"
    ).read_text(encoding="utf-8")
    cmake_source = Path("native/subtitle_renderer/CMakeLists.txt").read_text(
        encoding="utf-8"
    )

    assert "QBrush brushForFill(" in header_source
    assert "QBrush brushForFill(" not in main_source
    for private_rule in (
        "colorValue(",
        "validColor(",
        "imageFillCache(",
        "cachedFillImage(",
    ):
        assert private_rule in implementation_source
        assert private_rule not in header_source
        assert private_rule not in main_source
    assert "ImageFillCacheEntry" not in header_source
    assert "QFileInfo" not in header_source
    assert "QPainter" not in implementation_source
    assert "runtime/" not in implementation_source
    assert '#include "backends/qt/qt_fill_brush.h"' not in main_source
    assert '#include "qt_fill_brush.h"' in text_layer_source
    assert "src/backends/qt/qt_fill_brush.cpp" in cmake_source
    assert "src/backends/qt/qt_fill_brush.h" in cmake_source


def test_native_qt_font_factory_owns_font_selection_and_registration():
    main_source = Path("native/subtitle_renderer/src/main.cpp").read_text(
        encoding="utf-8"
    )
    header_source = Path(
        "native/subtitle_renderer/src/backends/qt/qt_font_factory.h"
    ).read_text(encoding="utf-8")
    implementation_source = Path(
        "native/subtitle_renderer/src/backends/qt/qt_font_factory.cpp"
    ).read_text(encoding="utf-8")
    glyph_run_source = Path(
        "native/subtitle_renderer/src/backends/qt/qt_glyph_run.cpp"
    ).read_text(encoding="utf-8")
    cmake_source = Path("native/subtitle_renderer/CMakeLists.txt").read_text(
        encoding="utf-8"
    )

    public_declarations = (
        "QFont buildLineFont(",
        "bool isEmojiText(",
        "QFont buildEmojiFont(",
        "QFont buildRubyFont(",
    )
    for declaration in public_declarations:
        assert declaration in header_source
        assert declaration not in main_source
    assert "QFontDatabase::addApplicationFont" in implementation_source
    assert "QFontDatabase" not in main_source
    assert "QPainter" not in implementation_source
    assert "runtime/" not in implementation_source
    assert '#include "backends/qt/qt_font_factory.h"' not in main_source
    assert '#include "qt_font_factory.h"' in glyph_run_source
    assert "src/backends/qt/qt_font_factory.cpp" in cmake_source
    assert "src/backends/qt/qt_font_factory.h" in cmake_source


def test_native_qt_style_metrics_hides_pen_and_glow_formulas():
    main_source = Path("native/subtitle_renderer/src/main.cpp").read_text(
        encoding="utf-8"
    )
    header_source = Path(
        "native/subtitle_renderer/src/backends/qt/qt_style_metrics.h"
    ).read_text(encoding="utf-8")
    implementation_source = Path(
        "native/subtitle_renderer/src/backends/qt/qt_style_metrics.cpp"
    ).read_text(encoding="utf-8")
    glyph_run_source = Path(
        "native/subtitle_renderer/src/backends/qt/qt_glyph_run.cpp"
    ).read_text(encoding="utf-8")
    cmake_source = Path("native/subtitle_renderer/CMakeLists.txt").read_text(
        encoding="utf-8"
    )

    public_declarations = (
        "double visualStrokeExtent(",
        "double visualStrokeExtentForWidths(",
        "int glowRadius(",
        "double glowExtentForWidths(",
        "double afterClipVerticalExtent(",
        "int scaledPx(",
        "int scaledSignedPx(",
        "double rubyScale(",
        "double rubyVisualPadding(",
    )
    for declaration in public_declarations:
        assert declaration in header_source
        assert declaration not in main_source
    for private_rule in (
        "strokePenWidth(",
        "stroke2PenWidth(",
        "glowPenWidth(",
        "glowPenWidthForWidths(",
        "glowExtent(",
    ):
        assert private_rule in implementation_source
        assert private_rule not in header_source
        assert private_rule not in main_source
    assert "QFont" not in implementation_source
    assert "QPainter" not in implementation_source
    assert "runtime/" not in implementation_source
    assert '#include "backends/qt/qt_style_metrics.h"' not in main_source
    assert '#include "qt_style_metrics.h"' in glyph_run_source
    assert "src/backends/qt/qt_style_metrics.cpp" in cmake_source
    assert "src/backends/qt/qt_style_metrics.h" in cmake_source


def test_native_qt_line_layout_exposes_one_pure_layout_operation():
    main_source = Path("native/subtitle_renderer/src/main.cpp").read_text(
        encoding="utf-8"
    )
    header_source = Path(
        "native/subtitle_renderer/src/backends/qt/qt_line_layout.h"
    ).read_text(encoding="utf-8")
    implementation_source = Path(
        "native/subtitle_renderer/src/backends/qt/qt_line_layout.cpp"
    ).read_text(encoding="utf-8")
    cached_layout_source = Path(
        "native/subtitle_renderer/src/backends/qt/qt_cached_line_layout.cpp"
    ).read_text(encoding="utf-8")
    cmake_source = Path("native/subtitle_renderer/CMakeLists.txt").read_text(
        encoding="utf-8"
    )

    assert "LineLayout layoutLine(" in header_source
    assert "LineLayout layoutLine(" not in main_source
    for private_rule in ("baselineYForLine(", "lineXForLine("):
        assert private_rule in implementation_source
        assert private_rule not in header_source
        assert private_rule not in main_source
    assert "cachedLayoutLine" not in implementation_source
    assert "QPainter" not in implementation_source
    assert "runtime/" not in implementation_source
    assert '#include "qt_display_plan.h"' in implementation_source
    assert '#include "qt_font_factory.h"' in implementation_source
    assert '#include "qt_style_metrics.h"' in implementation_source
    assert '#include "backends/qt/qt_line_layout.h"' not in main_source
    assert '#include "qt_line_layout.h"' in cached_layout_source
    assert "src/backends/qt/qt_line_layout.cpp" in cmake_source
    assert "src/backends/qt/qt_line_layout.h" in cmake_source


def test_native_checksum_rules_have_single_runtime_owner():
    main_source = Path("native/subtitle_renderer/src/main.cpp").read_text(
        encoding="utf-8"
    )
    header_source = Path(
        "native/subtitle_renderer/src/runtime/checksum.h"
    ).read_text(encoding="utf-8")
    implementation_source = Path(
        "native/subtitle_renderer/src/runtime/checksum.cpp"
    ).read_text(encoding="utf-8")
    frame_commands_source = Path(
        "native/subtitle_renderer/src/commands/gpu_frame_commands.cpp"
    ).read_text(encoding="utf-8")
    cmake_source = Path("native/subtitle_renderer/CMakeLists.txt").read_text(
        encoding="utf-8"
    )

    for declaration in (
        "std::uint64_t imageChecksum(",
        "std::uint64_t imageFullChecksum(",
        "std::uint64_t bytesChecksum(",
    ):
        assert declaration in header_source
        assert declaration in implementation_source
        assert declaration not in main_source
    assert "protocol/" not in implementation_source
    assert "backends/" not in implementation_source
    assert '#include "runtime/checksum.h"' not in main_source
    assert '#include "../runtime/checksum.h"' in frame_commands_source
    assert "src/runtime/checksum.cpp" in cmake_source
    assert "src/runtime/checksum.h" in cmake_source


def test_native_qt_render_cache_has_single_state_owner():
    main_source = Path("native/subtitle_renderer/src/main.cpp").read_text(
        encoding="utf-8"
    )
    header_source = Path(
        "native/subtitle_renderer/src/backends/qt/qt_render_cache.h"
    ).read_text(encoding="utf-8")
    implementation_source = Path(
        "native/subtitle_renderer/src/backends/qt/qt_render_cache.cpp"
    ).read_text(encoding="utf-8")
    frame_commands_source = Path(
        "native/subtitle_renderer/src/commands/qt_frame_commands.cpp"
    ).read_text(encoding="utf-8")
    cmake_source = Path("native/subtitle_renderer/CMakeLists.txt").read_text(
        encoding="utf-8"
    )

    for operation in (
        "clearGlowBitmapCache",
        "clearTextLayerCache",
        "clearLayoutCache",
        "glowBitmapCacheEnabled",
        "textLayerCacheEnabled",
        "fontCacheKey",
        "textStackStyleCacheKey",
        "lookupTextLayerCache",
        "storeTextLayerCache",
        "lookupLayoutCache",
        "storeLayoutCache",
        "cachedBlurImage",
        "glowBitmapCacheSize",
        "textLayerCacheSize",
        "layoutCacheSize",
    ):
        assert operation in header_source
    for private_state in (
        "glowBitmapCache()",
        "textLayerCache()",
        "layoutCache()",
        "layoutCacheGeneration()",
        "glowBitmapCacheMutex()",
        "kGlowBitmapCacheMax",
        "kTextLayerCacheMax",
        "kLayoutCacheMax",
    ):
        assert private_state in implementation_source
        assert private_state not in header_source
        assert private_state not in main_source
    assert "imageFullChecksum" in implementation_source
    assert "paintKaraokePath" not in implementation_source
    assert "brushForFill" not in implementation_source
    assert '#include "backends/qt/qt_render_cache.h"' not in main_source
    assert '#include "../backends/qt/qt_render_cache.h"' in frame_commands_source
    assert "QGraphicsBlurEffect" not in main_source
    assert "src/backends/qt/qt_render_cache.cpp" in cmake_source
    assert "src/backends/qt/qt_render_cache.h" in cmake_source


def test_native_cached_line_layout_hides_cache_key_and_bypass_policy():
    main_source = Path("native/subtitle_renderer/src/main.cpp").read_text(
        encoding="utf-8"
    )
    header_source = Path(
        "native/subtitle_renderer/src/backends/qt/qt_cached_line_layout.h"
    ).read_text(encoding="utf-8")
    implementation_source = Path(
        "native/subtitle_renderer/src/backends/qt/qt_cached_line_layout.cpp"
    ).read_text(encoding="utf-8")
    cmake_source = Path("native/subtitle_renderer/CMakeLists.txt").read_text(
        encoding="utf-8"
    )

    assert "LineLayout cachedLayoutLine(" in header_source
    assert "LineLayout cachedLayoutLine(" not in main_source
    for private_rule in (
        "timingLineLayoutTextKey(",
        "layoutLineCacheKey(",
        "lineHasRoleLabels(",
        "layout.lineStyle = nullptr",
        "layout.charStyles.clear()",
    ):
        assert private_rule in implementation_source
        assert private_rule not in header_source
    assert "layoutLineCacheKey(" not in main_source
    assert '#include "qt_line_layout.h"' in implementation_source
    assert '#include "qt_render_cache.h"' in implementation_source
    assert "QPainter" not in implementation_source
    assert '#include "backends/qt/qt_cached_line_layout.h"' not in main_source
    assert "src/backends/qt/qt_cached_line_layout.cpp" in cmake_source
    assert "src/backends/qt/qt_cached_line_layout.h" in cmake_source


def test_native_qt_clip_geometry_hides_ruby_aware_segment_model():
    main_source = Path("native/subtitle_renderer/src/main.cpp").read_text(
        encoding="utf-8"
    )
    header_source = Path(
        "native/subtitle_renderer/src/backends/qt/qt_clip_geometry.h"
    ).read_text(encoding="utf-8")
    implementation_source = Path(
        "native/subtitle_renderer/src/backends/qt/qt_clip_geometry.cpp"
    ).read_text(encoding="utf-8")
    cmake_source = Path("native/subtitle_renderer/CMakeLists.txt").read_text(
        encoding="utf-8"
    )

    public_declarations = (
        "QRegion afterClipRegion(",
        "std::optional<QRectF> afterClipRect(",
    )
    for declaration in public_declarations:
        assert declaration in header_source
        assert declaration not in main_source
    for private_rule in (
        "NativeFillSegment",
        "rubyForCharIndex(",
        "fillSegmentsForLine(",
        "fillClipBands(",
        "fillClipBand(",
        "afterClipBandsFromCharacterTiming(",
        "afterClipRectFromCharacterTiming(",
        "mergeBands(",
        "bandsToRegion(",
    ):
        assert private_rule in implementation_source
        assert private_rule not in header_source
        assert private_rule not in main_source
    assert "QPainter &" not in implementation_source
    assert "runtime/" not in implementation_source
    assert '#include "qt_character_animation.h"' in implementation_source
    assert '#include "qt_ruby_target.h"' in implementation_source
    assert '#include "qt_ruby_timing.h"' in implementation_source
    assert '#include "qt_style_metrics.h"' in implementation_source
    assert '#include "backends/qt/qt_clip_geometry.h"' not in main_source
    assert "src/backends/qt/qt_clip_geometry.cpp" in cmake_source
    assert "src/backends/qt/qt_clip_geometry.h" in cmake_source


def test_native_qt_text_layer_hides_low_level_glow_and_path_painting():
    main_source = Path("native/subtitle_renderer/src/main.cpp").read_text(encoding="utf-8")
    header_source = Path("native/subtitle_renderer/src/backends/qt/qt_text_layer.h").read_text(encoding="utf-8")
    implementation_source = Path("native/subtitle_renderer/src/backends/qt/qt_text_layer.cpp").read_text(encoding="utf-8")
    cmake_source = Path("native/subtitle_renderer/CMakeLists.txt").read_text(encoding="utf-8")

    for declaration in (
        "blitTransformedGlowLayerWithWidths(",
        "paintTextLayerStackWithWidths(",
        "buildTextLayerStackWithWidths(",
    ):
        assert declaration in header_source
    for private_rule in (
        "paintKaraokePathWithWidths(",
        "buildGlowLayerWithWidths(",
        "paintGlowPathWithWidths(",
    ):
        assert private_rule in implementation_source
        assert private_rule not in header_source
        assert private_rule not in main_source
    assert '#include "qt_fill_brush.h"' in implementation_source
    assert '#include "qt_render_cache.h"' in implementation_source
    assert '#include "qt_style_metrics.h"' in implementation_source
    assert "runtime/" not in implementation_source
    assert '#include "backends/qt/qt_text_layer.h"' not in main_source
    assert "src/backends/qt/qt_text_layer.cpp" in cmake_source
    assert "src/backends/qt/qt_text_layer.h" in cmake_source


def test_native_qt_cached_text_layer_owns_cache_policy():
    main_source = Path("native/subtitle_renderer/src/main.cpp").read_text(encoding="utf-8")
    header_source = Path("native/subtitle_renderer/src/backends/qt/qt_cached_text_layer.h").read_text(encoding="utf-8")
    implementation_source = Path("native/subtitle_renderer/src/backends/qt/qt_cached_text_layer.cpp").read_text(encoding="utf-8")
    cmake_source = Path("native/subtitle_renderer/CMakeLists.txt").read_text(encoding="utf-8")

    assert "paintCachedTextLayerStackWithWidths(" in header_source
    assert "void paintCachedTextLayerStackWithWidths(" not in main_source
    assert "mainTextLayerCacheKey(" not in main_source
    assert '#include "qt_render_cache.h"' in implementation_source
    assert '#include "qt_text_layer.h"' in implementation_source
    assert "runtime/" not in implementation_source
    assert '#include "backends/qt/qt_cached_text_layer.h"' not in main_source
    assert "src/backends/qt/qt_cached_text_layer.cpp" in cmake_source
    assert "src/backends/qt/qt_cached_text_layer.h" in cmake_source


def test_native_qt_glyph_run_exposes_only_line_painting():
    main_source = Path("native/subtitle_renderer/src/main.cpp").read_text(encoding="utf-8")
    types_source = Path("native/subtitle_renderer/src/backends/qt/qt_render_types.h").read_text(encoding="utf-8")
    header_source = Path("native/subtitle_renderer/src/backends/qt/qt_glyph_run.h").read_text(encoding="utf-8")
    implementation_source = Path("native/subtitle_renderer/src/backends/qt/qt_glyph_run.cpp").read_text(encoding="utf-8")
    cmake_source = Path("native/subtitle_renderer/CMakeLists.txt").read_text(encoding="utf-8")

    assert "paintGlyphRunTextLayers(" in header_source
    for private_rule in (
        "GlyphRunRef",
        "layoutCharStyle(",
        "layoutCharFont(",
        "glyphRunVisualSignature(",
        "glyphRunsForLayout(",
        "glyphRunPath(",
        "glyphRunRect(",
        "glyphRunTextLayerCacheKey(",
        "paintGlyphRunTextLayer(",
    ):
        assert private_rule in implementation_source
        assert private_rule not in header_source
        assert private_rule not in main_source
    assert "GlyphRunRef" not in types_source
    assert '#include "qt_cached_text_layer.h"' in implementation_source
    assert "runtime/" not in implementation_source
    assert '#include "backends/qt/qt_glyph_run.h"' not in main_source
    assert "src/backends/qt/qt_glyph_run.cpp" in cmake_source
    assert "src/backends/qt/qt_glyph_run.h" in cmake_source


def test_native_qt_cached_ruby_layer_hides_build_and_key_details():
    main_source = Path("native/subtitle_renderer/src/main.cpp").read_text(encoding="utf-8")
    header_source = Path("native/subtitle_renderer/src/backends/qt/qt_cached_ruby_layer.h").read_text(encoding="utf-8")
    implementation_source = Path("native/subtitle_renderer/src/backends/qt/qt_cached_ruby_layer.cpp").read_text(encoding="utf-8")
    cmake_source = Path("native/subtitle_renderer/CMakeLists.txt").read_text(encoding="utf-8")

    assert "cachedRubyTextLayer(" in header_source
    for private_rule in ("buildRubyTextLayer(", "rubyTextLayerCacheKey("):
        assert private_rule in implementation_source
        assert private_rule not in header_source
        assert private_rule not in main_source
    for dependency in (
        '#include "qt_render_cache.h"',
        '#include "qt_ruby_layout.h"',
        '#include "qt_text_layer.h"',
    ):
        assert dependency in implementation_source
    assert "runtime/" not in implementation_source
    assert "src/backends/qt/qt_cached_ruby_layer.cpp" in cmake_source
    assert "src/backends/qt/qt_cached_ruby_layer.h" in cmake_source


def test_native_qt_ruby_painter_consumes_diagnostics_not_raw_timing():
    main_source = Path("native/subtitle_renderer/src/main.cpp").read_text(encoding="utf-8")
    header_source = Path("native/subtitle_renderer/src/backends/qt/qt_ruby_painter.h").read_text(encoding="utf-8")
    implementation_source = Path("native/subtitle_renderer/src/backends/qt/qt_ruby_painter.cpp").read_text(encoding="utf-8")
    cmake_source = Path("native/subtitle_renderer/CMakeLists.txt").read_text(encoding="utf-8")

    assert "paintRubyDiagnostics(" in header_source
    assert "void paintRubyDiagnostics(" not in main_source
    assert '#include "qt_cached_ruby_layer.h"' in implementation_source
    assert "RubyAnnotation" not in implementation_source
    assert "TimingLine" not in implementation_source
    assert "rubyTargetIndices" not in implementation_source
    assert "rubyProgressRatio" not in implementation_source
    assert "runtime/" not in implementation_source
    assert '#include "backends/qt/qt_ruby_painter.h"' not in main_source
    assert "qt_cached_ruby_layer.h" not in main_source
    assert "src/backends/qt/qt_ruby_painter.cpp" in cmake_source
    assert "src/backends/qt/qt_ruby_painter.h" in cmake_source


def test_native_qt_transformed_text_hides_fill_and_glow_composition():
    main_source = Path("native/subtitle_renderer/src/main.cpp").read_text(encoding="utf-8")
    header_source = Path("native/subtitle_renderer/src/backends/qt/qt_transformed_text.h").read_text(encoding="utf-8")
    implementation_source = Path("native/subtitle_renderer/src/backends/qt/qt_transformed_text.cpp").read_text(encoding="utf-8")
    cmake_source = Path("native/subtitle_renderer/CMakeLists.txt").read_text(encoding="utf-8")

    assert "paintTransformedTextStack(" in header_source
    assert "paintRubyTransformedStack(" in header_source
    assert "paintTransformedTextStackWithFills(" in implementation_source
    assert "paintTransformedTextStackWithFills(" not in header_source
    assert "paintTransformedTextStackWithFills(" not in main_source
    assert '#include "qt_render_cache.h"' in implementation_source
    assert '#include "qt_text_layer.h"' in implementation_source
    assert "runtime/" not in implementation_source
    assert '#include "backends/qt/qt_transformed_text.h"' not in main_source
    assert "qt_text_layer.h" not in main_source
    assert "src/backends/qt/qt_transformed_text.cpp" in cmake_source
    assert "src/backends/qt/qt_transformed_text.h" in cmake_source


def test_native_qt_utopia_painter_hides_specialized_unit_iteration():
    main_source = Path("native/subtitle_renderer/src/main.cpp").read_text(encoding="utf-8")
    header_source = Path("native/subtitle_renderer/src/backends/qt/qt_utopia_painter.h").read_text(encoding="utf-8")
    implementation_source = Path("native/subtitle_renderer/src/backends/qt/qt_utopia_painter.cpp").read_text(encoding="utf-8")
    cmake_source = Path("native/subtitle_renderer/CMakeLists.txt").read_text(encoding="utf-8")

    assert "paintRubyUtopiaText(" in header_source
    assert "paintUtopiaMainText(" in header_source
    assert "void paintRubyUtopiaText(" not in main_source
    assert "void paintUtopiaMainText(" not in main_source
    for dependency in (
        '#include "qt_character_animation.h"',
        '#include "qt_ruby_layout.h"',
        '#include "qt_ruby_target.h"',
        '#include "qt_ruby_timing.h"',
        '#include "qt_ruby_wipe.h"',
        '#include "qt_transformed_text.h"',
    ):
        assert dependency in implementation_source
    assert "runtime/" not in implementation_source
    assert '#include "backends/qt/qt_utopia_painter.h"' not in main_source
    assert "qt_transformed_text.h" not in main_source
    assert "src/backends/qt/qt_utopia_painter.cpp" in cmake_source
    assert "src/backends/qt/qt_utopia_painter.h" in cmake_source


def test_native_qt_line_painter_is_the_cpu_line_composition_boundary():
    main_source = Path("native/subtitle_renderer/src/main.cpp").read_text(encoding="utf-8")
    header_source = Path("native/subtitle_renderer/src/backends/qt/qt_line_painter.h").read_text(encoding="utf-8")
    implementation_source = Path("native/subtitle_renderer/src/backends/qt/qt_line_painter.cpp").read_text(encoding="utf-8")
    cmake_source = Path("native/subtitle_renderer/CMakeLists.txt").read_text(encoding="utf-8")

    assert "void paintLine(" in header_source
    assert "void paintLine(" not in main_source
    for dependency in (
        '#include "qt_cached_line_layout.h"',
        '#include "qt_character_animation.h"',
        '#include "qt_clip_geometry.h"',
        '#include "qt_glyph_run.h"',
        '#include "qt_ruby_diagnostics.h"',
        '#include "qt_ruby_painter.h"',
        '#include "qt_utopia_painter.h"',
    ):
        assert dependency in implementation_source
    for hidden_dependency in (
        "qt_cached_line_layout.h",
        "qt_clip_geometry.h",
        "qt_glyph_run.h",
        "qt_ruby_diagnostics.h",
        "qt_ruby_painter.h",
        "qt_utopia_painter.h",
    ):
        assert hidden_dependency not in main_source
    assert "runtime/" not in implementation_source
    assert '#include "backends/qt/qt_line_painter.h"' not in main_source
    assert "src/backends/qt/qt_line_painter.cpp" in cmake_source
    assert "src/backends/qt/qt_line_painter.h" in cmake_source


def test_native_qt_frame_renderer_owns_the_cpu_frame_loop():
    main_source = Path("native/subtitle_renderer/src/main.cpp").read_text(encoding="utf-8")
    header_source = Path("native/subtitle_renderer/src/backends/qt/qt_frame_renderer.h").read_text(encoding="utf-8")
    implementation_source = Path("native/subtitle_renderer/src/backends/qt/qt_frame_renderer.cpp").read_text(encoding="utf-8")
    frame_commands_source = Path(
        "native/subtitle_renderer/src/commands/qt_frame_commands.cpp"
    ).read_text(encoding="utf-8")
    cmake_source = Path("native/subtitle_renderer/CMakeLists.txt").read_text(encoding="utf-8")

    assert "RenderResult renderFrame(" in header_source
    assert "RenderResult renderFrame(" not in main_source
    assert '#include "qt_display_plan.h"' in implementation_source
    assert '#include "qt_line_painter.h"' in implementation_source
    assert "QPainter painter" in implementation_source
    assert "visibleDisplayLines(" in implementation_source
    assert "paintLine(" in implementation_source
    assert "runtime/" not in implementation_source
    assert '#include "backends/qt/qt_frame_renderer.h"' not in main_source
    assert '#include "../backends/qt/qt_frame_renderer.h"' in frame_commands_source
    assert "qt_line_painter.h" not in main_source
    assert "src/backends/qt/qt_frame_renderer.cpp" in cmake_source
    assert "src/backends/qt/qt_frame_renderer.h" in cmake_source


def test_native_gpu_scene_projection_hides_style_and_layout_mapping():
    main_source = Path("native/subtitle_renderer/src/main.cpp").read_text(
        encoding="utf-8"
    )
    header_source = Path(
        "native/subtitle_renderer/src/backends/qt/gpu_scene_projection.h"
    ).read_text(encoding="utf-8")
    implementation_source = Path(
        "native/subtitle_renderer/src/backends/qt/gpu_scene_projection.cpp"
    ).read_text(encoding="utf-8")
    lifecycle_commands_source = Path(
        "native/subtitle_renderer/src/commands/gpu_lifecycle_commands.cpp"
    ).read_text(encoding="utf-8")
    cmake_source = Path("native/subtitle_renderer/CMakeLists.txt").read_text(
        encoding="utf-8"
    )

    assert "RenderScene gpuSceneFromConfig(" in header_source
    assert "RenderScene gpuSceneFromConfig(" not in main_source
    projected_source = "\n".join(p.read_text(encoding="utf-8") for p in
                                 Path("native/subtitle_renderer/src/scene").glob("*.cpp"))
    for private_rule in (
        "projectColor(",
        "projectPaint(",
        "applyResolvedStyle(",
        "alignmentIndexForLane(",
        "applyLineLayout(",
    ):
        assert private_rule in projected_source
        assert private_rule in implementation_source
        assert private_rule not in header_source
        assert private_rule not in main_source
    assert '"qt_font_factory.h"' not in projected_source
    assert '"qt_ruby_timing.h"' not in projected_source
    assert "RenderRuntime" not in implementation_source
    assert "SharedFrameRing" not in implementation_source
    assert '#include "backends/qt/gpu_scene_projection.h"' not in main_source
    assert (
        '#include "../backends/qt/gpu_scene_projection.h"'
        in lifecycle_commands_source
    )
    assert "src/backends/qt/gpu_scene_projection.cpp" in cmake_source
    assert "src/backends/qt/gpu_scene_projection.h" in cmake_source


def test_native_qt_frame_diagnostics_json_hides_cache_serialization():
    main_source = Path("native/subtitle_renderer/src/main.cpp").read_text(
        encoding="utf-8"
    )
    header_source = Path(
        "native/subtitle_renderer/src/diagnostics/qt_frame_diagnostics_json.h"
    ).read_text(encoding="utf-8")
    implementation_source = Path(
        "native/subtitle_renderer/src/diagnostics/qt_frame_diagnostics_json.cpp"
    ).read_text(encoding="utf-8")
    frame_commands_source = Path(
        "native/subtitle_renderer/src/commands/qt_frame_commands.cpp"
    ).read_text(encoding="utf-8")
    cmake_source = Path("native/subtitle_renderer/CMakeLists.txt").read_text(
        encoding="utf-8"
    )

    assert "void appendQtFrameDiagnostics(" in header_source
    assert "void appendQtFrameDiagnostics(" not in main_source
    for field in (
        "glow_cache_recent_misses",
        "line_diagnostics",
        "ruby_diagnostics",
    ):
        assert field in implementation_source
        assert field not in header_source
        assert field not in main_source
    assert "RenderRuntime" not in implementation_source
    assert "RenderConfig" not in implementation_source
    assert '#include "diagnostics/qt_frame_diagnostics_json.h"' not in main_source
    assert (
        '#include "../diagnostics/qt_frame_diagnostics_json.h"'
        in frame_commands_source
    )
    assert "src/diagnostics/qt_frame_diagnostics_json.cpp" in cmake_source
    assert "src/diagnostics/qt_frame_diagnostics_json.h" in cmake_source


def test_native_gpu_diagnostics_json_hides_backend_serialization():
    main_source = Path("native/subtitle_renderer/src/main.cpp").read_text(
        encoding="utf-8"
    )
    header_source = Path(
        "native/subtitle_renderer/src/diagnostics/gpu_diagnostics_json.h"
    ).read_text(encoding="utf-8")
    implementation_source = Path(
        "native/subtitle_renderer/src/diagnostics/gpu_diagnostics_json.cpp"
    ).read_text(encoding="utf-8")
    lifecycle_commands_source = Path(
        "native/subtitle_renderer/src/commands/gpu_lifecycle_commands.cpp"
    ).read_text(encoding="utf-8")
    cmake_source = Path("native/subtitle_renderer/CMakeLists.txt").read_text(
        encoding="utf-8"
    )

    assert "void appendGpuDiagnostics(" in header_source
    assert "void appendGpuFrameDiagnostics(" in header_source
    assert "QJsonObject backendCapsJson(" in header_source
    assert "void appendGpuDiagnostics(" not in main_source
    assert "void appendGpuFrameDiagnostics(" not in main_source
    assert "QJsonObject backendCapsJson(" not in main_source
    for field in (
        "estimated_cache_bytes",
        "realization_prewarm_create_p95_ms",
        "end_draw_frame_layers_count",
        "dedicated_video_memory",
    ):
        assert field in implementation_source
        assert field not in header_source
        assert field not in main_source
    assert "RenderRuntime" not in implementation_source
    assert "RenderConfig" not in implementation_source
    assert '#include "diagnostics/gpu_diagnostics_json.h"' not in main_source
    assert (
        '#include "../diagnostics/gpu_diagnostics_json.h"'
        in lifecycle_commands_source
    )
    assert "src/diagnostics/gpu_diagnostics_json.cpp" in cmake_source
    assert "src/diagnostics/gpu_diagnostics_json.h" in cmake_source


def test_native_shared_frame_metadata_has_one_json_owner():
    main_source = Path("native/subtitle_renderer/src/main.cpp").read_text(
        encoding="utf-8"
    )
    range_commands_source = Path(
        "native/subtitle_renderer/src/commands/qt_range_commands.cpp"
    ).read_text(encoding="utf-8")
    gpu_frame_commands_source = Path(
        "native/subtitle_renderer/src/commands/gpu_frame_commands.cpp"
    ).read_text(encoding="utf-8")
    header_source = Path(
        "native/subtitle_renderer/src/diagnostics/shared_frame_metadata_json.h"
    ).read_text(encoding="utf-8")
    implementation_source = Path(
        "native/subtitle_renderer/src/diagnostics/shared_frame_metadata_json.cpp"
    ).read_text(encoding="utf-8")
    cmake_source = Path("native/subtitle_renderer/CMakeLists.txt").read_text(
        encoding="utf-8"
    )

    assert "void appendSharedFrameMetadata(" in header_source
    for field in (
        "slot_offset",
        "payload_offset",
        "payload_bytes",
        "pixel_format",
    ):
        assert field in implementation_source
        assert field not in header_source
        assert field not in main_source
        assert field not in range_commands_source
    assert "RenderRuntime" not in implementation_source
    assert "RenderConfig" not in implementation_source
    assert "appendSharedFrameMetadata(out, ring, slotIndex)" not in main_source
    assert (
        "appendSharedFrameMetadata(out, ring, slotIndex)"
        in gpu_frame_commands_source
    )
    assert (
        "appendSharedFrameMetadata(frame, ring, slotIndex)"
        in range_commands_source
    )
    assert "src/diagnostics/shared_frame_metadata_json.cpp" in cmake_source
    assert "src/diagnostics/shared_frame_metadata_json.h" in cmake_source


def test_native_shared_frame_transport_hides_runtime_writes():
    main_source = Path("native/subtitle_renderer/src/main.cpp").read_text(
        encoding="utf-8"
    )
    header_source = Path(
        "native/subtitle_renderer/src/runtime/shared_frame_transport.h"
    ).read_text(encoding="utf-8")
    implementation_source = Path(
        "native/subtitle_renderer/src/runtime/shared_frame_transport.cpp"
    ).read_text(encoding="utf-8")
    frame_commands_source = Path(
        "native/subtitle_renderer/src/commands/gpu_frame_commands.cpp"
    ).read_text(encoding="utf-8")
    cmake_source = Path("native/subtitle_renderer/CMakeLists.txt").read_text(
        encoding="utf-8"
    )

    for operation in (
        "ensureSharedFrameRing(",
        "writeSharedRgbaSlot(",
        "writeSharedPackedRgbaSlot(",
        "writeSharedBandSlot(",
    ):
        assert operation in header_source
        assert f"bool {operation}" not in main_source
        assert f"runtime->{operation}" in implementation_source
    assert "QJsonObject" not in implementation_source
    assert "RenderBackend" not in implementation_source
    assert "protocol/" not in implementation_source
    assert '#include "runtime/shared_frame_transport.h"' not in main_source
    assert (
        '#include "../runtime/shared_frame_transport.h"'
        in frame_commands_source
    )
    assert "src/runtime/shared_frame_transport.cpp" in cmake_source
    assert "src/runtime/shared_frame_transport.h" in cmake_source


def test_native_qt_frame_commands_own_single_frame_request_flow():
    main_source = Path("native/subtitle_renderer/src/main.cpp").read_text(
        encoding="utf-8"
    )
    header_source = Path(
        "native/subtitle_renderer/src/commands/qt_frame_commands.h"
    ).read_text(encoding="utf-8")
    implementation_source = Path(
        "native/subtitle_renderer/src/commands/qt_frame_commands.cpp"
    ).read_text(encoding="utf-8")
    router_source = Path(
        "native/subtitle_renderer/src/commands/command_router.cpp"
    ).read_text(encoding="utf-8")
    cmake_source = Path("native/subtitle_renderer/CMakeLists.txt").read_text(
        encoding="utf-8"
    )

    for operation in (
        "handleConfigure(",
        "handleRenderFrame(",
        "handleRenderFrameStats(",
    ):
        assert operation in header_source
        assert f"QJsonObject {operation}" not in main_source
    assert "output_path is required for native smoke render" in implementation_source
    assert "output_path is required for native smoke render" not in main_source
    assert "RenderRuntime" not in implementation_source
    assert "Direct2D" not in implementation_source
    assert '#include "commands/qt_frame_commands.h"' not in main_source
    assert '#include "qt_frame_commands.h"' in router_source
    assert "src/commands/qt_frame_commands.cpp" in cmake_source
    assert "src/commands/qt_frame_commands.h" in cmake_source


def test_native_command_router_hides_session_state_and_dispatch_table():
    main_source = Path("native/subtitle_renderer/src/main.cpp").read_text(
        encoding="utf-8"
    )
    header_source = Path(
        "native/subtitle_renderer/src/commands/command_router.h"
    ).read_text(encoding="utf-8")
    implementation_source = Path(
        "native/subtitle_renderer/src/commands/command_router.cpp"
    ).read_text(encoding="utf-8")
    cmake_source = Path("native/subtitle_renderer/CMakeLists.txt").read_text(
        encoding="utf-8"
    )

    assert "class CommandRouter" in header_source
    assert "CommandDispatchResult dispatch(" in header_source
    assert "struct Impl;" in header_source
    assert "RenderConfig" not in header_source
    assert "RenderRuntime" not in header_source
    assert "switch (commandFromName(commandName))" in implementation_source
    assert "std::optional<RenderConfig> config" in implementation_source
    assert "RenderRuntime runtime" in implementation_source
    assert "switch (" not in main_source
    assert "RenderConfig" not in main_source
    assert "RenderRuntime" not in main_source
    assert "handleRenderGpuFrame" not in main_source
    assert "router.dispatch(*request)" in main_source
    assert "router.shutdown()" in main_source
    assert '#include "commands/command_router.h"' in main_source
    assert "src/commands/command_router.cpp" in cmake_source
    assert "src/commands/command_router.h" in cmake_source


def test_native_gpu_probe_commands_hide_probe_transport_flow():
    main_source = Path("native/subtitle_renderer/src/main.cpp").read_text(
        encoding="utf-8"
    )
    header_source = Path(
        "native/subtitle_renderer/src/commands/gpu_probe_commands.h"
    ).read_text(encoding="utf-8")
    implementation_source = Path(
        "native/subtitle_renderer/src/commands/gpu_probe_commands.cpp"
    ).read_text(encoding="utf-8")
    router_source = Path(
        "native/subtitle_renderer/src/commands/command_router.cpp"
    ).read_text(encoding="utf-8")
    cmake_source = Path("native/subtitle_renderer/CMakeLists.txt").read_text(
        encoding="utf-8"
    )

    assert "handleBackendInfo(" in header_source
    assert "handleRenderProbe(" in header_source
    assert "QJsonObject handleBackendInfo(" not in main_source
    assert "QJsonObject handleRenderProbe(" not in main_source
    assert "render probe dimensions must be within 1..8192" in implementation_source
    assert "render probe dimensions must be within 1..8192" not in main_source
    assert "gpuSceneFromConfig" not in implementation_source
    assert "GpuPreviewWorkerPool" not in implementation_source
    assert '#include "commands/gpu_probe_commands.h"' not in main_source
    assert '#include "gpu_probe_commands.h"' in router_source
    assert "src/commands/gpu_probe_commands.cpp" in cmake_source
    assert "src/commands/gpu_probe_commands.h" in cmake_source


def test_native_gpu_lifecycle_commands_own_configuration_state():
    main_source = Path("native/subtitle_renderer/src/main.cpp").read_text(
        encoding="utf-8"
    )
    header_source = Path(
        "native/subtitle_renderer/src/commands/gpu_lifecycle_commands.h"
    ).read_text(encoding="utf-8")
    implementation_source = Path(
        "native/subtitle_renderer/src/commands/gpu_lifecycle_commands.cpp"
    ).read_text(encoding="utf-8")
    runtime_source = Path(
        "native/subtitle_renderer/src/runtime/gpu_backend_runtime.cpp"
    ).read_text(encoding="utf-8")
    router_source = Path(
        "native/subtitle_renderer/src/commands/command_router.cpp"
    ).read_text(encoding="utf-8")
    cmake_source = Path("native/subtitle_renderer/CMakeLists.txt").read_text(
        encoding="utf-8"
    )

    for operation in (
        "handleConfigureGpu(",
        "handleResizeGpuTarget(",
        "handleGpuDiagnostics(",
        "handleCloseGpuPreview(",
    ):
        assert operation in header_source
        assert f"QJsonObject {operation}" not in main_source
        assert f"QJsonObject {operation}" in implementation_source
    for runtime_detail in (
        "hardwarePreviewPoolCache",
        "warpPreviewPoolCache",
    ):
        assert runtime_detail in runtime_source
        assert runtime_detail not in header_source
        assert runtime_detail not in main_source
    for private_detail in (
        "target_cache_hit",
        "realization_capacity",
    ):
        assert private_detail in implementation_source
        assert private_detail not in header_source
        assert private_detail not in main_source
    assert "writeSharedRgbaSlot" not in implementation_source
    assert "QIODevice" not in implementation_source
    assert '#include "commands/gpu_lifecycle_commands.h"' not in main_source
    assert '#include "gpu_lifecycle_commands.h"' in router_source
    assert "src/commands/gpu_lifecycle_commands.cpp" in cmake_source
    assert "src/commands/gpu_lifecycle_commands.h" in cmake_source


def test_native_gpu_frame_commands_hide_hot_path_transport_details():
    main_source = Path("native/subtitle_renderer/src/main.cpp").read_text(
        encoding="utf-8"
    )
    header_source = Path(
        "native/subtitle_renderer/src/commands/gpu_frame_commands.h"
    ).read_text(encoding="utf-8")
    implementation_source = Path(
        "native/subtitle_renderer/src/commands/gpu_frame_commands.cpp"
    ).read_text(encoding="utf-8")
    router_source = Path(
        "native/subtitle_renderer/src/commands/command_router.cpp"
    ).read_text(encoding="utf-8")
    cmake_source = Path("native/subtitle_renderer/CMakeLists.txt").read_text(
        encoding="utf-8"
    )

    assert "handleRenderGpuFrame(" in header_source
    assert "handlePresentGpuFrame(" in header_source
    assert "std::optional<QJsonObject> handleRenderGpuFrame(" not in main_source
    assert "QJsonObject handlePresentGpuFrame(" not in main_source
    for private_rule in (
        "renderGpuFrameWithBackend(",
        "generationCancelled(",
        "defaultSharedMemoryKey(",
    ):
        assert private_rule in implementation_source
        assert private_rule not in header_source
        assert private_rule not in main_source
    for private_detail in (
        "native_pack_ms",
        "slot_count",
        "parent_hwnd",
        "direct_composition",
    ):
        assert private_detail in implementation_source
        assert private_detail not in header_source
        assert private_detail not in main_source
    assert "gpuSceneFromConfig" not in implementation_source
    assert "Direct2DGpuBackend" not in implementation_source
    assert '#include "commands/gpu_frame_commands.h"' not in main_source
    assert '#include "gpu_frame_commands.h"' in router_source
    assert "src/commands/gpu_frame_commands.cpp" in cmake_source
    assert "src/commands/gpu_frame_commands.h" in cmake_source


def test_native_qt_range_commands_hide_parallel_render_flow():
    main_source = Path("native/subtitle_renderer/src/main.cpp").read_text(
        encoding="utf-8"
    )
    header_source = Path(
        "native/subtitle_renderer/src/commands/qt_range_commands.h"
    ).read_text(encoding="utf-8")
    implementation_source = Path(
        "native/subtitle_renderer/src/commands/qt_range_commands.cpp"
    ).read_text(encoding="utf-8")
    router_source = Path(
        "native/subtitle_renderer/src/commands/command_router.cpp"
    ).read_text(encoding="utf-8")
    cmake_source = Path("native/subtitle_renderer/CMakeLists.txt").read_text(
        encoding="utf-8"
    )

    assert "handleRenderRangeStats(" in header_source
    assert "handleRenderRange(" in header_source
    assert "QJsonObject handleRenderRangeStats(" not in main_source
    assert "QJsonObject handleRenderRange(" not in main_source
    for private_rule in (
        "rangeTimestampsFromRequest(",
        "rangeWorkerCountFromRequest(",
        "launchRenderRangeJob(",
        "writeSharedFrameSlot(",
    ):
        assert private_rule in implementation_source
        assert private_rule not in header_source
        assert private_rule not in main_source
    assert "Direct2D" not in implementation_source
    assert "gpuSceneFromConfig" not in implementation_source
    assert '#include "commands/qt_range_commands.h"' not in main_source
    assert '#include "qt_range_commands.h"' in router_source
    assert "src/commands/qt_range_commands.cpp" in cmake_source
    assert "src/commands/qt_range_commands.h" in cmake_source


def test_native_qt_ruby_target_hides_text_matching_and_disambiguation():
    main_source = Path("native/subtitle_renderer/src/main.cpp").read_text(
        encoding="utf-8"
    )
    header_source = Path(
        "native/subtitle_renderer/src/backends/qt/qt_ruby_target.h"
    ).read_text(encoding="utf-8")
    implementation_source = Path(
        "native/subtitle_renderer/src/backends/qt/qt_ruby_target.cpp"
    ).read_text(encoding="utf-8")
    projection_source = Path(
        "native/subtitle_renderer/src/backends/qt/gpu_scene_projection.cpp"
    ).read_text(encoding="utf-8")
    cmake_source = Path("native/subtitle_renderer/CMakeLists.txt").read_text(
        encoding="utf-8"
    )

    public_declarations = (
        "rubyTargetIndices(",
        "effectiveRubyForTarget(",
        "rubyTargetXRange(",
        "rubyGroupForCharIndex(",
    )
    for declaration in public_declarations:
        assert declaration in header_source
    for private_rule in (
        "rubyTimeIndices(",
        "lineFullText(",
        "textSpanIndices(",
        "findRubyTextSpan(",
    ):
        assert private_rule in implementation_source
        assert private_rule not in header_source
        assert private_rule not in main_source
    assert "QPainter" not in implementation_source
    assert "runtime/" not in implementation_source
    assert '#include "backends/qt/qt_ruby_target.h"' not in main_source
    assert '#include "qt_ruby_target.h"' in projection_source
    assert "src/backends/qt/qt_ruby_target.cpp" in cmake_source
    assert "src/backends/qt/qt_ruby_target.h" in cmake_source


def test_native_qt_ruby_timing_hides_interval_compatibility_rules():
    main_source = Path("native/subtitle_renderer/src/main.cpp").read_text(
        encoding="utf-8"
    )
    header_source = Path(
        "native/subtitle_renderer/src/backends/qt/qt_ruby_timing.h"
    ).read_text(encoding="utf-8")
    implementation_source = Path(
        "native/subtitle_renderer/src/backends/qt/qt_ruby_timing.cpp"
    ).read_text(encoding="utf-8")
    ruby_layout_header = Path(
        "native/subtitle_renderer/src/backends/qt/qt_ruby_layout.h"
    ).read_text(encoding="utf-8")
    cmake_source = Path("native/subtitle_renderer/CMakeLists.txt").read_text(
        encoding="utf-8"
    )

    for declaration in (
        "rubyReadingUnits(",
        "rubyUtopiaVisualUnits(",
        "rubyUtopiaReadingUnitsAndIntervals(",
        "rubyProgressRatio(",
    ):
        assert declaration in header_source
    for private_rule in (
        "rubyReadingBoundaries(",
        "rubyReadingIntervals(",
        "rubyProgressPartsAndIntervals(",
    ):
        assert private_rule in implementation_source
        assert private_rule not in header_source
        assert private_rule not in main_source
    assert "QPainter" not in implementation_source
    assert "runtime/" not in implementation_source
    assert '#include "backends/qt/qt_ruby_timing.h"' not in main_source
    assert '#include "qt_ruby_timing.h"' in ruby_layout_header
    assert "src/backends/qt/qt_ruby_timing.cpp" in cmake_source
    assert "src/backends/qt/qt_ruby_timing.h" in cmake_source


def test_native_qt_ruby_wipe_exposes_projection_not_interpolation_details():
    main_source = Path("native/subtitle_renderer/src/main.cpp").read_text(
        encoding="utf-8"
    )
    header_source = Path(
        "native/subtitle_renderer/src/backends/qt/qt_ruby_wipe.h"
    ).read_text(encoding="utf-8")
    implementation_source = Path(
        "native/subtitle_renderer/src/backends/qt/qt_ruby_wipe.cpp"
    ).read_text(encoding="utf-8")
    projection_source = Path(
        "native/subtitle_renderer/src/backends/qt/gpu_scene_projection.cpp"
    ).read_text(encoding="utf-8")
    cmake_source = Path("native/subtitle_renderer/CMakeLists.txt").read_text(
        encoding="utf-8"
    )

    assert "utopiaWipeWindowForIndex(" in header_source
    assert "applyRubyMainWipeProjection(" in header_source
    for private_rule in (
        "isUtopiaGroupMarker(",
        "rubyMainWipeIntervals(",
        "rubyMainProgressTimeAtRatio(",
        "rubyMainUsesBaseTiming(",
        "applyRubyMainWipePoints(",
    ):
        assert private_rule in implementation_source
        assert private_rule not in header_source
        assert private_rule not in main_source
    assert "QPainter" not in implementation_source
    assert "runtime/" not in implementation_source
    assert '#include "backends/qt/qt_ruby_wipe.h"' not in main_source
    assert '#include "qt_ruby_wipe.h"' in projection_source
    assert "src/backends/qt/qt_ruby_wipe.cpp" in cmake_source
    assert "src/backends/qt/qt_ruby_wipe.h" in cmake_source


def test_native_qt_ruby_layout_depends_only_on_timing_and_render_types():
    main_source = Path("native/subtitle_renderer/src/main.cpp").read_text(
        encoding="utf-8"
    )
    header_source = Path(
        "native/subtitle_renderer/src/backends/qt/qt_ruby_layout.h"
    ).read_text(encoding="utf-8")
    implementation_source = Path(
        "native/subtitle_renderer/src/backends/qt/qt_ruby_layout.cpp"
    ).read_text(encoding="utf-8")
    cmake_source = Path("native/subtitle_renderer/CMakeLists.txt").read_text(
        encoding="utf-8"
    )

    for declaration in (
        "double rubyLayoutWidth(",
        "QPainterPath rubyTextPath(",
        "std::vector<RubyUnitLayout> rubyUnitLayouts(",
    ):
        assert declaration in header_source
        assert declaration not in main_source
    assert '#include "qt_ruby_timing.h"' in implementation_source
    assert "qt_ruby_target" not in implementation_source
    assert "QPainter &" not in implementation_source
    assert "runtime/" not in implementation_source
    assert '#include "backends/qt/qt_ruby_layout.h"' not in main_source
    assert "src/backends/qt/qt_ruby_layout.cpp" in cmake_source
    assert "src/backends/qt/qt_ruby_layout.h" in cmake_source


def test_native_qt_ruby_diagnostics_is_a_read_only_projection_boundary():
    main_source = Path("native/subtitle_renderer/src/main.cpp").read_text(
        encoding="utf-8"
    )
    header_source = Path(
        "native/subtitle_renderer/src/backends/qt/qt_ruby_diagnostics.h"
    ).read_text(encoding="utf-8")
    implementation_source = Path(
        "native/subtitle_renderer/src/backends/qt/qt_ruby_diagnostics.cpp"
    ).read_text(encoding="utf-8")
    cmake_source = Path("native/subtitle_renderer/CMakeLists.txt").read_text(
        encoding="utf-8"
    )

    assert "std::vector<RubyDiagnostics> rubyDiagnosticsForLine(" in header_source
    assert "std::vector<RubyDiagnostics> rubyDiagnosticsForLine(" not in main_source
    for dependency in (
        '#include "qt_character_animation.h"',
        '#include "qt_font_factory.h"',
        '#include "qt_ruby_layout.h"',
        '#include "qt_ruby_target.h"',
        '#include "qt_ruby_timing.h"',
        '#include "qt_style_metrics.h"',
    ):
        assert dependency in implementation_source
    assert "QPainter &" not in implementation_source
    assert "runtime/" not in implementation_source
    assert '#include "backends/qt/qt_ruby_diagnostics.h"' not in main_source
    assert "src/backends/qt/qt_ruby_diagnostics.cpp" in cmake_source
    assert "src/backends/qt/qt_ruby_diagnostics.h" in cmake_source


def test_track_ir_requires_resolved_plan_when_serializing_style():
    from krok_helper.subtitle_render.native.protocol import track_to_ir

    with pytest.raises(ValueError, match="resolved layout_plan"):
        track_to_ir(TimingTrack(), Style())


_NATIVE_PARITY_DIVERGED = pytest.mark.skipif(
    os.environ.get("KROK_SUBTITLE_NATIVE_PARITY_STRICT") != "1",
    reason=(
        "已知漂移：native CPU 渲染语义落后于 2026-07 的 Python painter 布局改动"
        "（N3 字体像素等），parity 恢复并入 GPU 计划（docs/字幕渲染-GPU后端逆向与实施计划.md §2.3）；"
        "设 KROK_SUBTITLE_NATIVE_PARITY_STRICT=1 可强制运行"
    ),
)


def _scoped_ir_track() -> TimingTrack:
    return TimingTrack(
        meta=TimingTrackMeta(title="曲名"),
        lines=[TimingLine(chars=[TimingChar("終", 3_000)], end_ms=4_000)],
    )


def _count_plan_rebuilds(monkeypatch):
    """数**真实整轨重建**次数（``assemble_track_layout_plan`` 调用）。

    不能用 ``store_track_layout_plan`` 计数：paint-only 编辑后缓存命中、逐行
    样式需要重绑时，重绑结果也会写回缓存（避免逐帧 rebind 击穿行级缓存），
    但那不是全量装配。拦截装配函数才能区分「重建」与「重绑写回」。

    返回重建过的轨道 id 列表（按重建顺序，含重复）。
    """
    import krok_helper.subtitle_render.engine.layout.plan.orchestrator as orchestrator

    rebuilds: list[int] = []
    real_assemble = orchestrator.assemble_track_layout_plan

    def counting_assemble(track, style, **kwargs):
        rebuilds.append(id(track))
        return real_assemble(track, style, **kwargs)

    monkeypatch.setattr(
        orchestrator, "assemble_track_layout_plan", counting_assemble
    )
    return rebuilds


def _write_fake_sidecar(tmp_path: Path, *, mode: str = "normal") -> Path:
    script = tmp_path / "fake_sidecar.py"
    script.write_text(
        textwrap.dedent(
            f"""
            import json
            import sys
            import time

            mode = {mode!r}

            if mode == "slow_stages":
                time.sleep(0.2)
            sys.stdout.write("qt debug noise before ready\\n")
            sys.stdout.flush()
            for i in range(160):
                sys.stderr.write("qt warning %03d %s\\n" % (i, "x" * 1024))
            sys.stderr.flush()
            print(json.dumps({{"ok": True, "event": "ready", "schema": 1}}), flush=True)

            for raw in sys.stdin:
                request = json.loads(raw)
                command = request.get("cmd")
                if mode == "hang_after_ready":
                    time.sleep(30)
                if mode == "slow_stages" and command in {{"configure", "gpu_configure"}}:
                    time.sleep(0.2)
                if command == "configure":
                    print(json.dumps({{"ok": True, "event": "configured"}}), flush=True)
                elif command == "gpu_configure":
                    print(json.dumps({{"ok": True, "event": "gpu_configured"}}), flush=True)
                elif command == "gpu_resize_target":
                    print(json.dumps({{
                        "ok": True,
                        "event": "gpu_configured",
                        "width": request.get("width"),
                        "height": request.get("height"),
                        "dpr": request.get("dpr"),
                        "target_cache_hit": True,
                    }}), flush=True)
                elif command == "render_frame":
                    print(json.dumps({{"ok": True, "event": "frame_ready", "checksum": "fake", "render_ms": 1.25}}), flush=True)
                elif command == "render_frame_stats":
                    print(json.dumps({{"ok": True, "event": "frame_stats", "checksum": "fake", "render_ms": 1.25}}), flush=True)
                elif command == "render_range_stats":
                    frames = [
                        {{"t_ms": t_ms, "render_ms": 1.5, "checksum": "fake", "visible_lines": 1}}
                        for t_ms in request.get("t_ms", [])
                    ]
                    print(json.dumps({{"ok": True, "event": "range_stats", "frames": len(frames), "threads": request.get("threads", 1), "elapsed_ms": 3.0, "frame_stats": frames}}), flush=True)
                elif command == "render_range":
                    generation = request.get("generation", 0)
                    frames = request.get("t_ms", [])
                    shm_key = request.get("shm_key", "fake-shm")
                    ring_slots = request.get("ring_slots", 3)
                    print(json.dumps({{"ok": True, "event": "range_started", "generation": generation, "frames": len(frames), "threads": request.get("threads", 1), "shm_key": shm_key, "ring_slots": ring_slots, "width": 640, "height": 360}}), flush=True)
                    for index, t_ms in enumerate(frames):
                        print(json.dumps({{"ok": True, "event": "frame_ready", "generation": generation, "frame_index": index, "t_ms": t_ms, "render_ms": 1.5, "checksum": "fake", "payload": "shared_memory", "shm_key": shm_key, "slot_index": index % ring_slots, "slot_count": ring_slots, "slot_offset": 0, "slot_bytes": 64, "header_bytes": 64, "payload_offset": 64, "payload_bytes": 0, "width": 640, "height": 360, "stride": 2560, "pixel_format": "rgba8888"}}), flush=True)
                    print(json.dumps({{"ok": True, "event": "range_done", "generation": generation, "frames": len(frames), "frames_done": len(frames), "frames_emitted": len(frames), "cancelled": False}}), flush=True)
                elif command == "cancel_generation":
                    print(json.dumps({{"ok": True, "event": "generation_cancelled", "generation": request.get("generation", 0)}}), flush=True)
                elif command == "shutdown":
                    print(json.dumps({{"ok": True, "event": "shutdown"}}), flush=True)
                    if mode == "slow_shutdown":
                        time.sleep(0.6)
                    break
                else:
                    print(json.dumps({{"ok": False, "event": "error", "error": "bad command"}}), flush=True)
            """
        ),
        encoding="utf-8",
    )

    if os.name == "nt":
        launcher = tmp_path / "fake_sidecar.cmd"
        launcher.write_text(f'@echo off\r\n"{sys.executable}" "{script}" %*\r\n', encoding="utf-8")
        return launcher

    launcher = tmp_path / "fake_sidecar"
    launcher.write_text(f'#!/bin/sh\nexec "{sys.executable}" "{script}" "$@"\n', encoding="utf-8")
    launcher.chmod(launcher.stat().st_mode | stat.S_IXUSR)
    return launcher


def test_collect_referenced_font_families_from_dict_ir() -> None:
    """收集器：按 ``*font_family`` 字段后缀收集 IR/源对象里的族名。"""
    from krok_helper.subtitle_render.native.protocol import (
        collect_referenced_font_families,
    )

    ir = {
        "style": {
            "font_family": "Yu Gothic",
            "font_family_latin": "Segoe UI",
            "ruby_font_family_latin": "Arial",
            "ruby_font_family": None,
            "font_weight": 700,
        },
        "lines": [
            {"font_family": "MS Gothic", "font_weight": 400},
            {"font_family": "Yu Gothic", "font_weight": 500},
        ],
        "unrelated": {"font": "不是槽位名"},
    }

    families = collect_referenced_font_families(ir)

    assert families == ["Yu Gothic", "Segoe UI", "Arial", "MS Gothic"]


def test_collect_referenced_font_families_walks_objects_and_cycles() -> None:
    """dataclass / 普通对象 / 嵌套容器 / 环引用都能走，Qt 对象跳过。"""
    from dataclasses import dataclass

    from krok_helper.subtitle_render.native.protocol import (
        collect_referenced_font_families,
    )

    @dataclass
    class Scheme:
        font_family: str
        font_family_latin: str | None = None

    class Holder:
        def __init__(self) -> None:
            self.ruby_font_family = "MS Mincho"
            self._private_font_family = "私有字段不该收"

    cyclic: dict = {"schemes": []}
    cyclic["schemes"].append({"font_family": "楷体", "back": cyclic})

    families = collect_referenced_font_families(
        Scheme("Meiryo", "Arial"),
        Holder(),
        [cyclic, ("游ゴシック", 42), {"font_family": "游ゴシック"}],
    )

    # 裸字符串（无字段名）不收集；同名字段去重；环引用不无限递归。
    assert set(families) == {"Meiryo", "Arial", "MS Mincho", "楷体", "游ゴシック"}
    assert len(families) == 5

    from PyQt6.QtCore import QObject

    qt_node = {"self": None, "font_family": "QObject"}
    qt_node["self"] = QObject()

    assert collect_referenced_font_families(qt_node) == ["QObject"]


def test_font_face_slot_overrides_empty_family_never_queries_capabilities(monkeypatch):
    """空字体族不得触发能力查询（渲染线程上会走默认字体引擎 → 死锁环）。

    2026-10 打开工程「未响应」：IR 里未设置的槽位经 ``str(family or "")``
    变空串，``QRawFont.fromFont(QFont(""))`` 创建 MS Sans Serif 默认引擎，
    持 Qt 字体锁发 DirectWrite 告警→消息处理器抢 GIL，GUI 线程等锁即死。
    """
    from krok_helper.subtitle_render.engine.text import font_weight
    from krok_helper.subtitle_render.native.protocol import (
        _font_face_slot_overrides,
    )

    def _must_not_resolve(*args, **kwargs):
        raise AssertionError("empty family must not reach resolve_weight_plan")

    monkeypatch.setattr(font_weight, "resolve_weight_plan", _must_not_resolve)

    payload = {
        "font_family": "",
        "font_family_latin": None,
        "ruby_font_family": "",
        "font_weight": 400,
    }
    _font_face_slot_overrides(payload)

    assert payload["font_axis"] is False
    assert payload["latin_font_axis"] is False
    assert payload["ruby_font_axis"] is False
    assert payload["ruby_latin_font_axis"] is False


def test_font_face_slot_overrides_resolve_per_slot_italic(monkeypatch):
    """逐槽斜体按描边 2 跟随链解析后各自送入字体实例决策。

    italic=True 的工程里英数槽显式关斜体：latin 槽必须以 italic=False 求
    解，而不是跟着 payload 的主文字 italic 走（GPU 端 C++ 侧同链解析，
    Python 决策与之逐槽一致才能保证双后端同一 face）。
    """
    from krok_helper.subtitle_render.engine.text import font_weight
    from krok_helper.subtitle_render.native.protocol import (
        _font_face_slot_overrides,
    )

    seen = []

    class _Instance:
        def __init__(self, italic):
            self.synthetic_bold = False
            self.synthetic_italic = italic
            self.italic_axis_tag = None
            self.italic_axis_value = 0.0
            self.axis_value = 0.0
            self.axis_values = ()
            self.is_variable = False
            self.reason = None
            self.face_style = "Regular" if not italic else "Italic"
            self.face_weight = 400
            self.resource_path = ""

    def _fake_resolve(name, weight, italic=False):
        seen.append((str(name), int(weight), bool(italic)))
        return _Instance(italic)

    monkeypatch.setattr(font_weight, "resolve_font_instance", _fake_resolve)

    payload = {
        "font_family": "F Main",
        "font_family_latin": "F Latin",
        "ruby_font_family": "F Ruby",
        "ruby_font_family_latin": "F RubyLatin",
        "font_weight": 400,
        "italic": True,
        "latin_italic": False,
        "ruby_italic": None,
        "ruby_latin_italic": None,
    }
    _font_face_slot_overrides(payload)

    # (族, 字重, 斜体)：主文字 True；英数显式 False；注音日文跟随 True；
    # 注音英数跟随注音日文的生效值 True。
    assert seen == [
        ("F Main", 400, True),
        ("F Latin", 400, False),
        ("F Ruby", 400, True),
        ("F RubyLatin", 400, True),
    ]


@pytest.mark.parametrize("prefix", ["", "latin_", "ruby_", "ruby_latin_"])
def test_font_slot_reset_removes_previous_gpu_resource(prefix):
    from krok_helper.subtitle_render.native.protocol import apply_resolved_font_faces
    payload = {
        "font_family": "", "font_weight": 400,
        prefix + "font_resolved": {"resource_path": "previous.otf", "axes": {"wght": 900}},
        prefix + "font_axis": True,
    }
    apply_resolved_font_faces(payload)
    assert prefix + "font_resolved" not in payload
    assert payload[prefix + "font_axis"] is False


def test_font_preparation_resolves_other_slots_before_reporting_failure(monkeypatch):
    from krok_helper.subtitle_render.native.protocol import _font_face_slot_overrides
    from krok_helper.subtitle_render.engine.text import font_weight
    calls = []

    def resolve(family, weight, italic=False):
        calls.append(family)
        raise ValueError("unavailable: " + family)

    monkeypatch.setattr(font_weight, "resolve_font_instance", resolve)
    payload = {"font_family": "Main", "font_weight": 400,
        "font_family_latin": "Latin", "ruby_font_family": "Ruby",
        "ruby_font_family_latin": "Ruby Latin"}
    with pytest.raises(ValueError, match="unavailable: Main"):
        _font_face_slot_overrides(payload)
    assert calls == ["Main", "Latin", "Ruby", "Ruby Latin"]


