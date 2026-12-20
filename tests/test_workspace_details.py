"""Collapsed details preserve list space; one bar keeps both progress values."""
import os
import json
from pathlib import Path
import sys
import tempfile
import time
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'app'))
os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
from PySide6.QtCore import Qt, QCoreApplication, QEvent, QPoint, QRect
from PySide6.QtGui import QColor, QPixmap
from PySide6.QtWidgets import QApplication, QProgressBar
from PySide6.QtTest import QTest
from qt_app import MainWindow, configure_application
from qt_task_progress import TaskProgressBar
from qt_style import theme_color
from tracker_core import Options


class WorkspaceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        configure_application(cls.app)

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(dir=ROOT / 'tests/artifacts')
        self.window = MainWindow(config_dir=self.temp.name, background=False)
        self.window.resize(1360, 820); self.window.show(); self.app.processEvents()

    def tearDown(self):
        self.window.tasks.running = False
        self.window.poller.stop(); self.window.hide(); self.window.deleteLater()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        self.temp.cleanup()

    def test_details_default_closed_release_list_space_and_keep_selection(self):
        w = self.window
        for i in range(12):
            w.tasks.add(f'clip-{i}.mp4', Options(), f'任务 {i}')
        w.rebuild_rows(); w.table.selectRow(0); self.app.processEvents()
        self.assertFalse(w.details_expanded)
        self.assertTrue(w.details_scroll.isHidden())
        self.assertEqual(w.detail_panel.height(), 44)
        self.assertIn('任务 0', w.collapsed_detail_name.text())
        for control in (w.edit_button, w.result_button, w.blend_button, w.remove_button):
            self.assertTrue(control.isVisible())
        self.assertTrue(w.edit_button.isEnabled())
        self.assertTrue(w.remove_button.isEnabled())
        closed_height = w.table.viewport().height()
        QTest.mouseClick(w.details_toggle, Qt.MouseButton.LeftButton); self.app.processEvents()
        self.assertTrue(w.details_expanded)
        self.assertGreater(w.details_scroll.height(), 100)
        self.assertLess(w.table.viewport().height(), closed_height - 100)
        w.table.selectRow(1); self.app.processEvents()
        self.assertIn('任务 1', w.detail_title.text())
        QTest.mouseClick(w.details_toggle, Qt.MouseButton.LeftButton); self.app.processEvents()
        self.assertEqual(w.table.viewport().height(), closed_height)
        self.assertEqual(w.selected()['name'], '任务 1')
        w.grab().save(str(ROOT / 'tests/artifacts/workspace-details-collapsed.png'))

    def test_expanded_state_is_persisted_and_small_windows_scroll_details(self):
        w = self.window
        w.set_details_expanded(True)
        w.resize(1020, 680); self.app.processEvents()
        self.assertLessEqual(w.detail_panel.geometry().bottom(), w.workspace_split.height())
        self.assertGreater(w.table.viewport().height(), 80)
        self.assertFalse(w.details_scroll.isHidden())
        for expanded in (False, True):
            w.set_details_expanded(expanded); self.app.processEvents()
            bar = w.details_toggle.parentWidget()
            for control in (w.edit_button, w.result_button, w.blend_button, w.remove_button):
                self.assertTrue(control.isVisible())
                self.assertTrue(bar.rect().contains(QRect(control.mapTo(bar, QPoint()), control.size())))
        w.save_preferences()
        other = MainWindow(config_dir=self.temp.name, background=False)
        try:
            other.show(); self.app.processEvents()
            self.assertTrue(other.details_expanded)
        finally:
            other.poller.stop(); other.hide(); other.deleteLater()
            QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)

    def test_creation_date_is_default_sort_and_each_sort_choice_persists(self):
        w = self.window
        first = w.tasks.add('first.mp4', Options(), '较早任务')
        second = w.tasks.add('second.mp4', Options(), '最新任务')
        w.tasks.jobs[first]['created_at'] = '2026-12-18T10:00:00'
        w.tasks.jobs[second]['created_at'] = '2026-12-19T10:00:00'
        w.rebuild_rows(); self.app.processEvents()
        header = w.table.horizontalHeader()
        self.assertEqual(header.sortIndicatorSection(), 4)
        self.assertEqual(header.sortIndicatorOrder(), Qt.SortOrder.DescendingOrder)
        self.assertEqual(w.proxy.index(0, 0).data(Qt.ItemDataRole.UserRole)['id'], second)
        w.table.sortByColumn(0, Qt.SortOrder.AscendingOrder); self.app.processEvents()
        saved = json.loads(Path(w.settings_path).read_text(encoding='utf-8'))
        self.assertEqual((saved['task_sort_column'], saved['task_sort_order']),
                         (0, Qt.SortOrder.AscendingOrder.value))
        w.table.sortByColumn(-1, Qt.SortOrder.AscendingOrder); self.app.processEvents()
        saved = json.loads(Path(w.settings_path).read_text(encoding='utf-8'))
        self.assertEqual((saved['task_sort_column'], saved['task_sort_order']),
                         (-1, Qt.SortOrder.AscendingOrder.value))
        other = MainWindow(config_dir=self.temp.name, background=False)
        try:
            self.assertEqual(other.table.horizontalHeader().sortIndicatorSection(), -1)
        finally:
            other.poller.stop(); other.hide(); other.deleteLater()
            QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)

    def test_one_progress_track_shows_both_values_and_stops_unknown_animation(self):
        w = self.window
        self.assertFalse(hasattr(w, 'phase_progress'))
        self.assertIsInstance(w.progress, TaskProgressBar)
        area = w.progress.parentWidget()
        self.assertEqual(len(area.findChildren(QProgressBar)), 1)
        w.progress.setRange(0, 1000); w.progress.setValue(600)
        w.progress.set_phase_progress(.2); self.app.processEvents()
        pixels = w.progress.grab().toImage()
        self.assertEqual(pixels.pixelColor(15, 1).name(), '#b7d0ff')
        self.assertEqual(pixels.pixelColor(15, 6).name(), theme_color('#2f6bff'))
        self.assertEqual(w.progress.value(), 600)
        self.assertEqual(w.progress.phase_fraction, .2)
        w._select_theme_card('dark'); self.app.processEvents()
        pixels = w.progress.grab().toImage()
        self.assertNotEqual(pixels.pixelColor(15, 1), pixels.pixelColor(15, 6))
        self.assertEqual(pixels.pixelColor(15, 1).name(), '#b7d0ff')
        w.progress.set_phase_progress(None)
        self.assertTrue(w.progress.animation.isActive())
        w.progress.hide()
        self.assertFalse(w.progress.animation.isActive())

    def test_task_list_uses_frosted_wallpaper_surface_in_both_themes(self):
        w = self.window
        wallpaper = Path(self.temp.name) / 'table-wallpaper.png'
        image = QPixmap(320, 180); image.fill(QColor('#4f9948')); image.save(str(wallpaper))
        w.ui_background_path_control.setText(str(wallpaper))
        w.ui_background_enabled_control.setChecked(True)
        w.ui_background_blur_control.setValue(18)
        w._background_setting_changed()
        w.tasks.add('frosted.mp4', Options(), '磨砂列表')
        w.rebuild_rows(); w.table.selectRow(0); self.app.processEvents()
        self.assertFalse(w.backdrop.isHidden())
        self.assertEqual(w.backdrop.blur_effect.blurRadius(), 18)
        for mode, panel_alpha in (('light', 156), ('dark', 156)):
            w._select_theme_card(mode); self.app.processEvents()
            style = self.app.styleSheet()
            self.assertIn(f'QMainWindow#mainWindow QWidget#taskWorkspaceArea {{ background: rgba(', style)
            self.assertIn(f'rgba({"255, 255, 255" if mode == "light" else "37, 43, 53"}, {panel_alpha})', style)
            area_style = style[style.index('QMainWindow#mainWindow QWidget#taskWorkspaceArea {'):]
            self.assertIn('border-radius: 0;', area_style)
            self.assertIn('QMainWindow#mainWindow QTableView { background: transparent; }', style)
            w.grab().save(str(ROOT / 'tests/artifacts' / f'table-frosted-{mode}.png'))
        w._select_theme_card('light', mark_dirty=False)
        w.progress.show(); w.progress.clear_phase_progress()
        self.assertFalse(w.progress.animation.isActive())

    def test_automatic_blender_progress_does_not_reset_total_to_phase_percent(self):
        w = self.window
        iid = w.tasks.add('sample.mp4', Options(), '导出进度')
        w.tasks.running = True
        from task_progress import TaskProgress
        progress = {}
        tracker = TaskProgress(Options(), lambda kind, **data: progress.update(data), blender=True)
        tracker.begin('blender', current=0, total=100)
        w.active_progress = {**progress, 'steps': 10}
        w.progress.setRange(0, 1000); w.progress.setValue(900)
        w.events.put(dict(type='blender_progress', iid=iid, text='正在保存', percent=20))
        w.poll()
        self.assertEqual(w.progress.value(), 920)
        self.assertEqual(w.progress.phase_fraction, .2)


if __name__ == '__main__':
    unittest.main()
