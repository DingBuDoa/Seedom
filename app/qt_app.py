"""PySide6 desktop workspace. Existing solvers, reports and importers are reused."""
from dataclasses import asdict, fields
from pathlib import Path
import argparse
import json
import os
import queue
import shutil
import subprocess
import sys
import threading
import time
import traceback
import uuid

from PySide6.QtCore import Qt, QModelIndex, QSortFilterProxyModel, QTimer, QSize, QUrl, QRect, QPoint, QEvent
from PySide6.QtGui import QColor, QFont, QFontDatabase, QDesktopServices, QAction, QKeySequence, QIcon
from PySide6.QtWidgets import (QApplication, QMainWindow, QWidget, QVBoxLayout, QHBoxLayout,
    QLabel, QPushButton, QLineEdit, QTableView, QHeaderView, QAbstractItemView,
    QStackedWidget, QButtonGroup, QSplitter, QFormLayout, QGridLayout, QGroupBox, QScrollArea,
    QTabWidget, QFrame,
    QComboBox, QCheckBox, QSpinBox, QFileDialog, QMessageBox,
    QMenu, QDialog, QPlainTextEdit, QInputDialog, QSizePolicy, QLayout, QSystemTrayIcon)

from tracker_core import Options, Pipeline, Cancelled
from paths import (ROOT, APP, CONFIG, LOGS, OUTPUTS, BINARY_DIRS, DEV_COLMAP,
                   RUNTIME_COLMAP_CUDA, PYTHON, saved_path, portable_path, python_runtime_path)
from project_library import ProjectLibrary, model_ready
from project_layout import result_directory, result_report, blend_filename
from estimate import estimate_jobs
from hardware import get_hardware, describe_hardware, hardware_summary, system_information
from log_management import rotate_log
from task_queue import TaskQueue, MOVABLE_STATES
from qt_dialogs import TaskDialog, BlenderDialog, NoWheelComboBox, button, label
from blender_runtime import discover_blenders, probe_blender
from qt_style import (STYLE, icon, inset_numeric_fields, application_style,
                      detect_system_theme, theme_color, apply_palette_and_titlebars, install_input_wheel_guard,
                      install_chinese_translation)
from qt_background import BackdropWidget, apply_backdrop, BACKGROUND_MODES
from qt_chrome import install_window_chrome, paint_window_surface, RoundedDialog
from qt_updates import UpdatePanel
from app_info import (APP_NAME, APP_VERSION, SOLVER_CHOICES, SOLVER_SELECTION_REVISION,
                      preferred_solver)
from json_store import atomic_write_json
from task_storage import restore_jobs
from task_progress import live_remaining
from qt_task_progress import TaskProgressBar
from system_actions import execute_power_action, power_action_label
from solver_preferences import SOLVER_KEYS, load_solver_defaults, options_for_solver
from qt_task_views import (DetailMessageLabel, DetailValueLabel, StickyActions,
                           TaskDelegate, TaskFilter, TaskModel, TaskTableView, ThemeCard,
                           output_size, row_actions)

SOLVERS = {'glomap-gpu': 'GLOMAP · 完整流程（CUDA）',
           'vggt-omega-cuda': 'VGGT-Omega（CUDA）',
           'vggt-omega-cpu': 'VGGT-Omega（CPU）',
           'glomap-cuda': 'GLOMAP · 完整流程（CUDA）',
           'glomap-cpu': 'GLOMAP · 完整流程（CPU）',
           'glomap': 'GLOMAP · 完整流程',
           'glomap-segmented-cuda': 'GLOMAP · 分段变焦（实验性 · CUDA）',
           'glomap-segmented-cpu': 'GLOMAP · 分段变焦（实验性 · CPU）',
           'colmap-global-cpu': 'COLMAP · Global Mapper（CPU）',
           'colmap-global-cuda': 'COLMAP · Global Mapper（CUDA）',
           'colmap-cpu': 'COLMAP · Global Mapper（CPU）'}


