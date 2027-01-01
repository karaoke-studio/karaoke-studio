#pragma once
#include "include/core/SkRect.h"
#include <cstdint>
#include <span>
#include <string_view>
#include <vector>

class SkCanvas;
class SkImage;

namespace subtitle::skia {
struct ResolvedLine;
struct BurstSeed {
    SkPoint offset;  // 相对字面左上角，随页面与视口一起移动。
    float length;
    std::uint8_t rank;  // 字内的序号。主形、伴随的小形和细粒共享一批笔画采样点。
    bool small;  // 振假名和字面较小的字符只用细小的伴随粒子。
    SkVector toCenter;  // 从采样笔画回到该字中心的偏移。
};
enum class VisualExitKind {
    None, Wind, Burn, Digital, Crystal, Crt, Glitch, Vhs, Hologram, Decode, Scramble, Pixelate, DimensionSlash,
    BlackHole, SpaceFold, WaterRefraction, MirrorFlip,
    LensFocus, LongExposure, Backlight, PrismDispersion, FilmBurn, Eclipse, InkBleed, PaperTear, NeonTube,
    WaterMist, Stardust, IridescentDust, BellEcho, FeatherBurst, PetalBurst,
    ButterflyFlight, DandelionDrift, BubblePop,
    FireflyDance, PaperCrane, GoldLeaf, LightThreads,
    Komorebi, TrainWindows, Moonbeam, SenkoHanabi, SumiFlow, GlassChime,
    ChimeSway, TidalWave, StringPluck, SplitFlap, TapeWarp,
    IaiSlash, SwallowReturn, TwinBlades, CrescentSlash, SwordRain, RiftSlash,
    InkSlash, LightningCut, PiercingArrow, BladeStorm, SnowMoonFlower
};
enum class VisualSweepDirection { Writing, Left, Right, Up, Down };

struct VisualExit {
    VisualExitKind kind = VisualExitKind::None;
    int durationMs = 0;
    int singingBoundaryMs = 0;
    float fontPx = 40.f;
    VisualSweepDirection direction = VisualSweepDirection::Writing;
    bool entering = false;

