#include "visual_exit.h"
#include "../../effects/unit_hash.h"
#include "include/core/SkCanvas.h"
#include "include/core/SkColorFilter.h"
#include "include/core/SkImage.h"
#include "include/core/SkPaint.h"
#include "include/core/SkPathBuilder.h"
#include <algorithm>
#include <cmath>

namespace subtitle::skia {
namespace {
using krok::subtitle::native::effects::fxUnitHash;
constexpr float pi = 3.14159265f;

float ease(float a, float b, float x) {
    const float t = std::clamp((x - a) / (b - a), 0.f, 1.f);
    return t * t * (3.f - 2.f * t);
}

struct Column {
    SkRect glyph, slice;
};

void stamp(SkCanvas& canvas, const SkImage& source, SkRect slice, float opacity,
           float dx = 0, float dy = 0, SkColor tint = SK_ColorTRANSPARENT) {
    if (opacity <= 0 || slice.isEmpty()) return;
    SkPaint paint;
    paint.setAlphaf(opacity);
    if (tint) paint.setColorFilter(SkColorFilters::Blend(tint, SkBlendMode::kSrcIn));
    canvas.drawImageRect(&source, slice, slice.makeOffset(dx, dy), SkSamplingOptions(SkFilterMode::kLinear),
                         &paint, SkCanvas::kStrict_SrcRectConstraint);
}

// 每轮先露出下一块牌的上半，再让翻叶的背面落到下半。中间牌取自本行的其他字。
void flap(SkCanvas& canvas, const SkImage& source, const std::vector<Column>& columns, size_t i, float t, float em) {
    const auto& [glyph, slice] = columns[i];
    const float show = ease(0.f, .06f, t) * (1.f - ease(.88f, 1.f, t));
    const float clock = 3.f * ease(.06f, .88f, t);
    const int step = std::min(int(clock), 2);
    const float phase = clock - step;
    const float tilt = std::cos(pi * phase);
    const float cx = glyph.centerX(), cy = glyph.centerY();
    const float w = std::min(1.06f * em, std::max(glyph.width() + .10f * em, .88f * em));
    const float h = std::max(.54f * em, glyph.height() * .55f);
    const auto plate = SkRect::MakeLTRB(std::max(slice.left(), cx - .5f*w), cy - h,
                                        std::min(slice.right(), cx + .5f*w), cy + h);
    if (plate.isEmpty()) return;
    SkPaint brush;
    brush.setAntiAlias(true);
    const auto rect = [&](SkRect box, SkColor color, float alpha) {
        brush.setColor(color);
        brush.setAlphaf(show * alpha);
        canvas.drawRoundRect(box, .046f * em, .046f * em, brush);
    };
    rect(plate.makeOutset(.012f * em, .022f * em), 0xff090f1e, .94f);
    const auto leaf = [&](int page, bool top, float scale, bool moving) {
        if (scale < .002f) return;
        SkAutoCanvasRestore save(&canvas, true);
        canvas.translate(0.f, cy);
        canvas.scale(1.f, scale);
        canvas.translate(0.f, -cy);
        const auto half = SkRect::MakeLTRB(plate.left(), top ? plate.top() : cy, plate.right(), top ? cy : plate.bottom());
        rect(half, top ? 0xff34435b : 0xff212c41, 1.f);
        if (page < 3) {
            SkAutoCanvasRestore letter(&canvas, true);
            const auto& next = columns[(i + page) % columns.size()];
            auto part = next.slice;
            // 过渡字牌只印借用的正文。用整列会把上方假名的一小截带进翻叶。
            if (page && !part.intersect(next.glyph.makeOutset(.014f * em, .014f * em))) return;
            if (top) part.fBottom = next.glyph.centerY();
            else part.fTop = next.glyph.centerY();
            if (page) {
                const float fit = std::min({1.f, .89f * plate.width() / next.glyph.width(),
                                            .90f * plate.height() / next.glyph.height()});
                canvas.translate(plate.centerX(), cy);
                canvas.scale(fit, fit);
                canvas.translate(-next.glyph.centerX(), -next.glyph.centerY());
            }
            stamp(canvas, source, part, page ? .84f : 1.f);
        }
        if (moving) rect(half, top ? 0xff0a1024 : 0xffbfdaff, (1.f - scale) * (top ? .68f : .32f));
    };
    if (tilt < 1.f) leaf(step + 1, true, 1.f, false);
    if (tilt > -1.f) leaf(step, false, 1.f, false);
    if (tilt > 0) leaf(step, true, tilt, true);
    else leaf(step + 1, false, -tilt, true);
    rect(SkRect::MakeLTRB(plate.left(), cy - .015f*em, plate.right(), cy + .015f*em), 0xff060b15, .97f);
    for (float x : {plate.left(), plate.right()}) {
        rect(SkRect::MakeXYWH(x - .018f*em, cy - .045f*em, .036f*em, .09f*em), 0xffcebfa9, .96f);
    }
}

void pluck(SkCanvas& canvas, const SkImage& source, const Column& col, float t, float em) {
    const float alpha = 1.f - ease(.45f, .96f, t);
    const float amplitude = ease(0.f, .56f, t) * (1.f - ease(.6f, 1.f, t));
    const float y = col.glyph.bottom() + em * .10f;
    const float x = col.glyph.centerX();
    const float span = em * .53f;
    const float phase = (t * 8.2f - t*t*2.4f) * pi;
    const float dy = .29f * em * amplitude * std::sin(phase);
    SkPathBuilder string;
    string.moveTo(x - span, y).quadTo(x, y + 2.f * dy, x + span, y);
    SkPaint pen;
    pen.setAntiAlias(true);
    pen.setStyle(SkPaint::kStroke_Style);
    pen.setStrokeWidth(std::max(.8f, em * .014f));
    pen.setColor(0xffffdf95);
    pen.setAlphaf(amplitude);
    canvas.drawPath(string.detach(), pen);
    for (float sign : {-1.f, 1.f}) {
        const float offset = .26f * em * amplitude * std::sin(phase + sign * .73f);
        stamp(canvas, source, col.slice, .39f * amplitude, 0, offset, sign < 0 ? 0xffffbe62 : 0xffffedcc);
    }
    stamp(canvas, source, col.slice, alpha, 0, dy);
}
} // namespace

void VisualExit::drawKineticCells(SkCanvas& canvas, const SkImage& source, const SkRect& ink, float p, float em,
                                  bool reverse, std::span<const SkRect> cells) const {
    // 正文与振假名共享同一列。分隔线取字间空白的中点，对齐像素，首尾保留描边和阴影。
    std::vector<Column> columns;
    columns.reserve(cells.size());
    const auto width = float(source.width()), height = float(source.height());
    float boundary = reverse ? width : 0.f;
    for (size_t i = 0; i < cells.size(); ++i) {
        const auto box = cells[i].makeOffset(ink.left(), ink.top());
        float edge = reverse ? 0.f : width;
        if (i + 1 < cells.size()) {
            const auto next = cells[i+1].makeOffset(ink.left(), ink.top());
            const float gap = reverse ? box.left() + next.right() : box.right() + next.left();
            edge = std::clamp(std::round(.5f * gap), reverse ? 0.f : boundary, reverse ? boundary : width);
        }
        const auto slice = SkRect::MakeLTRB(std::min(boundary, edge), 0.f, std::max(boundary, edge), height);
        if (!slice.isEmpty()) columns.push_back({box, slice});
        boundary = edge;
    }
    if (columns.empty()) columns.push_back({ink, SkRect::MakeWH(width, height)});
    for (size_t i = 0; i < columns.size(); ++i) {
        const auto& col = columns[i];
        const float along = columns.size() == 1 ? .5f : float(i) / float(columns.size() - 1);
        const float stagger = kind == VisualExitKind::TidalWave ? .47f : .32f;
        const float t = columns.size() == 1 ? p : (p - along * stagger) / (1.f - stagger);
        if (t >= 1.f) continue;
        if (t <= 0.f) {
            stamp(canvas, source, col.slice, 1.f);
        } else if (kind == VisualExitKind::SplitFlap) {
            flap(canvas, source, columns, i, t, em);
        } else if (kind == VisualExitKind::StringPluck) {
            pluck(canvas, source, col, t, em);
        } else {
            SkAutoCanvasRestore save(&canvas, true);
            const float x = col.glyph.centerX(), y = col.glyph.centerY();
            if (kind == VisualExitKind::ChimeSway) {
                const float ring = std::sin((2.55f + .67f * fxUnitHash(unsigned(i), 1)) * pi * t);
                const float angle = 22.f * ease(0.f, .63f, t) * ring;
                canvas.rotate(angle, x, y - 1.28f * em);
                canvas.translate(0.f, -.38f * em * t*t);
            } else {
                const float rise = std::sin(2.f * pi * t) * ease(0, .26f, t);
                const float crest = -.48f * rise + .56f * t*t;
                canvas.translate(x, y + em * crest);
                canvas.scale(1.f - .055f * rise, 1.f + .12f * rise);
                canvas.translate(-x, -y);
                stamp(canvas, source, col.slice, .33f * std::sin(pi*t), 0, .12f*em*rise, 0xff79ebff);
            }
            stamp(canvas, source, col.slice, 1.f - ease(.38f, 1.f, t));
        }
    }
}
} // namespace subtitle::skia
