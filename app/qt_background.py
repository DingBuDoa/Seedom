from pathlib import Path

from PySide6.QtCore import Qt, QRectF
from PySide6.QtGui import QPixmap, QPainter, QColor, QPainterPath, QRegion
from PySide6.QtWidgets import QGraphicsBlurEffect, QLabel, QWidget


BACKGROUND_MODES = (('填充（保持比例，裁剪边缘）', 'fill'),
                    ('适应（完整显示）', 'fit'),
                    ('拉伸（铺满窗口）', 'stretch'),
                    ('居中（原始尺寸）', 'center'),
                    ('平铺', 'tile'))


class BackdropWidget(QWidget):
    """A blurred wallpaper layer that stays behind a window's foreground UI."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.image = QLabel(self)
        self.image.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.image.setStyleSheet('background: transparent;')
        self.image.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.blur_effect = QGraphicsBlurEffect(self.image)
        self.blur_effect.setBlurRadius(0)
        self.image.setGraphicsEffect(self.blur_effect)
        self.overlay = QWidget(self)
        self.overlay.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self._pixmap = QPixmap()
        self._visibility = 18
        self._dark = False
        self._scale_mode = 'fill'
        self._image_signature = None
        self._frame_signature = None
        self._corner_radius = 0
        self.load_error = ''

    def set_corner_radius(self, radius):
        self._corner_radius = max(0, radius)
        self._update_clip()

    def _update_clip(self):
        # Clip the whole layer, including the blur effect and tint children.
        # A top-level window mask alone does not clip their offscreen surfaces.
        if self._corner_radius:
            path = QPainterPath()
            path.addRoundedRect(QRectF(self.rect()), self._corner_radius, self._corner_radius)
            self.setMask(QRegion(path.toFillPolygon().toPolygon()))
        else:
            self.clearMask()

    def set_scale_mode(self, mode):
        mode = mode if mode in {value for _, value in BACKGROUND_MODES} else 'fill'
        if mode != self._scale_mode:
            self._scale_mode = mode
            self._layout_children()

    def set_image(self, path):
        self.load_error = ''
        signature = None
        if path:
            try:
                path = Path(path).resolve()
                info = path.stat()
                if not path.is_file(): raise OSError('不是图片文件')
                signature = (str(path), info.st_mtime_ns, info.st_size)
                if signature == self._image_signature and not self._pixmap.isNull():
                    return
                pixmap = QPixmap(str(path))
                if pixmap.isNull(): raise OSError('图片无法解码，请选择受支持且完整的图片')
            except (OSError, ValueError) as error:
                self.load_error = f'背景图片不可用：{path}（{error}）'
                pixmap = QPixmap()
        else:
            pixmap = QPixmap()
        self._pixmap = pixmap
        self._image_signature = signature if not pixmap.isNull() else None
        self._frame_signature = None
        self.image.setVisible(not self._pixmap.isNull())
        self._layout_children()
        self.update()

    def set_blur(self, radius):
        radius = max(0, min(40, int(radius)))
        if self.blur_effect.blurRadius() != radius:
            self.blur_effect.setBlurRadius(radius)
        self.blur_effect.setEnabled(radius > 0)

    def set_visibility(self, value, dark=False):
        changed = self._visibility != max(0, min(100, int(value))) or self._dark != bool(dark)
        self._visibility = max(0, min(100, int(value)))
        theme_changed = self._dark != bool(dark)
        self._dark = bool(dark)
        alpha = round(255 * (1.0 - self._visibility / 100.0))
        color = '0, 0, 0' if self._dark else '255, 255, 255'
        if changed or not self.overlay.styleSheet():
            self.overlay.setStyleSheet(f'background: rgba({color}, {alpha});')
        if theme_changed:
            self._layout_children()

    def _layout_children(self):
        self.image.setGeometry(self.rect())
        self.overlay.setGeometry(self.rect())
        if self._pixmap.isNull() or not self.width() or not self.height():
            return
        signature = (self.width(), self.height(), self._scale_mode, self._dark, self._pixmap.cacheKey())
        if signature == self._frame_signature:
            return
        self._frame_signature = signature
        canvas = QPixmap(self.size())
        canvas.fill(QColor('#171a21' if self._dark else '#f4f5f7'))
        painter = QPainter(canvas)
        if self._scale_mode == 'tile':
            painter.drawTiledPixmap(canvas.rect(), self._pixmap)
        else:
            if self._scale_mode == 'center':
                scaled = self._pixmap
            else:
                aspect = {'fill': Qt.AspectRatioMode.KeepAspectRatioByExpanding,
                          'fit': Qt.AspectRatioMode.KeepAspectRatio,
                          'stretch': Qt.AspectRatioMode.IgnoreAspectRatio}[self._scale_mode]
                scaled = self._pixmap.scaled(self.size(), aspect, Qt.TransformationMode.SmoothTransformation)
            painter.drawPixmap((self.width() - scaled.width()) // 2,
                               (self.height() - scaled.height()) // 2, scaled)
        painter.end()
        self.image.setPixmap(canvas)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._update_clip()
        self._layout_children()


def apply_backdrop(backdrop, settings, dark=False):
    """Apply shared wallpaper settings to a dialog or main-window layer."""
    settings = settings or {}
    path = str(settings.get('path', '') or '')
    requested = settings.get('enabled') is True
    backdrop.set_scale_mode(settings.get('mode', 'fill'))
    backdrop.set_image(path if requested else '')
    if requested and not path:
        backdrop.load_error = '请先选择背景图片。'
    enabled = requested and not backdrop._pixmap.isNull()
    backdrop.set_blur(settings.get('blur', 12))
    backdrop.set_visibility(settings.get('visibility', 18), dark)
    backdrop.setVisible(enabled)
    backdrop.lower()
    return enabled
