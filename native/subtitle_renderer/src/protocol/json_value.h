#pragma once

#include <QtCore/QJsonArray>
#include <QtCore/QJsonObject>
#include <QtCore/QString>

#include <initializer_list>
#include <stdexcept>
#include <vector>

namespace krok::subtitle::native::protocol {

QString stringValue(
    const QJsonObject &object,
    const QString &key,
    const QString &fallback = {}
);
int intValue(const QJsonObject &object, const QString &key, int fallback = 0);
std::vector<int> parseIntArray(const QJsonArray &items);

// Enum-valued strings. A value this sidecar does not know is rejected with a
// "rebuild the sidecar" error instead of being replaced by another effect, so
// adding a new value never needs a skia_protocol bump. The sidecar reports it
// with error_code "skia_unknown_value" so the client does not mistake an
// outdated build for an unsupported scene.
class UnknownValueError : public std::runtime_error {
public:
    using std::runtime_error::runtime_error;
};
[[noreturn]] void rejectUnknownValue(const QString &value, const char *label);
void requireKnownValue(
    const QString &value,
    std::initializer_list<const char *> known,
    const char *label
);
QString knownStringValue(
    const QJsonObject &object,
    const QString &key,
    const QString &fallback,
    std::initializer_list<const char *> known,
    const char *label
);

}  // namespace krok::subtitle::native::protocol
