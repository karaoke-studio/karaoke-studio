#include "json_value.h"

namespace krok::subtitle::native::protocol {

QString stringValue(
    const QJsonObject &object,
    const QString &key,
    const QString &fallback
) {
    const auto value = object.value(key);
    return value.isString() ? value.toString() : fallback;
}

int intValue(const QJsonObject &object, const QString &key, int fallback) {
    const auto value = object.value(key);
    return value.isDouble() ? value.toInt() : fallback;
}

std::vector<int> parseIntArray(const QJsonArray &items) {
    std::vector<int> out;
    out.reserve(static_cast<std::size_t>(items.size()));
    for (const auto &item : items) {
        if (item.isDouble()) {
            out.push_back(item.toInt());
        }
    }
    return out;
}

void rejectUnknownValue(const QString &value, const char *label) {
    throw UnknownValueError(
        QStringLiteral("Skia sidecar 不认识%1「%2」，请重新构建 sidecar")
            .arg(QString::fromUtf8(label), value)
            .toStdString()
    );
}

void requireKnownValue(
    const QString &value,
    std::initializer_list<const char *> known,
    const char *label
) {
    for (const char *candidate : known) {
        if (value == QLatin1String(candidate)) {
            return;
        }
    }
    rejectUnknownValue(value, label);
}

QString knownStringValue(
    const QJsonObject &object,
    const QString &key,
    const QString &fallback,
    std::initializer_list<const char *> known,
    const char *label
) {
    const QString value = stringValue(object, key, fallback);
    requireKnownValue(value, known, label);
    return value;
}

}  // namespace krok::subtitle::native::protocol