class MainWindow(QMainWindow):
    def paintEvent(self, event):
        super().paintEvent(event)
        paint_window_surface(self)

    def __init__(self, config_dir=None, background=True):
        super().__init__()
        self.setObjectName('mainWindow')
        self.setWindowTitle(f'{APP_NAME} {APP_VERSION}')
        self.setWindowIcon(QIcon(str(ROOT / 'LOGO.ico')))
        install_window_chrome(self, minimize=True)
        self.resize(1360, 870); self.setMinimumSize(1020, 680)
        self.config_dir = Path(config_dir) if config_dir else CONFIG
        self.config_dir.mkdir(parents=True, exist_ok=True)
        LOGS.mkdir(exist_ok=True); OUTPUTS.mkdir(exist_ok=True)
        self.settings_path = self.config_dir / 'settings.json'
        try:
            self.config = json.loads(self.settings_path.read_text(encoding='utf-8'))
            if not isinstance(self.config, dict): self.config = {}
        except (OSError, ValueError): self.config = {}
        self.blender_records = [record for record in self.config.get('blender_records', [])
                                if isinstance(record, dict) and record.get('path') and record.get('version')]
        self.blender_pending = queue.Queue()
        self.blender_discovery_running = False
        self.active_task_dialog = None
        self.environment_generation = 0
        self.vggt_detection_generation = 0
        self.hardware_profile = {}
        known = {f.name for f in fields(Options)}
        self.solver_defaults = load_solver_defaults(self.config)
        values = {key: value for key, value in self.config.items() if key in known}
        values['backend'] = preferred_solver(self.config)
        values.update(self.solver_defaults[values['backend']])
        if 'smart_lens' not in values:
            # ``auto_focal`` maps to continuous zoom.  A cut-only preference
            # must keep using the fast GLOMAP path.
            values['smart_lens'] = bool(values.get('auto_focal'))
        settings_error = None
        try:
            self.defaults = Options(**values).validate()
            for key in ('output_root', 'python'):
                resolver = python_runtime_path if key == 'python' else saved_path
                resolved = resolver(getattr(self.defaults, key), self.config.get('distribution_root'))
                setattr(self.defaults, key, str(resolved))
        except (ValueError, TypeError) as error:
            self.defaults = Options(); settings_error = str(error)
        if Path(self.defaults.output_root).resolve() == ROOT / 'outputs':
            self.defaults.output_root = str(OUTPUTS)
        self.library = ProjectLibrary(self.config_dir / 'project-library.json')
        self.events = queue.Queue()
        if settings_error:
            self.events.put(dict(type='log', text=f'[设置恢复] 处理参数无效，已使用默认值：{settings_error}\n'))
        self.tasks = TaskQueue(self.events.put)
        self.tasks.reuse_failed_projects = self.config.get('reuse_failed_projects') is True
        self.records = {}
        self.project_loading = False
        self.project_refresh_pending = False
        self.export_pipeline = None
        self.exporting = False
        self.started = 0
        self.active_progress = None
        self.active_progress_iid = None
        self.progress_log_at = 0
        self.estimate_generation = 0
        self.recent_log_signature = None
        self.last_scene = None
        self.background = background
        self.backdrop = None
        self.ui_background_enabled = self.config.get('ui_background_enabled') is True
        self.ui_background_path = str(self.config.get('ui_background_path', '') or '')
        self.ui_background_mode = self.config.get('ui_background_mode', 'fill')
        if self.ui_background_mode not in {value for _, value in BACKGROUND_MODES}:
            self.ui_background_mode = 'fill'
        try:
            self.ui_background_blur = max(0, min(40, int(self.config.get('ui_background_blur', 12))))
        except (TypeError, ValueError):
            self.ui_background_blur = 12
        try:
            self.ui_background_visibility = max(0, min(100, int(self.config.get('ui_background_visibility', 18))))
        except (TypeError, ValueError):
            self.ui_background_visibility = 18
        self._theme_mode = self.config.get('theme_mode', 'auto')
        if self._theme_mode not in ('auto', 'light', 'dark'):
            self._theme_mode = 'auto'
        self.apply_theme()
        color_scheme_changed = getattr(QApplication.instance().styleHints(), 'colorSchemeChanged', None)
        if color_scheme_changed is not None:
            color_scheme_changed.connect(self.system_theme_changed)
        self.restore_tasks()
        self.build()
        self.queue_notification_icon = QSystemTrayIcon(self.windowIcon(), self)
        self.queue_notification_icon.setToolTip(APP_NAME)
        self.sync_queue_notification_icon()
        self.rebuild_rows()
        self.poller = QTimer(self); self.poller.setInterval(100); self.poller.timeout.connect(self.poll); self.poller.start()
        self.estimate_timer = QTimer(self); self.estimate_timer.setSingleShot(True); self.estimate_timer.setInterval(300)
        self.estimate_timer.timeout.connect(self.estimate)
        if background:
            QTimer.singleShot(100, self.refresh_projects)
            QTimer.singleShot(300, self.check_environment)
            QTimer.singleShot(120, self.cache_blender_versions)
            QTimer.singleShot(150, self.check_vggt_assets)
            if self.update_panel.automatic.isChecked():
                QTimer.singleShot(3000, self.update_panel.check_updates)

    @property
    def busy(self):
        return self.tasks.running or self.exporting

    def build(self):
        central = QWidget(); central.setObjectName('centralSurface')
        frame_layout = QVBoxLayout(central); frame_layout.setContentsMargins(0, 0, 0, 0); frame_layout.setSpacing(0)
        frame_layout.addWidget(self.window_bar)
        body = QWidget(); body.setObjectName('windowBody'); frame_layout.addWidget(body, 1)
        shell = QHBoxLayout(body); shell.setContentsMargins(0, 0, 0, 0); shell.setSpacing(0)
        self.setCentralWidget(central)
        self.backdrop = BackdropWidget(central)
        self.backdrop.setGeometry(central.rect())
        side = QWidget(); side.setObjectName('sidebar'); side.setFixedWidth(196)
        sl = QVBoxLayout(side); sl.setContentsMargins(12, 22, 12, 16); sl.setSpacing(4)
        brand = QHBoxLayout(); brand.setContentsMargins(6, 0, 0, 0); brand.setSpacing(10)
        mark = QLabel(); mark.setObjectName('mark'); mark.setFixedSize(46, 46); mark.setAlignment(Qt.AlignmentFlag.AlignCenter)
        mark.setPixmap(QIcon(str(ROOT / 'LOGO.ico')).pixmap(QSize(46, 46)))
        brand.addWidget(mark)
        names = QVBoxLayout(); names.setSpacing(1)
        names.addWidget(label('拾点VFX', 'brand'))
        names.addWidget(label('SeedomVFX'))
        brand.addLayout(names); brand.addStretch(); sl.addLayout(brand); sl.addSpacing(25)
        self.pages = QStackedWidget(); self.nav_group = QButtonGroup(self)
        for i, (text, name) in enumerate((('任务', 'tasks'), ('设置', 'settings'), ('关于', 'about'))):
            nav = QPushButton('  ' + text); nav.setIcon(icon(name)); nav.setIconSize(QSize(17, 17)); nav.setObjectName('nav'); nav.setCheckable(True)
            self.nav_group.addButton(nav, i); sl.addWidget(nav)
        self.settings_dirty = False
        self.nav_group.idClicked.connect(self.navigate_page)
        self.nav_group.button(0).setChecked(True)
        sl.addStretch()
        self.sidebar_update = button('发现新版本', lambda: self.show_updates())
        self.sidebar_update.hide(); sl.addWidget(self.sidebar_update)
        sl.addWidget(label(f'版本 {APP_VERSION}'))
        shell.addWidget(side)
        main = QWidget(); right = QVBoxLayout(main); right.setContentsMargins(0, 0, 0, 0); right.setSpacing(0)
        self.solver_notice = QWidget(); self.solver_notice.setObjectName('solverNotice')
        notice = QHBoxLayout(self.solver_notice); notice.setContentsMargins(20, 12, 20, 12)
        self.solver_notice_text = label('', 'solverNoticeText'); self.solver_notice_text.setTextFormat(Qt.TextFormat.PlainText)
        notice.addWidget(self.solver_notice_text, 1)
        self.solver_notice_log = ''
        notice.addWidget(button('查看日志', lambda: self.open_path(self.solver_notice_log)))
        notice.addWidget(button('关闭提醒', self.solver_notice.hide))
        self.solver_notice.hide(); right.addWidget(self.solver_notice); right.addWidget(self.pages, 1)
        shell.addWidget(main, 1)
        self.build_workspace(); self.build_settings(); self.build_about(); inset_numeric_fields(self)
        self.hardware_label = DetailValueLabel(hardware_summary({**system_information(), 'pending': True}))
        self.hardware_label.setObjectName('muted')
        self.hardware_label.setMinimumWidth(0)
        self.hardware_label.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.elapsed_label = label('00:00')
        self.statusBar().addWidget(self.hardware_label, 1); self.statusBar().addPermanentWidget(self.elapsed_label)
        self.statusBar().setSizeGripEnabled(False)
        self.apply_theme()
        # The settings controls are created by build_settings above.  Reload
        # the persisted wallpaper now so a restart restores the visible layer,
        # rather than only restoring the numeric settings.
        self.update_ui_background()
        add_action = QAction(self); add_action.setShortcut(QKeySequence('Ctrl+N')); add_action.triggered.connect(self.add_task); self.addAction(add_action)

    def build_workspace(self):
        page = QWidget(); page.setObjectName('workspace'); layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 0, 0, 0); layout.setSpacing(0); self.pages.addWidget(page)
        header = QWidget(); header.setObjectName('header'); hl = QVBoxLayout(header); hl.setContentsMargins(24, 22, 24, 16); hl.setSpacing(17)
        top = QHBoxLayout(); titles = QVBoxLayout(); titles.setSpacing(4)
        titles.addWidget(label('任务工作区', 'title')); self.summary_label = label('统一管理重建任务、点云与 Blender 场景'); titles.addWidget(self.summary_label)
        top.addLayout(titles, 1)
        self.add_button = button('添加任务', self.add_task, True); self.add_button.setIcon(icon('plus', 'white')); top.addWidget(self.add_button)
        hl.addLayout(top)
        tools = QHBoxLayout(); tools.setSpacing(8)
        self.start_button = button('开始队列', self.start_queue, True); self.start_button.setObjectName('startQueue'); self.start_button.setIcon(icon('play', 'white')); self.start_button.setMinimumWidth(118); self.start_button.setFixedHeight(36); tools.addWidget(self.start_button)
        self.start_button.setToolTip('按执行顺序依次处理全部待执行任务')
        self.pause_button = button('暂停队列', self.toggle_pause); self.pause_button.setIcon(icon('pause')); tools.addWidget(self.pause_button)
        self.stop_button = button('停止', self.stop); self.stop_button.setIcon(icon('stop')); tools.addWidget(self.stop_button)
        saved_power_action = self.config.get('queue_power_action', 'shutdown')
        self.auto_poweroff = QCheckBox(f'完成任务后：{power_action_label(saved_power_action)}')
        self.auto_poweroff.setChecked(self.config.get('auto_poweroff_after_queue') is True)
        self.auto_poweroff.setToolTip('队列自然完成后执行设置中的关机或休眠动作；手动停止不会触发。')
        self.auto_poweroff.stateChanged.connect(self.queue_behavior_changed)
        tools.addWidget(self.auto_poweroff)
        tools.addStretch(); tools.addWidget(label('Ctrl + N  添加任务')); hl.addLayout(tools)
        filters = QHBoxLayout(); filters.setSpacing(12)
        self.search = QLineEdit(); self.search.setPlaceholderText('搜索任务名称、素材或求解方案'); self.search.setClearButtonEnabled(True); self.search.setMaximumWidth(300)
        self.search.setObjectName('taskSearch'); self.search.setFixedHeight(34)
        self.search.addAction(icon('search'), QLineEdit.ActionPosition.LeadingPosition)
        self.search.textChanged.connect(self.apply_filter); filters.addWidget(self.search, 1)
        segments = QWidget(); segments.setObjectName('segments'); seg = QHBoxLayout(segments); seg.setContentsMargins(3, 3, 3, 3); seg.setSpacing(1)
        segments.setFixedHeight(34)
        self.filters = QButtonGroup(self)
        for i, text in enumerate(('全部', '待处理', '进行中', '已完成', '异常')):
            control = QPushButton(text); control.setObjectName('segment'); control.setCheckable(True); self.filters.addButton(control, i); seg.addWidget(control)
            control.setFixedHeight(28)
        self.filters.button(0).setChecked(True); self.filters.idClicked.connect(self.apply_filter)
        filters.addWidget(segments); filters.addStretch()
        right_tools = QHBoxLayout(); right_tools.setContentsMargins(0, 0, 0, 0); right_tools.setSpacing(10)
        self.priority_up = button('', lambda: self.move_selected(-1)); self.priority_down = button('', lambda: self.move_selected(1))
        for control, direction, title in ((self.priority_up, 'up', '上移选中任务，提高执行优先级'),
                                          (self.priority_down, 'down', '下移选中任务，降低执行优先级')):
            control.setObjectName('iconButton'); control.setIcon(icon(direction)); control.setFixedSize(34, 34)
            control.setToolTip(title + '；自动切换到执行顺序'); control.setEnabled(False); right_tools.addWidget(control)
        self.refresh_button = button('', self.refresh_projects); self.refresh_button.setObjectName('iconButton'); self.refresh_button.setIcon(icon('refresh')); self.refresh_button.setToolTip('刷新历史结果'); self.refresh_button.setFixedSize(36, 34); right_tools.addWidget(self.refresh_button)
        more = button('', lambda: None); more.setObjectName('iconButton'); more.setIcon(icon('more')); more.setFixedSize(36, 34); more.setToolTip('工作区操作')
        menu = QMenu(more); menu.addAction('添加已有项目目录…', self.import_projects); menu.addAction('打开默认输出目录', lambda: self.open_path(self.defaults.output_root))
        more.setMenu(menu); right_tools.addWidget(more); filters.addLayout(right_tools); hl.addLayout(filters); layout.addWidget(header)
        self.banner = label('', 'banner'); self.banner.hide(); layout.addWidget(self.banner)
        split = QSplitter(Qt.Orientation.Vertical); split.setChildrenCollapsible(False)
        split.setObjectName('workspaceSplitter')
        self.workspace_split = split
        area = QWidget(); area.setObjectName('taskWorkspaceArea')
        al = QVBoxLayout(area); al.setContentsMargins(24, 16, 24, 12); al.setSpacing(8)
        area.setMinimumHeight(200)
        self.table_area = QWidget(); self.table_area.setObjectName('taskTableArea')
        table_layout = QHBoxLayout(self.table_area); table_layout.setContentsMargins(0, 0, 0, 0); table_layout.setSpacing(0)
        self.table = TaskTableView(); self.model = TaskModel(self); self.proxy = TaskFilter(self); self.proxy.setSourceModel(self.model)
        self.table.setModel(self.proxy); self.table.setItemDelegate(TaskDelegate(self.table, self.row_action))
        self.table.setViewportMargins(0, 0, StickyActions.WIDTH, 0)
        self.sticky_actions = StickyActions(self.table, self.row_action, self.table_area)
        self.table.sticky_actions = self.sticky_actions
        table_layout.addWidget(self.table, 1)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setShowGrid(False); self.table.setWordWrap(False); self.table.setSortingEnabled(True)
        self.table.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self.table.verticalHeader().hide(); self.table.verticalHeader().setDefaultSectionSize(58)
        self.table.horizontalHeader().setHighlightSections(False)
        self.table.horizontalHeader().setDefaultAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        self.table.horizontalHeader().setMinimumSectionSize(75)
        for column, width in enumerate((300, 110, 125, 110, 125, 125, 142)):
            self.table.setColumnWidth(column, width)
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        self.table.horizontalHeader().setSectionResizeMode(5, QHeaderView.ResizeMode.Stretch)
        self.table.horizontalHeader().setSectionResizeMode(6, QHeaderView.ResizeMode.Fixed)
        self.table.setColumnHidden(6, True)
        saved_sort_column = self.config.get('task_sort_column', 4)
        saved_sort_order = self.config.get('task_sort_order', Qt.SortOrder.DescendingOrder.value)
        try:
            saved_sort_column = int(saved_sort_column)
            saved_sort_order = Qt.SortOrder(int(saved_sort_order))
        except (TypeError, ValueError):
            saved_sort_column, saved_sort_order = 4, Qt.SortOrder.DescendingOrder
        if saved_sort_column not in (-1, 0, 1, 2, 3, 4, 5):
            saved_sort_column = 4
        self.table.sortByColumn(saved_sort_column, saved_sort_order)
        self.table.horizontalHeader().sortIndicatorChanged.connect(self.task_sort_changed)
        self.table.viewport().installEventFilter(self)
        self.table.setHorizontalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        self.table.setVerticalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        self.table.verticalScrollBar().valueChanged.connect(lambda *_: self.sticky_actions.update())
        self.table.horizontalScrollBar().valueChanged.connect(lambda *_: self.sticky_actions.update())
        self.table.selectionModel().selectionChanged.connect(lambda *_: self.sticky_actions.update())
        self.table.selectionModel().selectionChanged.connect(self.update_details)
        self.table.doubleClicked.connect(self.row_double_click)
        self.table.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.table.customContextMenuRequested.connect(self.context_menu)
        al.addWidget(self.table_area, 1)
        self.empty = QLabel(self.table.viewport()); self.empty.setObjectName('muted'); self.empty.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.empty.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.empty.setText('还没有任务\n\n点击「添加任务」选择视频，或从右上角菜单加入已有项目目录')
        self.table.viewport().installEventFilter(self)
        self.estimate_label = label('预估任务时长：添加视频后自动估算'); al.addWidget(self.estimate_label)
        self.state_label = label('就绪', 'sectionTitle'); al.addWidget(self.state_label)
        self.progress = TaskProgressBar(); self.progress.setRange(0, 5); self.progress.setValue(0); al.addWidget(self.progress)
        self.progress_note = label(''); self.progress_note.setWordWrap(True)
        self.progress_note.hide(); al.addWidget(self.progress_note)
        split.addWidget(area)
        self.detail_panel = QWidget(); self.detail_panel.setObjectName('detail')
        panel = QVBoxLayout(self.detail_panel); panel.setContentsMargins(0, 0, 0, 0); panel.setSpacing(0)
        toggle_bar = QWidget(); toggle_bar.setObjectName('detailToggleBar'); toggle_bar.setFixedHeight(44)
        toggle_layout = QHBoxLayout(toggle_bar); toggle_layout.setContentsMargins(18, 2, 20, 2); toggle_layout.setSpacing(12)
        self.details_toggle = button('展开任务详情', lambda: None)
        self.details_toggle.setObjectName('detailToggle'); self.details_toggle.setCheckable(True)
        self.details_toggle.setFixedSize(136, 36)
        toggle_layout.addWidget(self.details_toggle)
        self.collapsed_detail_name = DetailValueLabel('未选择任务')
        self.collapsed_detail_name.setObjectName('muted')
        self.collapsed_detail_name.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        toggle_layout.addWidget(self.collapsed_detail_name, 1)
        self.edit_button = button('编辑参数', self.edit_task); self.edit_button.setIcon(icon('edit')); toggle_layout.addWidget(self.edit_button)
        self.result_button = button('打开输出目录', self.open_result); self.result_button.setIcon(icon('folder')); toggle_layout.addWidget(self.result_button)
        self.blend_button = button('生成 Blender 文件…', self.export_selected); toggle_layout.addWidget(self.blend_button)
        self.remove_button = button('移除任务', self.remove_selected); self.remove_button.setObjectName('danger'); toggle_layout.addWidget(self.remove_button)
        panel.addWidget(toggle_bar)
        self.details_scroll = QScrollArea(); self.details_scroll.setObjectName('taskDetailsScroll')
        self.details_scroll.setWidgetResizable(True); self.details_scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.details_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.details_scroll.viewport().setObjectName('detailsScrollViewport')
        self.details_scroll.setWidget(self.build_task_details()); panel.addWidget(self.details_scroll, 1)
        split.addWidget(self.detail_panel); split.setStretchFactor(0, 1); split.setStretchFactor(1, 0)
        layout.addWidget(split, 1)
        self.details_expanded = None
        self._details_open_height = 300
        self.details_resize_timer = QTimer(self); self.details_resize_timer.setSingleShot(True)
        self.details_resize_timer.timeout.connect(self._size_expanded_details)
        split.splitterMoved.connect(self._details_split_moved)
        self.details_toggle.toggled.connect(self.set_details_expanded)
        self.set_details_expanded(self.config.get('task_details_expanded') is True)

    def task_sort_changed(self, column, order):
        """Persist the active sort column and direction on each header switch."""
        if not hasattr(self, 'settings_path') or not hasattr(self, 'defaults'):
            return
        self.config['task_sort_column'] = int(column)
        self.config['task_sort_order'] = int(order.value)
        try:
            self.save_preferences()
        except OSError as error:
            self.state_label.setText(f'列表排序状态保存失败：{error}')

    def set_details_expanded(self, expanded):
        expanded = bool(expanded)
        if self.details_expanded == expanded:
            return
        sizes = self.workspace_split.sizes()
        if not expanded and self.details_expanded and len(sizes) > 1:
            self._details_open_height = max(180, sizes[1])
        self.details_expanded = expanded
        self.config['task_details_expanded'] = expanded
        blocked = self.details_toggle.blockSignals(True)
        self.details_toggle.setChecked(expanded)
        self.details_toggle.blockSignals(blocked)
        self.details_toggle.setText('收起任务详情' if expanded else '展开任务详情')
        self.details_toggle.setIcon(icon('down' if expanded else 'up'))
        self.details_toggle.setAccessibleName(self.details_toggle.text())
        self.details_scroll.setVisible(expanded)
        self.detail_panel.setMinimumHeight(180 if expanded else 44)
        self.detail_panel.setMaximumHeight(16777215 if expanded else 44)
        self.workspace_split.setHandleWidth(5 if expanded else 0)
        if expanded:
            self._size_expanded_details()
            QTimer.singleShot(0, self._size_expanded_details)
        else:
            self.workspace_split.setSizes([max(160, self.workspace_split.height() - 44), 44])

    def _size_expanded_details(self):
        if self.details_expanded:
            total = self.workspace_split.height()
            height = min(self._details_open_height, max(180, total - 240))
            self.workspace_split.setSizes([max(160, total - height), height])

    def _details_split_moved(self, _position, _index):
        if self.details_expanded:
            self._details_open_height = max(180, self.workspace_split.sizes()[1])

    def build_task_details(self):
        """Build the title/status row, two-column summary, and recent logs."""
        detail = QWidget(); detail.setObjectName('detailBody'); dl = QVBoxLayout(detail); dl.setContentsMargins(20, 12, 20, 14); dl.setSpacing(10)
        dl.setSizeConstraint(QLayout.SizeConstraint.SetMinimumSize)
        row = QHBoxLayout(); row.setSpacing(8)
        self.detail_title = DetailValueLabel('任务详情'); self.detail_title.setObjectName('sectionTitle')
        self.detail_title.setSizePolicy(QSizePolicy.Policy.Maximum, QSizePolicy.Policy.Preferred)
        row.addWidget(self.detail_title)
        self.detail_status = label('未选择', 'detailStatus'); row.addWidget(self.detail_status)
        row.addStretch(1)
        self.more_button = button('更多', lambda: None); self.more_button.setMenu(self.selection_menu()); self.more_button.hide()
        dl.addLayout(row)

        def detail_field(name, title):
            cell = QWidget(); cell.setObjectName('detailField'); cell_layout = QVBoxLayout(cell)
            cell_layout.setContentsMargins(0, 0, 0, 0); cell_layout.setSpacing(2)
            cell.setMinimumWidth(0); cell.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
            caption = label(title, 'detailCaption')
            value = DetailValueLabel('—')
            value.setObjectName('detailValue')
            cell_layout.addWidget(caption); cell_layout.addWidget(value)
            caption.ensurePolished(); value.ensurePolished()
            caption.setMinimumHeight(caption.fontMetrics().height() + 2)
            cell.setMinimumHeight(caption.minimumHeight() + cell_layout.spacing() + value.minimumHeight())
            setattr(self, name, value)
            return cell

        content = QHBoxLayout(); content.setSpacing(24)
        summary = QWidget(); summary.setObjectName('detailSummary')
        summary.setMinimumWidth(0); summary.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Expanding)
        grid = QGridLayout(summary); grid.setContentsMargins(0, 3, 0, 0); grid.setHorizontalSpacing(20); grid.setVerticalSpacing(8)
        grid.setColumnStretch(0, 1); grid.setColumnStretch(1, 1)
        fields = (('source_path', '输入素材'), ('output_path', '输出目录'),
                  ('processing_value', '处理参数'), ('output_content', '输出内容'),
                  ('sequence_value', '序列帧'), ('created_value', '创建时间'),
                  ('duration_value', '耗时 / 结果'))
        for index, (name, title) in enumerate(fields):
            grid.addWidget(detail_field(name, title), index // 2, index % 2)
        self.detail_info = DetailMessageLabel('选择任务以查看处理状态和结果。')
        self.detail_info.setObjectName('detailMessage')
        grid.addWidget(self.detail_info, 4, 0, 1, 2)
        content.addWidget(summary, 5)

        logs_panel = QWidget(); logs_panel.setObjectName('recentLogsPanel'); logs_layout = QVBoxLayout(logs_panel)
        logs_panel.setMinimumWidth(0); logs_panel.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Expanding)
        logs_layout.setContentsMargins(0, 0, 0, 0); logs_layout.setSpacing(5)
        logs_layout.addWidget(label('最近日志', 'detailCaption'))
        self.recent_logs = QPlainTextEdit(); self.recent_logs.setObjectName('recentTaskLogs'); self.recent_logs.setReadOnly(True)
        self.recent_logs.setLineWrapMode(QPlainTextEdit.LineWrapMode.NoWrap); self.recent_logs.setFont(QFont('Consolas', 9))
        self.recent_logs.setMaximumBlockCount(500); logs_layout.addWidget(self.recent_logs, 1)
        content.addWidget(logs_panel, 5); dl.addLayout(content, 1)
        detail.ensurePolished()
        detail.setMinimumHeight(max(220, dl.minimumSize().height()))
        return detail

    def eventFilter(self, watched, event):
        if hasattr(self, 'empty') and watched is self.table.viewport():
            self.empty.setGeometry(self.table.viewport().rect())
            if hasattr(self, 'sticky_actions'): self.sticky_actions.update()
        return super().eventFilter(watched, event)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if getattr(self, 'backdrop', None) is not None and self.centralWidget() is not None:
            self.backdrop.setGeometry(self.centralWidget().rect())
        if hasattr(self, 'sticky_actions'): self.table.update_sticky_actions()
        if getattr(self, 'details_expanded', False): self.details_resize_timer.start(0)

    def showEvent(self, event):
        super().showEvent(event)
        # A child backdrop is considered hidden while its top-level window is
        # hidden. Reapply the translucent surface rules after the first show.
        if getattr(self, 'backdrop', None) is not None and not self.backdrop._pixmap.isNull():
            self.apply_theme()

    def changeEvent(self, event):
        super().changeEvent(event)
        if event.type() == QEvent.Type.WindowStateChange and hasattr(self, 'sticky_actions'):
            QTimer.singleShot(0, self.table.update_sticky_actions)

    def build_settings(self):
        body = QWidget(); body.setObjectName('workspace')
        self.pages.addWidget(body)
        outer = QVBoxLayout(body); outer.setContentsMargins(0, 0, 0, 0); outer.setSpacing(0)
        surface = QWidget(); surface.setObjectName('settingsSurface'); outer.addWidget(surface)
        layout = QVBoxLayout(surface); layout.setContentsMargins(28, 24, 28, 16); layout.setSpacing(0)
        layout.addWidget(label('设置', 'title')); layout.addSpacing(4)
        layout.addWidget(label('管理运行环境、默认路径和全局解算参数。')); layout.addSpacing(16)
        tabs = QTabWidget(); tabs.setObjectName('settingsTabs')
        general_page, general_layout = self._settings_tab('常规')
        solver_page = QWidget(); solver_page.setObjectName('settingsTabPage')
        solver_layout = QVBoxLayout(solver_page); solver_layout.setContentsMargins(4, 12, 4, 0)
        appearance_page, appearance_layout = self._settings_tab('外观')
        update_page, update_layout = self._settings_tab('更新')
        tabs.addTab(general_page, '常规')
        tabs.addTab(solver_page, '解算')
        tabs.addTab(appearance_page, '外观')
        tabs.addTab(update_page, '更新')
        layout.addWidget(tabs, 1)
        self.settings_tabs = tabs
        self.update_settings_page = update_page
        self.default_controls = {}
        self.vggt_default_controls = {}
        def settings_form(title):
            group = QGroupBox(title); form = QFormLayout(group)
            form.setVerticalSpacing(14); form.setHorizontalSpacing(32)
            form.setLabelAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
            return group, form
        group, form = settings_form('路径与环境')
        for key, title in [('output_root', '默认输出目录')]:
            control = QLineEdit(getattr(self.defaults, key)); self.default_controls[key] = control
            row = QHBoxLayout(); row.addWidget(control, 1); row.addWidget(button('浏览…', lambda checked=False, k=key: self.browse_default(k))); form.addRow(title, row)
        self.gpu_choice = QComboBox()
        self.gpu_choice.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.gpu_choice.setMinimumContentsLength(24)
        self.gpu_choice.addItem(f'GPU {self.defaults.gpu_index}（等待检测）', self.defaults.gpu_index)
        self.default_controls['gpu_index'] = self.gpu_choice
        form.addRow('处理显卡', self.gpu_choice)
        form.addRow(label('选择任务使用的 NVIDIA 显卡；多个 GPU 会分别显示型号和显存。'))
        self.gpu_choice.currentIndexChanged.connect(self.check_environment)
        self.reuse_failed_projects = QCheckBox('失败任务重试时复用原项目目录')
        self.reuse_failed_projects.setChecked(self.tasks.reuse_failed_projects)
        form.addRow(self.reuse_failed_projects)
        retry_note = label('启用后，重试同名、同素材的未完成任务时复用项目目录；已完成项目始终另建目录。')
        retry_note.setWordWrap(True)
        form.addRow(retry_note)
        self.power_action = QComboBox()
        self.power_action.addItem('关机', 'shutdown')
        self.power_action.addItem('休眠', 'sleep')
        saved_action = self.config.get('queue_power_action', 'shutdown')
        saved_index = self.power_action.findData(saved_action)
        self.power_action.setCurrentIndex(saved_index if saved_index >= 0 else 0)
        self.update_queue_poweroff_label()
        form.addRow('完成队列后', self.power_action)
        form.addRow(label('主界面勾选“完成任务后：关机”或“完成任务后：休眠”后，队列自然完成时执行此动作；停止或异常中断不会执行。'))
        self.queue_notifications = QCheckBox('完成队列后发送 Windows 系统通知')
        self.queue_notifications.setChecked(self.config.get('queue_notifications', True) is not False)
        self.queue_notifications.setToolTip('队列自然完成时显示系统通知；如果主界面勾选了完成后关机或休眠，则不发送通知。')
        form.addRow(self.queue_notifications)
        self.environment_info = label('使用随软件提供的独立运行环境。'); form.addRow(self.environment_info)
        self.settings_cuda_decode = QCheckBox('优先使用 GPU 解码视频')
        self.settings_cuda_decode.setChecked(self.defaults.cuda_decode)
        self.settings_cuda_decode.setToolTip('两种解算器共用；不可用时自动改用 CPU 解码。')
        self.default_controls['cuda_decode'] = self.settings_cuda_decode
        form.addRow(self.settings_cuda_decode)
        form.addRow(button('重新检测运行环境', self.check_environment)); general_layout.addWidget(group)
        self.solver_settings_tabs = QTabWidget()
        self.solver_settings_tabs.setObjectName('solverSettingsTabs')
        self.solver_settings_tabs.setDocumentMode(True)
        vggt_page, vggt_layout = self._settings_tab('VGGT-Omega')
        glomap_page, glomap_layout = self._settings_tab('GLOMAP')
        self.solver_settings_tabs.addTab(vggt_page, 'VGGT-Omega')
        self.solver_settings_tabs.addTab(glomap_page, 'GLOMAP')
        self.solver_settings_tabs.setCurrentIndex(0 if self.defaults.backend == 'vggt-omega' else 1)
        solver_layout.addWidget(self.solver_settings_tabs)
        group, form = settings_form('VGGT-Omega 模型')
        model_directory = self.config.get('vggt_model_directory', '')
        self.vggt_model_directory = QLineEdit(model_directory if isinstance(model_directory, str) else '')
        self.vggt_model_directory.setReadOnly(True)
        self.vggt_model_directory.setPlaceholderText('自动查找本地模型')
        self.vggt_model_directory.setToolTip('选择包含 vggt_omega_1b_512.pt 的文件夹；模型可存放在其他磁盘，不会复制或重复下载。')
        model_row = QHBoxLayout(); model_row.setSpacing(8); model_row.addWidget(self.vggt_model_directory, 1)
        model_row.addWidget(button('选择目录…', self.browse_vggt_model_directory))
        model_row.addWidget(button('自动查找', self.reset_vggt_model_directory))
        form.addRow('模型目录', model_row)
        self.vggt_model_status = label('尚未检测模型。', 'vggtAssetStatus')
        self.vggt_model_details = label('')
        self.vggt_model_details.setTextFormat(Qt.TextFormat.PlainText)
        self.vggt_model_details.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        form.addRow('检测状态', self.vggt_model_status)
        form.addRow('', self.vggt_model_details)
        self.vggt_check_button = button('重新检测模型', self.check_vggt_assets)
        form.addRow('', self.vggt_check_button)
        self.settings_vggt_quality = NoWheelComboBox()
        for title, value in (('低 · 384 像素 / 每批 8 帧', 'fast'), ('中 · 512 像素 / 每批 12 帧', 'balanced'), ('高 · 512 像素 / 每批 20 帧', 'high')):
            self.settings_vggt_quality.addItem(title, value)
        self.settings_vggt_quality.setCurrentIndex(self.settings_vggt_quality.findData(self.solver_defaults['vggt-omega']['solver_quality']))
        self.vggt_default_controls['solver_quality'] = self.settings_vggt_quality
        form.addRow('默认推理档位', self.settings_vggt_quality)
        self.settings_vggt_color = QCheckBox('生成彩色点云')
        self.settings_vggt_color.setChecked(self.solver_defaults['vggt-omega']['color'])
        self.vggt_default_controls['color'] = self.settings_vggt_color
        form.addRow(self.settings_vggt_color)
        vggt_layout.addWidget(group); vggt_layout.addStretch()
        group, form = settings_form('GLOMAP 默认解算项')
        self.settings_max_size = QSpinBox(); self.settings_max_size.setRange(256, 16384)
        self.settings_max_size.setValue(self.solver_defaults['glomap']['max_size'])
        self.default_controls['max_size'] = self.settings_max_size
        form.addRow('特征提取最大尺寸', self.settings_max_size)
        self.settings_overlap = QSpinBox(); self.settings_overlap.setRange(1, 200)
        self.settings_overlap.setValue(self.solver_defaults['glomap']['overlap'])
        self.default_controls['overlap'] = self.settings_overlap
        form.addRow('相邻匹配范围', self.settings_overlap)
        self.settings_gpu_min = QSpinBox(); self.settings_gpu_min.setRange(2, 1000000)
        self.settings_gpu_min.setValue(self.solver_defaults['glomap']['gpu_min_images'])
        self.default_controls['gpu_min_images'] = self.settings_gpu_min
        form.addRow('GPU 最少图像', self.settings_gpu_min)
        self.settings_camera = NoWheelComboBox()
        self.settings_camera.addItem('自动估计畸变（默认）', 'radial')
        self.settings_camera.addItem('近似针孔（无畸变）', 'pinhole')
        camera_index = self.settings_camera.findData(self.solver_defaults['glomap']['camera_mode'])
        self.settings_camera.setCurrentIndex(camera_index if camera_index >= 0 else 0)
        self.default_controls['camera_mode'] = self.settings_camera
        form.addRow('相机模型', self.settings_camera)
        self.settings_color = QCheckBox('点云取色')
        self.settings_color.setChecked(self.solver_defaults['glomap']['color'])
        self.default_controls['color'] = self.settings_color
        form.addRow(self.settings_color)
        form.addRow(label('仅用于新建 GLOMAP 任务；已有任务保留原参数。'))
        self.smart_lens_default = QCheckBox('新建任务默认启用连续变焦优化（实验性）')
        self.smart_lens_default.setChecked(self.solver_defaults['glomap']['smart_lens'])
        self.smart_lens_default.setToolTip('勾选后使用 GLOMAP 的实验性连续变焦分段流程；普通镜头不需要开启。')
        self.default_controls['smart_lens'] = self.smart_lens_default
        form.addRow(self.smart_lens_default)
        form.addRow(label('新建任务可单独调整；仅在同一镜头连续推拉变焦时启用。'))
        glomap_layout.addWidget(group); glomap_layout.addStretch()
        self.update_panel = UpdatePanel(ROOT, automatic=self.config.get('check_updates_on_startup', True) is not False,
                                       can_install=lambda: not self.busy,
                                       open_url=lambda url: QDesktopServices.openUrl(QUrl(url)))
        self.update_panel.update_available.connect(self.notify_update)
        self.update_panel.install_requested.connect(self.install_update)
        update_layout.addWidget(self.update_panel)
        group, form = settings_form('界面主题')
        # Keep the combo as a compatibility/state adapter for existing
        # settings files and save/restore code.  The visible control is the
        # theme-card row below, so this adapter must not occupy a blank form
        # row of its own.
        self.theme_choice = QComboBox(self)
        self.theme_choice.addItem('自动（跟随系统）', 'auto')
        self.theme_choice.addItem('浅色', 'light')
        self.theme_choice.addItem('深色', 'dark')
        index = self.theme_choice.findData(self._theme_mode)
        self.theme_choice.setCurrentIndex(index if index >= 0 else 0)
        self.theme_choice.currentIndexChanged.connect(self.theme_choice_changed)
        self.theme_choice.hide()
        self._build_theme_cards(form)
        form.addRow('', label('跟随系统会根据 Windows 当前的浅色或深色模式自动切换。'))
        appearance_layout.addWidget(group)
        group, form = settings_form('窗口背景')
        self.ui_background_enabled_control = QCheckBox('启用自定义背景')
        self.ui_background_enabled_control.setChecked(self.ui_background_enabled)
        self.ui_background_enabled_control.setToolTip('让背景贯穿主界面，并通过透明前景层保持文字和控件清晰。')
        form.addRow(self.ui_background_enabled_control)
        self.ui_background_path_control = QLineEdit(self.ui_background_path)
        self.ui_background_path_control.setReadOnly(True)
        self.ui_background_path_control.setPlaceholderText('未选择图片')
        bg_row = QHBoxLayout(); bg_row.addWidget(self.ui_background_path_control, 1)
        bg_row.addWidget(button('选择图片…', self.browse_ui_background))
        bg_row.addWidget(button('清除', self.clear_ui_background))
        form.addRow('背景图片', bg_row)
        self.ui_background_status = label('', 'backgroundError')
        self.ui_background_status.hide(); form.addRow(self.ui_background_status)
        self.ui_background_mode_control = NoWheelComboBox()
        for title, value in BACKGROUND_MODES:
            self.ui_background_mode_control.addItem(title, value)
        self.ui_background_mode_control.setCurrentIndex(
            self.ui_background_mode_control.findData(self.ui_background_mode))
        form.addRow('图片适配', self.ui_background_mode_control)
        self.ui_background_blur_control = QSpinBox(); self.ui_background_blur_control.setRange(0, 40); self.ui_background_blur_control.setSuffix(' px')
        self.ui_background_blur_control.setValue(self.ui_background_blur)
        self.ui_background_blur_control.setToolTip('0 为不模糊；数值越大，背景越柔和。')
        form.addRow('高斯模糊', self.ui_background_blur_control)
        self.ui_background_visibility_control = QSpinBox(); self.ui_background_visibility_control.setRange(0, 100); self.ui_background_visibility_control.setSuffix(' %')
        self.ui_background_visibility_control.setValue(self.ui_background_visibility)
        self.ui_background_visibility_control.setToolTip('控制背景图片的可见程度，前景控件不会随之变透明。')
        form.addRow('背景可见度', self.ui_background_visibility_control)
        form.addRow('', label('背景会贯穿主界面；模糊和可见度只作用于背景层，不会降低文字清晰度。'))
        appearance_layout.addWidget(group)
        group, form = settings_form('Blender 版本')
        self.blender_cache_label = label(f'检测到 {len(self.blender_records)} 个 Blender 版本。' if self.blender_records else '启动时自动检测 Blender 版本。'); form.addRow('Blender 版本', self.blender_cache_label)
        row = QHBoxLayout(); row.setSpacing(8)
        self.blender_add_button = button('添加 Blender 安装目录…', self.add_blender_directory)
        row.addWidget(self.blender_add_button, 1)
        row.addWidget(button('重新扫描', self.cache_blender_versions))
        form.addRow(row); general_layout.addWidget(group)
        general_layout.addStretch(); appearance_layout.addStretch(); update_layout.addStretch()
        footer = QWidget(); footer.setObjectName('settingsFooter')
        row = QHBoxLayout(footer); row.setContentsMargins(28, 16, 40, 18); row.setSpacing(10)
        row.addStretch(1)
        self.settings_revert_button = button('还原修改', self.restore_settings_controls)
        self.settings_save_button = button('保存设置', self.save_settings_clicked, True)
        for control in (self.settings_revert_button, self.settings_save_button):
            control.setMinimumWidth(88); control.setFixedHeight(36)
        self.settings_revert_button.setEnabled(False); self.settings_save_button.setEnabled(False)
        row.addWidget(self.settings_revert_button); row.addWidget(self.settings_save_button); layout.addWidget(footer)
        for control in (*self.default_controls.values(), *self.vggt_default_controls.values()):
            if isinstance(control, QLineEdit): control.textChanged.connect(self.mark_settings_dirty)
            elif isinstance(control, QComboBox): control.currentIndexChanged.connect(self.mark_settings_dirty)
            elif isinstance(control, QCheckBox): control.stateChanged.connect(self.mark_settings_dirty)
            elif isinstance(control, QSpinBox): control.valueChanged.connect(self.mark_settings_dirty)
        self.reuse_failed_projects.stateChanged.connect(self.mark_settings_dirty)
        self.power_action.currentIndexChanged.connect(self.mark_settings_dirty)
        self.queue_notifications.stateChanged.connect(self.mark_settings_dirty)
        self.update_panel.automatic.stateChanged.connect(self.mark_settings_dirty)
        self.theme_choice.currentIndexChanged.connect(self.mark_settings_dirty)
        self.ui_background_enabled_control.stateChanged.connect(self._background_setting_changed)
        self.ui_background_mode_control.currentIndexChanged.connect(self._background_setting_changed)
        self.ui_background_blur_control.valueChanged.connect(self._background_setting_changed)
        self.ui_background_visibility_control.valueChanged.connect(self._background_setting_changed)
        self.vggt_model_directory.textChanged.connect(self.vggt_model_directory_changed)
        for group in body.findChildren(QGroupBox):
            form = group.layout()
            if not isinstance(form, QFormLayout):
                continue
            for index in range(form.rowCount()):
                item = form.itemAt(index, QFormLayout.ItemRole.LabelRole)
                if item and item.widget(): item.widget().setMinimumWidth(190)
        self._saved_settings = self.settings_values()
        self.settings_dirty = False
        self._settings_tab_index = tabs.currentIndex()
        tabs.currentChanged.connect(self.settings_tab_changed)
        self._solver_settings_tab_index = self.solver_settings_tabs.currentIndex()
        self.solver_settings_tabs.currentChanged.connect(self.solver_settings_tab_changed)

    def browse_vggt_model_directory(self):
        directory = QFileDialog.getExistingDirectory(
            self, '选择 VGGT-Omega 模型目录', self.vggt_model_directory.text() or str(ROOT))
        if directory:
            self.vggt_model_directory.setText(directory)

    def reset_vggt_model_directory(self):
        if self.vggt_model_directory.text():
            self.vggt_model_directory.clear()
        else:
            self.check_vggt_assets()

    def vggt_model_directory_changed(self, *_):
        self.mark_settings_dirty()
        self.check_vggt_assets()

    def check_vggt_assets(self):
        self.vggt_detection_generation += 1
        generation = self.vggt_detection_generation
        model_directory = self.vggt_model_directory.text().strip()
        self.vggt_check_button.setEnabled(False)
        self.vggt_model_status.setText('正在检测模型…')
        self.vggt_model_status.setProperty('state', 'checking')
        self.vggt_model_status.style().unpolish(self.vggt_model_status)
        self.vggt_model_status.style().polish(self.vggt_model_status)
        self.vggt_model_details.clear()
        def work():
            from vggt_runtime import inspect_assets
            try:
                report = inspect_assets(model_directory=model_directory, config_dir=self.config_dir)
            except Exception as error:
                report = dict(ready=False, configuration_error=str(error))
            self.events.put(dict(type='vggt_assets', generation=generation,
                                 model_directory=model_directory, report=report))
        threading.Thread(target=work, daemon=True).start()

    def display_vggt_assets(self, report):
        self.vggt_check_button.setEnabled(True)
        if report.get('configuration_error'):
            title, details = '模型配置无法读取', report['configuration_error']
        elif report.get('checkpoint_error'):
            title, details = '模型未就绪', report['checkpoint_error']
            if report.get('source_error'):
                details += '\n' + report['source_error']
        elif report.get('source_error'):
            title = '模型已找到，运行组件缺失'
            details = f"模型：{report['checkpoint']}\n{report['source_error']}"
        else:
            title = '模型已就绪（文件大小已检查）'
            details = f"模型：{report['checkpoint']}\n来源：{report['checkpoint_origin']} · 运行组件已就绪"
        if self.vggt_model_directory.text().strip() != self._saved_settings.get('vggt_model_directory', ''):
            details += '\n目录已更改，保存设置后生效。'
        self.vggt_model_status.setText(title)
        self.vggt_model_status.setProperty('state', 'ready' if report.get('ready') else 'missing')
        self.vggt_model_status.style().unpolish(self.vggt_model_status)
        self.vggt_model_status.style().polish(self.vggt_model_status)
        self.vggt_model_details.setText(details)

    def _settings_tab(self, title):
        page = QWidget(); page.setObjectName('settingsTabPage')
        layout = QVBoxLayout(page); layout.setContentsMargins(4, 16, 4, 8); layout.setSpacing(16)
        scroll = QScrollArea(); scroll.setObjectName('settingsTabScroll'); scroll.setWidgetResizable(True)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        scroll.setFrameShape(QFrame.Shape.NoFrame); scroll.setWidget(page)
        scroll.viewport().setObjectName('settingsScrollViewport')
        scroll.viewport().setAutoFillBackground(False)
        scroll.setMinimumSize(0, 0)
        return scroll, layout

    def _build_theme_cards(self, form):
        """Create visual theme choices while keeping the persisted combo value."""
        row = QHBoxLayout(); row.setSpacing(12); row.setContentsMargins(0, 8, 0, 4)
        self.theme_cards = QButtonGroup(self)
        self.theme_cards.setExclusive(True)
        cards = (
            ('light', '☀', '白天', '#f7f3fa', '#ffffff', '#d9d2df'),
            ('dark', '☾', '夜间', '#24252a', '#17181c', '#3d414c'),
            ('auto', '◐', '跟随系统', '#f7f3fa', '#24252a', '#8b74c8'),
        )
        for value, symbol, title, outer, inner, border in cards:
            card = ThemeCard(value, title, outer, inner, border)
            card.setProperty('themeValue', value)
            card.clicked.connect(lambda checked=False, v=value: self._select_theme_card(v))
            self.theme_cards.addButton(card); row.addWidget(card)
            setattr(self, f'theme_card_{value}', card)
        row.addStretch()
        form.addRow('外观主题', row)
        self._select_theme_card(self.theme_choice.currentData() or 'auto', mark_dirty=False)

    def _select_theme_card(self, value, mark_dirty=True):
        if not hasattr(self, 'theme_cards'):
            return
        card = next((button for button in self.theme_cards.buttons()
                     if button.property('themeValue') == value), None)
        if card is None:
            value = 'auto'; card = next(button for button in self.theme_cards.buttons()
                                       if button.property('themeValue') == value)
        for button in self.theme_cards.buttons():
            button.blockSignals(True); button.setChecked(button is card); button.blockSignals(False)
        self.theme_choice.blockSignals(True)
        index = self.theme_choice.findData(value)
        if index >= 0: self.theme_choice.setCurrentIndex(index)
        self.theme_choice.blockSignals(False)
        self._theme_mode = value
        self.apply_theme()
        if mark_dirty: self.mark_settings_dirty()

    def browse_ui_background(self):
        path, _ = QFileDialog.getOpenFileName(
            self, '选择界面背景图片', self.ui_background_path or str(ROOT),
            '图片 (*.png *.jpg *.jpeg *.bmp *.webp);;所有文件 (*.*)')
        if path:
            self.ui_background_path_control.setText(path)
            self.ui_background_enabled_control.setChecked(True)
            self._background_setting_changed()

    def clear_ui_background(self):
        self.ui_background_path_control.clear()
        self.ui_background_enabled_control.setChecked(False)
        self._background_setting_changed()

    def _background_setting_changed(self, *_):
        self.ui_background_enabled = self.ui_background_enabled_control.isChecked()
        self.ui_background_path = self.ui_background_path_control.text().strip()
        self.ui_background_mode = self.ui_background_mode_control.currentData()
        self.ui_background_blur = self.ui_background_blur_control.value()
        self.ui_background_visibility = self.ui_background_visibility_control.value()
        self.update_ui_background()
        self.mark_settings_dirty()

    def update_ui_background(self):
        if self.backdrop is None:
            return
        was_active = not self.backdrop.isHidden() and not self.backdrop._pixmap.isNull()
        active = apply_backdrop(self.backdrop, self.ui_background_settings(), self.selected_theme() == 'dark')
        if hasattr(self, 'ui_background_status'):
            self.ui_background_status.setText(self.backdrop.load_error)
            self.ui_background_status.setVisible(bool(self.backdrop.load_error))
        if was_active != active:
            self.apply_theme()

    def ui_background_settings(self):
        return {
            'enabled': self.ui_background_enabled,
            'path': self.ui_background_path,
            'mode': self.ui_background_mode,
            'blur': self.ui_background_blur,
            'visibility': self.ui_background_visibility,
        }

    def build_about(self):
        from qt_about import about_page
        self.pages.addWidget(about_page(self.open_path, lambda: self.show_updates(check=True)))

    def selected_theme(self):
        mode = self.theme_choice.currentData() if hasattr(self, 'theme_choice') else self._theme_mode
        return detect_system_theme(QApplication.instance()) if mode == 'auto' else mode

    def apply_theme(self):
        app = QApplication.instance()
        theme = self.selected_theme()
        backdrop = getattr(self, 'backdrop', None)
        active = backdrop is not None and not backdrop.isHidden() and not backdrop._pixmap.isNull()
        if (getattr(self, '_applied_theme_key', None) == (theme, active) and
                getattr(app, '_seedom_style_key', None) == (theme, active)):
            return
        self._applied_theme_key = (theme, active)
        app._seedom_style_key = (theme, active)
        app.setStyleSheet(application_style(theme, active))
        apply_palette_and_titlebars(app, theme)
        if backdrop is not None:
            backdrop.set_visibility(self.ui_background_visibility, theme == 'dark')
        if hasattr(self, 'table'):
            self.sticky_actions.setProperty('wallpaperActive', active)
            delegate = self.table.itemDelegate()
            if hasattr(delegate, 'refresh_theme'):
                delegate.refresh_theme()
            self.table.viewport().update()
            self.sticky_actions.update()

    def system_theme_changed(self, *_):
        if (self.theme_choice.currentData() if hasattr(self, 'theme_choice') else self._theme_mode) == 'auto':
            self.apply_theme()

    def theme_choice_changed(self, _index=0):
        self._theme_mode = self.theme_choice.currentData()
        if hasattr(self, 'theme_cards'):
            for card in self.theme_cards.buttons():
                card.blockSignals(True); card.setChecked(card.property('themeValue') == self._theme_mode); card.blockSignals(False)
        self.apply_theme()
        self.mark_settings_dirty()

    def navigate_page(self, index):
        current = self.pages.currentIndex()
        self.mark_settings_dirty()
        if current == 1 and index != current and self.settings_dirty:
            choice = self.prompt_unsaved_settings('设置页面有未保存的改动，要保存后再离开吗？')
            if choice == QMessageBox.StandardButton.Cancel:
                self.nav_group.button(current).setChecked(True)
                return
            if choice == QMessageBox.StandardButton.Save:
                if not self.save_settings_clicked():
                    self.nav_group.button(current).setChecked(True)
                    return
            else:
                self.restore_settings_controls()
        self.pages.setCurrentIndex(index)

    def mark_settings_dirty(self, *_):
        if hasattr(self, '_saved_settings'):
            self.settings_dirty = self.settings_values() != self._saved_settings
            self.settings_save_button.setEnabled(self.settings_dirty)
            self.settings_revert_button.setEnabled(self.settings_dirty)

    def settings_values(self):
        values = {}
        for key, control in self.default_controls.items():
            if isinstance(control, QCheckBox): values[key] = control.isChecked()
            elif isinstance(control, QComboBox): values[key] = control.currentData()
            elif isinstance(control, QLineEdit): values[key] = control.text().strip()
            else: values[key] = control.value()
        values.update(reuse_failed_projects=self.reuse_failed_projects.isChecked(),
                      queue_notifications=self.queue_notifications.isChecked(),
                      vggt_quality=self.settings_vggt_quality.currentData(),
                      vggt_color=self.settings_vggt_color.isChecked(),
                      queue_power_action=self.power_action.currentData(),
                      check_updates_on_startup=self.update_panel.automatic.isChecked(),
                      vggt_model_directory=self.vggt_model_directory.text().strip(),
                      theme_mode=self.theme_choice.currentData(),
                      ui_background_enabled=self.ui_background_enabled_control.isChecked(),
                      ui_background_path=self.ui_background_path_control.text().strip(),
                      ui_background_mode=self.ui_background_mode_control.currentData(),
                      ui_background_blur=self.ui_background_blur_control.value(),
                      ui_background_visibility=self.ui_background_visibility_control.value())
        return values

    def settings_tab_changed(self, index):
        self._settings_tab_changed(self.settings_tabs, '_settings_tab_index', index)

    def solver_settings_tab_changed(self, index):
        self._settings_tab_changed(self.solver_settings_tabs, '_solver_settings_tab_index', index)

    def _settings_tab_changed(self, tabs, index_attribute, index):
        previous = getattr(self, index_attribute)
        self.mark_settings_dirty()
        if self.pages.currentIndex() == 1 and index != previous and self.settings_dirty:
            choice = self.prompt_unsaved_settings('当前设置有未保存的改动，要保存后切换分类吗？')
            if choice == QMessageBox.StandardButton.Cancel or (
                    choice == QMessageBox.StandardButton.Save and not self.save_settings_clicked()):
                tabs.blockSignals(True)
                tabs.setCurrentIndex(previous)
                tabs.blockSignals(False)
                return
            if choice == QMessageBox.StandardButton.Discard:
                self.restore_settings_controls()
        setattr(self, index_attribute, index)

    def prompt_unsaved_settings(self, message):
        dialog = QMessageBox(self)
        dialog.setIcon(QMessageBox.Icon.Question)
        dialog.setWindowTitle('设置尚未保存')
        dialog.setText(message)
        dialog.setStandardButtons(QMessageBox.StandardButton.Save |
                                  QMessageBox.StandardButton.Discard |
                                  QMessageBox.StandardButton.Cancel)
        dialog.setDefaultButton(QMessageBox.StandardButton.Save)
        dialog.button(QMessageBox.StandardButton.Save).setText('保存')
        dialog.button(QMessageBox.StandardButton.Discard).setText('放弃')
        dialog.button(QMessageBox.StandardButton.Cancel).setText('取消')
        return dialog.exec()

    def restore_settings_controls(self):
        previous_gpu = self.gpu_choice.currentData()
        controls = [*self.default_controls.values(), *self.vggt_default_controls.values()]
        for control in controls:
            control.blockSignals(True)
        self.reuse_failed_projects.blockSignals(True)
        self.power_action.blockSignals(True)
        self.queue_notifications.blockSignals(True)
        self.update_panel.automatic.blockSignals(True)
        self.vggt_model_directory.blockSignals(True)
        self.ui_background_enabled_control.blockSignals(True)
        self.ui_background_mode_control.blockSignals(True)
        self.ui_background_blur_control.blockSignals(True)
        self.ui_background_visibility_control.blockSignals(True)
        try:
            for key, control in self.default_controls.items():
                value = self.solver_defaults['glomap'].get(key, getattr(self.defaults, key))
                if isinstance(control, QLineEdit):
                    control.setText(str(value))
                elif isinstance(control, QComboBox):
                    index = control.findData(value)
                    if index >= 0: control.setCurrentIndex(index)
                elif isinstance(control, QCheckBox):
                    control.setChecked(bool(value))
                elif isinstance(control, QSpinBox):
                    control.setValue(int(value))
            self.reuse_failed_projects.setChecked(self.tasks.reuse_failed_projects)
            saved_action = self.config.get('queue_power_action', 'shutdown')
            index = self.power_action.findData(saved_action)
            self.power_action.setCurrentIndex(index if index >= 0 else 0)
            self.queue_notifications.setChecked(self.config.get('queue_notifications', True) is not False)
            self.update_panel.automatic.setChecked(self.config.get('check_updates_on_startup', True) is not False)
            self.vggt_model_directory.setText(str(self.config.get('vggt_model_directory', '') or ''))
            self.ui_background_enabled_control.setChecked(self.config.get('ui_background_enabled') is True)
            self.ui_background_path_control.setText(str(self.config.get('ui_background_path', '') or ''))
            index = self.ui_background_mode_control.findData(self.config.get('ui_background_mode', 'fill'))
            self.ui_background_mode_control.setCurrentIndex(index if index >= 0 else 0)
            try:
                blur = int(self.config.get('ui_background_blur', 12))
            except (TypeError, ValueError):
                blur = 12
            try:
                visibility = int(self.config.get('ui_background_visibility', 18))
            except (TypeError, ValueError):
                visibility = 18
            self.ui_background_blur_control.setValue(max(0, min(40, blur)))
            self.ui_background_visibility_control.setValue(max(0, min(100, visibility)))
            saved_theme = self.config.get('theme_mode', 'auto')
            index = self.theme_choice.findData(saved_theme)
            self.theme_choice.setCurrentIndex(index if index >= 0 else 0)
            if hasattr(self, 'theme_cards'):
                self._select_theme_card(self.theme_choice.currentData() or 'auto', mark_dirty=False)
            self.settings_vggt_quality.setCurrentIndex(self.settings_vggt_quality.findData(self.solver_defaults['vggt-omega']['solver_quality']))
            self.settings_vggt_color.setChecked(self.solver_defaults['vggt-omega']['color'])
        finally:
            for control in controls:
                control.blockSignals(False)
            self.reuse_failed_projects.blockSignals(False)
            self.power_action.blockSignals(False)
            self.queue_notifications.blockSignals(False)
            self.update_panel.automatic.blockSignals(False)
            self.vggt_model_directory.blockSignals(False)
            self.ui_background_enabled_control.blockSignals(False)
            self.ui_background_mode_control.blockSignals(False)
            self.ui_background_blur_control.blockSignals(False)
            self.ui_background_visibility_control.blockSignals(False)
        self.ui_background_enabled = self.ui_background_enabled_control.isChecked()
        self.ui_background_path = self.ui_background_path_control.text().strip()
        self.ui_background_mode = self.ui_background_mode_control.currentData()
        self.ui_background_blur = self.ui_background_blur_control.value()
        self.ui_background_visibility = self.ui_background_visibility_control.value()
        self.update_queue_poweroff_label()
        self._theme_mode = self.theme_choice.currentData()
        self.update_ui_background()
        self._saved_settings = self.settings_values()
        self.settings_dirty = False
        self.settings_save_button.setEnabled(False); self.settings_revert_button.setEnabled(False)
        self.sync_queue_notification_icon()
        self.check_vggt_assets()
        if self.background and previous_gpu != self.gpu_choice.currentData():
            self.check_environment()

    def notify_update(self, version):
        self.sidebar_update.setText(f'更新至 {version}')
        self.sidebar_update.setVisible(bool(version))

    def show_updates(self, check=False):
        self.nav_group.button(1).click()
        if self.pages.currentIndex() != 1:
            return
        if hasattr(self, 'settings_tabs') and hasattr(self, 'update_settings_page'):
            self.settings_tabs.setCurrentWidget(self.update_settings_page)
            if self.settings_tabs.currentWidget() is not self.update_settings_page:
                return
        self.update_settings_page.ensureWidgetVisible(self.update_panel)
        if check:
            self.update_panel.check_updates()

    def install_update(self, package):
        if self.busy:
            self.update_panel.status.setText('请等待当前任务结束后安装更新。')
            return
        if QMessageBox.question(self, '安装热补丁',
                '软件将关闭并安装已校验的热补丁，完成后自动重启。\n'
                '被替换文件会自动备份，个人设置、任务记录和项目文件保留。\n\n现在安装？',
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No) != QMessageBox.StandardButton.Yes:
            return
        try:
            from hotfix import safe_path, validate_package
            validate_package(package, APP_VERSION)
            self.persist_tasks(); self.save_preferences()
            snapshot = safe_path(ROOT, '.updates/installer-' + uuid.uuid4().hex)
            snapshot.mkdir(parents=True)
            for name in ('hotfix.py', 'update_installer.py'):
                shutil.copyfile(APP / name, snapshot / name)
            executable = ROOT / 'runtime/python/python.exe'
            subprocess.Popen([str(executable), '-B', str(snapshot / 'update_installer.py'),
                '--target', str(ROOT), '--package', str(package), '--wait-pid', str(os.getpid())],
                cwd=str(snapshot), creationflags=subprocess.CREATE_NO_WINDOW if os.name == 'nt' else 0)
            self.close()
        except (OSError, ValueError, SyntaxError) as error:
            self.show_error(error)

    def selection_menu(self):
        menu = QMenu(self)
        self.selection_actions = {}
        for key, title, callback in [('open_blend', '打开 Blender 文件…', self.open_blend), ('logs', '打开任务日志目录', self.open_task_logs),
            ('source', '打开素材位置', self.open_source), ('sequence', '打开导出序列帧', self.open_sequence),
            ('rename', '重命名', self.rename_selected), ('copy', '复制结果路径', self.copy_result), ('remove', '从队列移除所选任务', self.remove_selected),
            ('archive', '移入项目回收目录…', self.archive_selected)]:
            action = menu.addAction(title, callback); self.selection_actions[key] = action
        return menu

    def selected_rows(self):
        return [self.proxy.index(index.row(), 0).data(Qt.ItemDataRole.UserRole) for index in self.table.selectionModel().selectedRows()]

    def selected(self):
        rows = self.selected_rows(); return rows[0] if len(rows) == 1 else None

    def rebuild_rows(self):
        selected = [row['id'] for row in self.selected_rows()]
        records_by_model = {str(Path(r['result']['model']).resolve()): r for r in self.records.values()}
        rows, seen = [], set()
        jobs = self.tasks.snapshot()
        ordered_ids = [iid for iid, job in jobs.items() if job['state'] == '运行中']
        ordered_ids += [iid for iid, job in jobs.items() if job['state'] in (('排队',) if self.tasks.running else MOVABLE_STATES)]
        positions = {iid: index + 1 for index, iid in enumerate(ordered_ids)}
        for iid, job in jobs.items():
            result = job.get('result', {}); record = records_by_model.get(str(Path(result['model']).resolve())) if result.get('model') else None
            if record: seen.add(record['id'])
            options = job['options']; backend = options['backend']
            if backend == 'vggt-omega':
                backend = 'vggt-omega-cuda' if options.get('use_gpu') else 'vggt-omega-cpu'
            elif options.get('smart_lens'):
                backend = 'glomap-segmented-cuda' if options.get('use_gpu') else 'glomap-segmented-cpu'
            elif options.get('backend') == 'colmap':
                backend = 'colmap-global-cuda' if options.get('use_gpu') else 'colmap-global-cpu'
            else:
                backend = 'glomap-cuda' if options.get('use_gpu') else 'glomap-cpu'
            row = {**job, 'result': result, 'record': record, 'exports': record['exports'] if record else [],
                   'date': job.get('created_at', '') or (record.get('created', '') if record else result.get('completed_at', '')), 'solver': backend,
                   'bytes': record.get('bytes') if record else None, 'queued': True, 'queue_position': positions.get(iid)}
            if record: row['name'] = record['name']
            if row['state'] == '完成' and not (record['ready'] if record else model_ready(result)):
                row['state'] = '文件不完整'
            row['settings'] = ('单张图片 · 静态相机' if options.get('input_type') == 'image' else
                               (f"{options['fps']:g} fps" if options['fps'] else '原始帧率') +
                               f" / {options.get('image_scale', 1):g}×")
            rows.append(row)
        for record in self.records.values():
            if record['id'] in seen: continue
            result = record['result']
            work = result.get('workload') or {}
            settings = result.get('estimate_settings') or {}
            fps = settings.get('fps', 0)
            rows.append(dict(id=record['id'], name=record['name'], path=record['source'], result=result,
                record=record, state='完成' if record['ready'] else '文件不完整', exports=record['exports'],
                date=record.get('created', record['completed']), solver=result.get('backend', '未知'),
                bytes=record.get('bytes'), queued=False,
                settings=('单张图片 · 静态相机' if result.get('input_type') == 'image' else
                          (f'{fps:g} fps' if fps else '原始帧率') + f" / {settings.get('image_scale', 1):g}×")))
        rows.sort(key=lambda row: 0 if row['state'] == '运行中' else
                  1 if row.get('queued') and row['state'] in MOVABLE_STATES else 2)
        for row in rows:
            metrics = row['result'].get('metrics', {})
            row['busy'] = self.busy
            directory = (row['record']['directory'] if row.get('record') else
                         str(result_directory(row['result'])) if row['result'].get('model') else
                         row.get('scene_path') or row.get('options', {}).get('output_root'))
            row['directory'] = directory if directory and Path(directory).is_dir() else None
            display_date = row['date'][5:16].replace('T', ' ') if row['date'] else '—'
            row['cells'] = [row['name'], SOLVERS.get(row['solver'], row['solver']), row['settings'], output_size(row.get('bytes')),
                            display_date, row['state'], '']
        self.model.replace(rows)
        for index in range(self.proxy.rowCount()):
            if self.proxy.index(index, 0).data(Qt.ItemDataRole.UserRole)['id'] in selected:
                self.table.selectionModel().select(self.proxy.index(index, 0), self.table.selectionModel().SelectionFlag.Select | self.table.selectionModel().SelectionFlag.Rows)
        self.summary_label.setText(f'{len(rows)} 项任务与历史结果')
        self.update_empty(); self.update_details(); self.update_busy()

    def apply_filter(self, *_):
        self.proxy.beginFilterChange()
        self.proxy.query = self.search.text().strip().casefold(); self.proxy.state = self.filters.checkedButton().text()
        self.proxy.endFilterChange(QSortFilterProxyModel.Direction.Rows); self.update_empty(); self.update_details()

    def update_priority_buttons(self):
        ids = [row['id'] for row in self.selected_rows()]
        self.priority_up.setEnabled(not self.exporting and self.tasks.can_move(ids, -1))
        self.priority_down.setEnabled(not self.exporting and self.tasks.can_move(ids, 1))

    def move_selected(self, direction):
        ids = [row['id'] for row in self.selected_rows()]
        if self.exporting or not self.tasks.move(ids, direction): return
        self.table.sortByColumn(-1, Qt.SortOrder.AscendingOrder)
        self.persist_tasks(); self.rebuild_rows()
        selected = self.table.selectionModel().selectedRows()
        if selected: self.table.scrollTo(selected[0])
        self.state_label.setText('执行顺序已保存；当前任务完成后按新顺序继续。' if self.tasks.running else
                                '执行顺序已保存；点击「开始队列」依次处理全部待执行任务。')

    def row_action(self, row, action):
        for index in range(self.proxy.rowCount()):
            if self.proxy.index(index, 0).data(Qt.ItemDataRole.UserRole)['id'] == row['id']:
                self.table.selectRow(index)
                break
        current = self.selected()
        if not current or current['id'] != row['id']: return
        available = {key: enabled for key, _, enabled in row_actions(current)}
        if not available.get(action): return
        if action == 'edit':
            if current.get('queued') and current['state'] in ('等待', '排队', '失败', '已停止'): self.edit_task()
            else: self.rename_selected()
        elif action == 'play': self.start_queue([current['id']])
        elif action == 'folder': self.open_path(current['directory'])
        elif action == 'log': self.open_selected_log_view()
        elif action == 'trash':
            if current.get('record'): self.archive_selected()
            else: self.remove_selected()

    def open_selected_log_view(self):
        row = self.selected()
        if not row: return
        path = Path(self.task_log_path())
        dialog = RoundedDialog(self); dialog.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        dialog.setWindowTitle('任务日志 · ' + row['name']); dialog.resize(940, 580)
        root = QVBoxLayout(dialog); root.setContentsMargins(0, 0, 0, 0); root.setSpacing(0)
        root.addWidget(install_window_chrome(dialog, title='任务日志'))
        body = QWidget(); root.addWidget(body, 1)
        layout = QVBoxLayout(body); layout.setContentsMargins(20, 12, 20, 20)
        head = QHBoxLayout(); head.addWidget(label('任务日志', 'sectionTitle')); head.addStretch()
        head.addWidget(button('打开完整日志目录', lambda: self.open_path(path))); layout.addLayout(head)
        layout.addWidget(label(str(path)))
        preview = QPlainTextEdit(); preview.setReadOnly(True); preview.setFont(QFont('Consolas', 10)); preview.document().setMaximumBlockCount(1500)
        preview.setPlainText('正在读取最近的日志…'); layout.addWidget(preview, 1)
        pending = queue.Queue()
        def work():
            try:
                files = sorted(path.glob('*.log'), key=lambda p: p.stat().st_mtime, reverse=True)[:8]
                pieces = []
                for file in reversed(files):
                    with file.open('rb') as stream:
                        stream.seek(max(0, file.stat().st_size - 16384))
                        text = stream.read(16384).decode('utf-8', errors='replace')
                        pieces.append(f'\n── {file.name} ──\n' + text)
                pending.put(''.join(pieces) or '尚无日志文件。')
            except OSError as error: pending.put(str(error))
        timer = QTimer(dialog); timer.setInterval(100)
        reading = True
        last_read = time.monotonic()
        def receive():
            nonlocal reading, last_read
            if not pending.empty():
                text = pending.get_nowait()
                # Bound line length as well as total memory to keep wrapping responsive.
                text = '\n'.join(line[:2000] + ('…' if len(line) > 2000 else '') for line in text.splitlines())
                preview.setPlainText(text); preview.verticalScrollBar().setValue(preview.verticalScrollBar().maximum())
                reading = False
                if self.tasks.snapshot().get(row['id'], {}).get('state') != '运行中':
                    timer.stop()
            if timer.isActive() and not reading and time.monotonic() - last_read >= 1:
                reading = True; last_read = time.monotonic()
                threading.Thread(target=work, daemon=True).start()
        timer.timeout.connect(receive); timer.start(); threading.Thread(target=work, daemon=True).start(); dialog.show()

    def update_empty(self):
        self.empty.setVisible(self.proxy.rowCount() == 0)
        self.empty.setGeometry(self.table.viewport().rect())
        self.empty.setText('没有符合筛选条件的任务\n\n试试其他关键词或状态' if self.model.rows else '还没有任务\n\n点击「添加任务」选择视频，或从右上角菜单加入已有项目目录')

    def update_details(self, *_):
        row = self.selected(); rows = self.selected_rows()
        self.collapsed_detail_name.setFullText(f"{row['name']} · {row['state']}" if row else f'已选择 {len(rows)} 项任务' if rows else '未选择任务')
        self.update_priority_buttons()
        self.detail_title.setFullText(row['name'] if row else f'已选择 {len(rows)} 项任务' if rows else '任务详情')
        self.detail_title.setToolTip(row['name'] if row else '')
        self.edit_button.setEnabled(bool(row and row['id'] in self.tasks.jobs and row['state'] in ('等待', '排队', '失败', '已停止')))
        result = row['result'] if row else {}
        self.blend_button.setEnabled(bool(row and model_ready(result) and not self.busy))
        self.result_button.setEnabled(bool(row and result.get('model')))
        self.remove_button.setEnabled(bool(rows and all(r['id'] in self.tasks.jobs and r['state'] not in ('运行中', '排队') for r in rows)))
        self.more_button.setEnabled(bool(rows))
        self.detail_status.setText(row['state'] if row else '未选择')
        self.detail_status.setProperty('state', row['state'] if row else '未选择')
        self.detail_status.style().unpolish(self.detail_status); self.detail_status.style().polish(self.detail_status)
        if row:
            source = row.get('path', '')
            directory = row.get('directory') or (str(result_directory(result)) if result.get('model') else '')
            self.source_path.setFullText(source)
            self.output_path.setFullText(directory or ('处理中…' if row['state'] == '运行中' else '—'))
            if directory: self.output_path.setToolTip(directory)
            options = row.get('options') or {}
            params = f"{row.get('settings', '—')} · {row.get('solver', '—')}"
            if options and options.get('backend') != 'vggt-omega':
                params += f" · SIFT {options.get('max_size', '—')} · 匹配 {options.get('overlap', '—')}"
            self.processing_value.setFullText(params)
            exports = row.get('exports', [])
            blend_names = [Path(item if isinstance(item, str) else item.get('path', '')).name
                           for item in exports if isinstance(item, str) or isinstance(item, dict) and item.get('path')]
            if not blend_names and row.get('blender') and row['state'] == '完成':
                blend_names = [f"{row['name']}_{row['blender'].get('version', '')}.blend"]
            content = '点云' + (f" · {blend_names[-1]}" if blend_names else '') if result.get('model') else ('Blender 场景' if row.get('scene_path') else '待生成')
            self.output_content.setFullText(content)
            sequence = result.get('sequence') or (str(Path(directory) / 'video') if options.get('export_sequence') and directory else '')
            self.sequence_value.setFullText('已导出' if result.get('sequence') else '生成中' if sequence and row['state'] == '运行中' else '未输出')
            if sequence: self.sequence_value.setToolTip(sequence)
            created = row.get('date', '')
            self.created_value.setFullText(created.replace('T', ' ')[:16] if created else '—')
            if created: self.created_value.setToolTip(created)
            metrics = result.get('metrics', {}); error = metrics.get('mean_reprojection_error_px')
            duration = result.get('task_wall_seconds', result.get('mapping_wall_seconds'))
            if duration is None and row['state'] == '运行中' and self.busy:
                duration = max(0, time.perf_counter() - self.started)
            elapsed_text = f'{duration / 60:.1f} 分钟' if isinstance(duration, (int, float)) else '—'
            if metrics: elapsed_text += f" · {metrics.get('registered_images', '—')} 帧 / {metrics.get('points', 0):,} 点"
            self.duration_value.setFullText(elapsed_text)
            info = f"{row.get('cells', ['', '未知'])[1]} · {row['state']}"
            if row.get('queue_position'): info += f" · 执行顺序：第 {row['queue_position']} 项"
            if metrics:
                if isinstance(error, (int, float)): info += f' · 重投影误差 {error:.3f} px'
            if row.get('error'): info += ' · ' + row['error']
            if row.get('export_error'): info += ' · Blender 导出失败：' + row['export_error']
            for warning in row.get('solver_warnings', result.get('solver_warnings', [])):
                info += ' · 求解提醒：' + warning['text']
            self.detail_info.setFullText(info)
            warning_logs = '\n'.join(w['log_path'] for w in row.get('solver_warnings', result.get('solver_warnings', [])))
            if warning_logs:
                self.detail_info.setToolTip(f'{info}\n\n{warning_logs}')
            self.refresh_recent_logs(row)
        else:
            for name in ('source_path', 'output_path', 'processing_value', 'output_content', 'sequence_value', 'created_value', 'duration_value'):
                getattr(self, name).setFullText('—')
            self.detail_info.setFullText('可批量移除未排队的任务。' if rows else '选择任务以查看处理状态和结果。')
            self.recent_logs.setPlainText('选择任务后显示最近日志。')
            self.recent_log_signature = None
        for key, action in self.selection_actions.items():
            enabled = bool(row)
            if key == 'open_blend': enabled = bool(row and row.get('exports') and not self.busy)
            elif key == 'sequence': enabled = bool(result.get('sequence'))
            elif key == 'archive': enabled = bool(row and row.get('record') and not self.busy)
            elif key == 'rename': enabled = bool(row and row['state'] not in ('运行中', '排队'))
            elif key == 'remove': enabled = bool(rows and all(r['id'] in self.tasks.jobs and r['state'] not in ('运行中', '排队') for r in rows))
            elif key == 'copy': enabled = bool(result.get('model'))
            action.setEnabled(enabled)

    def refresh_recent_logs(self, row):
        log_dir = self.task_log_path(fallback=False)
        files = sorted(log_dir.glob('*.log'), key=lambda path: path.stat().st_mtime_ns, reverse=True)[:4] if log_dir and log_dir.is_dir() else []
        signature = (row['id'], tuple((str(path), path.stat().st_size, path.stat().st_mtime_ns) for path in files))
        if signature == self.recent_log_signature:
            return
        snippets = []
        for path in reversed(files):
            try:
                size = path.stat().st_size
                with path.open('rb') as stream:
                    stream.seek(max(0, size - 8192))
                    excerpt = stream.read(8192).decode('utf-8', errors='replace').splitlines()[-24:]
                snippets.extend(f'[{path.name}] {line[:300]}' for line in excerpt)
            except OSError:
                continue
        placeholder = '任务尚未开始，暂无日志。' if row['state'] in ('等待', '排队') else '尚无任务日志。'
        self.recent_logs.setPlainText('\n'.join(snippets) or placeholder)
        self.recent_logs.verticalScrollBar().setValue(self.recent_logs.verticalScrollBar().maximum())
        self.recent_log_signature = signature

    def context_menu(self, position):
        index = self.table.indexAt(position)
        if index.isValid() and not self.table.selectionModel().isRowSelected(index.row(), QModelIndex()):
            self.table.selectRow(index.row())
        if self.selected_rows(): self.more_button.menu().exec(self.table.viewport().mapToGlobal(position))

    def row_double_click(self, _):
        row = self.selected()
        if row and row['id'] in self.tasks.jobs and row['state'] in ('等待', '排队', '失败', '已停止'): self.edit_task()
        elif row: self.open_result()

    def add_task(self, paths=None):
        if isinstance(paths, bool): paths = None
        self.ensure_blender_versions()
        dialog = TaskDialog(self, self.defaults, paths=paths,
                            solver_defaults=self.solver_defaults,
                            blender_records=self.blender_records, blender_settings=self.config,
                            name_validator=self.tasks.validate_names, hardware_profile=self.hardware_profile,
                            ui_background=self.ui_background_settings(),
                            dark_theme=self.selected_theme() == 'dark')
        self.active_task_dialog = dialog
        try: accepted = dialog.exec() == QDialog.DialogCode.Accepted
        finally: self.active_task_dialog = None
        if not accepted: return
        data = dialog.result_data; blender = data.get('blender') if data['auto_blender'] else None
        if data['auto_blender'] and not blender: return
        names = [data['name'] + (' · ' + Path(path).stem if data['name'] and len(data['paths']) > 1 else '')
                 or Path(path).stem for path in data['paths']]
        self.tasks.validate_names(names)
        if blender:
            self.remember_blender_settings(blender)
        for path in data['paths']:
            name = data['name']
            if name and len(data['paths']) > 1: name += ' · ' + Path(path).stem
            iid = self.tasks.add(path, data['options'], name)
            if blender: self.tasks.jobs[iid]['blender'] = blender
        self.config['last_video_directory'] = str(Path(data['paths'][0]).parent)
        self.persist_tasks(); self.rebuild_rows(); self.schedule_estimate()

    def edit_task(self):
        row = self.selected()
        if not row or row['id'] not in self.tasks.jobs: return
        job = self.tasks.begin_edit(row['id'])
        if not job: return
        self.update_busy()
        try:
            self.ensure_blender_versions()
            dialog = TaskDialog(self, Options(**job['options']), job=job,
                                solver_defaults=self.solver_defaults,
                                blender_records=self.blender_records, blender_settings=self.config,
                                name_validator=self.tasks.validate_names, hardware_profile=self.hardware_profile,
                                ui_background=self.ui_background_settings(),
                                dark_theme=self.selected_theme() == 'dark')
            self.active_task_dialog = dialog
            try: accepted = dialog.exec() == QDialog.DialogCode.Accepted
            finally: self.active_task_dialog = None
            if accepted:
                data = dialog.result_data
                blender = data.get('blender') if data['auto_blender'] else None
                if data['auto_blender'] and not blender: return
                name = data['name'] or Path(data['paths'][0]).stem
                self.tasks.validate_names([name], ignore_id=row['id'])
                if blender:
                    self.remember_blender_settings(blender)
                self.tasks.end_edit(dict(name=name, path=data['paths'][0],
                    options=asdict(data['options']), blender=blender, state=job['state'], error=''))
            else: self.tasks.end_edit()
        finally:
            if self.tasks.editing: self.tasks.end_edit()
            self.persist_tasks(); self.rebuild_rows(); self.schedule_estimate()

    def start_queue(self, ids=None):
        if self.busy: return
        if isinstance(ids, bool): ids = None
        if self.tasks.start(ids):
            self.active_progress = None
            self.progress.clear_phase_progress(); self.progress_note.hide()
            self.estimate_generation += 1
            self.started = time.perf_counter(); self.progress.setRange(0, 5); self.progress.setValue(0); self.state_label.setText('正在启动任务队列…'); self.rebuild_rows(); self.persist_tasks()
        else: QMessageBox.information(self, '没有待处理任务', '请添加新任务，或选择等待、失败、已停止的任务。')

    def toggle_pause(self):
        self.tasks.pause(not self.tasks.paused); self.update_busy()

    def stop(self):
        if self.exporting and self.export_pipeline:
            threading.Thread(target=self.export_pipeline.cancel, daemon=True).start()
        else: self.tasks.cancel()
        self.stop_button.setEnabled(False); self.state_label.setText('正在停止子进程，已完成的缓存会保留…')

    def update_busy(self):
        self.start_button.setEnabled(not self.busy)
        self.pause_button.setEnabled(self.tasks.running)
        self.pause_button.setText('继续队列' if self.tasks.paused else '暂停队列')
        self.stop_button.setEnabled(self.busy)
        self.update_panel.refresh_actions()
        self.update_priority_buttons()
        editing = bool(self.tasks.editing)
        self.banner.setVisible(self.tasks.running and (self.tasks.paused or editing))
        self.banner.setText('正在编辑任务：当前计算继续，完成后将等待编辑结束再启动下一项。' if editing else '队列已暂停：当前计算继续完成，点击「继续队列」启动下一项。')

    def refresh_projects(self):
        if self.project_loading:
            self.project_refresh_pending = True; return
        self.project_loading = True; self.refresh_button.setEnabled(False)
        output = self.defaults.output_root
        def work():
            try:
                records, warnings = self.library.scan(output); self.events.put(dict(type='projects', records=records, warnings=warnings))
            except Exception as error: self.events.put(dict(type='projects', records=[], warnings=[str(error)]))
        threading.Thread(target=work, daemon=True).start()

    def import_projects(self):
        path = QFileDialog.getExistingDirectory(self, '添加已有项目或输出目录', self.defaults.output_root)
        if not path: return
        try: self.library.add_root(path); self.refresh_projects()
        except (ValueError, OSError) as error: self.show_error(error)

    def remove_selected(self):
        rows = self.selected_rows()
        if not rows or any(r['id'] not in self.tasks.jobs or r['state'] in ('运行中', '排队') for r in rows): return
        for row in rows: self.tasks.remove(row['id'])
        self.persist_tasks(); self.rebuild_rows(); self.schedule_estimate()

    def rename_selected(self):
        row = self.selected()
        if not row or row['state'] in ('运行中', '排队'): return
        name, ok = QInputDialog.getText(self, '重命名', '显示名称（不更改文件目录）', text=row['name'])
        if not ok or not name.strip(): return
        try:
            if row['id'] in self.tasks.jobs:
                self.tasks.validate_names([name.strip()], ignore_id=row['id'])
            elif any(other['id'] != row['id'] and other['name'].casefold() == name.strip().casefold()
                     for other in self.model.rows):
                raise ValueError('任务名称已存在，请更换名称后再重命名。')
            if row.get('record'): self.library.rename(row['record'], name); row['record']['name'] = name.strip()
            if row['id'] in self.tasks.jobs: self.tasks.rename(row['id'], name.strip()); self.persist_tasks()
            self.rebuild_rows()
        except (OSError, ValueError) as error: self.show_error(error)

    def archive_selected(self):
        row = self.selected()
        if not row or not row.get('record') or self.busy: return
        if QMessageBox.question(self, '移入项目回收目录', f"将「{row['name']}」移入输出目录的 .trash 回收文件夹？\n项目文件与缓存一并保留，原视频保留。可依据 recovery.json 恢复。") != QMessageBox.StandardButton.Yes: return
        try:
            destination = self.library.archive(row['record'])
            if row['id'] in self.tasks.jobs: self.tasks.remove(row['id']); self.persist_tasks()
            self.records.pop(row['record']['id'], None); self.rebuild_rows(); self.refresh_projects(); self.append_log(f'[项目回收] {destination}\n')
        except (ValueError, OSError) as error: self.show_error(error)

    def open_path(self, path):
        path = Path(path)
        if path.exists():
            if not QDesktopServices.openUrl(QUrl.fromLocalFile(str(path.resolve()))): self.show_error(f'无法打开：{path}')
        else: self.show_error(f'文件或目录不存在，可能已被移动：\n{path}')

    def open_result(self):
        row = self.selected()
        if row and row['result'].get('model'): self.open_path(row['record']['directory'] if row.get('record') else result_directory(row['result']))

    def open_source(self):
        row = self.selected()
        if row: self.open_path(Path(row['path']) if Path(row['path']).is_dir() else Path(row['path']).parent)

    def open_sequence(self):
        row = self.selected()
        if row and row['result'].get('sequence'): self.open_path(row['result']['sequence'])

    def copy_result(self):
        row = self.selected()
        if row: QApplication.clipboard().setText(row['result'].get('model', ''))

    def task_log_path(self, fallback=True):
        row = self.selected()
        if row:
            result = row['result']
            if result.get('log_dir') and Path(result['log_dir']).is_dir(): return Path(result['log_dir'])
            if result.get('model'):
                run = Path(result['model']).parent.parent
                scene = result.get('scene')
                if scene:
                    path = Path(scene) / 'logs' / f"{result.get('backend', 'unknown')}_{run.name}"
                    if path.exists(): return path
            scene = row.get('scene_path')
            if scene and (Path(scene) / 'log').exists(): return Path(scene) / 'log'
            if scene and (Path(scene) / 'logs').exists(): return Path(scene) / 'logs'
            project_dir = row.get('project_dir')
            if project_dir and (Path(project_dir) / 'log').is_dir(): return Path(project_dir) / 'log'
            pipeline = self.export_pipeline or self.tasks.pipeline
            if row['id'] == self.active_progress_iid and pipeline and pipeline.log_dir:
                return pipeline.log_dir
            if not fallback: return None
        elif not fallback:
            return None
        pipeline = self.export_pipeline or self.tasks.pipeline
        return pipeline.log_dir if pipeline and pipeline.log_dir else LOGS

    def open_task_logs(self): self.open_path(self.task_log_path())

    def choose_blender(self, opening=False, preferred=None, fps=None):
        self.ensure_blender_versions()
        if preferred and not any(record['path'].casefold() == str(preferred).casefold()
                                 for record in self.blender_records):
            try:
                record = probe_blender(preferred)
                self.blender_records.append(record)
            except (OSError, ValueError):
                pass
        selected = next((record for record in self.blender_records
                         if preferred and record['path'].casefold() == str(preferred).casefold()), None)
        if selected is None:
            selected = next((record for record in self.blender_records
                             if record['path'].casefold() == str(self.config.get('blender_path', '')).casefold()), None)
        if selected is None and self.blender_records:
            selected = self.blender_records[0]
        if selected is None:
            raise FileNotFoundError('未检测到 Blender。请在设置中添加 blender.exe 后重试。')
        chosen = dict(selected, fps=float(fps or self.config.get('blender_fps', 30)),
                      as_mesh=self.config.get('blender_as_mesh', True),
                      draw_points=self.config.get('blender_draw_points', True),
                      suppress_warnings=self.config.get('blender_suppress_warnings', True),
                      background_images=self.config.get('blender_background_images', True),
                      point_radius=float(self.config.get('blender_point_radius', .005)),
                      frame_start_offset=int(self.config.get('blender_frame_start_offset', 0)),
                      paths=[record['path'] for record in self.blender_records])
        if not opening:
            settings = {**self.config, 'blender_paths': chosen['paths'],
                        'blender_records': self.blender_records, '_blender_record': selected}
            dialog = BlenderDialog(self, settings, fps=chosen['fps'])
            if dialog.exec() != QDialog.DialogCode.Accepted:
                return None
            chosen = dialog.result_data
        self.config.update(blender_path=chosen['path'], blender_paths=chosen['paths'],
                           blender_records=self.blender_records)
        if not opening:
            self.remember_blender_settings(chosen)
        self.save_preferences()
        return chosen

    def remember_blender_settings(self, settings):
        self.config.update(blender_path=settings['path'], blender_paths=settings.get('paths', []),
            blender_records=self.blender_records, blender_fps=settings['fps'],
            blender_fps_mode=settings.get('fps_mode', 'custom'),
            blender_as_mesh=settings['as_mesh'], blender_draw_points=settings['draw_points'],
            blender_suppress_warnings=settings['suppress_warnings'],
            blender_background_images=settings['background_images'],
            blender_point_radius=settings['point_radius'],
            blender_frame_start_offset=settings.get('frame_start_offset', 0),
            blender_export_sequence=settings.get('export_sequence', True),
            blender_sequence_format=settings.get('sequence_format', 'jpg'),
            blender_sequence_resolution=settings.get('sequence_resolution', 'original'))

    def export_selected(self):
        row = self.selected()
        if not row or not model_ready(row['result']) or self.busy: return
        try: chosen = self.choose_blender()
        except OSError as error: self.show_error(error); return
        if not chosen: return
        result = row['result']; model = Path(result['model'])
        suggested = result_directory(result) / blend_filename(row['name'], chosen['version'])
        if suggested.exists(): suggested = suggested.with_stem(suggested.stem + '_' + time.strftime('%H%M%S'))
        output, _ = QFileDialog.getSaveFileName(self, '保存新的 Blender 场景', str(suggested), 'Blender (*.blend)')
        if not output: return
        if not output.lower().endswith('.blend'): output += '.blend'
        if Path(output).exists(): self.show_error('请使用新的文件名，已有 Blender 文件不会覆盖。'); return
        from blender_export import export_blender
        pipeline = Pipeline(Options(), self.events.put); self.export_pipeline = pipeline; self.exporting = True
        self.started = time.perf_counter(); self.progress.setRange(0, 0)
        self.active_progress = None; self.progress.clear_phase_progress(); self.progress_note.hide()
        self.state_label.setText('正在启动 Blender…'); self.update_busy(); self.update_details()
        def work():
            try:
                saved = export_blender(pipeline, result, output, chosen)
                self.events.put(dict(type='blender_saved', model=str(model), output=saved, blender=chosen))
                self.events.put(dict(type='export_finished', text='Blender 文件已生成', success=True))
            except Cancelled:
                self.events.put(dict(type='export_finished', text='Blender 导出已停止，原有结果保留', success=False))
            except Exception as error:
                self.events.put(dict(type='log', text=traceback.format_exc())); self.events.put(dict(type='export_finished', text=f'Blender 导出失败：{error}'))
        threading.Thread(target=work, daemon=True).start()

    def open_blend(self):
        row = self.selected()
        if not row or not row.get('exports') or self.busy: return
        blend = row['exports'][0]; settings = self.library.data['export_settings'].get(blend, {})
        if not Path(blend).is_file(): self.show_error('Blender 文件不存在，请刷新结果列表。'); return
        try:
            chosen = self.choose_blender(opening=True, preferred=settings.get('path'))
            if chosen: subprocess.Popen([chosen['path'], '--python', str(APP / 'blender_open.py'), '--', '--blend', blend], cwd=str(ROOT))
        except (OSError, ValueError) as error: self.show_error(error)

    def append_log(self, text):
        rotate_log(LOGS / 'session.log', len(text.encode('utf-8')))
        try:
            with (LOGS / 'session.log').open('a', encoding='utf-8') as stream: stream.write(text)
        except OSError: pass

    def schedule_estimate(self):
        self.estimate_generation += 1
        if self.background: self.estimate_timer.start()

    def estimate(self):
        jobs = [job for job in self.tasks.snapshot().values() if job['state'] in ('等待', '排队', '失败', '已停止')]
        if not jobs: self.estimate_label.setText('预估任务时长：没有待处理任务'); return
        generation = self.estimate_generation
        self.estimate_label.setText('预估任务时长：正在读取本机历史与视频信息…')
        def work():
            try:
                # Different tasks have independent settings; estimate matching groups separately.
                groups = {}
                for job in jobs: groups.setdefault(json.dumps(job['options'], sort_keys=True), []).append(job)
                texts = [estimate_jobs(group, Options(**json.loads(key))) for key, group in groups.items()]
                text = texts[0] if len(texts) == 1 else f'{len(groups)} 组独立参数 · ' + '；'.join(texts)
            except Exception as error: text = f'预估任务时长：暂不可用（{error}）'
            self.events.put(dict(type='estimate', generation=generation, text=text))
        threading.Thread(target=work, daemon=True).start()

    def check_environment(self):
        # The Python path is bundled and no longer exposed in Settings.
        # Keep environment detection independent from the removed control.
        python = str(self.defaults.python)
        gpu_index = self.gpu_choice.currentData()
        self.environment_generation += 1
        generation = self.environment_generation
        self.environment_info.setText('正在检测运行环境…')
        def work():
            try:
                profile = get_hardware(python, force=True, gpu_index=gpu_index)
                text = describe_hardware(profile)
                colmap_ready = ((BINARY_DIRS['01 GLOMAP'] / 'colmap.exe').is_file()
                                or DEV_COLMAP.is_file() or RUNTIME_COLMAP_CUDA.is_file())
                text += ' · 原生 COLMAP ' + ('已就绪' if colmap_ready else '待构建')
            except Exception as error:
                profile = {**system_information(), 'gpu_index': gpu_index, 'error': str(error)}
                text = '环境检测失败：' + str(error)
            self.events.put(dict(type='environment', generation=generation, profile=profile,
                                 text=text, summary=hardware_summary(profile)))
        threading.Thread(target=work, daemon=True).start()

    def update_gpu_choices(self, profile):
        selected = self.gpu_choice.currentData()
        self.gpu_choice.blockSignals(True)
        try:
            self.gpu_choice.clear()
            for fallback_index, device in enumerate(profile.get('devices', [])):
                index = device.get('index', fallback_index)
                self.gpu_choice.addItem(f"GPU {index} · {device['name']} · {device['total_bytes'] / 2**30:.1f} GiB", index)
            index = self.gpu_choice.findData(selected)
            if index < 0:
                self.gpu_choice.addItem(f'GPU {selected}（未检测到，请检查驱动或重新选择）', selected)
                index = self.gpu_choice.count() - 1
            self.gpu_choice.setCurrentIndex(index)
        finally:
            self.gpu_choice.blockSignals(False)

    def add_blender_directory(self):
        directory = QFileDialog.getExistingDirectory(self, '选择 Blender 安装目录')
        if not directory:
            return
        root = Path(directory)
        candidates = [root / 'blender.exe', *root.glob('*/blender.exe'), *root.glob('*/*/blender.exe')]
        executable = next((path for path in candidates if path.is_file()), None)
        if executable is None:
            self.show_error('所选目录中没有找到 blender.exe。请选择 Blender 安装目录。')
            return
        self.blender_add_button.setEnabled(False)
        self.blender_cache_label.setText('正在验证所选 Blender 版本…')
        def work():
            try:
                result = probe_blender(executable)
            except Exception as error:
                result = error
            self.blender_pending.put(('manual', result))
        threading.Thread(target=work, daemon=True).start()

    def cache_blender_versions(self):
        if self.blender_discovery_running:
            return
        self.blender_discovery_running = True
        settings = dict(self.config)
        if not self.blender_records:
            self.blender_cache_label.setText('正在扫描本机 Blender 版本…')
        def work():
            try:
                self.blender_pending.put(discover_blenders(settings))
            except Exception as error:
                self.blender_pending.put(error)
        threading.Thread(target=work, daemon=True).start()

    def commit_blender_records(self, records, preferred=None):
        previous_config, previous_records = dict(self.config), self.blender_records
        selected = next((record for record in records if record['path'].casefold() == str(preferred or '').casefold()),
                        records[0] if records else None)
        self.blender_records = records
        self.config.update(blender_records=records, blender_paths=[record['path'] for record in records],
                           blender_path=selected['path'] if selected else '')
        try:
            self.save_preferences()
        except (OSError, ValueError):
            self.config, self.blender_records = previous_config, previous_records
            raise

    def ensure_blender_versions(self):
        """Use the startup cache; a first task may synchronously finish discovery."""
        if self.blender_records:
            return
        try:
            records = discover_blenders(dict(self.config))
        except Exception:
            records = []
        if records:
            self.commit_blender_records(records, self.config.get('blender_path'))
        elif self.blender_records:
            self.blender_records = [record for record in self.blender_records
                                    if Path(record['path']).is_file()]
        if hasattr(self, 'blender_cache_label'):
            self.blender_cache_label.setText(f'检测到 {len(self.blender_records)} 个 Blender 版本。'
                                             if self.blender_records else '未检测到 Blender，请安装后重新扫描。')

    def poll(self):
        dirty = False; chunks = []
        try:
            blender_result = self.blender_pending.get_nowait()
        except queue.Empty:
            blender_result = None
        manual_blender_result = isinstance(blender_result, tuple) and len(blender_result) == 2 and blender_result[0] == 'manual'
        if manual_blender_result:
            self.blender_add_button.setEnabled(True)
            result = blender_result[1]
            if isinstance(result, Exception):
                self.blender_cache_label.setText(f'添加失败：{result}')
                self.show_error(result)
            else:
                records = [record for record in self.blender_records
                           if record['path'].casefold() != result['path'].casefold()]
                records.append(result)
                try:
                    self.commit_blender_records(records, result['path'])
                except OSError as error:
                    self.blender_cache_label.setText('添加失败，已保留原 Blender 设置。')
                    self.show_error(f'Blender 已验证，但设置保存失败：{error}')
                else:
                    self.blender_cache_label.setText(f'检测到 {len(records)} 个 Blender 版本；已保存 {result["version"]}。')
                    if self.active_task_dialog:
                        self.active_task_dialog.set_blender_records(records)
        elif blender_result is not None:
            self.blender_discovery_running = False
            if isinstance(blender_result, list):
                if blender_result:
                    found_paths = {record['path'].casefold() for record in blender_result}
                    records = blender_result + [record for record in self.blender_records
                        if record['path'].casefold() not in found_paths and Path(record['path']).is_file()]
                    preferred = self.config.get('blender_path')
                    try: self.commit_blender_records(records, preferred)
                    except OSError as error:
                        chunks.append(f'[Blender 版本保存失败，保留原设置] {error}\n')
                else:
                    self.blender_records = [record for record in self.blender_records
                                            if Path(record['path']).is_file()]
                if hasattr(self, 'blender_cache_label'):
                    self.blender_cache_label.setText(
                        f'检测到 {len(self.blender_records)} 个 Blender 版本。'
                        if self.blender_records else '未检测到 Blender，请安装后重新扫描。')
            elif isinstance(blender_result, Exception):
                chunks.append('[Blender 检测] ' + str(blender_result) + '\n')
            if self.active_task_dialog:
                self.active_task_dialog.set_blender_records(self.blender_records)
        deadline = time.perf_counter() + .012
        for _ in range(500):
            if time.perf_counter() >= deadline: break
            try: event = self.events.get_nowait()
            except queue.Empty: break
            kind, iid = event['type'], event.get('iid')
            if kind == 'log':
                chunks.append(event['text'])
                if iid == self.active_progress_iid:
                    self.progress_log_at = time.monotonic()
            elif kind == 'solver_warning':
                job = self.tasks.snapshot().get(iid, {})
                self.solver_notice_text.setText(f"求解提醒 · {job.get('name', 'COLMAP')}\n{event['text']}")
                self.solver_notice_log = event['log_path']
                self.solver_notice_text.setToolTip(event['log_path'])
                self.solver_notice.show()
                self.persist_tasks(); dirty = True
            elif kind == 'stage':
                if not self.active_progress or iid != self.active_progress_iid:
                    self.state_label.setText(event['text'] + f" · 阶段 {event['index']}/{event['total']}")
                    self.progress.setRange(0, 5)
                    self.progress.setValue(event['index'] - 1)
                    self.progress.clear_phase_progress()
                with self.tasks.condition:
                    if iid in self.tasks.jobs: self.tasks.jobs[iid].update(stage=event['text'], progress=event['index'] - 1)
                dirty = True
            elif kind == 'task_progress':
                previous_iid = self.active_progress_iid
                self.active_progress, self.active_progress_iid = event, iid
                self.progress_log_at = max(event['last_log'], self.progress_log_at if iid == previous_iid else 0)
                detail = ' · ' + event['detail'] if event['detail'] else ''
                self.state_label.setText(f"阶段 {event['step']}/{event['steps']} · {event['text']}{detail}")
                self.progress.setRange(0, 1000); self.progress.setValue(round(event['overall'] * 1000))
                fraction = event['fraction']
                self.progress.set_phase_progress(fraction)
                self.progress_note.show()
                with self.tasks.condition:
                    if iid in self.tasks.jobs:
                        self.tasks.jobs[iid].update(stage=event['text'] + detail, progress=event['overall'] * 5)
                dirty = True
            elif kind == 'blender_progress':
                self.state_label.setText(event['text'])
                percent = event['percent']
                if self.active_progress and not self.exporting:
                    steps = self.active_progress['steps']
                    overall = (steps - 1 + percent / 100) / steps
                    self.progress.setRange(0, 1000)
                    self.progress.setValue(max(self.progress.value(), round(overall * 1000)))
                else:
                    self.progress.setRange(0, 100 if percent else 0)
                    if percent: self.progress.setValue(percent)
                self.progress.set_phase_progress(percent / 100 if percent else None)
                with self.tasks.condition:
                    if iid in self.tasks.jobs:
                        self.tasks.jobs[iid]['stage'] = event['text']; dirty = True
            elif kind == 'scene':
                self.last_scene = event['path']
                with self.tasks.condition:
                    if iid in self.tasks.jobs: self.tasks.jobs[iid]['scene_path'] = event['path']
                self.persist_tasks()
            elif kind == 'job':
                dirty = True
                if event.get('state') == '运行中':
                    self.active_progress = None; self.active_progress_iid = iid
                    self.progress_log_at = time.monotonic()
                    self.progress.setRange(0, 5); self.progress.setValue(0)
                    self.progress.clear_phase_progress(); self.progress_note.hide()
                    self.estimate_label.setText('当前任务剩余时间将按阶段进度实时更新；此估时不含后续排队任务。')
                    self.estimate_generation += 1
                elif iid == self.active_progress_iid:
                    self.active_progress = None; self.progress.clear_phase_progress()
                    if event.get('state') == '完成':
                        self.progress.setRange(0, 1000); self.progress.setValue(1000)
                    self.progress_note.setText(event.get('state', ''))
                if 'result' in event:
                    result = event['result']; job = self.tasks.snapshot().get(iid, {})
                    report = result_report(result)
                    try:
                        self.library.data['names'][str(report.resolve())] = job.get('name', Path(result['source']).stem)
                        if job.get('created_at'): self.library.data['created'][str(report.resolve())] = job['created_at']
                        self.library.add_root(job.get('options', {}).get('output_root', self.defaults.output_root)); self.library.save()
                    except (ValueError, OSError) as error: chunks.append(f'[项目名称保存失败] {error}\n')
                self.persist_tasks()
            elif kind == 'complete':
                if not self.active_progress:
                    self.progress.setRange(0, 5); self.progress.setValue(5)
                metrics = event.get('metrics', {})
                chunks.append(f"[完成] {metrics.get('registered_images', '?')} 注册帧 / {metrics.get('points', '?')} 点\n{event['model']}\n")
            elif kind in ('finished', 'export_finished'):
                self.active_progress = None; self.progress.clear_phase_progress(); self.progress_note.hide()
                if kind == 'export_finished':
                    self.progress.setRange(0, 5)
                    self.exporting = False; self.export_pipeline = None
                    self.progress.setValue(5 if event.get('success') else 0)
                self.state_label.setText(event['text']); self.persist_tasks(); self.refresh_projects(); self.schedule_estimate(); dirty = True
                if kind == 'finished' and event.get('completed') and self.auto_poweroff.isChecked():
                    action = self.config.get('queue_power_action', 'shutdown')
                    self.state_label.setText(f"{event['text']} · 即将{power_action_label(action)}")
                    QTimer.singleShot(800, lambda a=action: self.perform_queue_power_action(a))
                elif (kind == 'finished' and event.get('completed') and
                      self.queue_notifications.isChecked()):
                    self.send_queue_notification(event.get('text', '队列处理完成'))
            elif kind == 'projects':
                self.project_loading = False; self.refresh_button.setEnabled(True)
                self.records = {r['id']: r for r in event['records']}
                if event['warnings']: chunks.append('[项目读取] ' + '\n'.join(event['warnings']) + '\n')
                dirty = True
                if self.project_refresh_pending: self.project_refresh_pending = False; self.refresh_projects()
            elif kind == 'blender_saved':
                try: self.library.record_export(event['model'], event['output'], event['blender'])
                except OSError as error: chunks.append(f'[Blender 已保存，记录失败] {error}\n')
                chunks.append(f"[Blender] 已保存 {event['output']}\n")
            elif kind == 'environment':
                if event.get('generation', self.environment_generation) != self.environment_generation:
                    continue
                if 'profile' in event:
                    self.hardware_profile = event['profile'] or {}
                    self.update_gpu_choices(event['profile'])
                self.hardware_label.setFullText(event['summary'])
                self.hardware_label.setToolTip(f"{event['summary']}\n{event['text']}")
                self.environment_info.setText(event['text']); self.schedule_estimate()
            elif kind == 'vggt_assets':
                if (event['generation'] == self.vggt_detection_generation and
                        event['model_directory'] == self.vggt_model_directory.text().strip()):
                    self.display_vggt_assets(event['report'])
            elif kind == 'estimate' and event['generation'] == self.estimate_generation and not self.busy:
                self.estimate_label.setText(event['text']); self.estimate_label.setToolTip(event['text'])
            elif kind == 'queue_wait': self.update_busy()
        if chunks: self.append_log(''.join(chunks))
        if dirty: self.rebuild_rows()
        if self.busy:
            elapsed = int(time.perf_counter() - self.started); self.elapsed_label.setText(f'{elapsed // 60:02}:{elapsed % 60:02}')
            if self.active_progress:
                note = live_remaining(self.active_progress, last_log=self.progress_log_at)
                if self.progress_note.text() != note: self.progress_note.setText(note)

    def browse_default(self, key):
        control = self.default_controls[key]
        path = QFileDialog.getExistingDirectory(self, '默认输出目录', control.text()) if key == 'output_root' else QFileDialog.getOpenFileName(self, '选择 Python', control.text(), 'Python (python.exe)')[0]
        if path: control.setText(path)

    def read_solver_defaults(self):
        values = {backend: dict(items) for backend, items in self.solver_defaults.items()}
        for key in SOLVER_KEYS['glomap']:
            control = self.default_controls[key]
            values['glomap'][key] = (control.isChecked() if isinstance(control, QCheckBox) else
                                    control.currentData() if isinstance(control, QComboBox) else control.value())
        values['vggt-omega'].update(solver_quality=self.settings_vggt_quality.currentData(),
                                  color=self.settings_vggt_color.isChecked())
        for backend in values:
            options_for_solver(Options(), values, backend)
        return values

    def read_defaults(self, solver_defaults=None):
        values = asdict(self.defaults)
        for key, control in self.default_controls.items():
            if key in SOLVER_KEYS['glomap']: continue
            if isinstance(control, QCheckBox): values[key] = control.isChecked()
            elif isinstance(control, QComboBox): values[key] = control.currentData()
            elif isinstance(control, QLineEdit): values[key] = control.text().strip()
            else: values[key] = control.value()
        options = options_for_solver(Options(**values), solver_defaults or self.read_solver_defaults(), values['backend'])
        if not options.output_root: raise ValueError('默认输出目录不能为空。')
        return options

    def save_preferences(self):
        data = {**self.config, **asdict(self.defaults), 'distribution_root': str(ROOT)}
        data['solver_selection_revision'] = SOLVER_SELECTION_REVISION
        data.pop('log_retention_days', None)
        data['blender_records'] = self.blender_records
        data['solver_defaults'] = self.solver_defaults
        for key in ('python', 'output_root'): data[key] = portable_path(data[key])
        data['backend_label'] = SOLVER_CHOICES[self.defaults.backend]
        data['camera_label'] = '近似针孔（无畸变）' if self.defaults.camera_mode == 'pinhole' else '自动估计畸变（默认）'
        if hasattr(self, 'auto_poweroff'):
            data['auto_poweroff_after_queue'] = self.auto_poweroff.isChecked()
        data['theme_mode'] = self.config.get('theme_mode', self._theme_mode)
        # Background scans/queue actions also save preferences. Do not commit
        # an unfinished settings form through those unrelated operations.
        atomic_write_json(self.settings_path, data)
        self.config = data

    def queue_behavior_changed(self, _state=0):
        """Persist the main-window opt-in without requiring a settings visit."""
        try:
            self.save_preferences()
        except OSError as error:
            self.state_label.setText(f'自动关机设置保存失败：{error}')

    def update_queue_poweroff_label(self, _index=0):
        action = self.config.get('queue_power_action', 'shutdown')
        self.auto_poweroff.setText(f'完成任务后：{power_action_label(action)}')

    def sync_queue_notification_icon(self):
        """Show the Windows notification-area icon only while notifications are enabled."""
        if not hasattr(self, 'queue_notification_icon') or not hasattr(self, 'queue_notifications'):
            return
        if self.queue_notifications.isChecked() and QSystemTrayIcon.isSystemTrayAvailable():
            self.queue_notification_icon.show()
        else:
            self.queue_notification_icon.hide()

    def send_queue_notification(self, message):
        if (not self.queue_notifications.isChecked() or self.auto_poweroff.isChecked() or
                not QSystemTrayIcon.isSystemTrayAvailable()):
            return False
        self.sync_queue_notification_icon()
        self.queue_notification_icon.showMessage(
            APP_NAME, str(message or '队列处理完成'),
            QSystemTrayIcon.MessageIcon.Information, 10000)
        return True

    def perform_queue_power_action(self, action):
        if self.busy or not self.auto_poweroff.isChecked():
            return
        if action != self.config.get('queue_power_action', 'shutdown'):
            return
        try:
            self.save_preferences()
            execute_power_action(action)
        except OSError as error:
            self.auto_poweroff.setChecked(False)
            self.state_label.setText(f'未执行{power_action_label(action)}：{error}')
            self.append_log(f'[队列完成动作] {error}\n')

    def save_settings_clicked(self):
        previous_defaults, previous_config = self.defaults, dict(self.config)
        previous_solver_defaults = self.solver_defaults
        try:
            if (self.ui_background_enabled_control.isChecked() and
                    (not self._saved_settings.get('ui_background_enabled') or
                     self.ui_background_path_control.text().strip() != self._saved_settings.get('ui_background_path'))):
                self.update_ui_background()
                if self.backdrop._pixmap.isNull():
                    raise ValueError(self.backdrop.load_error or '背景图片无法读取。')
            solver_defaults = self.read_solver_defaults()
            self.defaults = self.read_defaults(solver_defaults)
            self.solver_defaults = solver_defaults
            self.config.update(self.settings_values(),
                               auto_poweroff_after_queue=self.auto_poweroff.isChecked())
            self.save_preferences()
            self.tasks.reuse_failed_projects = self.reuse_failed_projects.isChecked()
            self._saved_settings = self.settings_values()
            self.settings_dirty = False
            self.settings_save_button.setEnabled(False); self.settings_revert_button.setEnabled(False)
            self.update_queue_poweroff_label()
            self.sync_queue_notification_icon()
            self.refresh_projects()
            self.check_vggt_assets()
            return True
        except (OSError, ValueError) as error:
            self.defaults, self.config = previous_defaults, previous_config
            self.solver_defaults = previous_solver_defaults
            self.show_error(error)
        return False

    def persist_tasks(self):
        try:
            data = list(self.tasks.snapshot().values())
            for job in data:
                for key in ('python', 'output_root'): job['options'][key] = portable_path(job['options'][key])
                for key in ('project_dir', 'scene_path'):
                    if job.get(key): job[key] = portable_path(job[key])
            atomic_write_json(self.config_dir / 'task-queue.json', data)
        except OSError as error: self.state_label.setText(f'任务记录保存失败：{error}')

    def restore_tasks(self):
        jobs, warnings = restore_jobs(self.config_dir / 'task-queue.json', self.config.get('distribution_root'))
        self.tasks.jobs.update(jobs)
        for warning in warnings:
            self.events.put(dict(type='log', text=f'[任务恢复] {warning}\n'))

    def show_error(self, error): QMessageBox.warning(self, '无法完成操作', str(error))

    def closeEvent(self, event):
        if self.busy:
            QMessageBox.information(self, '任务仍在运行', '请先停止任务，并等待后台进程退出后关闭。'); event.ignore(); return
        if self.update_panel.downloading:
            self.update_panel.cancel_event.set()
            self.update_panel.status.setText('正在取消下载，完成后关闭软件…')
            QTimer.singleShot(250, self.close)
            event.ignore(); return
        self.mark_settings_dirty()
        if self.settings_dirty:
            choice = self.prompt_unsaved_settings('设置页面有未保存的改动，要保存后退出吗？')
            if choice == QMessageBox.StandardButton.Cancel:
                event.ignore(); return
            if choice == QMessageBox.StandardButton.Save and not self.save_settings_clicked():
                event.ignore(); return
            if choice == QMessageBox.StandardButton.Discard:
                self.restore_settings_controls()
        try:
            self.persist_tasks()
            # Save current defaults using the explicit settings action; preserve unfinished form edits.
            self.save_preferences()
        except OSError as error:
            self.show_error(error); event.ignore(); return
        self.poller.stop(); event.accept()


