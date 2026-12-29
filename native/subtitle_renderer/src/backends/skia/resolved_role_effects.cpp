#include "resolved_role_effects.h"
#include "image_fill_cache.h"
#include "../render_backend.h"
#include "../../protocol/json_value.h"
#include "../../protocol/render_config_parser.h"
#include "../../scene/paint_projection.h"
#include "core/subtitle_gradient.h"
#include "../../skia/core/resolved_scene.h"
#include <QtCore/QFileInfo>
#include <QtCore/QJsonArray>
#include <QtGui/QColor>
#include <QtGui/QImageReader>
#include <algorithm>
#include <cmath>

namespace krok::subtitle::native {
namespace {
using ::subtitle::skia::ResolvedLine;
using ::subtitle::skia::RoleEffect;

double number(const QJsonValue& v, double minimum, double maximum) {
    const double value = v.toDouble();
    if (!v.isDouble() || !std::isfinite(value) || value < minimum || value > maximum)
        throw BackendError("Skia 角色动效数值无效");
    return value;
}

int integer(const QJsonValue& v, int maximum) {
    const double n = number(v, 0, maximum);
    if (int(n) != n) throw BackendError("Skia 角色动效下标或时长无效");
    return int(n);
}

::subtitle::skia::CellMotion readMotion(const QJsonObject& span, const char* phase,
                                         std::initializer_list<const char*> options, const char* label) {
    ::subtitle::skia::CellMotion motion;
    if (!span.contains(phase)) return motion;
    const auto spec = span.value(phase).toObject();
    using protocol::knownStringValue;
    motion.effect = knownStringValue(spec, "effect", "inherit", options, label).toStdString();
    motion.scope = knownStringValue(spec, "scope", "cell", {"cell", "run", "line"}, "动画范围").toStdString();
    motion.strength = float(number(spec.value("strength"), 0, 2));
    if (QLatin1String(phase) != QLatin1String("sing")) motion.durationMs = integer(spec.value("duration_ms"), 3600000);
    if (spec.contains("run_accent")) motion.runAccent = float(number(spec.value("run_accent"), 0, 2));
    return motion;
}

::subtitle::skia::SingingScale readSingingScale(const std::string& effect, const QJsonObject& values) {
    ::subtitle::skia::SingingScale scale;
    const auto param = [&](const char* key, int min, int max, int fallback) {
        if (!values.contains(key)) return fallback;
        const int value = integer(values.value(key), max);
        if (value < min) throw BackendError("Skia 角色唱字动画参数超出范围");
        return value;
    };
    if (effect == "zoom_pulse") {
        scale.active = scale.zoomPulse = true;
        scale.curveLevel = param("zoom_pulse_curve_level", 0, 5, 1);
        scale.peakPercent = param("zoom_pulse_peak_pct", 100, 200, 125);
    } else if (effect == "pudding_sing") {
        scale.puddingStrength = param("pudding_strength_pct", 0, 400, 100) * .01f;
        scale.puddingSpeedPct = param("pudding_speed_pct", 25, 400, 100);
        scale.active = scale.puddingStrength > 0.f;
    } else {
        scale.active = effect == "utopia";
    }
    return scale;
}

void readTransitions(RoleEffect& fx, const QJsonObject& spec, double dpr) {
    fx.em = float(number(spec.value("em"), 1, 1e5) * dpr);
    fx.entry = readMotion(spec, "entry", {
        "inherit", "none", "drop", "float", "pop", "fade", "char_fade", "char_drip", "spin_flip", "utopia",
        "tracking_in", "wave_in", "stretch_in", "random_zoom", "star_drop", "slide_in", "rise", "pudding_bounce",
        "sparkle", "ripple", "note", "heart", "flame", "feather", "lightning", "petal", "snow", "snow_solid",
    }, "角色入场");
    fx.exit = readMotion(spec, "exit", {
        "inherit", "none", "drop", "float", "pop", "fade", "char_fade", "char_drip", "spin_flip", "utopia",
        "scatter_out", "converge_out", "stretch_out", "random_zoom", "candle_out", "star_return",
        "slide_out", "rise", "pudding_bounce",
        "sparkle", "ripple", "note", "heart", "flame", "feather", "lightning", "petal", "snow", "snow_solid",
    }, "角色退场");
}

void loadDrop(RoleEffect& fx, const QJsonObject& spec, SkiaImageFillCache& images, float dpr) {
    if (!spec.contains("drip")) return;
    const auto drop = spec.value("drip").toObject();
    auto& data = fx.drip;
    data.aboveText = drop.value("above_text").toBool();
    data.size = float(number(drop.value("size"), 0, 100)) / .4f;
    data.density = float(number(drop.value("count"), 0, 10000)) / 14.f;
    data.speed = float(number(drop.value("speed"), 0, 1000));
    if (drop.contains("life_ms")) {
        const auto life = drop.value("life_ms").toArray();
        if (life.size() != 2) throw BackendError("Skia 液滴寿命范围无效");
        data.lifeMinMs = integer(life[0], 10000);
        data.lifeMaxMs = integer(life[1], 10000);
    }
    const auto primary = drop.value("color").toString();
    const auto color = QColor::fromString(primary);
    const auto color2 = QColor::fromString(drop.value("color2").toString(primary));
    if (!color.isValid() || !color2.isValid()) throw BackendError("Skia 液滴颜色无效");
    data.color = color.rgba();
    data.color2 = color2.rgba();
    if (drop.contains("fill")) {
        const auto fill = protocol::paintFillSpec(drop.value("fill").toObject(), primary);
        const auto paint = scene::projectPaint(fill, primary);
        const float size = fx.em * data.size;
        data.shader = paint.mode == "image" ? images.fill(paint, dpr).shaderAt(SkMatrix::I())
            : ::subtitle::skia::lineGradient(paint, SkRect::MakeLTRB(-.14f * size, 0, .14f * size, .5f * size), 0);
    }
}

void loadIcon(RoleEffect& effect, const QJsonObject& spec, SkiaImageFillCache& images, double dpr) {
    const auto path = spec.value("image").toString();
    if (path.isEmpty()) return;
    effect.imageStrength = float(number(spec.value("image_strength"), 0, 2));
    const auto box = spec.value("icon_box").toArray();
    if (box.size() != 4) throw BackendError("Skia 角色图片位置无效");
    const auto px = [&](int i) { return float(number(box[i], -1e6, 1e6) * dpr); };
    effect.iconBox = SkRect::MakeLTRB(px(0), px(1), px(2), px(3));
    if (effect.iconBox.isEmpty()) throw BackendError("Skia 角色图片尺寸无效");
    effect.imageMotion = protocol::knownStringValue(spec, "image_motion", "float",
                                                   {"float", "pop", "swing"}, "角色图片动作").toStdString();
    // A file removed after preflight leaves a null icon. Keep the rest of the scene.
    const QFileInfo info(path);
    const auto modified = info.lastModified().toMSecsSinceEpoch();
    if (QImageReader(path).imageCount() > 1) {
        effect.iconAnimation = images.animatedGuide(path.toStdWString(), modified, info.size());
        if (effect.iconAnimation) effect.icon = effect.iconAnimation->front().image;
    } else {
        effect.icon = images.staticImage(path.toStdWString(), modified, info.size());
    }
}

// Keep the original star trajectory, candle cues and overlap with readings.
// Slice once per run, then share one immutable animation across its letters.
void prepareRoleCharacterMotion(const ResolvedLine& line, RoleEffect& fx, int first, int last,
                                const SkRect* volume = nullptr) {
    const bool entering = fx.entry.effect == "star_drop" && fx.entry.durationMs > 0;
    const bool leaving = (fx.exit.effect == "star_return" || fx.exit.effect == "candle_out")
        && fx.exit.durationMs > 0;
    if (!entering && !leaving) return;
    ResolvedLine run{{}, line.startMs, line.endMs};
    run.characterMotion = {entering ? fx.entry.effect : "", leaving ? fx.exit.effect : "",
        entering ? fx.entry.durationMs : 0, leaving ? fx.exit.durationMs : 0, fx.em,
        line.characterMotion.stacked, line.characterMotion.lowerLane};
    run.wipeRightToLeft = line.wipeRightToLeft;
    run.vertical = line.vertical;
    if (volume) {
        auto& cell = run.cells.emplace_back();
        cell.path = SkPath::Rect(*volume);
        cell.left = volume->left();
        cell.right = volume->right();
        cell.startMs = fx.runStartMs;
        cell.endMs = fx.runEndMs;
        fx.characterMotion = std::make_shared<::subtitle::skia::CharacterMotion>(run, volume->bottom());
        return;
    }
    run.cells.assign(line.cells.begin() + first, line.cells.begin() + last + 1);
    auto ink = SkRect::MakeEmpty();
    const auto include = [&](const auto& cell) {
        ink.join(cell.path.computeTightBounds());
        if (cell.outline) ink.join(cell.outline->path.computeTightBounds());
        if (cell.outerOutline) ink.join(cell.outerOutline->path.computeTightBounds());
    };
    for (const auto& cell : run.cells) include(cell);
    for (const auto& group : line.rubyGroups) {
        const auto owner = group.roleSpan ? std::optional(group.roleSpan->first) : group.fadeOwner;
        if (!owner || *owner < std::size_t(first) || *owner > std::size_t(last)) continue;
        auto& reading = run.rubyGroups.emplace_back();
        reading.fadeOwner = *owner - first;
        reading.cells = group.cells;
        for (const auto& cell : reading.cells) include(cell);
    }
    fx.characterMotion = std::make_shared<::subtitle::skia::CharacterMotion>(
        run, run.vertical ? ink.left() : ink.bottom());
}

SkRect inkBounds(const ResolvedLine& line, int first, int last) {
    SkRect bounds = SkRect::MakeEmpty();
    for (int i = first; i <= last; ++i) {
        const auto& cell = line.cells[i];
        bounds.join(cell.bitmap ? cell.bitmap->box : cell.path.getBounds());
    }
    return bounds;
}

// A guide or a group of volume bars supplies one ordinary animation cell.
// Only this projection includes the bars. Text, ruby and wipe indices stay intact.
struct MotionCell {
    RoleEffect& effect;
    QString role;
    SkRect bounds;
    int start, end;
};

void resolveTransitions(ResolvedLine& line, const QJsonArray& chars, bool reverse,
                        int volumeOwner, const QJsonObject& volume, double dpr) {
    const int count = int(line.cells.size());
    if (!count) return;
    const auto sourceIndex = [&](int i) { return reverse ? count - 1 - i : i; };
    const auto label = [&](int i) { return chars[i].toObject().value("role_label").toString(); };
    std::shared_ptr<::subtitle::skia::VolumeSignal::Motion> columns;
    QString columnRole;
    if (line.volumeSignal && (volumeOwner >= 0 || !volume.isEmpty())) {
        columns = std::make_shared<::subtitle::skia::VolumeSignal::Motion>();
        auto& fx = columns->effect;
        if (volumeOwner >= 0) {
            const auto& cell = line.roleEffects[sourceIndex(volumeOwner)];
            fx.entry = cell.entry;
            fx.exit = cell.exit;
            fx.em = cell.em;
            columnRole = label(volumeOwner);
        } else {
            readTransitions(fx, volume, dpr);
            columnRole = volume.value("role").toString();
        }
        if (fx.entry.effect == "inherit" && fx.exit.effect == "inherit") {
            columns.reset();
        } else {
            const auto& clock = line.volumeSignal->clock;
            columns->bounds = line.volumeSignal->bounds();
            fx.runBounds = columns->bounds;
            fx.runCount = 1;
            fx.runStartMs = int(clock.endMs - clock.activeDurationMs);
            fx.runEndMs = int(clock.endMs);
            prepareRoleCharacterMotion(line, fx, 0, 0, &columns->bounds);
            line.volumeSignal->motion = columns;
        }
    }

    if (!columns && std::ranges::none_of(line.roleEffects, [](const auto& fx) {
            return fx.entry.effect != "inherit" || fx.exit.effect != "inherit";
        })) return;

    std::vector<MotionCell> cells;
    cells.reserve(count + (columns ? 1 : 0));
    auto lineBox = SkRect::MakeEmpty();
    const auto append = [&](RoleEffect& fx, const QString& role, SkRect bounds, int start, int end) {
        cells.push_back({fx, role, bounds, start, end});
        lineBox.join(bounds);
    };
    const auto appendColumns = [&] {
        auto& fx = columns->effect;
        append(fx, columnRole, columns->bounds, fx.runStartMs, fx.runEndMs);
        columns.reset();
    };
    // Keep lyric clocks as authored. The signal contributes its own interval,
    // including the user's offset and duration, regardless of the selected role.
    for (int i = 0; i < count; ++i) {
        const auto& glyph = line.cells[i];
        if (columns && columns->effect.runStartMs <= glyph.startMs) appendColumns();
        append(line.roleEffects[i], label(sourceIndex(i)), inkBounds(line, i, i), glyph.startMs, glyph.endMs);
    }
    if (columns) appendColumns();

    const int size = int(cells.size());
    for (int first = 0, next; first < size; first = next) {
        auto runBox = cells[first].bounds;
        int runEnd = cells[first].end;
        next = first + 1;
        while (next < size && cells[next].role == cells[first].role) {
            runBox.join(cells[next].bounds);
            runEnd = std::max(runEnd, cells[next++].end);
        }
        for (int i = first; i < next; ++i) {
            auto& cell = cells[i];
            for (auto* motion : {&cell.effect.entry, &cell.effect.exit}) {
                if (motion->effect == "inherit") continue;
                const bool single = motion->scope == "cell", run = motion->scope == "run";
                motion->count = size;
                motion->first = single ? i : run ? first : 0;
                motion->last = single ? i : run ? next - 1 : size - 1;
                motion->bounds = single ? cell.bounds : run ? runBox : lineBox;
                motion->startMs = cells[motion->first].start;
                motion->endMs = run ? runEnd : cells[motion->last].end;
            }
        }
    }
}
}

void resolveRoleEffects(const QJsonObject& source, ResolvedLine& line,
                        SkiaImageFillCache& images, double dpr, bool reverse,
                        const QJsonArray& chars, int volumeOwner) {
    const auto runs = source.value("role_effects");
    const auto volume = source.value("volume_role_effects").toObject();
    if (!runs.isUndefined() && !runs.isArray()) throw BackendError("Skia 角色动效列表无效");
    const int count = int(line.cells.size());
    const auto spans = runs.toArray();
    if (spans.isEmpty() && volume.isEmpty()) return;
    line.roleEffects.resize(count);
    int bodyFirst = 0, bodyLast = count - 1;
    if (source.contains("role_body_range")) {
        const auto body = source.value("role_body_range").toArray();
        if (body.size() != 2) throw BackendError("Skia 角色正文范围无效");
        bodyFirst = integer(body[0], count - 1);
        bodyLast = integer(body[1], count - 1);
        if (bodyLast < bodyFirst) throw BackendError("Skia 角色正文范围颠倒");
        if (reverse) {
            std::swap(bodyFirst, bodyLast);
            bodyFirst = count - 1 - bodyFirst;
            bodyLast = count - 1 - bodyLast;
        }
    }
    const auto lineBox = inkBounds(line, bodyFirst, bodyLast);
    int previous = -1;
    for (const auto& value : spans) {
        const auto spec = value.toObject();
        int first = integer(spec.value("first"), count - 1);
        int last = integer(spec.value("last"), count - 1);
        if (first <= previous || last < first)
            throw BackendError("Skia 角色动效区间重叠或颠倒");
        previous = last;
        if (reverse) {
            std::swap(first, last);
            first = count - 1 - first;
            last = count - 1 - last;
        }
        RoleEffect fx;
        readTransitions(fx, spec, dpr);
        fx.sing = readMotion(spec, "sing", {
            "inherit", "none", "bounce", "lift", "swing", "utopia", "zoom_pulse", "pudding_sing", "no_wipe",
        }, "角色唱字");
        fx.singingScale = readSingingScale(fx.sing.effect, spec.value("sing").toObject());
        if (spec.contains("wave")) fx.wave = float(number(spec.value("wave"), 0, 2));
        if (spec.contains("shine")) fx.shine = float(number(spec.value("shine"), 0, 2));
        fx.runFirst = first;
        fx.runStartMs = line.cells[first].startMs;
        loadDrop(fx, spec, images, float(dpr));
        fx.runBounds = inkBounds(line, first, last);
        prepareRoleCharacterMotion(line, fx, first, last);
        fx.runCount = last - first + 1;
        fx.runEndMs = line.cells[last].endMs;
        for (int i = first; i <= last; ++i) {
            auto& cell = line.roleEffects[i];
            cell = fx;
            auto& sing = cell.sing;
            if (sing.effect == "inherit") continue;
            const bool single = sing.scope == "cell", run = sing.scope == "run";
            sing.first = single ? i : run ? first : bodyFirst;
            sing.last = single ? i : run ? last : bodyLast;
            sing.bounds = single ? inkBounds(line, i, i) : run ? fx.runBounds : lineBox;
            sing.startMs = line.cells[sing.first].startMs;
            sing.endMs = line.cells[sing.last].endMs;
        }
        loadIcon(line.roleEffects[first], spec, images, dpr);
    }
    resolveTransitions(line, chars, reverse, volumeOwner, volume, dpr);
}
}
