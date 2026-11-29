// Private Qt APIs are restricted to this test helper, built only with native tests enabled.
#include <QtGui/QGuiApplication>
#include <QtCore/QThread>
#include <QtGui/private/qhighdpiscaling_p.h>
#include <QtGui/private/qwindow_p.h>
#include <QtQuick/QQuickWindow>
#include <atomic>
#include <memory>
#include <QtCore/QDebug>
#include <cmath>

extern "C" Q_DECL_EXPORT bool krokSetPreviewTestScreenScale(double factor) {
    auto* app = QCoreApplication::instance();
    if (!app || QThread::currentThread() != app->thread() || !std::isfinite(factor) || factor <= 0)
        return false;
    auto* screen = QGuiApplication::primaryScreen();
    if (!screen) return false;
    QHighDpiScaling::setScreenFactor(screen, factor);
    // The platform plugin normally refreshes each window's cached DPR after an OS screen
    // notification. This test changes only Qt's process-local factor, so perform that step
    // explicitly; updateDevicePixelRatio sends the genuine DevicePixelRatioChange event.
    for (auto* window : QGuiApplication::allWindows())
        QWindowPrivate::get(window)->updateDevicePixelRatio();
    return true;
}

namespace {
struct RenderDelayToken final : QObject {
    explicit RenderDelayToken(QObject* parent) : QObject(parent) {}
    std::shared_ptr<std::atomic_bool> active = std::make_shared<std::atomic_bool>(false);
};
}

// Simulate a blocking driver call without holding Python's GIL. A GUI timer
// can then prove that events run while a native render callback is occupied.
extern "C" Q_DECL_EXPORT void* krokCreatePreviewTestRenderDelay(QQuickWindow* window, int milliseconds) {
    auto* app = QCoreApplication::instance();
    if (!window || !app || QThread::currentThread() != app->thread()
        || milliseconds < 1 || milliseconds > 2000) return nullptr;
    auto* token = new RenderDelayToken(window);
    QObject::connect(window, &QQuickWindow::beforeRendering, token,
        [state = token->active, milliseconds] {
            qInfo() << "preview-test-render-delay" << milliseconds
                    << "gui" << (QThread::currentThread() == QCoreApplication::instance()->thread());
            state->store(true);
            QThread::msleep(static_cast<unsigned long>(milliseconds));
            state->store(false);
        }, Qt::DirectConnection);
    return token;
}

extern "C" Q_DECL_EXPORT bool krokPreviewTestRenderDelayActive(void* token) {
    return token && static_cast<RenderDelayToken*>(token)->active->load();
}
