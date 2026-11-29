#include "skia_resource_cache.h"
#include "core/solid_outline.h"
#include <bit>
#include <list>
#include <map>
#include <tuple>

namespace krok::subtitle::native::scene {
namespace {
template<class T> void scalar(std::string& key, T value) {
    key.append(reinterpret_cast<const char*>(&value), sizeof(value));
}
void string(std::string& key, const std::string& value) {
    scalar(key, value.size()); key += value;
}
template<class T> class Lru {
    struct Entry { T value; std::size_t bytes; typename std::list<std::string>::iterator age; };
    std::map<std::string, Entry> entries_;
    std::list<std::string> order_;
    std::size_t budget_, capacity_, bytes_ = 0;
public:
    Lru(std::size_t budget, std::size_t capacity): budget_(budget), capacity_(capacity) {}
    const T* find(const std::string& key) {
        auto found = entries_.find(key);
        if (found == entries_.end()) return nullptr;
        order_.splice(order_.end(), order_, found->second.age);
        return &found->second.value;
    }
    void put(std::string key, T value, std::size_t bytes) {
        bytes += 2 * key.size() + sizeof(Entry);
        if (!capacity_ || bytes > budget_) return;
        if (auto old = entries_.find(key); old != entries_.end()) {
            bytes_ -= old->second.bytes; order_.erase(old->second.age); entries_.erase(old);
        }
        while (!order_.empty() && (entries_.size() >= capacity_ || bytes_ + bytes > budget_)) {
            auto old = entries_.find(order_.front());
            bytes_ -= old->second.bytes; entries_.erase(old); order_.pop_front();
        }
        order_.push_back(key);
        entries_.emplace(std::move(key), Entry{std::move(value), bytes, std::prev(order_.end())});
        bytes_ += bytes;
    }
    std::size_t bytes() const { return bytes_; }
};
using namespace ::subtitle::skia::text;
struct PathEntry { SkPath source, result; };
}
struct SkiaResourceCache::Impl {
    Stats counters;
    Lru<std::shared_ptr<const FontInstance>> fonts;
    Lru<ShapedCell> cells;
    Lru<PathEntry> paths, outlines;
    Impl(std::size_t fontBudget, std::size_t geometryBudget, std::size_t capacity)
        : fonts(fontBudget, 256), cells(geometryBudget / 3, capacity),
          paths(geometryBudget / 3, capacity), outlines(geometryBudget - 2 * (geometryBudget / 3), capacity) {}
};
SkiaResourceCache::SkiaResourceCache(std::size_t fonts, std::size_t geometry, std::size_t capacity)
    : impl_(std::make_unique<Impl>(fonts, geometry, capacity)) {}
SkiaResourceCache::~SkiaResourceCache() = default;
std::shared_ptr<const FontInstance> SkiaResourceCache::font(const FontSpec& spec) {
    std::string key;
    string(key, spec.resource->sha256); scalar(key, spec.resource->faceIndex);
    scalar(key, spec.resource->axes.size());
    for (const auto& axis : spec.resource->axes) { scalar(key, axis.tag); scalar(key, axis.value); }
    scalar(key, spec.size); scalar(key, spec.scaleX);
    scalar(key, spec.syntheticBold); scalar(key, spec.syntheticItalic);
    if (const auto* found = impl_->fonts.find(key)) { ++impl_->counters.fontHits; return *found; }
    ++impl_->counters.fontMisses;
    auto result = std::make_shared<FontInstance>(spec);
    // Conservative accounting charges shared font bytes to every instance.
    impl_->fonts.put(std::move(key), result, spec.resource->bytes.size() + sizeof(FontInstance));
    return result;
}
ShapedCell SkiaResourceCache::cell(const std::string& text,
    const std::vector<std::shared_ptr<const FontInstance>>& fonts, const std::string& language,
    bool rtl, bool mixed, bool notdef) {
    std::string key;
    scalar(key, fonts.size());
    for (const auto& font : fonts) string(key, font->identity());
    string(key, language); string(key, text);
    scalar(key, rtl); scalar(key, mixed); scalar(key, notdef);
    if (const auto* found = impl_->cells.find(key)) { ++impl_->counters.cellHits; return *found; }
    ++impl_->counters.cellMisses;
    auto result = shapeCell(text, fonts, language, rtl, mixed, notdef);
    std::size_t bytes = sizeof(result) + result.fontIdentity.size() + result.outline.approximateBytesUsed()
        + result.glyphs.capacity() * sizeof(ShapedGlyph) + result.fontRuns.capacity() * sizeof(ShapedFontRun);
    for (const auto& run : result.fontRuns) bytes += run.identity.capacity();
    impl_->cells.put(std::move(key), result, bytes);
    return result;
}
SkPath SkiaResourceCache::sourcePath(const std::string& identity, const std::function<SkPath()>& build) {
    const auto key = 's' + identity;
    if (const auto* found = impl_->paths.find(key)) { ++impl_->counters.pathHits; return found->result; }
    ++impl_->counters.pathMisses;
    auto path = build();
    impl_->paths.put(key, PathEntry{{}, path}, path.approximateBytesUsed());
    return path;
}
SkPath SkiaResourceCache::transform(const SkPath& path, const SkMatrix& matrix) {
    std::string key(1, 't'); scalar(key, path.getGenerationID());
    for (int i = 0; i < 9; ++i) scalar(key, matrix[i]);
    if (const auto* found = impl_->paths.find(key); found && found->source == path) {
        ++impl_->counters.pathHits; return found->result;
    }
    ++impl_->counters.pathMisses;
    auto result = path.makeTransform(matrix);
    impl_->paths.put(std::move(key), PathEntry{path, result},
                     path.approximateBytesUsed() + result.approximateBytesUsed());
    return result;
}
SkPath SkiaResourceCache::outline(const SkPath& path, float width, bool includeBody) {
    std::string key; scalar(key, path.getGenerationID()); scalar(key, width); scalar(key, includeBody);
    if (const auto* found = impl_->outlines.find(key); found && found->source == path) {
        ++impl_->counters.outlineHits; return found->result;
    }
    ++impl_->counters.outlineMisses;
    auto result = ::subtitle::skia::prepareOutlinePath(path, width, includeBody);
    impl_->outlines.put(std::move(key), PathEntry{path, result},
                        path.approximateBytesUsed() + result.approximateBytesUsed());
    return result;
}
SkiaResourceCache::Stats SkiaResourceCache::stats() const {
    auto result = impl_->counters;
    result.fontBytes = impl_->fonts.bytes();
    result.geometryBytes = impl_->cells.bytes() + impl_->paths.bytes() + impl_->outlines.bytes();
    return result;
}
}
