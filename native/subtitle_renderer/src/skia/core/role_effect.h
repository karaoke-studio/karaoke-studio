#pragma once
#include "bitmap_guide.h"
#include "singing_scale.h"
#include "include/core/SkColor.h"
#include "include/core/SkShader.h"
#include <memory>
#include <optional>
#include <string>

namespace subtitle::skia {
class CharacterMotion;

// Each phase can have a different clock and centre on the same glyph.
struct CellMotion {
    std::string effect = "inherit", scope = "cell";
    float strength = 1.f, runAccent = 0.f;
    int first = 0, last = 0, count = 0, startMs = 0, endMs = 0, durationMs = 0;
    SkRect bounds = SkRect::MakeEmpty();
};

struct AttachedDrop {
    bool aboveText = false;
    float size = 0.f, density = 0.f, speed = 1.f;
    int lifeMinMs = 0, lifeMaxMs = 0;
    SkColor color = SK_ColorWHITE, color2 = SK_ColorWHITE;
    sk_sp<SkShader> shader;
};

struct RoleEffect {
    CellMotion entry, sing, exit;
    SingingScale singingScale;
    std::shared_ptr<const CharacterMotion> characterMotion;
    int runCount = 0, runEndMs = 0;
    SkRect runBounds = SkRect::MakeEmpty();
    AttachedDrop drip;
    float wave = 0.f, shine = 0.f, em = 0.f, imageStrength = 1.f;
    int runFirst = 0, runStartMs = 0;
    std::string imageMotion = "float";
    SkRect iconBox = SkRect::MakeEmpty();
    sk_sp<SkImage> icon;
    std::shared_ptr<const BitmapGuideAnimation> iconAnimation;
};
}
