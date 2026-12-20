"""Settings commit boundaries, independent solver defaults and small-window UX."""
import json
import os
from pathlib import Path
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'app'))
os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
from PySide6.QtCore import QPoint
from PySide6.QtWidgets import QApplication, QDialog, QScrollArea, QWidget
from PySide6.QtGui import QColor, QPixmap
from qt_app import MainWindow, configure_application
from qt_dialogs import TaskDialog
from qt_background import BackdropWidget
from solver_preferences import load_solver_defaults, options_for_solver
from tracker_core import Options, Pipeline


class SettingsTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        configure_application(cls.app)

    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(dir=ROOT / 'tests/artifacts')
        self.directory = Path(self.temporary.name)
        self.window = MainWindow(config_dir=self.directory, background=False)
        self.window.show(); self.app.processEvents()
        self.window._select_theme_card('light', mark_dirty=False)
        self.window._saved_settings = self.window.settings_values()

    def tearDown(self):
        self.window.poller.stop(); self.window.hide(); self.window.deleteLater()
        self.app.processEvents(); self.temporary.cleanup()

    def wallpaper(self):
        path = self.directory / 'wallpaper.png'
        image = QPixmap(300, 150); image.fill(QColor('#257fbd')); image.save(str(path))
        self.window.ui_background_path_control.setText(str(path))
        self.window.ui_background_enabled_control.setChecked(True)
        return path

    def test_settings_frosted_surface_is_square_and_footer_is_attached(self):
        w = self.window
        self.wallpaper(); w._background_setting_changed(); w.pages.setCurrentIndex(1)
        self.app.processEvents()
        footer = w.findChild(QWidget, 'settingsFooter')
        self.assertEqual(footer.geometry().top(), w.settings_tabs.geometry().bottom() + 1)
        style = self.app.styleSheet()
        self.assertIn('QMainWindow#mainWindow QWidget#settingsFooter { background: rgba(255, 255, 255, 190);', style)
        self.assertIn('QMainWindow#mainWindow QWidget#settingsScrollViewport { background: transparent; }', style)
        self.assertNotIn('QMainWindow#mainWindow QTabWidget#settingsTabs QTabBar { background:', style)
        self.assertIn('QMainWindow#mainWindow QTabWidget#settingsTabs::pane { background: rgba(255, 255, 255, 190);', style)
        self.assertIn('QMainWindow#mainWindow QScrollArea#settingsTabScroll QGroupBox { background: transparent; }', style)
        self.assertIn('QMainWindow#mainWindow QTabWidget#settingsTabs QTabBar::tab:hover', style)
        self.assertIn('QMainWindow#mainWindow QTabWidget#settingsTabs QTabBar::tab:selected', style)
        self.assertIn('border-radius: 0;', style)
        self.assertFalse(hasattr(w, 'settings_note'))
        w._select_theme_card('dark', mark_dirty=False); self.app.processEvents()
        style = self.app.styleSheet()
        self.assertIn('QMainWindow#mainWindow QWidget#settingsFooter { background: rgba(37, 43, 53, 190);', style)
        w._select_theme_card('light', mark_dirty=False)

    def test_settings_surface_matches_home_rendering_across_tabs_and_themes(self):
        w = self.window
        self.wallpaper()
        # A strong, flat wallpaper makes a missing foreground layer measurable
        # without depending on stylesheet text or a particular photo.
        w.ui_background_visibility_control.setValue(90)
        for theme in ('light', 'dark'):
            w._select_theme_card(theme, mark_dirty=False)
            for enabled in (True, False):
                w.ui_background_enabled_control.setChecked(enabled)
                w._saved_settings = w.settings_values()
                w.pages.setCurrentIndex(0); self.app.processEvents()
                home = w.grab().toImage().pixelColor(w.pages.widget(0).mapTo(w, QPoint(10, 10)))
                surface = home if enabled else QColor('#f4f5f7' if theme == 'light' else '#171a21')
                w.pages.setCurrentIndex(1)
                for index in range(w.settings_tabs.count()):
                    with self.subTest(theme=theme, wallpaper=enabled, tab=index):
                        w.settings_tabs.setCurrentIndex(index); self.app.processEvents()
                        rendered = w.grab().toImage()
                        page = w.pages.widget(1)
                        self.assertEqual(rendered.pixelColor(page.mapTo(w, QPoint(10, 10))), surface)
                        tab = w.settings_tabs.currentWidget()
                        scroll = tab if isinstance(tab, QScrollArea) else tab.findChild(QScrollArea)
                        color = rendered.pixelColor(scroll.viewport().mapTo(w, QPoint(10, 2)))
                        footer = w.findChild(QWidget, 'settingsFooter')
                        content = rendered.pixelColor(footer.mapTo(w, QPoint(10, 10)))
                        self.assertLessEqual(max(abs(a - b) for a, b in zip(color.getRgb(), content.getRgb())), 2)
                        bar = w.settings_tabs.tabBar()
                        selected = rendered.pixelColor(bar.mapTo(w, bar.tabRect(index).topLeft() + QPoint(10, 10)))
                        self.assertLessEqual(max(abs(a - b) for a, b in zip(selected.getRgb(), content.getRgb())), 2)

    def test_glomap_zoom_and_vggt_defaults_save_independently(self):
        w = self.window
        w.smart_lens_default.setChecked(True)
        w.settings_overlap.setValue(31)
        w.settings_color.setChecked(False)
        w.settings_vggt_quality.setCurrentIndex(w.settings_vggt_quality.findData('fast'))
        self.assertTrue(w.save_settings_clicked())
        saved = json.loads(w.settings_path.read_text(encoding='utf-8'))
        self.assertTrue(saved['solver_defaults']['glomap']['smart_lens'])
        self.assertEqual(saved['solver_defaults']['glomap']['overlap'], 31)
        self.assertFalse(w.defaults.smart_lens)
        self.assertEqual(w.defaults.overlap, 15)
        self.assertEqual(w.defaults.solver_quality, 'fast')
        self.assertTrue(w.defaults.color)
        restored = load_solver_defaults(saved)
        glomap = options_for_solver(w.defaults, restored, 'glomap')
        self.assertTrue(glomap.smart_lens); self.assertEqual(glomap.overlap, 31)
        self.assertFalse(glomap.color)
        self.assertEqual(glomap.solver_quality, 'balanced')

    def test_task_switch_uses_saved_glomap_defaults_without_changing_vggt(self):
        w = self.window
        w.smart_lens_default.setChecked(True); w.settings_overlap.setValue(27)
        self.assertTrue(w.save_settings_clicked())
        dialog = TaskDialog(w, w.defaults, solver_defaults=w.solver_defaults)
        dialog.show(); self.app.processEvents()
        dialog.backend.setCurrentIndex(dialog.backend.findData('glomap'))
        self.assertTrue(dialog.smart_lens.isChecked())
        dialog.backend.setCurrentIndex(dialog.backend.findData('vggt-omega'))
        self.assertFalse(dialog.smart_lens.isChecked())
        self.assertEqual(w.solver_defaults['glomap']['overlap'], 27)
        dialog.reject(); dialog.deleteLater(); self.app.processEvents()

    def test_theme_save_is_independent_from_missing_model(self):
        w = self.window; w.theme_card_dark.click()
        with patch('vggt_runtime.locate_assets', side_effect=FileNotFoundError('missing model')) as preflight:
            self.assertTrue(w.save_settings_clicked())
            preflight.assert_not_called()
        self.assertEqual(json.loads(w.settings_path.read_text(encoding='utf-8'))['theme_mode'], 'dark')

    def test_unsaved_power_action_cannot_change_queue_completion(self):
        w = self.window
        self.assertTrue(w.save_settings_clicked())
        w.auto_poweroff.setChecked(True)
        w.power_action.setCurrentIndex(w.power_action.findData('sleep'))
        self.assertIn('关机', w.auto_poweroff.text())
        callbacks = []
        with patch.object(w, 'refresh_projects'), patch.object(w, 'schedule_estimate'), \
                patch.object(w, 'send_queue_notification') as notify, \
                patch('qt_app.QTimer.singleShot', side_effect=lambda ms, callback: callbacks.append((ms, callback))):
            w.events.put(dict(type='finished', completed=True, text='queue complete')); w.poll()
            notify.assert_not_called()
        with patch('qt_app.execute_power_action') as execute:
            for ms, callback in callbacks:
                if ms == 800: callback()
            execute.assert_called_once_with('shutdown')
        self.assertTrue(w.save_settings_clicked())
        self.assertIn('休眠', w.auto_poweroff.text())
        with patch('qt_app.execute_power_action') as execute:
            w.perform_queue_power_action('shutdown')
            execute.assert_not_called()

    def test_queue_notification_settings_persist_and_only_fire_without_power_action(self):
        w = self.window
        self.assertTrue(w.queue_notifications.isChecked())
        w.queue_notifications.setChecked(False)
        self.assertTrue(w.settings_dirty)
        self.assertTrue(w.save_settings_clicked())
        self.assertFalse(json.loads(w.settings_path.read_text(encoding='utf-8'))['queue_notifications'])
        w.restore_settings_controls()
        self.assertFalse(w.queue_notifications.isChecked())

        w.queue_notifications.setChecked(True)
        w.auto_poweroff.setChecked(False)
        with patch.object(w, 'refresh_projects'), patch.object(w, 'schedule_estimate'), \
                patch.object(w, 'send_queue_notification') as notify:
            w.events.put(dict(type='finished', completed=False, text='queue stopped')); w.poll()
            notify.assert_not_called()
            w.events.put(dict(type='finished', completed=True, text='queue complete')); w.poll()
            notify.assert_called_once_with('queue complete')

    def test_blender_save_failure_rolls_back_records_and_selected_path(self):
        w = self.window
        old = {'path': 'C:/old/blender.exe', 'version': 'Blender old'}
        new = {'path': 'C:/new/blender.exe', 'version': 'Blender new'}
        w.commit_blender_records([old], old['path'])
        before = dict(w.config)
        w.blender_pending.put(('manual', new))
        with patch.object(w, 'save_preferences', side_effect=OSError('disk full')), patch.object(w, 'show_error'):
            w.poll()
        self.assertEqual(w.blender_records, [old]); self.assertEqual(w.config, before)

    def test_background_adjustments_reuse_image_without_global_style_reset(self):
        w = self.window; path = self.wallpaper()
        with patch('qt_background.QPixmap', wraps=QPixmap) as images, \
                patch.object(self.app, 'setStyleSheet', wraps=self.app.setStyleSheet) as styles:
            w.ui_background_blur_control.setValue(8)
            w.ui_background_visibility_control.setValue(42)
            w.ui_background_mode_control.setCurrentIndex(w.ui_background_mode_control.findData('fit'))
            self.assertFalse(any(call.args and call.args[0] == str(path) for call in images.call_args_list))
            styles.assert_not_called()
        self.assertEqual(w.backdrop.blur_effect.blurRadius(), 8)
        self.assertIn('settingsScrollViewport', self.app.styleSheet())

    def test_bad_background_has_feedback_and_cannot_be_newly_saved(self):
        w = self.window; path = self.directory / 'broken.png'; path.write_bytes(b'bad image')
        w.ui_background_path_control.setText(str(path)); w.ui_background_enabled_control.setChecked(True)
        self.assertFalse(w.ui_background_status.isHidden())
        self.assertIn('不可用', w.ui_background_status.text())
        self.assertTrue(w.backdrop.isHidden())
        with patch.object(w, 'show_error'):
            self.assertFalse(w.save_settings_clicked())
        self.assertTrue(w.settings_dirty)

    def test_save_footer_and_tabs_remain_visible_in_small_window(self):
        w = self.window; w.resize(1020, 680); w.nav_group.button(1).click()
        for index in range(4):
            w.settings_tabs.setCurrentIndex(index); self.app.processEvents()
            save = w.settings_save_button
            point = save.mapTo(w.pages.widget(1), save.rect().center())
            self.assertTrue(w.pages.widget(1).rect().contains(point))
            self.assertTrue(save.isVisible())
            self.assertFalse(save.isEnabled())
        w.settings_overlap.setValue(w.settings_overlap.value() + 1)
        self.assertTrue(w.settings_save_button.isEnabled())
        w.settings_revert_button.click(); self.app.processEvents()
        self.assertFalse(w.settings_save_button.isEnabled())

    def test_theme_cards_have_names_and_one_selection(self):
        w = self.window; w.theme_card_dark.click()
        self.assertTrue(w.theme_card_dark.isChecked())
        self.assertFalse(w.theme_card_auto.isChecked())
        self.assertEqual(w.theme_card_dark.accessibleName(), '夜间')


if __name__ == '__main__':
    unittest.main()
