#pragma once

class QJsonObject;
class QJsonArray;
namespace subtitle::skia { struct ResolvedLine; }

namespace krok::subtitle::native {
void resolveRoleEffects(const QJsonObject& source, ::subtitle::skia::ResolvedLine& line,
                        double dpr, bool reverse,
                        const QJsonArray& chars, int volumeOwner);
}
