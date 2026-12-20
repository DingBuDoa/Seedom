"""Media picker localization, navigation, selection and opt-in thumbnails."""
import os
from pathlib import Path
import sys
import tempfile
import time
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'app'))
os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
from PIL import Image
from PySide6.QtCore import Qt, QSize, QPoint
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QFileDialog, QDialogButtonBox, QLineEdit, QTreeView, QComboBox
from qt_app import configure_application
from qt_media_import import MediaImportDialog
from qt_style import style_for_theme, apply_palette_and_titlebars
from qt_thumbnails import read_thumbnail


class PickerTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        configure_application(cls.app)

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(dir=ROOT / 'tests/artifacts')
        self.addCleanup(self.temp.cleanup)
        self.folder = Path(self.temp.name).resolve()
        self.photo = self.folder / '中文素材 0001.png'
        Image.new('RGB', (640, 360), '#1177cc').save(self.photo)
        (self.folder / 'subfolder').mkdir()
        self.dialog = MediaImportDialog(None, str(self.folder), sequence=True)
        self.dialog.show(); self.app.processEvents()

    def tearDown(self):
        self.dialog.reject(); self.dialog.deleteLater(); self.app.processEvents()
        self.app.setStyleSheet(style_for_theme('light'))
        apply_palette_and_titlebars(self.app, 'light')

    def wait_for(self, predicate):
        deadline = time.monotonic() + 8
        while not predicate():
            if time.monotonic() >= deadline:
                self.fail('picker operation timed out')
            self.app.processEvents(); time.sleep(.01)

    def test_styles_chinese_labels_and_controls_in_both_themes(self):
        d = self.dialog
        for theme in ('light', 'dark'):
            self.app.setStyleSheet(style_for_theme(theme)); apply_palette_and_titlebars(self.app, theme)
            self.app.processEvents()
            self.assertTrue(d.windowFlags() & Qt.WindowType.FramelessWindowHint)
            self.assertFalse(d.mask().contains(QPoint(0, 0)))
            self.assertEqual(d.window_bar.caption.text(), '导入素材')
            expected = ['后退', '前进', '上一级文件夹', '新建文件夹',
                        '缩略图视图；点击右侧箭头选择大小', '详细列表']
            self.assertEqual([b.toolTip() for b in d.navigation_buttons.values()], expected)
            for control in d.navigation_buttons.values():
                self.assertGreaterEqual(control.width(), 40)
                self.assertGreaterEqual(control.height(), 36)
                self.assertGreaterEqual(control.iconSize().width(), 20)
            tree = d.findChild(QTreeView, 'treeView')
            self.assertEqual(tree.model().headerData(0, Qt.Orientation.Horizontal), '名称')
            self.assertEqual(tree.model().headerData(2, Qt.Orientation.Horizontal), '类型')
            combo = d.findChild(QComboBox, 'fileTypeCombo')
            self.assertEqual(combo.currentText(), '视频与图片')
            self.assertEqual(d.image_sequence.text(), '图像序列')

    def test_thumbnail_sizes_are_explicit_and_can_return_to_details(self):
        d = self.dialog
        self.assertEqual(d.viewMode(), QFileDialog.ViewMode.Detail)
        self.assertFalse(d.media_model.large_icons)
        self.assertFalse(d.thumbnail_loader.cache)
        d.navigation_buttons['listModeButton'].click()
        self.assertTrue(d.media_model.large_icons)
        self.wait_for(lambda: bool(d.thumbnail_loader.cache))
        cached_icons = [entry[0] for entry in d.thumbnail_loader.cache.values()]
        self.assertTrue(any(icon is not None and not icon.isNull() for icon in cached_icons))
        self.assertLessEqual(len(d.thumbnail_loader.active), 2)
        for action in d.thumbnail_actions.actions():
            action.trigger(); self.app.processEvents()
            self.assertEqual(d.icon_view.iconSize().width(), action.data())
            self.assertTrue(action.isChecked())
        d.navigation_buttons['detailModeButton'].click(); self.app.processEvents()
        self.assertEqual(d.viewMode(), QFileDialog.ViewMode.Detail)
        self.assertFalse(d.media_model.large_icons)
        d.reject()
        self.assertTrue(d.thumbnail_loader.stopped.is_set())

    def test_native_navigation_and_selection_survive_layout_changes(self):
        d = self.dialog
        sub = self.folder / 'subfolder'
        d.setDirectory(str(sub)); self.app.processEvents()
        self.wait_for(lambda: d.navigation_buttons['toParentButton'].isEnabled())
        d.navigation_buttons['toParentButton'].click(); self.app.processEvents()
        self.assertEqual(Path(d.directory().absolutePath()).resolve(), self.folder)
        tree = d.findChild(QTreeView, 'treeView')
        index = d.media_model.mapFromSource(d.media_model.sourceModel().index(str(self.photo)))
        self.wait_for(lambda: tree.visualRect(index).isValid())
        QTest.mouseClick(tree.viewport(), Qt.MouseButton.LeftButton, pos=tree.visualRect(index).center())
        self.app.processEvents()
        buttons = d.findChild(QDialogButtonBox, 'buttonBox')
        accept = buttons.button(QDialogButtonBox.StandardButton.Open)
        self.assertIsNotNone(accept)
        self.wait_for(accept.isEnabled)
        self.assertEqual(accept.text(), '导入')
        self.assertEqual(accept.objectName(), 'primary')
        accept.click()
        self.assertEqual(d.result(), QFileDialog.DialogCode.Accepted)
        self.assertEqual([Path(p).resolve() for p in d.selectedFiles()], [self.photo])
        self.assertTrue(d.image_sequence.isChecked())

    def test_image_and_video_thumbnails_are_small_and_create_no_proxy_files(self):
        from tracker_core import Pipeline, Options, find_binary
        image = read_thumbnail(str(self.photo), QSize(160, 112))
        self.assertFalse(image.isNull())
        self.assertLessEqual(image.width(), 160); self.assertLessEqual(image.height(), 112)
        video = self.folder / 'video-test.mkv'
        pipeline = Pipeline(Options(use_gpu=False))
        pipeline.log_dir = self.folder / 'log'; pipeline.log_dir.mkdir()
        pipeline.command([find_binary('03 FFMPEG', 'ffmpeg.exe'), '-hide_banner', '-loglevel', 'error',
            '-f', 'lavfi', '-i', 'color=c=blue:s=320x180:r=1:d=1', '-c:v', 'ffv1', video], 'fixture')
        before = set(self.folder.iterdir())
        preview = read_thumbnail(str(video), QSize(160, 112))
        self.assertFalse(preview.isNull())
        self.assertLessEqual(preview.width(), 160); self.assertLessEqual(preview.height(), 112)
        self.assertEqual(set(self.folder.iterdir()), before)


if __name__ == '__main__':
    unittest.main()
