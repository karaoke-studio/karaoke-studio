#pragma once

#include "include/core/SkCanvas.h"
#include "include/core/SkImage.h"
#include "include/core/SkImageFilter.h"
#include "include/core/SkRect.h"
#include "include/core/SkRefCnt.h"
#include "include/core/SkSurface.h"

#include <array>
#include <cstdint>
#include <vector>

class SkPixmap;

namespace subtitle::skia {

// Pixels whose alpha is not zero; other color types count as fully covered.
SkIRect contentBounds(const SkPixmap& pixels);

enum class PostFilterKind {
    None, Chromatic, Wave, Glitch, Bloom, InkBleed, FilmGrain, TapeDistortion,
    OilPaint, PixelSmear, LiquidEdge, Afterimage,
    SandDiffusion, Microlens, GrainClumping, FilmWear, PhotocopyLoss,
    DirectionalBlur, Starburst, Turbulence, LineBoil,
    PixelSort, FlutedGlass, RadialBlur, AnamorphicFlare, GradientMap, Posterize
};
enum class PostFilterTrigger { Always, Singing, Transition };

// Per-line post-processing wraps the text, in-glyph highlights and volume bars.
// Line bands, particles, scanline columns and cue lights stay outside the filter.
struct PostFilter {
    PostFilterKind kind = PostFilterKind::None;
    PostFilterTrigger trigger = PostFilterTrigger::Always;
    float strength = 0.5f;   // Normalized [0, 1]
    float param = 0.5f;      // Normalized [0, 1]
    float layoutScale = 1.f; // Output height / 1080
    int singStartMs = 0;
    int singEndMs = 0;
    int entryMs = 0;
    int exitMs = 0;
    bool heatHaze = false;   // 同一个湍流滤镜的热浪预设，只有此滤镜读取它。

    bool starburstTwinkle = false;
    std::array<std::uint32_t, 3> gradientColors{};
    bool dynamicSampling = false;

    bool active() const { return kind != PostFilterKind::None && strength > 0.f; }
    float envelopeAt(int tMs, int lineStartMs, int lineEndMs) const;
    sk_sp<SkImageFilter> imageFilter(int tMs, int lineStartMs, int lineEndMs, SkPoint center) const;
    // Visible output reach beyond the sampling reach the filter itself declares.
    float extraReach() const;
};

// Line boil traces the body and volume bars in its own pass. All other
// filters take the previous filter's output as their input.
struct PostFilterChain {
    std::vector<PostFilter> filters;

    bool active() const;
    // Number of filters other than line boil that can draw.
    int chainedCount() const;
    const PostFilter* lineBoil() const;
    // Afterimage combines several samples of the preceding filters, then runs the rest once.
    const PostFilter* afterimage() const;
    enum class Pass { Full, HistoryInput, HistoryOutput };
    sk_sp<SkImageFilter> imageFilter(int tMs, int lineStartMs, int lineEndMs, SkPoint center,
                                    Pass pass = Pass::Full) const;
    // The prepared chain is immutable. Only the sampling clock can change
    // within the same eligible filter pass.
    struct RasterKey {
        const PostFilterChain* chain = nullptr;
        Pass pass = Pass::Full;
        int tick = 0;
    };
    RasterKey rasterKey(Pass pass, int tMs) const;
    sk_sp<SkImageFilter> lineBoilFilter(int tMs, int lineStartMs, int lineEndMs) const;
    float extraReach() const;
    float layoutScale() const;
};

// Worker-local, two recent filter passes. Each entry retains at most 4 MiB of input
// and the same amount of output, independent of project length.
class RasterFilterCache {
public:
    bool composite(SkCanvas& canvas, PostFilterChain::RasterKey key, sk_sp<SkImage> input,
                   const SkIRect& local, int reach, sk_sp<SkImageFilter> filter);

private:
    struct Entry {
        PostFilterChain::RasterKey key;
        SkIRect local = SkIRect::MakeEmpty();
        sk_sp<SkImage> input;
        sk_sp<SkSurface> output;
    };
    std::array<Entry, 2> entries_;
};

// Applies a post filter to everything drawn between construction and finish().
// Skia treats a runtime-shader filter as able to paint anywhere, so a layer
// filters the whole canvas. Every filter here leaves pixels transparent when no
// content lies within its sampling reach, so on a Raster canvas the layer is
// drawn plainly first, and the filter runs only over the content's alpha bounds
// plus that reach and extraReach. GPU canvases keep one filtered layer: shading
// there is cheap.
class PostFilterLayer {
public:
    enum class Mode { Filter, TintF16 };
    static bool supportsBounds(SkCanvas& canvas);
    static int filterReach(const SkImageFilter& filter, const SkMatrix& matrix, float extraReach = 0.f);
    PostFilterLayer(SkCanvas& canvas, sk_sp<SkImageFilter> filter, float extraReach = 0.f,
                    Mode mode = Mode::Filter);
    ~PostFilterLayer();
    PostFilterLayer(const PostFilterLayer&) = delete;
    PostFilterLayer& operator=(const PostFilterLayer&) = delete;
    // Composite the filtered content. Later calls do nothing.
    void finish(RasterFilterCache* cache = nullptr, PostFilterChain::RasterKey key = {});

private:
    SkCanvas* canvas_;
    sk_sp<SkImageFilter> filter_;
    SkCanvas::SaveLayerFlags flags_;
    int saveCount_ = 0;
    bool bounded_ = false;
    bool finished_ = false;
    SkIRect device_ = SkIRect::MakeEmpty(); // Device pixels of the plain layer
    SkIPoint translation_ = {0, 0};         // Integer translation of the canvas
    int reach_ = 0;
};

} // namespace subtitle::skia
