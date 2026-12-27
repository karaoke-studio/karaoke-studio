#include "role_ornaments.h"
#include "character_transform.h"
#include "role_effect.h"
#include "include/core/SkCanvas.h"
#include "include/core/SkPaint.h"
#include <algorithm>
#include <cmath>
#include <cstdint>
#include <numbers>

namespace subtitle::skia {
namespace {
constexpr float pi = std::numbers::pi_v<float>;

// The image belongs to the run, independent of the singing pose of its first letter.
void drawIcon(SkCanvas& canvas, const RoleEffect& fx, float opacity, int timeMs, int displayStartMs) {
    const auto& box = fx.iconBox;
    if (box.isEmpty()) return;
    const auto elapsed = std::int64_t(timeMs) - displayStartMs;
    const SkImage* image = fx.icon.get();
    if (const auto& frames = fx.iconAnimation; frames && !frames->empty() && frames->back().endMs > 0) {
        const auto phase = elapsed % frames->back().endMs;
        const auto frame = std::upper_bound(frames->begin(), frames->end(), phase,
            [](auto t, const BitmapGuideFrame& item) { return t < item.endMs; });
        image = frame->image.get();
    }
    if (!image) return;

    const float age = float(timeMs - fx.runStartMs);
    const float beat = std::sin(pi * std::clamp((age + 105.f) / 345.f, 0.f, 1.f));
    const float sway = std::sin(float(elapsed) * .0045f);
    float lift = 0.f, angle = 0.f, scale = 1.f;
    if (fx.imageMotion == "pop") {
        lift = .13f * beat;
        scale += .18f * beat * fx.imageStrength;
        angle = 10.f * beat;
    } else if (fx.imageMotion == "swing") {
        angle = 12.f * sway + 14.f * beat;
        lift = .07f * beat;
    } else {
        lift = .065f * sway + .09f * beat;
        angle = 5.f * sway;
    }

    SkAutoCanvasRestore restore(&canvas, true);
    canvas.translate(box.centerX(), box.centerY() - lift * fx.em * fx.imageStrength);
    canvas.rotate(angle * fx.imageStrength);
    const float fit = std::min(box.width() / image->width(), box.height() / image->height());
    canvas.scale(fit * scale, fit * scale);
    SkPaint paint;
    paint.setAntiAlias(true);
    paint.setAlphaf(opacity);
    canvas.drawImage(image, -.5f * image->width(), -.5f * image->height(),
                     SkSamplingOptions(SkFilterMode::kLinear), &paint);
}

}

void drawRoleOrnaments(SkCanvas& canvas, const RoleEffect& fx, const CharacterTransformState& pose,
                       int index, int timeMs,
                       int displayStartMs, int displayEndMs) {
    if (timeMs < displayStartMs || timeMs >= displayEndMs || pose.opacity <= 0.f) return;
    if (index == fx.runFirst) drawIcon(canvas, fx, pose.opacity, timeMs, displayStartMs);
}
}
