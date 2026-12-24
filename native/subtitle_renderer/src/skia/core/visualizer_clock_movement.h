// What is inside the watch of preset "star_clock". The clock decides where the parts stand and what
// light falls on them; a movement knows what they are made of.
#pragma once

#include "visualizer_kit.h"
#include "include/core/SkCanvas.h"
#include "include/core/SkPathBuilder.h"

#include <memory>

namespace subtitle::skia::viz {

struct Wheel {
    SkPoint at{0, 0}; // from the middle of the dial, which is 1 wide
    int teeth = 0;
    float turn = 0;
    int sides = 0;     // spokes, or the sides of the figure on it; 0 for a plain one
    bool warm = false; // of the warmer of two metals
    float pitch = .0174f; // radius for each tooth
    float radius() const { return float(teeth) * pitch; }
};

class ClockMovement {
public:
    ClockMovement(SkCanvas& canvas, SkPoint center, float dial, float unit, const PulsePalette& colors)
        : canvas_(canvas), center_(center), dial_(dial), unit_(unit), colors_(colors) {}
    virtual ~ClockMovement() = default;

    SkPoint place(SkPoint at) const { return {center_.x() + at.x() * dial_, center_.y() + at.y() * dial_}; }

    // Drawn as if fully lit; the clock lays the light over them.
    virtual void plate() = 0;                                               // the ground of it all
    virtual void wheel(const Wheel& wheel) = 0;
    virtual void bridge(SkPoint from, SkPoint to, float half) = 0;          // carries the bearings of two arbors
    virtual void balance(SkPoint where, float size, float swing) = 0;       // swings to and fro
    virtual void lever(SkPoint where, float toward, float size) = 0;        // between the train and the balance

    // Always in the light.
    struct Pulse {
        float punch, bass; // 0 to 1
        float notch, roll; // how far the beat and the loudness have turned it
        float seconds;
    };
    virtual void rim(const SkPath& ring, float punch, float alpha) = 0;
    // What the hands turn in, `hub` wide; `open` leaves its middle for a cover.
    virtual void bearing(float hub, bool open, const Pulse& pulse, float alpha) = 0;

protected:
    SkCanvas& canvas_;
    SkPoint center_;
    float dial_, unit_;
    PulsePalette colors_;
};

std::unique_ptr<ClockMovement> brassMovement(SkCanvas& canvas, SkPoint center, float dial, float unit, const PulsePalette& colors);
std::unique_ptr<ClockMovement> neonMovement(SkCanvas& canvas, SkPoint center, float dial, float unit, const PulsePalette& colors);

inline SkPath circle(SkPoint center, float radius) {
    SkPathBuilder path;
    path.addCircle(center.x(), center.y(), radius);
    return path.detach();
}
inline SkColor4f shade(SkColor4f color, float by) { return {color.fR * by, color.fG * by, color.fB * by, color.fA}; }

} // namespace subtitle::skia::viz
