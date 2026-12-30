#pragma once
// The placeable parts of the audio visualizer: a spectrum, a progress bar, a cover and the song's
// name, each in a box of its own on the project's background. Colours are painted as they are
// rather than added as light, so they read on bright pictures as well as on dark ones.
#include "include/core/SkColor.h"
#include "include/core/SkImage.h"

#include <optional>
#include <vector>

namespace subtitle::skia {
// Centre and size, in shares of the frame.
struct ElementBox {
    float x = .5f, y = .5f, width = .4f, height = .1f;
};

struct SpectrumElement {
    enum class Shape { Pill, Bar, Segment, Dot, Line, Area };
    enum class Layout { Line, Arch, Ring };
    enum class Direction { Both, Out, In }; // up and down on a line
    enum class Bass { Center, Left, Right };
    enum class Paint { Solid, Along, Tall };
    ElementBox box;
    float rotation = 0.f; // degrees clockwise about the middle of the box
    Shape shape = Shape::Pill;
    Layout layout = Layout::Line;
    Direction direction = Direction::Both;
    int count = 96;
    float thickness = .5f; // of the room each bar has
    float taper = 0.f;     // how much lower the two ends are; a ring has none
    float gain = 1.f, minimum = 0.f;
    Bass bass = Bass::Center;
    float lowHz = 40.f, highHz = 12000.f;
    float smoothing = .5f; // how slowly a level falls
    Paint paint = Paint::Solid;
    SkColor4f a{1, 1, 1, 1}, b{1, 1, 1, 1};
    float opacity = 1.f, glow = 0.f, outline = 0.f;
    SkColor4f outlineColor{1, 1, 1, 1};
};

struct ProgressElement {
    enum class Marker { Flower, Dot, Diamond, Bar, Heart, Star, None };
    enum class Time { Total, Remaining, None };
    ElementBox box;
    Marker marker = Marker::Flower;
    Time time = Time::Total;
    float thickness = .3f;
    SkColor4f played{1, 1, 1, 1}, rest{1, 1, 1, 1};
    float opacity = 1.f;
    bool controls = false;
};

struct CoverElement {
    enum class Shape {
        Circle, Rounded, Square, Sleeve, Vinyl, Cassette, Print, Reel, Radio, Pocket, Arcade, Film, Fan, Disc
    };
    ElementBox box;
    Shape shape = Shape::Circle;
    bool spin = false;
    float border = 0.f;
    SkColor4f borderColor{1, 1, 1, 1};
    float opacity = 1.f;
    float brightness = 1.f, shadowStrength = 0.f;
    float shadowBlur = 25.f, shadowOffset = 8.f; // in the artwork's 400-unit coordinates
};

struct TitleElement {
    enum class Align { Left, Center, Right };
    ElementBox box;
    Align align = Align::Center;
    SkColor4f color{1, 1, 1, 1};
    float opacity = 1.f;
};

struct ImageElement {
    ElementBox box;
    sk_sp<SkImage> image;
    float rotation = 0.f, opacity = 1.f, brightness = 1.f;
    float shadowStrength = 0.f, shadowBlur = 25.f, shadowOffset = 8.f;
};

struct VisualizerLayer {
    enum class Kind { Cover, Title, Progress, Spectrum, Image };
    struct Window { int startMs, endMs, fadeInMs, fadeOutMs; };
    Kind kind;
    std::vector<Window> windows;
    std::optional<ImageElement> picture;
};

struct VisualizerElements {
    std::optional<SpectrumElement> spectrum;
    std::optional<ProgressElement> progress;
    std::optional<CoverElement> cover;
    std::optional<TitleElement> title;
    std::vector<VisualizerLayer> layers; // Back to front. Empty for the original fixed composition.
};
} // namespace subtitle::skia
