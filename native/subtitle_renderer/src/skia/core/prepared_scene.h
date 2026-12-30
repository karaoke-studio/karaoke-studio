#pragma once
#include "include/core/SkPath.h"
#include "resolved_scene.h"
#include "wipe_group.h"
#include "character_motion.h"
#include <memory>
#include <cstdint>
#include <vector>

class SkCanvas;
namespace subtitle::skia {
// P04's deliberately small input contract. Full shaping/metrics are a P05 gate.
// Neither device handles, Qt objects nor filesystem paths enter the drawing core.
struct SubtitleCell {
    std::uint32_t codepoint = 0;
    int startMs = 0;
    int endMs = 0;
};
struct SubtitleLine {
    std::vector<std::uint8_t> fontBytes;
    std::vector<SubtitleCell> cells;
    float fontSize = 40;
    float letterSpacing = 0;
    float spaceWidth = 8;
    float centerX = 0;
    float bottomY = 0;
    std::uint32_t beforeArgb = 0xffffffff;
    std::uint32_t afterArgb = 0xffff5a6f;
    int visibleStartMs = 0;
    int visibleEndMs = 0;
};
struct SubtitleInput {
    int width = 0;
    int height = 0;
    std::vector<SubtitleLine> lines;
};
class PreparedScene {
public:
    explicit PreparedScene(const SubtitleInput& input);
    explicit PreparedScene(const ResolvedSubtitleInput& input);
    void draw(SkCanvas& canvas, int tMs) const;
    // False when draw() would only clear the canvas to transparent.
    bool hasContent(int tMs) const;
    int width() const { return width_; }
    int height() const { return height_; }
private:
    struct Cell {
        SkPath path;
        float left, right;
        int startMs, endMs;
        std::uint32_t before, after;
        std::vector<krok::subtitle::native::WipePoint> wipePoints;
        bool adjustedWipeEnd = false;
        float top = 0, bottom = 0;
        std::optional<SolidOutline> outline;
        std::optional<SolidOutline> outerOutline;
        CharacterPivot pivot;
        float strokeFlashWidth = 0;
        std::shared_ptr<const PreparedBitmapGuide> bitmap;
        int bodyPaintIndex = -1;
        float strokeFlashStrength = 1.f;
        krok::subtitle::native::RgbaColor strokeFlashColor;
        std::optional<bool> roleNoWipe;
        float wipeFeather = 0.f;
    };
    struct Line {
        std::vector<Cell> cells;
        int startMs, endMs;
        std::vector<ResolvedLine::Translation> translations;
        std::vector<ResolvedLine::TitleWindow> titleWindows;
        bool title = false;
        ResolvedLine::TitlePlacement titlePlacement;
        SkPoint translationAt(int timeMs) const;
        SkRect lineBand = SkRect::MakeEmpty();
        sk_sp<SkShader> bandReflection;
        LineBandTransition lineBandTransition;
        std::vector<PreparedWipeGroup> rubyGroups;
        bool noWipe = false;
        bool wipeRightToLeft = false;
        bool vertical = false;
        bool isolateVerticalDecoration = false;
        bool hasOutline = false;
        bool hasOuterOutline = false;
        bool hasRubyShadow = false;
        bool hasStrokeFlash = false;
        std::optional<CharacterMotion> characterMotion;
        LineAnimation animation;
        bool splitEntry = false, splitExit = false;
        SkRect puddingInk = SkRect::MakeEmpty(); // 正文字面包络（含导唱图像），注音随同这条底边变换。
        sk_sp<SkShader> beforeGradient, afterGradient;
        sk_sp<SkShader> beforeOutlineGradient, afterOutlineGradient, beforeOuterGradient, afterOuterGradient;
        LineImageFills images;
        LineMaterialFills materials;
        std::vector<BodyPaint> roleBodyPaints;
        StaticShadow shadow;
        std::vector<StaticShadow> cellShadows;
        std::vector<PreparedGlow> glow;
        ParticleEntryGlow particleEntryGlow = ParticleEntryGlow::None;
        SkRect bodyGlowTransitionBounds = SkRect::MakeEmpty();
        struct RoleGlow { std::vector<PreparedGlow> phases; std::vector<std::size_t> cells; };
        std::vector<RoleGlow> roleGlows;
        struct RubyGlow { std::vector<PreparedGlow> phases; std::vector<std::size_t> readings; };
        std::array<std::vector<RubyGlow>, 2> rubyGlows; // upper, lower
        bool hasRubyGlow() const { return !rubyGlows[0].empty() || !rubyGlows[1].empty(); }
        SkRect decorationInk = SkRect::MakeEmpty();
        NoiseTransition noise;
        VisualExit visualEntry, visualExit;
        TextScramble scramble;
        std::vector<SkRect> transitionCells; // 按书写顺序排列，相对整行绘制框。
        std::vector<BurstSeed> burstSeeds;
        CharacterFade characterFade;
        CharacterGeometry characterGeometry;
        bool rubyGeometryComposition = false;
        bool geometryOwnsPose = false;
        SingingScale singingScale;
        float rubySingingOrigin = 0;
        UtopiaTransition utopiaTransition;
        std::vector<int> followingDone;
        std::optional<float> characterMotionCenter;
        std::optional<float> bitmapLineFrontOrigin;
        SkRect bitmapClipInk = SkRect::MakeEmpty();
        bool transformedWipe = false;
        float wipeFeather = 0.f;
        PostFilterChain postFilters;
        ScanlineBand scanline;
        std::optional<ShapeSignal> shapeSignal;
        std::optional<VolumeSignal> volumeSignal;
        std::vector<SingParticleBurst> particles;
        std::vector<SingParticleBurst> underlayParticles; // Below every lyric line, including adjacent rows.
        float particleEdge = 0;
        bool hasRaisedDrops = false;
        std::vector<RoleEffect> roleEffects;
        ParticleVisibility particleVisibility;
        float starEdge = 0;
        float inkStart = 0, inkTop = 0; // The band appears after the front enters body ink.
        SkRect bodyInk = SkRect::MakeEmpty();  // Main glyph ink; scanline shapes scale to its height.
        std::optional<float> rubyInkTop;       // Highest reading ink; scanline shapes reach up to it.
        SkRect paintBounds = SkRect::MakeEmpty();
        SkRect transitionInk = SkRect::MakeEmpty(); // 正文、注音和描边，不含阴影与光晕采样余量。
    };
    void drawLine(SkCanvas&, const Line&, int time, bool textVisible, float titleOpacity = 1.f,
                  int mediaTimeMs = 0, bool historySample = false) const;
    void drawTimedLine(SkCanvas&, const Line&, int time) const;
    void drawTitles(SkCanvas&, int time, bool song, float alpha) const;
    void drawLineBands(SkCanvas&, int time) const;
    void drawVisualTransition(SkCanvas&, const Line&, const VisualExit&, int time, float progress, int noiseLevel,
                        float titleOpacity = 1.f, int mediaTimeMs = 0) const;
    static float titleOpacity(const Line&, int tMs, float* crystalProgress = nullptr);
    static int bodyLevel(const Line&, int tMs);
    static void releaseGlowCaches(const Line&);
    int width_, height_;
    SkMatrix viewport_ = SkMatrix::I();
    LineBandTexture lineBand_;
    std::shared_ptr<const AudioVisualizer> visualizer_;
    std::vector<Line> lines_;
    std::vector<std::size_t> underlayLines_;
    mutable RasterFilterCache filterCache_;
};
}
