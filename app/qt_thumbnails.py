"""Bounded, in-memory thumbnail jobs for visible files in the media picker."""
from collections import OrderedDict
from pathlib import Path
import os
import subprocess
import threading

from PySide6.QtCore import QObject, QRunnable, QThreadPool, Signal, Slot, QSize, QPoint, QTimer, QEvent, Qt
from PySide6.QtGui import QImageReader, QImage, QIcon, QPixmap

from workload import IMAGE_EXTENSIONS
from paths import BINARY_DIRS


def read_thumbnail(path, size):
    """Read one small preview without writing proxies or touching source files."""
    if Path(path).suffix.lower() in IMAGE_EXTENSIONS:
        reader = QImageReader(path)
        reader.setAutoTransform(True)
        source_size = reader.size()
        if source_size.isValid():
            reader.setScaledSize(source_size.scaled(size, Qt.AspectRatioMode.KeepAspectRatio))
        image = reader.read()
        if not image.isNull():
            return image
    folder = BINARY_DIRS['03 FFMPEG']
    binary = next((p for p in (folder / 'ffmpeg.exe', folder / 'bin/ffmpeg.exe') if p.is_file()), None)
    if binary:
        args = [str(binary), '-hide_banner', '-loglevel', 'error', '-threads', '1', '-i', path,
                '-map', '0:v:0', '-frames:v', '1', '-vf',
                f'scale={size.width()}:{size.height()}:force_original_aspect_ratio=decrease',
                '-threads', '1', '-f', 'image2pipe', '-vcodec', 'png', 'pipe:1']
        try:
            result = subprocess.run(args, capture_output=True, timeout=6,
                                    creationflags=subprocess.CREATE_NO_WINDOW if os.name == 'nt' else 0)
            if not result.returncode:
                return QImage.fromData(result.stdout)
        except (OSError, subprocess.TimeoutExpired):
            pass
    return QImage()


class _ThumbnailSignals(QObject):
    ready = Signal(object, object)


class _ThumbnailJob(QRunnable):
    def __init__(self, key, stopped):
        super().__init__()
        self.key, self.stopped = key, stopped
        self.signals = _ThumbnailSignals()

    def run(self):
        image = QImage()
        try:
            if not self.stopped.is_set():
                image = read_thumbnail(self.key[0], QSize(224, 160))
        except Exception:
            pass  # A missing preview must never prevent file selection.
        try:
            self.signals.ready.emit(self.key, image)
        except RuntimeError:
            pass  # The picker may have closed while this job was running.


class ThumbnailLoader(QObject):
    """Two workers, visible-page scheduling and a 16 MiB memory cache."""
    def __init__(self, model, view, parent):
        super().__init__(parent)
        self.model, self.view = model, view
        self.cache = OrderedDict()
        self.bytes = 0
        self.active = {}
        self.waiting = OrderedDict()
        self.stopped = threading.Event()
        self.timer = QTimer(self)
        self.timer.setSingleShot(True)
        self.timer.setInterval(40)
        self.timer.timeout.connect(self.scan_visible)
        view.viewport().installEventFilter(self)

    def eventFilter(self, watched, event):
        if event.type() in (QEvent.Type.Paint, QEvent.Type.Resize, QEvent.Type.Show, QEvent.Type.Wheel):
            self.schedule()
        return False

    def schedule(self):
        if not self.timer.isActive() and not self.stopped.is_set():
            self.timer.start()

    def lookup(self, key):
        entry = self.cache.get(key)
        if entry is not None:
            self.cache.move_to_end(key)
            return entry[0]
        return None

    def scan_visible(self):
        self.waiting.clear()
        if self.stopped.is_set() or not self.model.large_icons or not self.view.isVisible():
            return
        grid = self.view.gridSize()
        width, height = self.view.viewport().width(), self.view.viewport().height()
        for y in range(0, height + 1, max(16, grid.height() // 2)):
            for x in range(0, width + 1, max(16, grid.width() // 2)):
                index = self.view.indexAt(QPoint(x, y))
                key = self.model.thumbnail_key(index)
                if key and key not in self.cache and key not in self.active:
                    self.waiting[key] = None
        self._start_jobs()

    def _start_jobs(self):
        while self.waiting and len(self.active) < 2 and not self.stopped.is_set():
            key, _ = self.waiting.popitem(last=False)
            job = _ThumbnailJob(key, self.stopped)
            job.signals.ready.connect(self._ready)
            self.active[key] = job
            QThreadPool.globalInstance().start(job)

    @Slot(object, object)
    def _ready(self, key, image):
        self.active.pop(key, None)
        if self.stopped.is_set():
            return
        cost = max(image.sizeInBytes(), image.width() * image.height() * 4) if not image.isNull() else 0
        self.cache[key] = (QIcon(QPixmap.fromImage(image)) if not image.isNull() else None, cost)
        self.bytes += cost
        while self.cache and (self.bytes > 16 * 1024 * 1024 or len(self.cache) > 256):
            _, (_, old_cost) = self.cache.popitem(last=False)
            self.bytes -= old_cost
        self.model.thumbnail_ready(key[0])
        self._start_jobs()

    def stop(self):
        self.stopped.set()
        self.timer.stop()
        self.waiting.clear()
