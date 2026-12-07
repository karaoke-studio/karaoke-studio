#pragma once
#include <QtCore/QString>
#include <deque>
#include <map>
#include <mutex>

namespace krok::subtitle::native::commands {
// Only server-issued, exclusively created POSIX names belong to this owner.
class PosixRingOwner {
public:
    ~PosixRingOwner();
    QString reserve(const QString& requested);
    void create(const QString& key, int bytes);
    void complete(const QString& key);
    bool release(const QString& key, bool force = false);
private:
    // Drops the name (live mappings of every process survive) plus the
    // keys_/retired_ bookkeeping. Caller must hold mutex_.
    void unlinkLocked(const QString& key);
    std::mutex mutex_;
    struct Allocation { bool created = false, complete = false, released = false; };
    std::map<QString, Allocation> keys_;
    // Client hint -> latest name issued for it. A hint is re-reserved only
    // after the range that used its previous name was fully consumed and
    // detached, so the superseded name is unlinked exactly there and never
    // inside release(), which the transport can observe before a consumer's
    // lazy first-frame attach.
    std::map<QString, QString> hints_;
    std::deque<QString> retired_; // released names whose unlink is still pending
};
}
