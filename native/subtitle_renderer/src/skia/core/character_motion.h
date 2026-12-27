#pragma once

#include "character_transform.h"
#include "scanline_shape.h"
#include "include/core/SkColorFilter.h"
#include "include/core/SkShader.h"
#include <optional>
#include <string>
#include <vector>

struct SkV3;

namespace subtitle::skia {
struct ResolvedLine;

struct CharacterMotionSpec {
    std::string entry, exit;
    int entryMs = 0, exitMs = 0;
    float fontPx = 0;
    bool stacked = false, lowerLane = false;

    bool active() const { return entryMs > 0 || exitMs > 0; }
    bool usesStar() const {
        return (entryMs > 0 && entry == "star_drop") || (exitMs > 0 && exit == "star_return");
    }
};

// The entry and both exits share the prepared positions of the typeset
// cells. Time is sampled from the media clock, including after a seek.
class CharacterMotion {
public:
    struct Frame {
        float entry = -1.f;
        float exit = -1.f;
        bool entering() const { return entry >= 0.f; }
        bool leaving() const { return exit >= 0.f; }
        bool active() const { return entering() || leaving(); }
    };

    // Both the glyph pass and a separately drawn line band sample this clock.
    struct Timing {
        int entryMs = 0, exitMs = 0;
        bool starReturn = false;
        bool longEntry() const { return entryMs >= 1000; }
        void clip(int lead, int tail);
        Frame at(int elapsed, int remaining, bool handoff = false) const;
        float bandOpacity(int elapsed, int remaining) const;
    };

    CharacterMotion(const ResolvedLine& line, float starEdge);
    Frame at(int timeMs) const;
    bool handoff() const { return guide_ && longEntry(); }
    bool takesGuide() const { return timing_.starReturn && guide_; }
    static constexpr float returnTrailSpan = .105f;
    int exitStart() const { return endMs_ - timing_.exitMs; }
    SkPoint guideRest() const { return pagePoint(returnPath(0.f)); }
    float guideEdge(float edge, float progress) const;
    float bandOpacity(int timeMs) const;
    CharacterTransformState pose(Frame, std::size_t index) const;
    sk_sp<SkColorFilter> entryTint(Frame, std::size_t index) const;
    sk_sp<SkImageFilter> exitTint(Frame) const;
    void drawStar(SkCanvas&, Frame) const;
    void drawBehind(SkCanvas&, Frame, std::size_t index, const CharacterTransformState&) const;
    void drawExit(SkCanvas&, Frame) const;

private:
    struct Glyph {
        SkRect ink;
        SkRect bounds;
        std::optional<SkPoint> wick;
        float release = 0.f;
        float cue = 0.f;
        CharacterTransformState transform(float opacity, float dx, float dy, float rotation, float scale = 1.f) const;
        float heat(Frame) const;
        float snuffAge(Frame) const;
    };
    static float unit(float x);
    static float ease(float start, float end, float x);
    static float variation(int index);
    static constexpr SkColor goldGlow = 0xffffa72b;
    static void glow(SkCanvas&, SkPoint, float radius, float opacity, SkColor color = goldGlow);
    float along(float x) const { return reverse_ ? -x : x; }

    void prepareStars(const ResolvedLine&, int done);
    std::optional<SkColor> dropColor(float time) const;
    std::optional<SkColor> returnColor(float progress) const;
    bool longEntry() const { return timing_.longEntry(); }
    static void sparkle(SkCanvas&, SkPoint, float radius, float opacity, std::optional<SkColor> color = {});
    static float returnEase(float u);
    static float returnBandOpacity(float progress);
    CharacterTransformState dropPose(Frame, std::size_t index) const;
    CharacterTransformState returnPose(Frame, std::size_t index) const;
    static const char returnLight[];
    static SkV3 returnTintClock(Frame);
    void drawDropThread(SkCanvas&, Frame, std::size_t index, const CharacterTransformState&) const;
    void drawReturnGlow(SkCanvas&, Frame, const Glyph&, const CharacterTransformState&) const;
    float passTime(float center) const;
    SkPoint returnPath(float t) const;
    SkPoint pagePoint(SkPoint point) const;
    void drawReturn(SkCanvas&, float t) const;
    float sweep(float time) const;
    void drawDropTrail(SkCanvas&, SkPoint head, float time, float scale, float moving, float opacity) const;
    void drawReturnTrail(SkCanvas&, SkPoint head, float t) const;
    void drawReturnSparks(SkCanvas&, float t) const;
    SkPoint flight(float time) const;

    void prepareCandles(const ResolvedLine&);
    CharacterTransformState candlePose(Frame, const Glyph&) const;
    static const char candleLight[];
    static SkV3 candleTintClock(Frame);
    void drawCandleGlow(SkCanvas&, Frame, const Glyph&) const;
    void drawCandles(SkCanvas&, Frame) const;

    std::vector<Glyph> glyphs_;
    sk_sp<SkShader> exitCues_;
    ScanlineShape star_;
    std::optional<SkColor> entryStarColor_, returnStarColor_;
    float em_, first_ = 0, last_ = 0, top_ = 0, bottom_ = 0, restingY_ = 0;
    float textEdge_ = 0.f;
    Timing timing_;
    int startMs_, endMs_, singMs_ = 0;
    bool guide_, stacked_, lower_, vertical_, reverse_;
};
}
