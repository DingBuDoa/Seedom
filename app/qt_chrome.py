"""Rounded application-owned window controls using Qt's native move/resize API."""
from PySide6.QtCore import Qt, QEvent, QObject, QPoint, QRect, QRectF, QTimer
from PySide6.QtGui import QColor, QPainter, QPainterPath, QPen, QRegion
from PySide6.QtWidgets import QApplication, QAbstractButton, QDialog, QHBoxLayout, QLabel, QWidget

from qt_style import theme_color

RADIUS = 14
EDGE = 6
SCREEN_GAP = 8


def caption_safe_position(position, size, available, caption_height=42):
    """Keep the caption inside one screen's work area, including top taskbars."""
    left, top = available.left() + SCREEN_GAP, available.top() + SCREEN_GAP
    right = available.right() - SCREEN_GAP - size.width() + 1
    if right < left:
        # A minimum-size window may be wider than a small display. Keep a
        # reachable drag area rather than freezing all horizontal movement.
        left = available.left() + SCREEN_GAP - max(0, size.width() - 160)
        right = available.right() - SCREEN_GAP - 160 + 1
    bottom = max(top, available.bottom() - SCREEN_GAP - caption_height - EDGE + 1)
    return QPoint(max(left, min(position.x(), right)), max(top, min(position.y(), bottom)))


def drag_screen(window, pointer):
    return QApplication.screenAt(pointer) or window.screen() or QApplication.primaryScreen()


def paint_window_surface(window):
    painter = QPainter(window); painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    painter.setPen(Qt.PenStyle.NoPen); painter.setBrush(QColor(theme_color('#f4f5f7')))
    radius = 0 if window.isMaximized() else RADIUS
    painter.drawRoundedRect(QRectF(window.rect()), radius, radius)
    painter.setBrush(Qt.BrushStyle.NoBrush)
    painter.setPen(QPen(QColor(theme_color('#e3e5e9')), 1))
    painter.drawRoundedRect(QRectF(window.rect()).adjusted(.5, .5, -.5, -.5), radius, radius)


class RoundedDialog(QDialog):
    def paintEvent(self, event):
        super().paintEvent(event)
        paint_window_surface(self)


class WindowControl(QAbstractButton):
    def __init__(self, kind, callback, parent=None):
        super().__init__(parent)
        self.kind = kind
        self.setObjectName('windowClose' if kind == 'close' else 'windowMinimize')
        self.setFixedSize(40, 32)
        self.setAccessibleName('关闭' if kind == 'close' else '最小化')
        self.setToolTip(self.accessibleName())
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self._keyboard_focus = False
        self.clicked.connect(callback)

    def focusInEvent(self, event):
        self._keyboard_focus = event.reason() in (
            Qt.FocusReason.TabFocusReason, Qt.FocusReason.BacktabFocusReason,
            Qt.FocusReason.ShortcutFocusReason)
        super().focusInEvent(event)
        self.update()

    def focusOutEvent(self, event):
        self._keyboard_focus = False
        super().focusOutEvent(event)
        self.update()

    def mousePressEvent(self, event):
        self._keyboard_focus = False
        super().mousePressEvent(event)
        self.update()

    def enterEvent(self, event):
        super().enterEvent(event); self.update()

    def leaveEvent(self, event):
        super().leaveEvent(event); self.update()

    def paintEvent(self, event):
        painter = QPainter(self); painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        closing = self.underMouse() and self.kind == 'close'
        if self.underMouse() or self.isDown():
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor('#d8443c' if closing else theme_color('#e3e5e9')))
            painter.drawRoundedRect(self.rect().adjusted(1, 1, -1, -1), 5, 5)
        painter.setPen(QPen(QColor('white' if closing else theme_color('#1c1f26')), 1.4))
        center = self.rect().center()
        if self.kind == 'close':
            painter.drawLine(center + QPoint(-4, -4), center + QPoint(4, 4))
            painter.drawLine(center + QPoint(4, -4), center + QPoint(-4, 4))
        else:
            painter.drawLine(center + QPoint(-5, 1), center + QPoint(5, 1))
        if self.hasFocus() and self._keyboard_focus:
            pen = QPen(QColor(theme_color('#2f6bff'))); pen.setStyle(Qt.PenStyle.DotLine)
            painter.setPen(pen); painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawRoundedRect(self.rect().adjusted(2, 2, -2, -2), 4, 4)


