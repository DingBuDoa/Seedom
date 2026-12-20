"""One progress track with overall fill and an independent phase highlight."""
import math
import time

from PySide6.QtCore import Qt, QRectF, QTimer
from PySide6.QtGui import QColor, QPainter, QPainterPath
from PySide6.QtWidgets import QProgressBar

from qt_style import theme_color


class TaskProgressBar(QProgressBar):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName('taskProgress')
        self.setTextVisible(False)
        self.setAccessibleName('任务总进度与当前阶段进度')
        self.phase_fraction = None
        self.phase_active = False
        self.animation = QTimer(self)
        self.animation.setInterval(60)
        self.animation.timeout.connect(self.update)
        self.setToolTip('深蓝：总进度；浅蓝细带：当前阶段进度。总进度按流程阶段推进，不代表耗时百分比。')

    def set_phase_progress(self, fraction):
        self.phase_fraction = max(0., min(1., float(fraction))) if fraction is not None and math.isfinite(float(fraction)) else None
        self.phase_active = True
        self._sync_animation()
        self.update()

    def clear_phase_progress(self):
        self.phase_active = False
        self.phase_fraction = None
        self._sync_animation()
        self.update()

    def setRange(self, minimum, maximum):
        super().setRange(minimum, maximum)
        self._sync_animation()

    def _sync_animation(self):
        unknown = self.minimum() == self.maximum() == 0 or (self.phase_active and self.phase_fraction is None)
        if self.isVisible() and unknown:
            if not self.animation.isActive():
                self.animation.start()
        else:
            self.animation.stop()

    def showEvent(self, event):
        super().showEvent(event)
        self._sync_animation()

    def hideEvent(self, event):
        self.animation.stop()
        super().hideEvent(event)

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        rect = QRectF(self.rect())
        path = QPainterPath(); path.addRoundedRect(rect, rect.height() / 2, rect.height() / 2)
        painter.setClipPath(path)
        painter.fillRect(rect, QColor(theme_color('#e6e9ef')))
        busy = self.minimum() == self.maximum() == 0
        span = self.maximum() - self.minimum()
        fraction = max(0., min(1., (self.value() - self.minimum()) / span)) if span > 0 else 0.
        if busy:
            position = (time.monotonic() % 1.6) / 1.6
            painter.fillRect(QRectF((position * 1.3 - .3) * rect.width(), 0, rect.width() * .3, rect.height()),
                             QColor(theme_color('#2f6bff')))
        else:
            painter.fillRect(QRectF(0, 0, rect.width() * fraction, rect.height()), QColor(theme_color('#2f6bff')))
        if self.phase_active:
            if self.phase_fraction is None:
                position = (time.monotonic() % 1.6) / 1.6
                phase = QRectF((position * 1.2 - .2) * rect.width(), 0, rect.width() * .2, 3)
            else:
                phase = QRectF(0, 0, rect.width() * self.phase_fraction, 3)
            painter.fillRect(phase, QColor('#b7d0ff'))
