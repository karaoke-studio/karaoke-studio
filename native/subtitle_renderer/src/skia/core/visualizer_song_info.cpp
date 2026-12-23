#include "visualizer_kit.h"

#include "include/core/SkBlurTypes.h"
#include "include/core/SkCanvas.h"
#include "include/core/SkMaskFilter.h"
#include "include/core/SkMatrix.h"
#include "include/core/SkPaint.h"

#include <algorithm>
#include <string>

// The song's cover, artist, title, elapsed time and progress line along the bottom, laid out as
// in the After Effects template: distances are pixels of a 1080-line frame, measured from the
// bottom edge.
namespace subtitle::skia::viz {
namespace {
constexpr float kMargin = 58.f, kLineUp = 60.f, kLineWidth = 5.f, kKnob = 8.f;
constexpr float kCoverSide = 200.f, kCoverUp = 84.f, kCoverGap = 24.f;
constexpr float kArtistUp = 137.f, kTitleUp = 84.f, kClockUp = 84.f;
constexpr float kArtistSize = 32.f, kTitleSize = 43.f, kClockSize = 32.f;
constexpr float kClockGap = 40.f, kLeastShrink = .35f;

// The colour of the line: the preset's own light in its default colours.
SkColor4f lineColor(const AudioVisualizer& visualizer) {
    switch (visualizer.scheme) {
    case VisualizerScheme::Custom: return visualizer.custom.main;
    case VisualizerScheme::Gold: return rgb(0xffc04a);
    case VisualizerScheme::Emerald: return rgb(0x3df0b4);
    case VisualizerScheme::Ruby: return rgb(0xff8a50);
    case VisualizerScheme::Violet: return rgb(0xb07cff);
    case VisualizerScheme::Rose: return rgb(0xff74c6);
    case VisualizerScheme::Default: break;
    }
    switch (visualizer.preset) {
    case VisualizerPreset::TwinWave: return rgb(0xff5ad0);
    case VisualizerPreset::HudRadar: return rgb(0x4fe0ff);
    case VisualizerPreset::DotWave: return rgb(0xffd2f0);
    case VisualizerPreset::AudioTunnel: return rgb(0xa98bff);
    default: return rgb(0x52c8ff);
    }
}

class Writer {
public:
    Writer(SkCanvas& canvas, float unit, float alpha) : canvas_(canvas) {
        shade_.setAntiAlias(true);
        shade_.setColor4f({0, 0, 0, .55f * alpha});
        shade_.setMaskFilter(SkMaskFilter::MakeBlur(kNormal_SkBlurStyle, std::max(4.f * unit, .5f)));
        ink_.setAntiAlias(true);
        ink_.setColor4f({1, 1, 1, alpha});
    }
    void write(const SkPath& glyphs, SkPoint at, float size) {
        if (glyphs.isEmpty()) return;
        SkMatrix place = SkMatrix::Translate(at.x(), at.y());
        place.preScale(size / SongInfo::kEm, size / SongInfo::kEm);
        const SkPath path = glyphs.makeTransform(place);
        canvas_.drawPath(path, shade_); // keeps white letters readable over a bright picture
        canvas_.drawPath(path, ink_);
    }

private:
    SkCanvas& canvas_;
    SkPaint shade_, ink_;
};

float drawClock(Writer& writer, const SongInfo& info, int seconds, float right, float baseline, float size) {
    std::string text;
    const auto two = [&](int value) { text += char('0' + value / 10), text += char('0' + value % 10); };
    if (seconds >= 3600) text += std::to_string(seconds / 3600) + ":";
    two(seconds / 60 % 60);
    text += ':';
    two(seconds % 60);
    // Every digit gets the widest one's room, so that the time does not jitter.
    float digit = 0.f;
    for (int index = 0; index < 10; ++index) digit = std::max(digit, info.clock[std::size_t(index)].width);
    const float k = size / SongInfo::kEm;
    float width = 0.f;
    for (const char c : text) width += k * (c == ':' ? info.clock[10].width : digit);
    float x = right - width;
    for (const char c : text) {
        const auto& glyph = info.clock[c == ':' ? 10u : std::size_t(c - '0')];
        const float room = c == ':' ? glyph.width : digit;
        writer.write(glyph.path, {x + k * .5f * (room - glyph.width), baseline}, size);
        x += k * room;
    }
    return right - width;
}
} // namespace

void drawSongInfo(SkCanvas& canvas, const AudioVisualizer& visualizer, int tMs, float width, float height, float alpha) {
    const SongInfo& info = *visualizer.info;
    const float edge = std::min(width / 1920.f, height / 1080.f), unit = edge * info.scale;
    const float left = kMargin * edge, right = width - left;
    // The line keeps its distance from the edge; the rest grows upwards from it.
    const float line = height * (1.f + info.offsetY) - kLineUp * edge;
    const auto above = [&](float up) { return line - (up - kLineUp) * unit; };
    const SkColor4f color = lineColor(visualizer);
    Writer writer(canvas, unit, alpha);

    float text = left, limit = right;
    if (info.progress) {
        SkPaint track;
        track.setAntiAlias(true);
        track.setStyle(SkPaint::kStroke_Style);
        track.setStrokeCap(SkPaint::kRound_Cap);
        track.setStrokeWidth(std::max(kLineWidth * unit, 1.f));
        track.setColor4f(withAlpha(color, .18f * alpha));
        const float cap = .5f * track.getStrokeWidth(); // the round ends stay within the margins
        canvas.drawLine(left + cap, line, right - cap, line, track);
        const float head = left + cap + (right - left - 2.f * cap) * std::clamp(progressAt(visualizer, tMs), 0.f, 1.f);
        track.setColor4f(withAlpha(color, .44f * alpha));
        canvas.drawLine(left + cap, line, head, line, track);
        SkPaint knob;
        knob.setAntiAlias(true);
        knob.setColor4f({1, 1, 1, alpha});
        canvas.drawCircle(head, line, std::max(kKnob * unit, 1.5f), knob);
        const int seconds = std::max(tMs - visualizer.startMs, 0) / 1000;
        limit = drawClock(writer, info, seconds, right, above(kClockUp), kClockSize * unit) - kClockGap * unit;
    }
    if (info.cover) {
        const float side = kCoverSide * unit, bottom = above(kCoverUp);
        const float crop = float(std::min(info.cover->width(), info.cover->height()));
        SkPaint paint;
        paint.setAntiAlias(true);
        paint.setAlphaf(alpha);
        canvas.drawImageRect(info.cover.get(),
                             SkRect::MakeXYWH((float(info.cover->width()) - crop) * .5f,
                                              (float(info.cover->height()) - crop) * .5f, crop, crop),
                             SkRect::MakeXYWH(left, bottom - side, side, side),
                             SkSamplingOptions(SkFilterMode::kLinear, SkMipmapMode::kLinear), &paint,
                             SkCanvas::kFast_SrcRectConstraint);
        text = left + side + kCoverGap * unit;
    }
    const auto row = [&](const SongInfo::Text& words, float size, float up) {
        const float natural = words.width * size * unit / SongInfo::kEm;
        const float fit = natural > limit - text ? std::max((limit - text) / natural, kLeastShrink) : 1.f;
        writer.write(words.path, {text, above(up)}, size * unit * fit);
    };
    row(info.artist, kArtistSize, info.title.path.isEmpty() ? kTitleUp : kArtistUp);
    row(info.title, kTitleSize, kTitleUp);
}
} // namespace subtitle::skia::viz
