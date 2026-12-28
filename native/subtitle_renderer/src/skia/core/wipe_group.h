#pragma once
#include "resolved_scene.h"
#include "include/core/SkRect.h"

class SkCanvas;
namespace subtitle::skia {
// How a reading's owner cell moves this frame; its shadow follows the same pose.
struct ReadingMotion {
    float opacity = 1.f;
    SkMatrix pose = SkMatrix::I();
    // Present only in the geometry window: readings then move around their own pivots.
    std::optional<SkPoint> ownerPivot;
    std::optional<float> entryScale;
    const UtopiaTransition* exit = nullptr;
    int followingDone = 0;
};
class PreparedWipeGroup {
public:
    explicit PreparedWipeGroup(const ResolvedRubyGroup&, bool noWipe = false, bool vertical = false,
                               std::optional<std::size_t> glowOffset = std::nullopt);
    std::optional<std::size_t> fadeOwner() const { return fadeOwner_; }
    const auto& puddingSpan() const { return puddingSpan_; }
    const auto& roleSpan() const { return roleSpan_; }
    std::optional<std::size_t> utopiaExitOwner() const { return utopiaExitOwner_; }
    const SkRect& inkBounds() const { return bounds_; }
    bool spins() const { return spinPivot_.has_value(); }
    bool drips() const { return drip_; }
    bool lower() const { return lower_; }
    SkMatrix spinMatrix(const CharacterTransformState& owner) const;
    void draw(SkCanvas&, int timeMs, const SingingScale&, float originX, float opacity, float viewportHeight,
              const SkMatrix& pose = SkMatrix::I(), std::optional<SkPoint> ownerPivot = {},
              std::optional<float> entryScale = {}) const;
    void drawShadow(SkCanvas&, int timeMs, const SingingScale&, float originX,
                    const ReadingMotion& motion = {}) const;
    void drawUtopiaExit(SkCanvas&, int timeMs, int followingDone, const UtopiaTransition&,
                        float originX, float viewportHeight) const;
    void drawGlowSource(SkCanvas&, const PreparedGlow&, int timeMs, bool after,
                        const SingingScale&, float originX, float opacity,
                        const UtopiaTransition* exit = nullptr, int followingDone = 0,
                        std::optional<float> entryScale = {}) const;
    void compositeTransformedGlow(SkCanvas&, const PreparedGlow&, int timeMs, bool after, float opacity, const SkMatrix&) const;
    void drawScanline(SkCanvas&, const ScanlineBand&, int timeMs, const SingingScale&, float originX) const;
private:
    void drawSinging(SkCanvas&, int timeMs, const SingingScale&, float originX, bool afterVisible,
                     float opacity, float viewportHeight, const UtopiaTransition* exit = nullptr,
                     int followingDone = 0, std::optional<float> entryScale = {}) const;
    SkMatrix unitPose(const ResolvedCell&, const SkMatrix& pose, std::optional<SkPoint> ownerPivot) const;
    float wipeStart() const;
    float frontAt(int timeMs, float startEdge) const;
    sk_sp<SkShader> fillShader(const SkCanvas&, bool after, int timeMs) const;
    std::vector<ResolvedCell> cells_;
    StaticShadow shadow_;
    std::vector<StaticShadow> cellShadows_;
    std::optional<std::size_t> glowOffset_;
    std::optional<std::size_t> fadeOwner_;
    std::optional<std::pair<std::size_t, std::size_t>> puddingSpan_, roleSpan_;
    std::optional<std::size_t> utopiaExitOwner_;
    SkRect bounds_;
    bool phaseOutlines_ = false;
    bool noWipe_ = false;
    bool vertical_ = false;
    bool rightToLeft_ = false;
    std::optional<SkPoint> spinPivot_;
    bool affine_ = false;
    bool lower_ = false;
    bool drip_ = false;
    std::array<sk_sp<SkShader>, 2> fillGradients_;
    std::array<ImageFill, 2> fillImages_;
    std::array<sk_sp<SkShader>, 2> outlineGradients_, outerOutlineGradients_;
    ScanlineGradients scanlineGradients_;
    std::array<ImageFill, 2> outlineImages_, outerOutlineImages_;
    std::array<MaterialPaint, 2> fillMaterials_, outlineMaterials_, outerOutlineMaterials_;
    std::vector<BodyPaint> cellPaints_;
    float wipeFeather_ = 0.f;
    // Outer outline, primary outline and fill shaders of one phase.
    std::array<sk_sp<SkShader>, 3> layerShaders(const SkCanvas&, bool after, int timeMs) const;
    std::array<sk_sp<SkShader>, 3> cellShaders(const SkCanvas&, std::size_t index, bool after, int timeMs,
                                               const std::array<sk_sp<SkShader>, 3>& shared,
                                               const SkMatrix* pose) const;
};
}
