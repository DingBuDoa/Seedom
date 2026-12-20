"""Themed media picker; QFileDialog retains navigation and selection semantics."""
from PySide6.QtCore import Qt, QSize, QEvent, QIdentityProxyModel
from PySide6.QtGui import QAction, QActionGroup
from PySide6.QtWidgets import (QApplication, QDialog, QFileDialog, QVBoxLayout, QHBoxLayout,
    QFormLayout, QWidget, QLabel, QToolButton, QComboBox, QLineEdit, QDialogButtonBox,
    QSplitter, QListView, QTreeView, QSizePolicy, QHeaderView, QMenu)
from PySide6.QtWidgets import QCheckBox

from qt_chrome import install_window_chrome, paint_window_surface
from qt_style import icon, theme_color, install_chinese_translation
from workload import VIDEO_EXTENSIONS, IMAGE_EXTENSIONS
from qt_thumbnails import ThumbnailLoader


class MediaFileModel(QIdentityProxyModel):
    """Use concise Chinese type names rather than shell-localized descriptions."""
    def __init__(self, parent):
        super().__init__(parent)
        self.large_icons = False
        self.thumbnails = None

    def thumbnail_key(self, index):
        if not index.isValid() or index.column() != 0:
            return None
        info = self.sourceModel().fileInfo(self.mapToSource(index))
        if info.isFile() and '.' + info.suffix().lower() in IMAGE_EXTENSIONS | VIDEO_EXTENSIONS:
            return info.absoluteFilePath(), info.lastModified().toMSecsSinceEpoch(), info.size()
        return None

    def thumbnail_ready(self, path):
        index = self.mapFromSource(self.sourceModel().index(path))
        if index.isValid():
            self.dataChanged.emit(index, index, [Qt.ItemDataRole.DecorationRole])

    def data(self, index, role=Qt.ItemDataRole.DisplayRole):
        if role == Qt.ItemDataRole.DecorationRole and self.large_icons and self.thumbnails:
            key = self.thumbnail_key(index)
            image = self.thumbnails.lookup(key) if key else None
            if image is not None:
                return image
        if role == Qt.ItemDataRole.DisplayRole and index.column() == 2:
            source = self.mapToSource(index)
            info = self.sourceModel().fileInfo(source)
            if info.isDir():
                return '文件夹'
            suffix = '.' + info.suffix().lower()
            kind = '图片' if suffix in IMAGE_EXTENSIONS else '视频' if suffix in VIDEO_EXTENSIONS else '文件'
            return f'{info.suffix().upper()} {kind}' if info.suffix() else kind
        return super().data(index, role)


