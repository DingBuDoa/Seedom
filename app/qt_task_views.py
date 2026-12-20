"""Reusable task table and display widgets for the desktop workspace."""
from PySide6.QtCore import (Qt, QAbstractTableModel, QModelIndex, QSortFilterProxyModel,
                            QTimer, QSize, QRect, QPoint, QEvent)
from PySide6.QtGui import QColor, QFont, QFontMetrics, QPainter, QPen
from PySide6.QtWidgets import (QApplication, QLabel, QPushButton, QTableView, QWidget,
                               QStyledItemDelegate, QStyleOptionViewItem, QStyle,
                               QSizePolicy, QToolTip)

from task_queue import MOVABLE_STATES
from qt_style import icon, theme_color

SORT_ROLE = Qt.ItemDataRole.UserRole + 1


class DetailValueLabel(QLabel):
    def __init__(self, text='—', parent=None):
        super().__init__(parent)
        self.full_text = text
        self.setMinimumWidth(0)
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.setTextFormat(Qt.TextFormat.PlainText)
        self.setIndent(0)
        self.setWordWrap(False)
        self.setToolTip(text)
        self._update_elision()

    def setFullText(self, text):
        new_text = str(text or '—')
        changed = self.full_text != new_text
        self.full_text = new_text
        self.setToolTip('' if self.full_text == '—' else self.full_text)
        self._update_elision()
        if changed:
            self.updateGeometry()

    def sizeHint(self):
        return QSize(self.fontMetrics().horizontalAdvance(self.full_text),
                     self.fontMetrics().height() + 4)

    def minimumSizeHint(self):
        return QSize(0, self.fontMetrics().height() + 4)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._update_elision()

    def changeEvent(self, event):
        super().changeEvent(event)
        if event.type() in (QEvent.Type.FontChange, QEvent.Type.StyleChange):
            self._update_elision()

    def _update_elision(self):
        self.setMinimumHeight(self.fontMetrics().height() + 4)
        width = max(0, self.contentsRect().width())
        self.setText(QFontMetrics(self.font()).elidedText(
            self.full_text, Qt.TextElideMode.ElideRight, width))


