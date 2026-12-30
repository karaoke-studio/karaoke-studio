#pragma once
#include "include/core/SkPath.h"
#include "character_fade.h"
#include "character_geometry.h"
#include "character_motion.h"
#include "character_transform.h"
#include "line_animation.h"
#include "noise_transition.h"
#include "visual_exit.h"
#include "text_scramble.h"
#include "post_filter.h"
#include "scanline_band.h"
#include "shape_signal.h"
#include "volume_signal.h"
#include "sing_particles.h"
#include "solid_outline.h"
#include "subtitle_gradient.h"
#include "image_fill.h"
#include "static_shadow.h"
#include "static_glow.h"
#include "bitmap_guide.h"
#include "role_effect.h"
#include "line_band.h"
#include "audio_visualizer.h"
#include "singing_scale.h"
#include "utopia_transition.h"
#include "../../model/wipe_point.h"
#include <array>
#include <cstdint>
#include <optional>
#include <vector>

namespace subtitle::skia {
// Final physical geometry. No font lookup, shaping, layout or timing allocation
// is allowed in PreparedScene's resolved-input path or in a frame draw.
struct ResolvedCell {
    SkPath path;
    float left = 0, right = 0;
    int startMs = 0, endMs = 0;
    std::uint32_t before = 0, after = 0;
    std::vector<krok::subtitle::native::WipePoint> wipePoints;
    bool adjustedWipeEnd = false; // Configuration-only validation marker; never changes time.
    float top = 0, bottom = 0; // Fixed vertical cell box; wipe axis on vertical lines only.
    std::optional<SolidOutline> outline;
    std::optional<SolidOutline> outerOutline;
    CharacterPivot pivot;
    float strokeFlashWidth = 0;
    std::optional<BitmapGuide> bitmap; // bitmap_guide_schema=1: drawn instead of the empty path.
    int bodyPaintIndex = -1;
    float strokeFlashStrength = 1.f;
    krok::subtitle::native::RgbaColor strokeFlashColor;
    // A reading's own pivot for affine owner motion, kept apart from the
    // singing pivot so a zoom pulse and a geometry transition compose.
    std::optional<SkPoint> affinePivot;
    std::array<bool, 2> glyphGlow{};
    GlowGradients glowGradients{};
    std::optional<bool> roleNoWipe;
    std::optional<float> roleFeather;
};
struct ResolvedRubyGroup {
    std::vector<ResolvedCell> cells;
    StaticShadow shadow;
    std::optional<StaticGlow> glow;
    std::optional<std::size_t> fadeOwner;
    std::optional<SkPoint> spinPivot;
    bool affine = false;
    bool lower = false;
    std::array<sk_sp<SkShader>, 2> fillGradients;
    std::array<ImageFill, 2> fillImages;
    int glowStyle = -1;
    bool rightToLeft = false;
    std::optional<std::size_t> utopiaExitOwner;
    std::array<sk_sp<SkShader>, 2> outlineGradients, outerOutlineGradients;
    ScanlineGradients scanlineGradients;
    bool drip = false;
    // Owner cells under this reading leave together, after its last cell (GPU clamp).
    std::optional<std::pair<std::size_t, std::size_t>> utopiaExitSpan;
    GlowImages glowImages{};
    std::array<ImageFill, 2> outlineImages{}, outerOutlineImages{};
    std::array<MaterialPaint, 2> fillMaterials{}, outlineMaterials{}, outerOutlineMaterials{};
    std::vector<BodyPaint> cellPaints;
    float wipeFeather = 0.f;
    std::vector<StaticShadow> cellShadows;
    // Inclusive base-cell range. The reading retains its own wipe clock.
    std::optional<std::pair<std::size_t, std::size_t>> puddingSpan, roleSpan;
};
enum class ParticleEntryGlow { None, Standard, SampledSymbols };

struct ResolvedLine {
    std::vector<ResolvedCell> cells;
    int startMs = 0, endMs = 0;
    struct Translation { int startMs, endMs; float x, y; };
    std::vector<Translation> translations;
    struct TitleWindow { int startMs, endMs, fadeInMs, fadeOutMs; };
    std::vector<TitleWindow> titleWindows;
    // A title stays below the lyrics and outside their viewport. Without titleWindows it is
    // timed and animated like a lyric line.
    bool title = false;
    // Optional placement of a whole title block, computed from its measured rows.
    struct TitlePlacement {
        float scale = 1.f, x = 0.f, y = 0.f, opacity = 1.f;
        bool visualizerLayer = false;
    };
    TitlePlacement titlePlacement;
    // One continuous wipe front clips every path in the group. Unit clocks
    // are final values; neither grouping nor timing is resolved while drawing.
    std::vector<ResolvedRubyGroup> rubyGroups;
    bool noWipe = false; // Whole-cell color switches at the final clock endpoint.
    bool wipeRightToLeft = false; // Physical wipe direction, never authored clock ownership or text shaping.
    // vertical_solid_schema=1: the front runs along y over each cell's top/bottom;
    // wipeRightToLeft then means bottom-to-top (the existing GPU's reverse vertical).
    bool vertical = false;
    LineAnimation animation;
    sk_sp<SkShader> beforeGradient, afterGradient;
    sk_sp<SkShader> beforeOutlineGradient, afterOutlineGradient, beforeOuterGradient, afterOuterGradient;
    LineImageFills images; // Device-anchored static image paints; take precedence over gradients.
    LineMaterialFills materials; // Time-evaluated SkSL surface material paints.
    std::vector<BodyPaint> roleBodyPaints;
    StaticShadow shadow;
    std::vector<StaticShadow> cellShadows;
    StaticGlow glow;
    SkRect bodyGlowTransitionBounds = SkRect::MakeEmpty();
    struct RoleGlow { StaticGlow glow; std::vector<std::size_t> cells; GlowGradients gradients; GlowImages images{}; };
    std::vector<RoleGlow> roleGlows;
    NoiseTransition noise;
    VisualExit visualEntry, visualExit;
    TextScramble scramble;
    CharacterFade characterFade;
    CharacterGeometry characterGeometry;
    bool rubyGeometryComposition = false;
    // The transition, not the singing pose, owns cells inside its window.
    bool geometryOwnsPose = false;
    ParticleEntryGlow particleEntryGlow = ParticleEntryGlow::None;
    SingingScale singingScale;
    float rubySingingOrigin = 0;
    UtopiaTransition utopiaTransition;
    bool transformedWipe = false;
    float wipeFeather = 0.f;
    PostFilterChain postFilters;
    ScanlineBand scanline;
    std::optional<ShapeSignal> shapeSignal;
    std::optional<VolumeSignal> volumeSignal;
    std::vector<SingParticleBurst> particles;
    std::vector<RoleEffect> roleEffects;
    ParticleVisibility particleVisibility;
    SkRect lineBand = SkRect::MakeEmpty();
    LineBandTransition lineBandTransition;
    CharacterMotionSpec characterMotion;
    bool hidden = false;
};
struct ResolvedSubtitleInput {
    int width = 0, height = 0;
    std::vector<ResolvedLine> lines;
    SkMatrix viewport = SkMatrix::I();
    LineBandTexture lineBand;
    std::shared_ptr<const AudioVisualizer> visualizer; // drawn under every subtitle element
};
}
