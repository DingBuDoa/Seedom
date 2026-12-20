"""Still-image selection, isolated inference input and persistent Blender plates."""
from dataclasses import asdict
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
from PIL import Image
from tracker_core import Options, Pipeline
from workload import image_info, image_sequence_info, source_signature, describe_workload, resolve_input_paths
from blender_export import project_frame_rate
from blender_sequence import prepare_sequence, clean_solver_cache
from task_storage import restore_jobs
from project_layout import result_report


class InputTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(dir=ROOT / 'tests/artifacts')
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.image = self.root / '单张 123.png'
        Image.new('RGB', (160, 96), '#6080a0').save(self.image)

    def test_metadata_and_sequence_limits_are_backend_specific(self):
        options = Options(backend='vggt-omega', input_type='image', fps=24).validate()
        self.assertEqual(options.fps, 0)
        self.assertEqual(image_info(self.image)['frames'], 1)
        self.assertEqual(describe_workload(self.image, options)['width'], 160)
        self.assertEqual(source_signature(self.image, options)['input_type'], 'image')
        self.assertEqual(project_frame_rate({'input_type': 'image', 'source': str(self.image)}), 30)
        with self.assertRaisesRegex(ValueError, '仅支持 VGGT'):
            Options(backend='glomap', input_type='image').validate()
        self.assertEqual(image_sequence_info(self.root, minimum_frames=1)['frames'], 1)
        with self.assertRaisesRegex(ValueError, '至少需要 3'):
            image_sequence_info(self.root)
        self.image.write_bytes(b'not an image')
        with self.assertRaisesRegex(ValueError, '无法读取图片'):
            image_info(self.image)

    def test_only_selected_image_reaches_worker_and_export_survives_cleanup(self):
        Image.new('RGB', (160, 96)).save(self.root / 'unselected.png')
        options = Options(backend='vggt-omega', input_type='image', use_gpu=False,
                          output_root=str(self.root / 'output'), python=sys.executable)
        from vggt_geometry import ModelWriter
        import numpy as np
        commands = []
        class FakeWorker(Pipeline):
            def command(worker, args, label, **kwargs):
                if label != '04-vggt-omega':
                    return super().command(args, label, **kwargs)
                commands.append(label)
                images, output = map(Path, args)
                self.assertEqual([p.name for p in images.iterdir()], [self.image.name])
                camera = np.column_stack((np.eye(3), np.zeros(3)))
                with ModelWriter(output) as writer:
                    writer.add_frame(self.image.name, camera, (160, 96, (0, 0, 160, 96), (160, 96)),
                        np.array([[100, 0, 80], [0, 100, 48], [0, 0, 1]]),
                        np.tile([0., 0., 2.], (30, 1)), np.full((30, 3), 128, np.uint8),
                        (np.full(30, 80), np.full(30, 48)))
                (output / 'vggt-report.json').write_text(json.dumps({
                    'metrics': {'registered_images': 1, 'points': 30}}))
        pipeline = FakeWorker(options)
        pipeline.defer_cache_cleanup = True
        with patch('vggt_runtime.locate_assets', return_value=(ROOT, ROOT)), \
             patch('vggt_runtime.worker_args', side_effect=lambda o, images, output: [images, output]), \
             patch('tracker_core.get_hardware', return_value={}), \
             patch.object(Pipeline, '_solve_native', side_effect=AssertionError('native solver called')):
            result = pipeline.run(self.image)
        self.assertEqual(commands, ['04-vggt-omega'])
        self.assertEqual(result['metrics']['registered_images'], 1)
        self.assertEqual(result['input_type'], 'image')
        clean_solver_cache(pipeline, result)
        self.assertTrue(self.image.is_file())
        # Real FFmpeg conversion must preserve the original image name in the
        # mapping, even when that name has spaces, Unicode and trailing digits.
        plates, manifest = prepare_sequence(pipeline, result, {'sequence_resolution': 'half'})
        mapping = json.loads(manifest.read_text(encoding='utf-8'))['images']
        self.assertEqual(list(mapping), [self.image.name])
        with Image.open(plates / mapping[self.image.name]) as image:
            self.assertEqual(image.size, (80, 48))
        self.assertTrue(result_report(result).is_file())
        queue = self.root / 'queue.json'
        queue.write_text(json.dumps([dict(id='single', name='单图', path=str(self.image),
            state='完成', options=asdict(options), result=result)]), encoding='utf-8')
        jobs, warnings = restore_jobs(queue)
        self.assertFalse(warnings)
        self.assertEqual(jobs['single']['options']['input_type'], 'image')

    def test_image_sequence_is_explicit_and_video_detection_stays_automatic(self):
        for name in ('0002.png', '0010.png'):
            Image.new('RGB', (160, 96)).save(self.root / name)
        paths, kind = resolve_input_paths([self.image])
        self.assertEqual((paths, kind), ([str(self.image.resolve())], 'image'))
        paths, kind = resolve_input_paths([self.image], image_sequence=True)
        self.assertEqual((paths, kind), ([str(self.root.resolve())], 'image_sequence'))
        paths, kind = resolve_input_paths([self.root])
        self.assertEqual(kind, 'image')
        self.assertEqual(len(paths), 3)
        paths, kind = resolve_input_paths([self.root], image_sequence=True)
        self.assertEqual((paths, kind), ([str(self.root.resolve())], 'image_sequence'))
        video = self.root / 'clip.mov'; video.write_bytes(b'fixture')
        self.assertEqual(resolve_input_paths([video], image_sequence=True)[1], 'video')
        with self.assertRaisesRegex(ValueError, '不要混合选择'):
            resolve_input_paths([self.image, video])

    def test_single_image_keeps_full_field_of_view_without_profile_limit(self):
        import numpy as np
        from vggt_geometry import image_geometry, load_images, original_intrinsics
        from vggt_runtime import worker_args
        Image.new('RGB', (2003, 601)).save(self.image)
        rgb, geometry = load_images([self.image], 0)
        crop, target = image_geometry(2003, 601, 0)
        self.assertEqual(crop, (0, 0, 2003, 601))
        self.assertGreater(target[0], 512)
        self.assertTrue(all(side % 16 == 0 for side in target))
        self.assertEqual(rgb.shape[1:3], (target[1], target[0]))
        params = np.array([[1000., 0, target[0] / 2], [0, 500, target[1] / 2], [0, 0, 1]])
        width, height, intrinsics = original_intrinsics(params, geometry[0])
        self.assertEqual((width, height), (2003, 601))
        np.testing.assert_allclose(intrinsics[2:], [2003 / 2, 601 / 2])
        with patch('vggt_runtime.locate_assets', return_value=(ROOT, ROOT)):
            for quality in ('fast', 'balanced', 'high'):
                args = worker_args(Options(input_type='image', solver_quality=quality), self.root, self.root / 'model')
                self.assertEqual(args[args.index('--resolution') + 1], '0')

    def test_original_resolution_oom_stops_without_profile_fallback(self):
        import io
        import torch
        from types import SimpleNamespace
        from vggt_worker import run
        class Model:
            def __init__(self, **kwargs): pass
            def load_state_dict(self, *a, **kw): pass
            def eval(self): return self
            def to(self, *a): return self
        args = SimpleNamespace(source=str(ROOT), checkpoint='fixture', images=str(self.root),
            output=str(self.root / 'model'), device='cpu', window=8, resolution=0, color=1)
        with patch.dict(sys.modules, {'vggt_omega.models': SimpleNamespace(VGGTOmega=Model)}), \
             patch('torch.load', return_value={}), \
             patch('vggt_worker.infer', side_effect=torch.OutOfMemoryError('fixture')) as infer, \
             patch('sys.stdout', io.StringIO()):
            with self.assertRaisesRegex(RuntimeError, '未降低分辨率'):
                run(args)
        self.assertEqual(infer.call_count, 1)
        self.assertEqual(args.resolution, 0)


class DialogTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from PySide6.QtWidgets import QApplication
        from qt_app import configure_application
        cls.app = QApplication.instance() or QApplication([])
        configure_application(cls.app)

    def test_file_picker_and_dropping_still_use_static_preview_and_accept(self):
        from qt_dialogs import TaskDialog
        with tempfile.TemporaryDirectory(dir=ROOT / 'tests/artifacts') as tmp:
            path = Path(tmp).resolve() / '静态图.PNG'
            Image.new('RGB', (300, 100)).save(path)
            dialog = TaskDialog(None, Options(backend='glomap'))
            try:
                dialog.show(); self.app.processEvents()
                with patch('qt_dialogs.choose_media_files', return_value=([str(path)], False)):
                    dialog.browse()
                self.assertFalse(hasattr(dialog, 'input_mode'))
                self.assertEqual(dialog.input_type, 'image')
                self.assertEqual(dialog.backend.currentData(), 'vggt-omega')
                with patch('qt_dialogs.video_info', side_effect=AssertionError('image probed as video')):
                    dialog.probe()
                    deadline = time.monotonic() + 5
                    while dialog.probing:
                        self.app.processEvents(); dialog.receive()
                        if time.monotonic() > deadline:
                            self.fail('image metadata timed out')
                        time.sleep(.01)
                self.assertIsNotNone(dialog.preview_image)
                self.assertFalse(dialog.preview_still.isHidden())
                self.assertTrue(dialog.preview_play.isHidden())
                self.assertTrue(dialog.preview_seek.isHidden())
                self.assertFalse(dialog.rate.isEnabled())
                self.assertTrue(dialog.quality.isHidden())
                self.assertEqual(dialog.sequence.text(), '导出背景图片')
                dialog.debounce.stop()
                with patch.object(Pipeline, 'preflight'):
                    dialog.accept_task()
                self.assertIsNotNone(dialog.result_data, dialog.error.text())
                self.assertEqual(dialog.result_data['options'].input_type, 'image')
                self.assertEqual(dialog.result_data['options'].fps, 0)
            finally:
                dialog.done(0); dialog.deleteLater(); self.app.processEvents()

    def test_sequence_checkbox_on_import_builds_one_sequence_and_can_be_unchecked(self):
        from qt_dialogs import TaskDialog, MediaImportDialog
        with tempfile.TemporaryDirectory(dir=ROOT / 'tests/artifacts') as tmp:
            folder = Path(tmp).resolve()
            for name in ('0001.png', '0002.png', '0010.png'):
                Image.new('RGB', (160, 96)).save(folder / name)
            chooser = MediaImportDialog(None, str(folder), sequence=True)
            self.assertTrue(chooser.image_sequence.isChecked())
            self.assertEqual(chooser.image_sequence.text(), '图像序列')
            chooser.deleteLater()
            dialog = TaskDialog(None, Options(backend='glomap'))
            try:
                with patch('qt_dialogs.choose_media_files', return_value=([str(folder / '0001.png')], True)):
                    dialog.browse()
                self.assertTrue(dialog.image_sequence_input.isChecked())
                self.assertEqual(dialog.input_type, 'image_sequence')
                self.assertEqual(dialog.paths(), [str(folder)])
                self.assertEqual(dialog.backend.currentData(), 'glomap')
                dialog.image_sequence_input.setChecked(False)
                self.assertEqual(dialog.input_type, 'image')
                self.assertEqual(dialog.paths(), [str(folder / '0001.png')])
                self.assertEqual(dialog.backend.currentData(), 'vggt-omega')
            finally:
                dialog.done(0); dialog.deleteLater(); self.app.processEvents()


if __name__ == '__main__':
    unittest.main()