class ThemeCard(QPushButton):
    """Small visual theme selector matching the settings reference layout."""
    def __init__(self, value, title, outer, inner, border, parent=None):
        super().__init__(parent)
        self.value, self.title = value, title
        self.outer, self.inner, self.border = outer, inner, border
        self.setCheckable(True); self.setObjectName('themeCard'); self.setFixedSize(142, 92)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setAccessibleName(title)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setToolTip({'light': '使用浅色界面', 'dark': '使用深色界面', 'auto': '跟随 Windows 系统主题'}[value])

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        rect = self.rect().adjusted(1, 1, -1, -1)
        painter.setPen(QPen(QColor('#2f6bff' if self.isChecked() else theme_color('#d3d6dc')), 2 if self.isChecked() else 1))
        painter.setBrush(QColor(self.outer))
        painter.drawRoundedRect(rect, 8, 8)
        preview = rect.adjusted(10, 8, -10, -30)
        painter.setPen(Qt.PenStyle.NoPen); painter.setBrush(QColor(self.inner))
        painter.drawRoundedRect(preview, 5, 5)
        if self.value == 'auto':
            painter.setBrush(QColor('#f7f3fa')); painter.drawRoundedRect(preview.left(), preview.top(), preview.width() // 2, preview.height(), 5, 5)
            painter.setBrush(QColor('#24252a')); painter.drawRoundedRect(preview.left() + preview.width() // 2, preview.top(), preview.width() // 2, preview.height(), 5, 5)
        painter.setPen(QColor('#c8cdd6') if self.value != 'dark' else QColor('#596271'))
        painter.setBrush(Qt.BrushStyle.NoBrush); painter.drawRoundedRect(preview, 5, 5)
        # A small window preview makes each card recognizable at a glance.
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor('#353943' if self.value == 'dark' else '#e8ebf0'))
        painter.drawRoundedRect(preview.left() + 5, preview.top() + 6, 24, preview.height() - 12, 2, 2)
        painter.setPen(QPen(QColor('#596271' if self.value == 'dark' else '#b9c1cd'), 2))
        for y in (12, 22, 32):
            painter.drawLine(preview.left() + 36, preview.top() + y, preview.right() - 10, preview.top() + y)
        if self.isChecked():
            painter.setPen(Qt.PenStyle.NoPen); painter.setBrush(QColor('#2f6bff'))
            center = QPoint(rect.right() - 9, rect.top() + 9)
            painter.drawEllipse(center, 7, 7)
            painter.setPen(QPen(QColor('white'), 2))
            painter.drawLine(center + QPoint(-3, 0), center + QPoint(-1, 2))
            painter.drawLine(center + QPoint(-1, 2), center + QPoint(3, -2))
        if self.hasFocus():
            pen = QPen(QColor('#2f6bff')); pen.setStyle(Qt.PenStyle.DotLine)
            painter.setPen(pen); painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawRoundedRect(rect.adjusted(4, 4, -4, -4), 5, 5)
        painter.setPen(QColor('#252b35') if self.value != 'dark' else QColor('#edf1f7'))
        painter.setFont(QFont('Microsoft YaHei UI', 11))
        painter.drawText(QRect(rect.left(), rect.bottom() - 24, rect.width(), 18), Qt.AlignmentFlag.AlignCenter, self.title)
        painter.end()


class DetailMessageLabel(QLabel):
    """Wrap diagnostic text and reserve its full height in the details panel."""
    def __init__(self, text='', parent=None):
        super().__init__(parent)
        self.setWordWrap(True)
        self.setTextFormat(Qt.TextFormat.PlainText)
        self.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop)
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Minimum)
        self.setFullText(text)

    def setFullText(self, text):
        self.setText(str(text))
        self.setToolTip(str(text))
        self._update_height()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._update_height()

    def changeEvent(self, event):
        super().changeEvent(event)
        if event.type() in (QEvent.Type.FontChange, QEvent.Type.StyleChange):
            self._update_height()

    def _update_height(self):
        height = self.fontMetrics().boundingRect(
            QRect(0, 0, max(1, self.contentsRect().width()), 16777215),
            Qt.TextFlag.TextWordWrap, self.text()).height() + 4
        if self.minimumHeight() != height:
            self.setMinimumHeight(height)


def output_size(size):
    if size is None: return '—'
    for suffix, divisor in (('GiB', 2**30), ('MiB', 2**20), ('KiB', 2**10)):
        if size >= divisor: return f'{size / divisor:.1f} {suffix}'
    return f'{size} B'


def row_actions(row):
    pending = row['state'] in ('等待', '排队', '失败', '已停止') and row.get('queued')
    return [('edit', '编辑任务参数' if pending else '重命名', bool(pending or row.get('record') and not row['busy'])),
            ('play', '开始此任务', bool(pending and not row['busy'])),
            ('folder', '打开结果 / 输出目录', bool(row.get('directory'))),
            ('log', '查看任务日志', bool(row['result'] or row.get('scene_path'))),
            ('trash', '移入项目回收目录' if row.get('record') else '从队列移除',
             bool(row.get('record') and not row['busy'] or row.get('queued') and row['state'] not in ('运行中', '排队')))]


