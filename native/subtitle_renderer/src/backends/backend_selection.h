#pragma once
namespace krok::subtitle::native {
enum class SkiaTarget { Gpu, Raster };
struct SkiaOptions {
    SkiaTarget target = SkiaTarget::Gpu;
    bool requireHardware = true; // applies to the GPU target only
};
}
