#include "posix_ring_owner.h"
#include "../../backends/render_backend.h"
#include <QtCore/QNativeIpcKey>
#include <QtCore/QUuid>
#include <QtCore/QFile>
#ifdef Q_OS_UNIX
#include <sys/mman.h>
#include <semaphore.h>
#include <fcntl.h>
#include <unistd.h>
#include <cerrno>
#include <cstring>
#include <algorithm>
#include <cstddef>
#endif

namespace krok::subtitle::native::commands {
#ifdef Q_OS_UNIX
namespace {
// Bound on names released but not yet unlinked. Alternating exports retire at
// most one ring per hint, so normal operation never reaches the cap; it only
// keeps unusual consumers from leaking /dev/shm names over a long run.
constexpr std::size_t kMaxRetired = 4;
}
#endif
PosixRingOwner::~PosixRingOwner() {
    while (!keys_.empty()) release(keys_.begin()->first, true);
}
QString PosixRingOwner::reserve(const QString& requested) {
#ifdef Q_OS_UNIX
    std::lock_guard lock(mutex_);
    // Re-reserving a hint proves the range using the previous name was fully
    // consumed, so its unlink here can no longer race a pending attach.
    // Unfamiliar hints never match, so only names this owner issued are ever
    // unlinked; concurrently alive rings stay capped at two, like on Windows.
    if (const auto hint = hints_.find(requested); hint != hints_.end())
        unlinkLocked(hint->second);
    // 28 characters, below macOS's short POSIX name limit. The client hint
    // cannot select an existing object's name or transfer its ownership.
    const auto name = QStringLiteral("/ks-") + QUuid::createUuid().toString(QUuid::Id128).left(24);
    const auto key = QNativeIpcKey(name, QNativeIpcKey::Type::PosixRealtime).toString();
    keys_.emplace(key, Allocation{});
    hints_.insert_or_assign(requested, key);
    return key;
#else
    return requested;
#endif
}
void PosixRingOwner::create(const QString& key, int bytes) {
#ifdef Q_OS_UNIX
    std::lock_guard lock(mutex_);
    auto entry = keys_.find(key);
    if (entry == keys_.end()) throw BackendError("Skia 共享帧缺少有效所有者");
    const auto name = QFile::encodeName(QNativeIpcKey::fromString(key).nativeKey());
    int fd;
    do { fd = ::shm_open(name.constData(), O_RDWR | O_CREAT | O_EXCL, 0600); } while (fd < 0 && errno == EINTR);
    if (fd < 0) throw BackendError(std::string("Skia 共享帧创建失败：") + std::strerror(errno));
    entry->second.created = true;
    int result;
    do { result = ::ftruncate(fd, bytes); } while (result < 0 && errno == EINTR);
    const int error = errno;
    ::close(fd);
    if (result < 0) throw BackendError(std::string("Skia 共享帧容量分配失败：") + std::strerror(error));
    // Qt 6.11 detaches without shm_unlink on Linux/macOS. The transport ring
    // attaches to this exclusive allocation; release/exit removes its name.
#else
    (void)key; (void)bytes;
#endif
}
void PosixRingOwner::complete(const QString& key) {
    std::lock_guard lock(mutex_);
    if (const auto entry = keys_.find(key); entry != keys_.end()) entry->second.complete = true;
}
void PosixRingOwner::unlinkLocked(const QString& key) {
#ifdef Q_OS_UNIX
    if (const auto entry = keys_.find(key); entry != keys_.end()) {
        if (entry->second.created) {
            const auto name = QFile::encodeName(QNativeIpcKey::fromString(key).nativeKey());
            ::shm_unlink(name.constData());
            ::sem_unlink(name.constData());
        }
        keys_.erase(entry);
    }
    if (const auto retired = std::find(retired_.begin(), retired_.end(), key); retired != retired_.end())
        retired_.erase(retired);
#endif
}
bool PosixRingOwner::release(const QString& key, bool force) {
    std::lock_guard lock(mutex_);
    const auto entry = keys_.find(key);
    if (entry == keys_.end() || (!force && !entry->second.complete)) return false;
#ifdef Q_OS_UNIX
    if (force) {
        // Destruction/cleanup path: no consumer can attach afterwards.
        unlinkLocked(key);
        return true;
    }
    if (!entry->second.released) {
        // Deferred: range_done can reach the transport before a consumer's
        // lazy first-frame attach, and unlinking here is what produced the
        // "shm_open: 不存在" attach failures. The name is removed when this
        // allocation's hint is reserved again (see reserve), or on exit.
        entry->second.released = true;
        retired_.push_back(key);
        while (retired_.size() > kMaxRetired) unlinkLocked(retired_.front());
    }
    return true;
#else
    keys_.erase(entry);
    return true;
#endif
}
}