def main():
    parser = argparse.ArgumentParser(description=APP_NAME + ' · Qt workspace')
    parser.add_argument('--check-ui', action='store_true'); parser.add_argument('--smoke-test', type=Path)
    args = parser.parse_args()
    app = QApplication.instance() or QApplication(sys.argv[:1])
    configure_application(app)
    window = MainWindow(); window.show()
    if args.check_ui or args.smoke_test:
        app.processEvents()
        assert window.pages.count() == 3
        if args.smoke_test:
            window.refresh_projects()
            deadline = time.monotonic() + 10
            while window.project_loading and time.monotonic() < deadline:
                app.processEvents(); time.sleep(.01)
            args.smoke_test.parent.mkdir(parents=True, exist_ok=True)
            for index, suffix in ((0, ''), (1, '-settings'), (2, '-about')):
                window.pages.setCurrentIndex(index); window.nav_group.button(index).setChecked(True); app.processEvents()
                window.grab().save(str(args.smoke_test.with_name(args.smoke_test.stem + suffix + '.png')))
        print('QT_UI_PASS', window.width(), window.height(), flush=True)
        window.poller.stop(); window.hide(); return
    sys.exit(app.exec())


def configure_application(app):
    install_input_wheel_guard(app)
    install_chinese_translation(app)
    app._seedom_style_key = None
    app.setApplicationName(APP_NAME); app.setApplicationVersion(APP_VERSION)
    app.setWindowIcon(QIcon(str(ROOT / 'LOGO.ico')))
    # The offscreen test platform has no OS font discovery on Windows.
    if not QFontDatabase.families():
        for name in ('msyh.ttc', 'msyhbd.ttc', 'segoeui.ttf', 'consola.ttf'):
            QFontDatabase.addApplicationFont(str(Path(os.environ.get('WINDIR', 'C:/Windows')) / 'Fonts' / name))
    app.setStyle('Fusion'); app.setFont(QFont('Microsoft YaHei UI', 9)); app.setStyleSheet(STYLE)


if __name__ == '__main__': main()
