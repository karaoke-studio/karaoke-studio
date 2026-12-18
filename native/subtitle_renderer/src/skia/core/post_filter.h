#pragma once

#include "include/core/SkCanvas.h"
#include "include/core/SkImageFilter.h"
#include "include/core/SkRect.h"
#include "include/core/SkRefCnt.h"

#include <vector>

class SkPixmap;

namespace subtitle::skia {

// Pixels whose alpha is not zero; other color types count as fully covered.
SkIRect contentBounds(const SkPixmap& pixels);

enum class PostFilterKind {
    None, Chromatic, Wave, Glitch, Bloom, InkBleed, FilmGrain, TapeDistortion,
    DirectionalBlur, Starburst, Turbulence, LineBoil
};
enum class PostFilterTrigger { Always, Singing, Transition };

// Per-line post-processing filter wrapping the glyph/glow/stroke/scanline-band stack,
// keeping line bands, particles, scanline columns, and signal widgets outside the filter.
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

    bool active() const { return kind != PostFilterKind::None && strength > 0.f; }
    float envelopeAt(int tMs, int lineStartMs, int lineEndMs) const;
    sk_sp<SkImageFilter> imageFilter(int tMs, int lineStartMs, int lineEndMs) const;
    // Visible output reach beyond the sampling reach the filter itself declares.
    float extraReach() const;
};

// A line's post filters in processing order. Line boil only strokes the body's
// edge in its own pass, so it stays out of the composed chain; every other
// filter takes the previous filter's output as its content.
struct PostFilterChain {
    std::vector<PostFilter> filters;

    bool active() const;
    // Number of filters other than line boil that can draw.
    int chainedCount() const;
    const PostFilter* lineBoil() const;
    // The chained filters composed in order, skipping those silent at tMs.
    sk_sp<SkImageFilter> imageFilter(int tMs, int lineStartMs, int lineEndMs) const;
    sk_sp<SkImageFilter> lineBoilFilter(int tMs, int lineStartMs, int lineEndMs) const;
    float extraReach() const;
    float layoutScale() const;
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
    PostFilterLayer(SkCanvas& canvas, sk_sp<SkImageFilter> filter, float extraReach = 0.f);
    ~PostFilterLayer();
    PostFilterLayer(const PostFilterLayer&) = delete;
    PostFilterLayer& operator=(const PostFilterLayer&) = delete;
    // Composite the filtered content. Later calls do nothing.
    void finish();

private:
    SkCanvas* canvas_;
    sk_sp<SkImageFilter> filter_;
    int saveCount_ = 0;
    bool bounded_ = false;
    bool finished_ = false;
    SkIRect device_ = SkIRect::MakeEmpty(); // Device pixels of the plain layer
    SkIPoint translation_ = {0, 0};         // Integer translation of the canvas
    int reach_ = 0;
};

} // namespace subtitle::skia
