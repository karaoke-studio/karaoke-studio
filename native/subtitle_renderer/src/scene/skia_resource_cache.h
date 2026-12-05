#pragma once
#include "text/shaped_cell.h"
#include "include/core/SkMatrix.h"
#include <functional>
#include <memory>

namespace krok::subtitle::native::scene {
// CPU-only, preparation-owner resources. Never stores a scene, clock, paint or
// GPU object. Successive Quick preparations may borrow it on different pool
// threads, but its owner must serialize preparations.
class SkiaResourceCache {
public:
    struct Stats {
        std::size_t fontHits = 0, fontMisses = 0, cellHits = 0, cellMisses = 0;
        std::size_t pathHits = 0, pathMisses = 0, outlineHits = 0, outlineMisses = 0;
        std::size_t fontBytes = 0, geometryBytes = 0;
    };
    explicit SkiaResourceCache(std::size_t fontBudget = 128u << 20, std::size_t geometryBudget = 64u << 20,
                               std::size_t capacity = 8192);
    ~SkiaResourceCache();
    std::shared_ptr<const ::subtitle::skia::text::FontInstance> font(const ::subtitle::skia::text::FontSpec&);
    ::subtitle::skia::text::ShapedCell cell(const std::string&, const std::vector<std::shared_ptr<const
        ::subtitle::skia::text::FontInstance>>&, const std::string&, bool rtl, bool mixed, bool notdef);
    SkPath sourcePath(const std::string& key, const std::function<SkPath()>&);
    SkPath transform(const SkPath&, const SkMatrix&);
    // `build` must expand exactly (path, width, includeBody); the cache keys on
    // those inputs and stays free of the drawing core.
    SkPath outline(const SkPath&, float width, bool includeBody, const std::function<SkPath()>& build);
    Stats stats() const;
private:
    struct Impl;
    std::unique_ptr<Impl> impl_;
};
}