class WindowBar(QWidget):
    def __init__(self, window, minimize=False, title=''):
        super().__init__(window)
        self.owner = window
        self._drag_offset = None
        self._press_position = None
        self._restore_on_drag = False
        self._press_fraction = .5
        self.setObjectName('windowChrome')
        self.setFixedHeight(42)
        layout = QHBoxLayout(self); layout.setContentsMargins(12, 0, 4, 0); layout.setSpacing(4)
        self.caption = QLabel(title or window.windowTitle())
        self.caption.setObjectName('windowCaption')
        self.caption.setTextFormat(Qt.TextFormat.PlainText)
        self.caption.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.caption.setMinimumWidth(0)
        layout.addWidget(self.caption, 1)
        if not title:
            window.windowTitleChanged.connect(self.caption.setText)
        window.window_minimize_button = None
        if minimize:
            window.window_minimize_button = WindowControl('minimize', window.showMinimized, self)
            layout.addWidget(window.window_minimize_button)
        window.window_close_button = WindowControl('close', window.close, self)
        layout.addWidget(window.window_close_button)

    def paintEvent(self, event):
        # Give Windows' layered window a painted, hit-testable caption surface.
        painter = QPainter(self)
        color = QColor(theme_color('#fbfbfc'))
        backdrop = getattr(self.owner, 'backdrop', None)
        if backdrop is not None and not backdrop.isHidden() and not backdrop._pixmap.isNull():
            color.setAlpha(238)
        painter.fillRect(self.rect(), color)
        painter.setPen(QColor(theme_color('#e3e5e9')))
        painter.drawLine(0, self.height() - 1, self.width(), self.height() - 1)

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            self._press_position = event.globalPosition().toPoint()
            self._drag_offset = self._press_position - self.owner.pos()
            self._restore_on_drag = self.owner.isMaximized() or self.owner.isFullScreen()
            self._press_fraction = max(0., min(1., event.position().x() / max(1, self.width())))
            event.accept()
        else:
            super().mousePressEvent(event)

    def mouseMoveEvent(self, event):
        if self._drag_offset is not None and event.buttons() & Qt.MouseButton.LeftButton:
            pointer = event.globalPosition().toPoint()
            if self._restore_on_drag:
                if (pointer - self._press_position).manhattanLength() < QApplication.startDragDistance():
                    event.accept(); return
                y_offset = min(self._drag_offset.y(), self.height() + EDGE)
                self.owner.showNormal()
                self._drag_offset = QPoint(round(self.owner.width() * self._press_fraction), max(EDGE, y_offset))
                self._restore_on_drag = False
            position = pointer - self._drag_offset
            screen = drag_screen(self.owner, pointer)
            if screen is not None:
                position = caption_safe_position(position, self.owner.size(), screen.availableGeometry(), self.height())
            self.owner.move(position)
            event.accept()
        else:
            super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event):
        self._drag_offset = None
        self._press_position = None
        self._restore_on_drag = False
        self.owner._window_chrome.ensure_caption_visible()
        super().mouseReleaseEvent(event)

    def mouseDoubleClickEvent(self, event):
        # No maximize/fullscreen action is attached to the application bar.
        event.accept()


class ResizeGrip(QWidget):
    def __init__(self, window, edges):
        super().__init__(window)
        self.owner, self.edges = window, edges
        self._start = self._geometry = None
        if edges in (Qt.Edge.LeftEdge, Qt.Edge.RightEdge):
            cursor = Qt.CursorShape.SizeHorCursor
        elif edges in (Qt.Edge.TopEdge, Qt.Edge.BottomEdge):
            cursor = Qt.CursorShape.SizeVerCursor
        elif edges in (Qt.Edge.LeftEdge | Qt.Edge.TopEdge, Qt.Edge.RightEdge | Qt.Edge.BottomEdge):
            cursor = Qt.CursorShape.SizeFDiagCursor
        else:
            cursor = Qt.CursorShape.SizeBDiagCursor
        self.setCursor(cursor)

    def native_resize(self):
        handle = self.owner.windowHandle()
        return bool(handle and handle.startSystemResize(self.edges))

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            if not self.native_resize():
                self._start = event.globalPosition().toPoint()
                self._geometry = self.owner.geometry()
            event.accept()
        else:
            super().mousePressEvent(event)

    def mouseMoveEvent(self, event):
        if self._start is None:
            return super().mouseMoveEvent(event)
        delta = event.globalPosition().toPoint() - self._start
        rect = QRect(self._geometry)
        if self.edges & Qt.Edge.LeftEdge:
            rect.setLeft(min(rect.right() - self.owner.minimumWidth() + 1, rect.left() + delta.x()))
        if self.edges & Qt.Edge.RightEdge:
            rect.setRight(max(rect.left() + self.owner.minimumWidth() - 1, rect.right() + delta.x()))
        if self.edges & Qt.Edge.TopEdge:
            rect.setTop(min(rect.bottom() - self.owner.minimumHeight() + 1, rect.top() + delta.y()))
        if self.edges & Qt.Edge.BottomEdge:
            rect.setBottom(max(rect.top() + self.owner.minimumHeight() - 1, rect.bottom() + delta.y()))
        self.owner.setGeometry(rect); event.accept()

    def mouseReleaseEvent(self, event):
        self._start = self._geometry = None
        super().mouseReleaseEvent(event)