class MediaImportDialog(QFileDialog):
    def __init__(self, parent, directory='', sequence=False, single=False):
        install_chinese_translation(QApplication.instance())
        super().__init__(parent, '导入素材', directory)
        self.setObjectName('mediaImportDialog')
        self.setOption(QFileDialog.Option.DontUseNativeDialog, True)
        self.setOption(QFileDialog.Option.HideNameFilterDetails, True)
        self.setFileMode(QFileDialog.FileMode.ExistingFile if single else QFileDialog.FileMode.ExistingFiles)
        self.setAcceptMode(QFileDialog.AcceptMode.AcceptOpen)
        videos = ' '.join('*' + ext for ext in sorted(VIDEO_EXTENSIONS))
        images = ' '.join('*' + ext for ext in sorted(IMAGE_EXTENSIONS))
        self.setNameFilters([f'视频与图片 ({videos} {images})', f'图片 ({images})',
                             f'视频 ({videos})', '所有文件 (*)'])
        self.media_model = MediaFileModel(self)
        self.setProxyModel(self.media_model)
        for role, text in ((QFileDialog.DialogLabel.Accept, '导入'),
                           (QFileDialog.DialogLabel.Reject, '取消'),
                           (QFileDialog.DialogLabel.LookIn, '当前位置'),
                           (QFileDialog.DialogLabel.FileName, '文件名'),
                           (QFileDialog.DialogLabel.FileType, '文件类型')):
            self.setLabelText(role, text)
        self._arrange_controls(sequence)
        self._install_thumbnail_controls()
        self.setViewMode(QFileDialog.ViewMode.Detail)
        self.resize(940, 660)
        self.setMinimumSize(720, 480)

    def _arrange_controls(self, sequence):
        # Reuse Qt's widgets and their connections; only replace the presentation.
        root = self.layout()
        old_items = [root.takeAt(0) for _ in range(root.count())]
        for item in old_items:
            if item.layout() is not None:
                item.layout().setParent(None)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)
        for row in range(root.rowCount()):
            root.setRowStretch(row, 0)
        root.addWidget(install_window_chrome(self), 0, 0, 1, 3)

        toolbar = QWidget(self); toolbar.setObjectName('mediaImportToolbar')
        tools = QHBoxLayout(toolbar); tools.setContentsMargins(18, 12, 18, 12); tools.setSpacing(8)
        self.navigation_buttons = {}
        self.native_buttons = {}
        self._native_toolbar = QWidget(self)
        self._native_toolbar.hide()
        for name, title, symbol in (('backButton', '后退', 'back'),
                                    ('forwardButton', '前进', 'forward'),
                                    ('toParentButton', '上一级文件夹', 'up')):
            tools.addWidget(self._tool(name, title, symbol))
        location = self.findChild(QComboBox, 'lookInCombo')
        location.setMinimumWidth(0)
        location.setMinimumHeight(40)
        location.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        location.setToolTip('当前位置；可输入路径跳转')
        location.setAccessibleName('当前位置')
        tools.addWidget(location, 1)
        folder = self._tool('newFolderButton', '新建文件夹', 'folder-plus')
        folder.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        folder.setText('新建文件夹'); folder.setFixedWidth(118)
        tools.addWidget(folder)
        for name, title, symbol in (('listModeButton', '图标视图', 'grid'),
                                    ('detailModeButton', '详细列表', 'list')):
            tools.addWidget(self._tool(name, title, symbol))
        self.findChild(QLabel, 'lookInLabel').hide()
        root.addWidget(toolbar, 1, 0, 1, 3)

        splitter = self.findChild(QSplitter, 'splitter')
        splitter.setHandleWidth(1)
        splitter.setChildrenCollapsible(False)
        splitter.setStretchFactor(0, 0); splitter.setStretchFactor(1, 1)
        splitter.setSizes([170, 720])
        root.addWidget(splitter, 2, 0, 1, 3); root.setRowStretch(2, 1)
        for name in ('listView', 'sidebar'):
            view = self.findChild(QListView, name)
            view.setIconSize(QSize(24, 24))
            view.setSpacing(2)
        tree = self.findChild(QTreeView, 'treeView')
        tree.setIconSize(QSize(22, 22))
        tree.setUniformRowHeights(True)
        tree.header().setStretchLastSection(False)
        tree.header().setMinimumSectionSize(90)
        tree.header().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        for column, width in ((1, 95), (2, 112), (3, 145)):
            tree.header().setSectionResizeMode(column, QHeaderView.ResizeMode.Fixed)
            tree.header().resizeSection(column, width)

        footer = QWidget(self); footer.setObjectName('mediaImportFooter')
        bottom = QVBoxLayout(footer); bottom.setContentsMargins(20, 14, 20, 16); bottom.setSpacing(14)
        fields = QFormLayout(); fields.setHorizontalSpacing(14); fields.setVerticalSpacing(10)
        fields.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.AllNonFixedFieldsGrow)
        fields.setLabelAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        for label_name, control_type, control_name in (('fileNameLabel', QLineEdit, 'fileNameEdit'),
                                                       ('fileTypeLabel', QComboBox, 'fileTypeCombo')):
            control = self.findChild(control_type, control_name)
            control.setMinimumWidth(0); control.setMinimumHeight(38)
            fields.addRow(self.findChild(QLabel, label_name), control)
        bottom.addLayout(fields)
        actions = QHBoxLayout(); actions.setSpacing(12)
        self.image_sequence = QCheckBox('图像序列', footer)
        self.image_sequence.setChecked(sequence)
        self.image_sequence.setToolTip('勾选后，将所选图片同文件夹内的图片按自然顺序作为一个序列导入。仅作用于图片。')
        actions.addWidget(self.image_sequence); actions.addStretch()
        buttons = self.findChild(QDialogButtonBox, 'buttonBox')
        buttons.setOrientation(Qt.Orientation.Horizontal)
        for control in buttons.buttons():
            control.setMinimumSize(96, 40)
            if buttons.buttonRole(control) == QDialogButtonBox.ButtonRole.AcceptRole:
                control.setObjectName('primary')
        actions.addWidget(buttons)
        bottom.addLayout(actions)
        root.addWidget(footer, 3, 0, 1, 3)

    def _tool(self, name, title, symbol):
        # QFileDialog rewrites its own tool buttons on show/style changes.
        # Keep those as action targets; our visible controls own their styling.
        native = self.findChild(QToolButton, name)
        native.setParent(self._native_toolbar)
        control = QToolButton(self)
        control.setObjectName('media_' + name)
        control.setCheckable(native.isCheckable())
        control.setChecked(native.isChecked())
        control.setEnabled(native.isEnabled())
        control.clicked.connect(native.click)
        native.toggled.connect(control.setChecked)
        control.setToolTip(title); control.setAccessibleName(title)
        control.setStatusTip(title)
        control.setFixedSize(40, 40); control.setIconSize(QSize(20, 20))
        control.setIcon(icon(symbol, theme_color('#697382')))
        self.navigation_buttons[name] = control
        self.native_buttons[native] = control
        native.installEventFilter(self)
        return control

    def _install_thumbnail_controls(self):
        self.icon_view = self.findChild(QListView, 'listView')
        self.thumbnail_loader = ThumbnailLoader(self.media_model, self.icon_view, self)
        self.media_model.thumbnails = self.thumbnail_loader
        self.thumbnail_size = 160
        self.thumbnail_menu = QMenu(self)
        self.thumbnail_actions = QActionGroup(self)
        for title, width in (('小图标', 64), ('中等缩略图', 112), ('大缩略图', 160), ('超大缩略图', 224)):
            action = QAction(title, self.thumbnail_menu)
            action.setCheckable(True); action.setData(width); action.setChecked(width == 160)
            action.triggered.connect(lambda checked, size=width: self.set_thumbnail_size(size))
            self.thumbnail_actions.addAction(action); self.thumbnail_menu.addAction(action)
        button = self.navigation_buttons['listModeButton']
        button.setToolTip('缩略图视图；点击右侧箭头选择大小')
        button.setAccessibleName('缩略图大小')
        button.setMenu(self.thumbnail_menu)
        button.setPopupMode(QToolButton.ToolButtonPopupMode.MenuButtonPopup)
        button.setFixedWidth(54)
        native_list = self.findChild(QToolButton, 'listModeButton')
        native_detail = self.findChild(QToolButton, 'detailModeButton')
        native_list.clicked.connect(self._thumbnail_view)
        native_detail.clicked.connect(self._detail_view)
        self.directoryEntered.connect(lambda *_: self.thumbnail_loader.schedule())

    def set_thumbnail_size(self, width):
        self.thumbnail_size = width
        for action in self.thumbnail_actions.actions():
            action.setChecked(action.data() == width)
        self.setViewMode(QFileDialog.ViewMode.List)
        self._thumbnail_view()

    def _thumbnail_view(self):
        view, width = self.icon_view, self.thumbnail_size
        self.media_model.large_icons = True
        view.setViewMode(QListView.ViewMode.IconMode)
        view.setFlow(QListView.Flow.LeftToRight)
        view.setWrapping(True)
        view.setMovement(QListView.Movement.Static)
        view.setResizeMode(QListView.ResizeMode.Adjust)
        view.setUniformItemSizes(True)
        view.setWordWrap(False)
        view.setTextElideMode(Qt.TextElideMode.ElideMiddle)
        view.setIconSize(QSize(width, round(width * .72)))
        view.setGridSize(QSize(width + 28, round(width * .72) + 44))
        view.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.thumbnail_loader.schedule()

    def _detail_view(self):
        self.media_model.large_icons = False
        self.thumbnail_loader.waiting.clear()

    def done(self, result):
        self.thumbnail_loader.stop()
        super().done(result)

    def eventFilter(self, watched, event):
        if event.type() == QEvent.Type.EnabledChange:
            control = getattr(self, 'native_buttons', {}).get(watched)
            if control is not None:
                control.setEnabled(watched.isEnabled())
        return super().eventFilter(watched, event)

    def paintEvent(self, event):
        super().paintEvent(event)
        paint_window_surface(self)

    def showEvent(self, event):
        screen = self.screen() or QApplication.primaryScreen()
        if screen:
            area = screen.availableGeometry().adjusted(16, 16, -16, -16)
            self.setMinimumSize(min(720, area.width()), min(480, area.height()))
            self.resize(min(self.width(), area.width()), min(self.height(), area.height()))
            parent = self.parentWidget()
            center = parent.frameGeometry().center() if parent and parent.isVisible() else area.center()
            self.move(max(area.left(), min(center.x() - self.width() // 2, area.right() - self.width() + 1)),
                      max(area.top(), min(center.y() - self.height() // 2, area.bottom() - self.height() + 1)))
        super().showEvent(event)


def choose_media_files(parent, directory='', sequence=False, single=False):
    dialog = MediaImportDialog(parent, directory, sequence=sequence, single=single)
    try:
        if dialog.exec() == QDialog.DialogCode.Accepted:
            return dialog.selectedFiles(), dialog.image_sequence.isChecked()
        return [], sequence
    finally:
        dialog.deleteLater()
