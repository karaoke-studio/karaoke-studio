"""Cooperative construction of hidden workflow pages on the Qt GUI thread."""
from __future__ import annotations

import logging
import time
from collections import deque
from collections.abc import Callable, Generator

from PyQt6.QtCore import QEvent, QObject, QTimer, Qt
from PyQt6.QtWidgets import QApplication

from krok_helper.app_event_hub import app_event_hub


class WorkflowLoader(QObject):
    """Run one construction step per turn. Only navigation is supersedable.

    Opening a project, a recovery check or a handoff must survive a later
    navigation click. No nested event loop runs inside a page constructor.
    """

    def __init__(self, host, builders: dict[str, Callable[[], Generator[None, None, None]]]):
        super().__init__(host)
        self.host = host
        self.builders = builders
        self.steps = {}
        self.failed = set()
        self.pending = deque()
        self.target = None
        self.closed = False
        self.running = False
        self.last_input = time.monotonic()
        self.timer = QTimer(self)
        self.timer.setSingleShot(True)
        self.timer.timeout.connect(self._tick)
        self._hub = app_event_hub()
        self._hub.subscribe((
            QEvent.Type.KeyPress, QEvent.Type.MouseButtonPress, QEvent.Type.MouseMove,
            QEvent.Type.MouseButtonRelease, QEvent.Type.Wheel,
            QEvent.Type.TouchBegin, QEvent.Type.DragMove, QEvent.Type.InputMethod,
        ), self._input)

    def _input(self, obj, event):
        self.last_input = time.monotonic()

    def start(self):
        if not self.closed and not self.timer.isActive():
            self.timer.start(400)

    def navigate(self, module):
        self.target = module
        self._feedback()
        if module is not None:
            self.timer.start(16)

    def request(self, module, action):
        if self.closed:
            return
        if (module, action) in self.pending:
            return
        self.pending.append((module, action))
        self._feedback()
        self.timer.start(16)

    def _feedback(self):
        module = self.pending[0][0] if self.pending else self.target
        self.host._indicate_loading(module)

    def _advance(self, module):
        if module in self.host.module_pages:
            return True
        if module not in self.steps:
            self.steps[module] = self.builders[module]()
        try:
            next(self.steps[module])
        except StopIteration:
            del self.steps[module]
            if module not in self.host.module_pages:
                raise RuntimeError(f"Workflow page {module} was not installed")
            self.failed.discard(module)
            return True
        except Exception:
            self.steps.pop(module, None)
            self.failed.add(module)
            raise
        return False

    def prepare(self, module):
        while not self._advance(module):
            yield

    def ensure(self, module):
        """Synchronous host contracts must see the same instance as prewarming."""
        if self.closed:
            return
        for _ in self.prepare(module):
            pass

    def _tick(self):
        if self.closed or self.running:
            return
        module = self.pending[0][0] if self.pending else self.target
        foreground = module is not None
        if not foreground:
            module = next((key for key in self.builders
                           if key not in self.host.module_pages and key not in self.failed
                           and self.host.workflow_stepper.isStepVisible(key)), None)
            if module is None:
                return
            if (QApplication.activeModalWidget() or QApplication.activePopupWidget()
                    or QApplication.mouseButtons() != Qt.MouseButton.NoButton
                    or not self.host._can_prewarm(module, time.monotonic() - self.last_input)):
                self.timer.start(150)
                return
        self.running = True
        try:
            if not self._advance(module) or self.closed:
                return
            if self.pending and self.pending[0][0] == module:
                _, action = self.pending.popleft()
                self._feedback()
                try:
                    action()
                except Exception as exc:
                    logging.getLogger(__name__).exception("工作流交接失败 %s", module)
                    self.host._page_load_error(exc)
            elif self.target == module:
                self.target = None
                self.host._show_module(module)
                self._feedback()
        except Exception as exc:
            logging.getLogger(__name__).exception("加载工作流页面失败 %s", module)
            self.steps.pop(module, None)
            self.failed.add(module)
            if foreground:
                if self.pending and self.pending[0][0] == module:
                    self.pending.popleft()
                if self.target == module:
                    self.target = None
                self._feedback()
                self.host._page_load_error(exc)
        finally:
            self.running = False
            if self.closed:
                self._release_steps()
            else:
                self.timer.start(1 if self.pending or self.target else 32)

    def stop(self):
        self.closed = True
        self.timer.stop()
        self._hub.unsubscribe(self._input)
        self.pending.clear()
        self.target = None
        if not self.running:
            self._release_steps()

    def _release_steps(self):
        for steps in self.steps.values():
            try:
                steps.close()
            except Exception:
                logging.getLogger(__name__).exception("释放未加载完成的页面失败")
        self.steps.clear()