class WindowChrome(QObject):
    def __init__(self, window, resizable=True):
        super().__init__(window)
        self.owner = window
        self.grips = []
        if resizable:
            edges = (Qt.Edge.TopEdge, Qt.Edge.BottomEdge, Qt.Edge.LeftEdge, Qt.Edge.RightEdge,
                     Qt.Edge.TopEdge | Qt.Edge.LeftEdge, Qt.Edge.TopEdge | Qt.Edge.RightEdge,
                     Qt.Edge.BottomEdge | Qt.Edge.LeftEdge, Qt.Edge.BottomEdge | Qt.Edge.RightEdge)
            self.grips = [ResizeGrip(window, edge) for edge in edges]
        self._shape = None
        self.position_timer = QTimer(self)
        self.position_timer.setSingleShot(True)
        self.position_timer.timeout.connect(self.ensure_caption_visible)
        window.installEventFilter(self)

    def ensure_caption_visible(self):
        window = self.owner
        if not window.isVisible() or window.isMinimized() or window.isMaximized() or window.isFullScreen():
            return
        bar = getattr(window, 'window_bar', None)
        if bar is None or bar._drag_offset is not None:
            return
        # Prefer the screen containing the caption, allowing negative monitor
        # coordinates without pinning all windows to the primary screen.
        center = QPoint(window.x() + window.width() // 2, window.y() + EDGE + bar.height() // 2)
        screen = drag_screen(window, center)
        if screen is not None:
            position = caption_safe_position(window.pos(), window.size(), screen.availableGeometry(), bar.height())
            if position != window.pos():
                window.move(position)

    def sync(self):
        window = self.owner
        square = window.isMaximized() or window.isFullScreen()
        shape = (window.width(), window.height(), square)
        if shape != self._shape:
            self._shape = shape
            path = QPainterPath()
            path.addRoundedRect(QRectF(window.rect()), 0 if square else RADIUS, 0 if square else RADIUS)
            window.setMask(QRegion(path.toFillPolygon().toPolygon()))
        window.update()
        width, height, edge = window.width(), window.height(), EDGE
        bounds = ((edge * 2, 0, width - edge * 4, edge),
                  (edge * 2, height - edge, width - edge * 4, edge),
                  (0, edge * 2, edge, height - edge * 4),
                  (width - edge, edge * 2, edge, height - edge * 4),
                  (0, 0, edge * 2, edge * 2), (width - edge * 2, 0, edge * 2, edge * 2),
                  (0, height - edge * 2, edge * 2, edge * 2),
                  (width - edge * 2, height - edge * 2, edge * 2, edge * 2))
        for grip, rect in zip(self.grips, bounds):
            grip.setGeometry(*rect); grip.setVisible(not square); grip.raise_()

    def eventFilter(self, watched, event):
        if event.type() in (QEvent.Type.Resize, QEvent.Type.Show, QEvent.Type.WindowStateChange):
            self.sync()
            self.position_timer.start(0)
        elif event.type() == QEvent.Type.Move:
            self.position_timer.start(0)
        elif event.type() in (QEvent.Type.PaletteChange, QEvent.Type.StyleChange):
            self.owner.update()
        return False


def install_window_chrome(window, minimize=False, resizable=True, title=''):
    flags = window.windowFlags() | Qt.WindowType.FramelessWindowHint
    flags &= ~(Qt.WindowType.WindowMaximizeButtonHint | Qt.WindowType.WindowContextHelpButtonHint)
    if minimize: flags |= Qt.WindowType.WindowMinimizeButtonHint
    else: flags &= ~Qt.WindowType.WindowMinimizeButtonHint
    window.setWindowFlags(flags)
    window.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
    window.setContentsMargins(EDGE, EDGE, EDGE, EDGE)
    window._window_chrome = WindowChrome(window, resizable=resizable)
    bar = WindowBar(window, minimize=minimize, title=title)
    window.window_bar = bar
    return bar
