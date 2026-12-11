"""Keep cyclic garbage collection (and Qt wrapper destruction) on the GUI thread."""
from __future__ import annotations

import gc
import time

from PySide6.QtCore import QObject, QThread, QTimer, Slot


class GuiGarbageCollector(QObject):
    def __init__(self, app):
        super().__init__(app)
        # Automatic GC can run in any allocating Python thread. An unreachable
        # PySide wrapper can then delete its QWidget on an API/sync worker.
        gc.disable()
        self._last_full_collection = time.monotonic()
        self._collecting = False
        self.timer = QTimer(self)
        self.timer.setInterval(1000)
        self.timer.timeout.connect(self.collect_if_needed)
        app.aboutToQuit.connect(self.stop)
        self.timer.start()

    @Slot()
    def collect_if_needed(self):
        if QThread.currentThread() != self.thread():
            raise RuntimeError("GUI garbage collection must run on the Qt GUI thread")
        if self._collecting:
            return
        counts, thresholds = gc.get_count(), gc.get_threshold()
        now = time.monotonic()
        if now - self._last_full_collection >= 30:
            # Bound the lifetime of older cycles, including on Python versions
            # whose generational bookkeeping differs from Python 3.13.
            generation = 2
        else:
            generation = next((i for i in (2, 1, 0) if counts[i] >= max(1, thresholds[i])), None)
        if generation is None:
            return
        self._collecting = True
        try:
            gc.collect(generation)
            if generation == 2:
                self._last_full_collection = now
        finally:
            self._collecting = False

    @Slot()
    def stop(self):
        self.timer.stop()
        # Leave automatic GC disabled through teardown: server/sync workers may
        # still be alive while the last GUI objects are being closed.


def install_gui_gc(app):
    """Install once per GUI process, before constructing windows or dialogs."""
    if QThread.currentThread() != app.thread():
        raise RuntimeError("Install GUI garbage collection on the Qt GUI thread")
    collector = getattr(app, "_stillpoint_gui_gc", None)
    if collector is None:
        collector = GuiGarbageCollector(app)
        app._stillpoint_gui_gc = collector
    return collector