class TaskModel(QAbstractTableModel):
    headings = ['任务 / 素材', '求解方案', '处理设置', '输出大小', '创建时间', '状态 / 阶段', '操作']

    def __init__(self, parent=None):
        super().__init__(parent)
        self.rows = []

    def rowCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(self.rows)

    def columnCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(self.headings)

    def headerData(self, section, orientation, role=Qt.ItemDataRole.DisplayRole):
        if role == Qt.ItemDataRole.DisplayRole and orientation == Qt.Orientation.Horizontal:
            return self.headings[section]

    def data(self, index, role=Qt.ItemDataRole.DisplayRole):
        if not index.isValid(): return None
        row, col = self.rows[index.row()], index.column()
        if role == Qt.ItemDataRole.UserRole: return row
        if role == Qt.ItemDataRole.ToolTipRole:
            if col == 0 and row.get('queue_position'):
                return f"执行顺序：第 {row['queue_position']} 项\n{row['name']}\n{row['path']}"
            if col == 4: return '创建：' + (row['date'] or '旧记录未提供') + '\n完成：' + (row['result'].get('completed_at') or '尚未完成')
            if col == 3:
                size = row.get('bytes')
                return (f'输出大小：{output_size(size)}（{size:,} 字节）\n' if size is not None else '') + row['result'].get('model', '尚未生成点云')
            if col == 6: return '编辑 · 开始 · 输出目录 · 日志 · 移除（按任务状态启用）'
            return f"{row['name']}\n{row['path']}\n{row.get('error', '')}".strip()
        if role == SORT_ROLE:
            if col == 3: return row.get('bytes') if row.get('bytes') is not None else -1
            return row['date'] if col == 4 else row['state'] if col == 5 else row['cells'][col].casefold()
        if role == Qt.ItemDataRole.DisplayRole: return row['cells'][col]
        if role == Qt.ItemDataRole.ForegroundRole:
            return QColor(theme_color('#1c1f26' if col == 0 else '#697382'))

    def replace(self, rows):
        self.beginResetModel(); self.rows = rows; self.endResetModel()


class TaskFilter(QSortFilterProxyModel):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.query, self.state = '', '全部'
        self.setSortRole(SORT_ROLE)

    def filterAcceptsRow(self, index, parent):
        row = self.sourceModel().rows[index]
        if self.query and self.query not in (row['name'] + ' ' + row['path'] + ' ' + row['cells'][1]).casefold():
            return False
        state = row['state']
        return (self.state == '全部' or self.state == '待处理' and state in ('等待', '排队')
                or self.state == '进行中' and state == '运行中'
                or self.state == '已完成' and state == '完成'
                or self.state == '异常' and state in ('失败', '已停止', '文件不完整'))


class TaskTableView(QTableView):
    """Reserve a fixed action rail while retaining Qt's native scrollbars."""
    def __init__(self):
        super().__init__()

    def update_sticky_actions(self):
        rail = getattr(self, 'sticky_actions', None)
        if rail:
            viewport = self.viewport().geometry()
            table_origin = self.mapTo(rail.parentWidget(), QPoint(0, 0))
            rail.setGeometry(QRect(table_origin + QPoint(viewport.right() + 1, 0),
                                   QSize(StickyActions.WIDTH, self.height())))
            rail.raise_()
            rail.update()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.update_sticky_actions()

    def updateGeometries(self):
        super().updateGeometries()
        self.setViewportMargins(0, self.horizontalHeader().height(), StickyActions.WIDTH, 0)
        self.update_sticky_actions()