    static VisualExitKind fromId(std::string_view id);
    static std::vector<BurstSeed> prepareBurstSeeds(const ResolvedLine&, const SkRect& ink, float em);
    float entryProgress(int timeMs, int displayStartMs) const;
    float exitProgress(int timeMs, int displayEndMs) const;
    bool usesBurstSeeds() const {
        return kind == VisualExitKind::FeatherBurst || kind == VisualExitKind::PetalBurst
            || kind == VisualExitKind::ButterflyFlight || kind == VisualExitKind::DandelionDrift
            || kind == VisualExitKind::BubblePop || kind == VisualExitKind::FireflyDance
            || kind == VisualExitKind::PaperCrane || kind == VisualExitKind::GoldLeaf
            || kind == VisualExitKind::LightThreads || kind == VisualExitKind::SenkoHanabi
            || kind == VisualExitKind::GlassChime;
    }
    bool usesAtmosphere() const {
        return kind == VisualExitKind::Komorebi || kind == VisualExitKind::TrainWindows
            || kind == VisualExitKind::Moonbeam || kind == VisualExitKind::SumiFlow
            || kind == VisualExitKind::TapeWarp;
    }
    bool usesGlyphBounds() const {
        return kind == VisualExitKind::FilmBurn || kind == VisualExitKind::Eclipse
            || kind == VisualExitKind::InkBleed || kind == VisualExitKind::PaperTear
            || kind == VisualExitKind::WaterMist || kind == VisualExitKind::Stardust
            || kind == VisualExitKind::IridescentDust || kind == VisualExitKind::BellEcho
            || usesAtmosphere() || usesBurstSeeds();
    }
    bool usesSwordMotion() const {
        return kind >= VisualExitKind::IaiSlash && kind <= VisualExitKind::SnowMoonFlower;
    }
    bool usesCellBounds() const {
        return usesSwordMotion() || kind == VisualExitKind::Decode || kind == VisualExitKind::NeonTube
            || kind == VisualExitKind::ChimeSway || kind == VisualExitKind::TidalWave
            || kind == VisualExitKind::StringPluck || kind == VisualExitKind::SplitFlap;
    }
    bool fadesLineBand() const {
        return kind == VisualExitKind::Crt || kind == VisualExitKind::Glitch
            || kind == VisualExitKind::Vhs || kind == VisualExitKind::Hologram
            || usesCellBounds() || kind == VisualExitKind::Scramble || kind == VisualExitKind::Pixelate
            || kind == VisualExitKind::DimensionSlash || kind == VisualExitKind::BlackHole
            || kind == VisualExitKind::SpaceFold || kind == VisualExitKind::WaterRefraction
            || kind == VisualExitKind::MirrorFlip || kind == VisualExitKind::LensFocus
            || kind == VisualExitKind::LongExposure || kind == VisualExitKind::Backlight
            || kind == VisualExitKind::PrismDispersion || kind == VisualExitKind::FilmBurn
            || kind == VisualExitKind::Eclipse || kind == VisualExitKind::InkBleed
            || kind == VisualExitKind::PaperTear
            || kind == VisualExitKind::WaterMist || kind == VisualExitKind::Stardust
            || kind == VisualExitKind::IridescentDust || kind == VisualExitKind::BellEcho
            || usesAtmosphere() || usesBurstSeeds();
    }
    // source 与字形外框均使用截图局部坐标，碎屑始终取自当前笔画和注音的真实颜色。
    void composite(SkCanvas& canvas, const SkImage& source, const SkRect& ink,
                   float progress, bool vertical, bool reverse, float gridBudgetArea,
                   std::span<const SkRect> cells = {}, std::span<const BurstSeed> seeds = {}) const;

private:
    void drawSwordMotion(SkCanvas&, const SkImage&, const SkRect&, float progress, float em,
                         bool vertical, bool reverse, std::span<const SkRect> cells) const;
    void drawSparklers(SkCanvas&, const SkImage&, const SkRect& ink, float progress, float em,
                       std::span<const BurstSeed>) const;
    void drawKineticCells(SkCanvas&, const SkImage&, const SkRect& ink, float progress, float em,
                          bool reverse, std::span<const SkRect> cells) const;
    static void drawInkGlow(SkCanvas&, const SkImage&, float em, float flash,
                            std::uint32_t outer, std::uint32_t inner);
    void drawGlyphMorph(SkCanvas&, const SkImage&, const SkRect& ink, float progress, float em, bool vertical,
                        std::span<const BurstSeed>) const;
    void drawGlyphBurst(SkCanvas&, const SkImage&, const SkRect& ink, float progress, float em, bool vertical,
                        std::span<const BurstSeed>) const;
    void drawBellEcho(SkCanvas&, const SkImage&, const SkRect& ink, float progress, float em, bool vertical) const;
    void drawMistTransition(SkCanvas&, const SkImage&, const SkRect& ink, float progress, float em,
                            bool vertical, bool reverse) const;
    void drawPaper(SkCanvas&, const SkImage&, const SkRect& ink, float progress, float em,
                   bool vertical, bool reverse) const;
    void drawNeon(SkCanvas&, const SkImage&, const SkRect& ink, float progress, float em,
                  bool vertical, bool reverse, std::span<const SkRect> cells) const;
    void drawLight(SkCanvas&, const SkImage&, const SkRect& ink, float progress, float em,
                   bool vertical, bool reverse) const;
    void drawOptical(SkCanvas&, const SkImage&, const SkRect& ink, float progress, float em,
                     bool vertical, bool reverse) const;
    void drawSlashes(SkCanvas&, const SkImage&, const SkRect& ink, float progress, float em, bool vertical) const;
    void drawSignal(SkCanvas&, const SkImage&, const SkRect& ink, float progress, float em) const;
    void drawReconstruction(SkCanvas&, const SkImage&, const SkRect& ink, float progress, float em,
                            bool vertical, bool reverse, std::span<const SkRect> decodeCells) const;
};
} // namespace subtitle::skia
