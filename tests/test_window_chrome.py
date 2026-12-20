"""Window controls must preserve resize, dialog and safe-close behavior."""
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'app'))
os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
from PySide6.QtCore import Qt, QPoint, QPointF, QEvent, QRect, QSize
from PySide6.QtGui import QMouseEvent, QPixmap, QColor
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QMessageBox
from qt_app import MainWindow, configure_application
from qt_chrome import WindowControl, caption_safe_position
from qt_dialogs import TaskDialog, BlenderDialog
from tracker_core import Options


class ChromeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        configure_application(cls.app)

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(dir=ROOT / 'tests/artifacts')
        self.window = MainWindow(config_dir=self.temp.name, background=False)
        self.window.show(); self.app.processEvents()

    def tearDown(self):
        self.window.poller.stop(); self.window.hide(); self.window.deleteLater()
        self.app.processEvents(); self.temp.cleanup()

    def test_frameless_round_corners_and_only_minimize_close(self):
        w = self.window
        self.assertTrue(w.windowFlags() & Qt.WindowType.FramelessWindowHint)
        self.assertFalse(w.windowFlags() & Qt.WindowType.WindowMaximizeButtonHint)
        self.assertEqual({b.kind for b in w.window_bar.findChildren(WindowControl)}, {'minimize', 'close'})
        self.assertFalse(w.mask().contains(QPoint(0, 0)))
        self.assertTrue(w.mask().contains(w.rect().center()))
        QTest.mouseDClick(w.window_bar, Qt.MouseButton.LeftButton, pos=QPoint(80, 15))
        self.assertFalse(w.isMaximized())
        QTest.mouseClick(w.window_minimize_button, Qt.MouseButton.LeftButton)
        self.assertTrue(w.isMinimized())
        w.showNormal(); self.app.processEvents()
        self.assertTrue(w.isVisible())

    def test_top_bar_direct_drag_moves_window(self):
        w = self.window; w.move(80, 80); start = w.pos()
        bar = w.window_bar; local = QPoint(75, 15); global_start = bar.mapToGlobal(local)
        QTest.mousePress(bar, Qt.MouseButton.LeftButton, pos=local)
        event = QMouseEvent(QEvent.Type.MouseMove, QPointF(local + QPoint(20, 10)),
                            QPointF(global_start + QPoint(20, 10)), Qt.MouseButton.NoButton,
                            Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier)
        self.app.sendEvent(bar, event)
        QTest.mouseRelease(bar, Qt.MouseButton.LeftButton, pos=local)
        self.assertEqual(w.pos(), start + QPoint(20, 10))

    def test_caption_position_uses_work_area_and_negative_monitor_coordinates(self):
        size = QSize(1200, 760)
        self.assertEqual(caption_safe_position(QPoint(100, -200), size, QRect(0, 40, 1920, 1000)), QPoint(100, 48))
        self.assertEqual(caption_safe_position(QPoint(-1700, -300), size, QRect(-1920, 0, 1920, 1080)), QPoint(-1700, 8))
        self.assertEqual(caption_safe_position(QPoint(100, -1400), size, QRect(0, -1080, 1920, 1080)), QPoint(100, -1072))

    def test_drag_to_top_is_clamped_and_can_drag_back_down(self):
        w = self.window; bar = w.window_bar
        area = QRect(0, 32, 1920, 1048)
        screen = type('Screen', (), {'availableGeometry': lambda self: area})()
        w.move(100, 100); self.app.processEvents()
        local = QPoint(100, 20)
        with patch('qt_chrome.drag_screen', return_value=screen):
            QTest.mousePress(bar, Qt.MouseButton.LeftButton, pos=local)
            self.app.sendEvent(bar, QMouseEvent(QEvent.Type.MouseMove, QPointF(local), QPointF(200, 0),
                Qt.MouseButton.NoButton, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier))
            QTest.mouseRelease(bar, Qt.MouseButton.LeftButton, pos=local)
            self.assertEqual(w.y(), 40)
            self.assertIs(w.childAt(bar.mapTo(w, local)), bar)
            QTest.mousePress(bar, Qt.MouseButton.LeftButton, pos=local)
            self.app.sendEvent(bar, QMouseEvent(QEvent.Type.MouseMove, QPointF(local), QPointF(200, 250),
                Qt.MouseButton.NoButton, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier))
            QTest.mouseRelease(bar, Qt.MouseButton.LeftButton, pos=local)
            self.assertGreater(w.y(), 40)

    def test_maximized_window_restores_when_caption_is_dragged_down(self):
        w = self.window; w.resize(1200, 760); w.showMaximized(); self.app.processEvents()
        bar = w.window_bar; local = QPoint(bar.width() // 2, 20)
        start = bar.mapToGlobal(local)
        QTest.mousePress(bar, Qt.MouseButton.LeftButton, pos=local)
        self.app.sendEvent(bar, QMouseEvent(QEvent.Type.MouseMove, QPointF(local), QPointF(start + QPoint(0, 140)),
            Qt.MouseButton.NoButton, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier))
        QTest.mouseRelease(bar, Qt.MouseButton.LeftButton, pos=QPoint(100, 20))
        self.app.processEvents()
        self.assertFalse(w.isMaximized())
        self.assertGreaterEqual(w.y(), w.screen().availableGeometry().top() + 8)
        self.assertGreater(w.width(), 0)

    def test_show_recovers_caption_moved_above_screen(self):
        w = self.window; w.hide()
        area = w.screen().availableGeometry()
        w.move(area.left() + 100, area.top() - 400)
        w.show(); self.app.processEvents(); self.app.processEvents()
        self.assertGreaterEqual(w.y(), area.top() + 8)

    def test_caption_and_controls_are_visible_and_hit_testable(self):
        w = self.window; bar = w.window_bar
        self.assertEqual(bar.caption.text(), w.windowTitle())
        self.assertGreater(bar.caption.fontMetrics().horizontalAdvance(bar.caption.text()), 100)
        self.assertGreater(bar.caption.width(), bar.caption.fontMetrics().horizontalAdvance(bar.caption.text()))
        self.assertIs(w.childAt(bar.mapTo(w, QPoint(150, 20))), bar)
        for control in (w.window_minimize_button, w.window_close_button):
            point = control.mapTo(w, control.rect().center())
            self.assertIs(w.childAt(point), control)
        self.assertFalse(w.findChildren(type(bar), 'windowOutline'))
        # Reset focus must not turn the painted bar into a transparent hole.
        pixels = bar.grab().toImage()
        self.assertGreater(pixels.pixelColor(150, 20).alpha(), 0)

    def test_blurred_wallpaper_keeps_caption_contrast_and_button_hit_targets(self):
        w = self.window
        path = Path(self.temp.name) / 'bright-wallpaper.png'
        pixmap = QPixmap(200, 200); pixmap.fill(QColor('#ff00ff')); pixmap.save(str(path))
        w.ui_background_path_control.setText(str(path))
        w.ui_background_enabled_control.setChecked(True)
        w.ui_background_blur_control.setValue(40)
        w.ui_background_visibility_control.setValue(100)
        w._background_setting_changed()
        for mode, light in (('light', True), ('dark', False)):
            w._select_theme_card(mode); self.app.processEvents()
            screenshot = w.grab().toImage()
            background = screenshot.pixelColor(w.window_bar.mapTo(w, QPoint(700, 20)))
            foreground = w.window_bar.caption.palette().windowText().color()
            def luminance(color):
                components = [value / 12.92 if value <= .04045 else ((value + .055) / 1.055) ** 2.4
                              for value in (color.redF(), color.greenF(), color.blueF())]
                return sum(a * b for a, b in zip(components, (.2126, .7152, .0722)))
            first, second = sorted((luminance(background), luminance(foreground)))
            self.assertGreater((second + .05) / (first + .05), 7)
            self.assertIs(w.childAt(w.window_bar.mapTo(w, QPoint(700, 20))), w.window_bar)
            for control in (w.window_minimize_button, w.window_close_button):
                self.assertIs(w.childAt(control.mapTo(w, control.rect().center())), control)

    def test_edge_resize_preserves_minimum_size_and_tracks_mask(self):
        w = self.window; w.resize(1200, 760); self.app.processEvents()
        grip = next(g for g in w._window_chrome.grips if g.edges == Qt.Edge.RightEdge)
        local = grip.rect().center(); global_start = grip.mapToGlobal(local)
        with patch.object(grip, 'native_resize', return_value=False):
            QTest.mousePress(grip, Qt.MouseButton.LeftButton, pos=local)
            event = QMouseEvent(QEvent.Type.MouseMove, QPointF(local + QPoint(-500, 0)),
                                QPointF(global_start + QPoint(-500, 0)), Qt.MouseButton.NoButton,
                                Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier)
            self.app.sendEvent(grip, event)
            QTest.mouseRelease(grip, Qt.MouseButton.LeftButton, pos=local)
        self.assertEqual(w.width(), w.minimumWidth())
        self.assertEqual(w.mask().boundingRect(), w.rect())

    def test_close_button_keeps_task_guard_and_unsaved_prompt(self):
        w = self.window; w.tasks.running = True
        with patch('qt_app.QMessageBox.information') as prompt:
            w.window_close_button.click()
            prompt.assert_called_once()
        self.assertTrue(w.isVisible()); w.tasks.running = False
        w.settings_overlap.setValue(w.settings_overlap.value() + 1)
        with patch.object(w, 'prompt_unsaved_settings', return_value=QMessageBox.StandardButton.Cancel) as prompt:
            w.window_close_button.click(); prompt.assert_called_once()
        self.assertTrue(w.isVisible())
        with patch.object(w, 'prompt_unsaved_settings', return_value=QMessageBox.StandardButton.Discard):
            w.window_close_button.click()
        self.assertFalse(w.isVisible())

    def test_task_and_export_dialog_have_the_same_close_control(self):
        for dialog in (TaskDialog(self.window, Options()), BlenderDialog(self.window, {})):
            dialog.show(); self.app.processEvents()
            self.assertTrue(dialog.windowFlags() & Qt.WindowType.FramelessWindowHint)
            self.assertTrue(dialog.testAttribute(Qt.WidgetAttribute.WA_TranslucentBackground))
            self.assertFalse(dialog.mask().contains(QPoint(0, 0)))
            self.assertEqual([b.kind for b in dialog.window_bar.findChildren(WindowControl)], ['close'])
            dialog.window_close_button.click()
            self.assertFalse(dialog.isVisible())
            dialog.deleteLater(); self.app.processEvents()

    def test_task_wallpaper_and_blur_do_not_fill_rounded_corners(self):
        path = Path(self.temp.name) / 'dialog-wallpaper.png'
        pixmap = QPixmap(80, 80); pixmap.fill(QColor('#0044ff')); pixmap.save(str(path))
        for dark in (False, True):
            for blur in (0, 40):
                with self.subTest(dark=dark, blur=blur):
                    self.window._select_theme_card('dark' if dark else 'light')
                    dialog = TaskDialog(self.window, Options(), dark_theme=dark, ui_background={
                        'enabled': True, 'path': str(path), 'blur': blur, 'visibility': 100})
                    try:
                        dialog.show(); self.app.processEvents()
                        # Check the rendered alpha as well as the native window
                        # region: composited wallpaper must be round on its own.
                        dialog.clearMask()
                        pixels = dialog.grab().toImage()
                        for point in (QPoint(0, 0), QPoint(dialog.width() - 1, 0),
                                      QPoint(0, dialog.height() - 1),
                                      QPoint(dialog.width() - 1, dialog.height() - 1)):
                            self.assertEqual(pixels.pixelColor(point).alpha(), 0)
                        self.assertEqual(pixels.pixelColor(dialog.rect().center()).alpha(), 255)
                        self.assertEqual(dialog.backdrop.geometry(), dialog.contentsRect())
                        self.assertFalse(dialog.backdrop.mask().contains(QPoint(0, 0)))
                    finally:
                        dialog.done(0); dialog.deleteLater(); self.app.processEvents()


if __name__ == '__main__':
    unittest.main()