class StickyActions(QWidget):
    """Render row actions in a fixed rail beside the horizontally scrolling table."""
    WIDTH = 142

    def __init__(self, table, callback, parent):
        super().__init__(parent)
        self.table, self.callback = table, callback
        self.setFixedWidth(self.WIDTH)
        self.setAutoFillBackground(False)

    def map_from_table(self, widget, point):
        parent_point = widget.mapTo(self.parentWidget(), point)
        return self.mapFromParent(parent_point)

    def header_bottom(self):
        header = self.table.horizontalHeader()
        return self.map_from_table(header, QPoint(0, header.height())).y()

    def row_rect(self, row_number):
        index = self.table.model().index(row_number, 0)
        rect = self.table.visualRect(index)
        top = self.map_from_table(self.table.viewport(), rect.topLeft()).y()
        return QRect(0, top, self.width(), rect.height())

    def paintEvent(self, _event):
        painter = QPainter(self)
        surface = QColor(theme_color('#ffffff'))
        if self.property('wallpaperActive'):
            surface.setAlpha(0)
        painter.fillRect(self.rect(), surface)
        header_bottom = self.header_bottom()
        header_surface = QColor(theme_color('#fafbfc'))
        if self.property('wallpaperActive'): header_surface.setAlpha(190)
        painter.fillRect(0, 0, self.width(), header_bottom, header_surface)
        action_left = 0
        painter.setPen(QColor(theme_color('#e3e5e9')))
        painter.drawLine(0, header_bottom - 1, self.width(), header_bottom - 1)
        painter.setPen(QColor(theme_color('#89929f')))
        painter.drawText(QRect(action_left + 12, 0, self.WIDTH - 20, header_bottom),
                         Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, '操作')
        model = self.table.model()
        row_count = model.rowCount()
        if row_count == 0:
            return
        delegate = self.table.itemDelegate()
        first = self.table.rowAt(0)
        last = self.table.rowAt(max(0, self.table.viewport().height() - 1))
        if first < 0:
            first = 0
        if last < first:
            last = row_count - 1
        last = min(last, row_count - 1)
        for row_number in range(first, last + 1):
            row_rect = self.row_rect(row_number)
            y, height = row_rect.top(), row_rect.height()
            if y + height <= 0 or y >= self.height(): continue
            index = model.index(row_number, 6)
            row = index.data(Qt.ItemDataRole.UserRole)
            if row is None: continue
            if self.table.selectionModel().isRowSelected(row_number, QModelIndex()):
                painter.fillRect(0, y, self.width(), height, QColor(theme_color('#eaf0ff')))
            painter.setPen(QColor(theme_color('#eef0f4')))
            painter.drawLine(0, y + height - 1, self.width(), y + height - 1)
            for (name, _, enabled), x in zip(row_actions(row),
                                              range(action_left + 6, action_left + 6 + 5 * 26, 26)):
                delegate.icons[name, enabled].paint(painter, QRect(x + 5, y + (height - 26) // 2 + 5, 16, 16))

    def mouseReleaseEvent(self, event):
        if event.button() != Qt.MouseButton.LeftButton:
            return super().mouseReleaseEvent(event)
        point = event.position().toPoint()
        viewport_y = self.y() + point.y() - self.table.viewport().geometry().top()
        row_number = self.table.rowAt(viewport_y)
        if row_number < 0: return
        index = self.table.model().index(row_number, 6)
        row = index.data(Qt.ItemDataRole.UserRole)
        if row is None: return
        action_index = (event.position().toPoint().x() - 6) // 26
        if 0 <= action_index < 5:
            name, _, enabled = row_actions(row)[action_index]
            if enabled: QTimer.singleShot(0, lambda: self.callback(row, name))
        self.update()

    def mousePressEvent(self, event):
        if event.position().toPoint().y() < self.header_bottom():
            event.accept(); return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event):
        point = event.position().toPoint()
        viewport_y = self.y() + point.y() - self.table.viewport().geometry().top()
        row_number = self.table.rowAt(viewport_y)
        offset = event.position().toPoint().x() - 6
        action_index = offset // 26
        if row_number >= 0 and 0 <= action_index < 5:
            index = self.table.model().index(row_number, 6)
            row = index.data(Qt.ItemDataRole.UserRole)
            name, title, enabled = row_actions(row)[action_index]
            self.setToolTip(title + ('' if enabled else '（当前不可用）'))
        else:
            self.setToolTip('')
        super().mouseMoveEvent(event)


class TaskDelegate(QStyledItemDelegate):
    def __init__(self, parent, callback):
        super().__init__(parent)
        self.callback = callback
        self.refresh_theme()

    def refresh_theme(self):
        self.icons = {(name, enabled): icon(name, theme_color('#697382' if enabled else '#c7ccd5'))
                      for name in ('edit', 'play', 'folder', 'log', 'trash') for enabled in (True, False)}

    def action_rects(self, option):
        return [QRect(option.rect.left() + 6 + index * 26, option.rect.center().y() - 13, 26, 26) for index in range(5)]

    def paint(self, painter, option, index):
        row = index.data(Qt.ItemDataRole.UserRole)
        if index.column() not in (0, 5, 6):
            return super().paint(painter, option, index)
        opt = QStyleOptionViewItem(option)
        self.initStyleOption(opt, index)
        opt.text = ''
        style = opt.widget.style() if opt.widget else QApplication.style()
        style.drawControl(QStyle.ControlElement.CE_ItemViewItem, opt, painter, opt.widget)
        painter.save()
        rect = option.rect.adjusted(12, 0, -12, 0)
        if index.column() == 6:
            for (name, _, enabled), target in zip(row_actions(row), self.action_rects(option)):
                self.icons[name, enabled].paint(painter, target.adjusted(5, 5, -5, -5))
        elif index.column() == 0:
            font = QFont(option.font); font.setWeight(QFont.Weight.Medium)
            painter.setFont(font); painter.setPen(QColor(theme_color('#1c1f26')))
            painter.drawText(rect.adjusted(0, 7, 0, -25), Qt.AlignmentFlag.AlignVCenter,
                             painter.fontMetrics().elidedText(row['name'], Qt.TextElideMode.ElideRight, rect.width()))
            font.setPixelSize(11); font.setWeight(QFont.Weight.Normal)
            painter.setFont(font); painter.setPen(QColor(theme_color('#98a0ac')))
            painter.drawText(rect.adjusted(0, 27, 0, -5), Qt.AlignmentFlag.AlignVCenter,
                             painter.fontMetrics().elidedText(row['path'], Qt.TextElideMode.ElideMiddle, rect.width()))
        else:
            state = row['state']
            color, fill = {'完成': ('#16865f', '#eaf7f1'), '运行中': ('#2f6bff', '#eaf0ff'),
                '失败': ('#d8443c', '#fdecea'), '已停止': ('#a77516', '#fff6e3'),
                '文件不完整': ('#d8443c', '#fdecea')}.get(state, ('#737c89', '#f0f2f5'))
            color, fill = theme_color(color), theme_color(fill)
            text = row.get('stage', '') if state == '运行中' else ('Blender 已生成' if state == '完成' and row.get('exports') else state)
            if state in MOVABLE_STATES and row.get('queue_position'):
                text += f" · {row['queue_position']}"
            if state == '完成' and row.get('export_error'): text = '完成 · 导出异常'
            text = text or state
            font = QFont(option.font); font.setPixelSize(12); painter.setFont(font)
            width = min(rect.width(), painter.fontMetrics().horizontalAdvance(text) + 16)
            badge = rect.adjusted(0, 15, 0, -15); badge.setWidth(width)
            painter.setPen(Qt.PenStyle.NoPen); painter.setBrush(QColor(fill)); painter.drawRoundedRect(badge, 4, 4)
            painter.setPen(QColor(color)); painter.drawText(badge.adjusted(8, 0, -8, 0), Qt.AlignmentFlag.AlignVCenter,
                painter.fontMetrics().elidedText(text, Qt.TextElideMode.ElideRight, width - 16))
        painter.restore()

    def editorEvent(self, event, model, option, index):
        if index.column() == 6 and event.type() == QEvent.Type.MouseButtonRelease and event.button() == Qt.MouseButton.LeftButton:
            row = index.data(Qt.ItemDataRole.UserRole)
            for (name, _, enabled), target in zip(row_actions(row), self.action_rects(option)):
                if target.contains(event.position().toPoint()) and enabled:
                    QTimer.singleShot(0, lambda r=row, key=name: self.callback(r, key))
                    return True
        return super().editorEvent(event, model, option, index)

    def helpEvent(self, event, view, option, index):
        if index.column() == 6:
            row = index.data(Qt.ItemDataRole.UserRole)
            for (_, title, enabled), target in zip(row_actions(row), self.action_rects(option)):
                if target.contains(event.pos()):
                    QToolTip.showText(event.globalPos(), title + ('' if enabled else '（当前不可用）'), view)
                    return True
        return super().helpEvent(event, view, option, index)
