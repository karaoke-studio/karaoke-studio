#include "role_ornaments.h"
#include "character_transform.h"
#include "role_effect.h"
#include "../../effects/unit_hash.h"
#include "include/core/SkCanvas.h"
#include "include/core/SkPaint.h"
#include "include/core/SkPathBuilder.h"
#include <algorithm>
#include <cmath>
#include <cstdint>
#include <numbers>

namespace subtitle::skia {
namespace {
using krok::subtitle::native::effects::fxUnitHash;
constexpr float pi = std::numbers::pi_v<float>;

float smooth(float t) {
    t = std::clamp(t, 0.f, 1.f);
    return t * t * (3.f - 2.f * t);
}

SkPaint tint(SkColor4f color, float light = 0.f, float alpha = 1.f) {
    SkPaint paint;
    paint.setAntiAlias(true);
    paint.setColor4f({std::lerp(color.fR, 1.f, light), std::lerp(color.fG, 1.f, light),
                      std::lerp(color.fB, 1.f, light), color.fA * alpha});
    return paint;
}

void outlined(SkCanvas& canvas, const SkPath& shape, SkColor4f color, float width, const sk_sp<SkShader>& shader) {
    auto rim = tint(color, .86f);
    rim.setStyle(SkPaint::kStroke_Style);
    rim.setStrokeWidth(width);
    rim.setStrokeJoin(SkPaint::kRound_Join);
    canvas.drawPath(shape, rim);
    auto paint = tint(color);
    if (shader) paint.setShader(shader);
    canvas.drawPath(shape, paint);
}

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

// Use an actual lower contour, even on open shapes like U or a pair of separated stems.
// Control points alone can lie well outside a curved stroke.
SkPoint dripRoot(const SkPath& glyph) {
    const auto& box = glyph.getBounds();
    SkPoint root = glyph.getPoint(0);
    float best = box.top() - box.width();
    const auto consider = [&](SkPoint p, float bonus) {
        const float score = p.y() - .14f * std::abs(p.x() - box.centerX()) + bonus;
        if (score > best) {
            best = score;
            root = p;
        }
    };
    SkPath::Iter it(glyph, true);
    while (const auto edge = it.next()) {
        const auto points = edge->fPoints;
        if (points.size() < 2) continue;
        const auto end = points[points.size() - 1];
        consider(end, 0.f);
        // On a flat base prefer the middle of the stroke over a corner.
        if (edge->fVerb == SkPathVerb::kLine)
            consider((points[0] + end) * .5f, .08f * std::abs(end.x() - points[0].x()));
    }
    return root;
}

}

void drawRoleDrop(SkCanvas& canvas, const RoleEffect& fx, const SkPath& glyph, const CharacterTransformState& pose,
                  int index, int timeMs, int cellStartMs, int cellEndMs, float edge, bool vertical) {
    const auto& drip = fx.drip;
    if (timeMs <= cellStartMs || drip.size <= 0.f || drip.density <= 0.f || glyph.isEmpty()) return;
    // One drop per three letters at normal density. Keep short runs visible too.
    const float sequence = float(index - fx.runFirst) * .381966f;
    if (sequence - std::floor(sequence) >= drip.density / 3.f) return;
    const auto seed = std::uint32_t(index) + std::uint32_t(cellStartMs) * 31u;
    auto color = SkColor4f::FromColor(fxUnitHash(seed, 1) < .5f ? drip.color : drip.color2);
    color.fA *= pose.opacity;
    const float elapsed = float(timeMs - cellStartMs);
    if (drip.lifeMinMs > 0) {
        const float life = std::lerp(float(drip.lifeMinMs), float(drip.lifeMaxMs), fxUnitHash(seed, 2));
        if (elapsed >= life) return;
        color.fA *= smooth((life - elapsed) / (.25f * life));
    }
    const float age = elapsed * drip.speed;
    const float grow = smooth(age / std::clamp(float(cellEndMs - cellStartMs), 145.f, 225.f));
    const float ripple = std::sin(age * .0065f + float(index) * 2.4f);
    const auto box = glyph.getBounds();
    const float radius = std::min(.10f * fx.em, .48f * box.width());
    const float r = radius * std::sqrt(drip.size * grow);
    if (r < .4f) return;
    const float h = fx.em * (.38f + .085f * ripple) * drip.size * grow;
    // Keep a fixed root for the entire growth cycle, leaving room for the tip and outline.
    SkPoint root;
    if (drip.aboveText) {
        const float margin = 1.8f * radius * std::sqrt(drip.size) + .06f * fx.em;
        const float length = .465f * fx.em * drip.size;
        root = vertical ? SkPoint{edge - margin, box.centerY() - .5f * length}
                        : SkPoint{box.centerX(), edge - margin - length};
    } else {
        root = dripRoot(glyph);
    }
    SkAutoCanvasRestore restore(&canvas, true);
    if (pose.transformed) canvas.concat(pose.matrix);
    canvas.translate(root.x(), root.y() - .45f * r);
    SkPathBuilder drop;
    if (drip.aboveText) {
        // A detached droplet tapers to a point instead of ending at a flat glyph edge.
        drop.moveTo(0, 0)
            .cubicTo(-.16f * r, h * .34f, -1.3f * r, h * .63f, -1.3f * r, h)
            .cubicTo(-1.3f * r, h + 1.7f * r, 1.3f * r, h + 1.7f * r, 1.3f * r, h)
            .cubicTo(1.3f * r, h * .63f, .16f * r, h * .34f, 0, 0).close();
    } else {
        drop.moveTo(-1.3f * r, 0)
            .cubicTo(-.32f * r, h * .46f, -1.12f * r, h * .68f, -r, h)
            .cubicTo(-.93f * r, h + 1.22f * r, .93f * r, h + 1.22f * r, r, h)
            .cubicTo(1.12f * r, h * .68f, .32f * r, h * .46f, 1.3f * r, 0);
    }
    outlined(canvas, drop.detach(), color, .45f * r, drip.shader);
    canvas.drawOval(SkRect::MakeXYWH(-.61f * r, h - .31f * r, .39f * r, .64f * r), tint(color, .66f));
}

void drawRoleOrnaments(SkCanvas& canvas, const RoleEffect& fx, const SkPath& glyph, const CharacterTransformState& pose,
                       int index, int timeMs, int cellStartMs, int cellEndMs,
                       int displayStartMs, int displayEndMs) {
    if (timeMs < displayStartMs || timeMs >= displayEndMs || pose.opacity <= 0.f) return;
    if (index == fx.runFirst) drawIcon(canvas, fx, pose.opacity, timeMs, displayStartMs);
    if (!fx.drip.aboveText)
        drawRoleDrop(canvas, fx, glyph, pose, index, timeMs, cellStartMs, cellEndMs, 0.f, false);
}
}
