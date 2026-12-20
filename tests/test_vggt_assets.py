"""Asset discovery and launcher arguments without loading neural weights."""
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'app'))
import vggt_runtime as runtime
from tracker_core import Options


class AssetTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(dir=ROOT / 'tests/artifacts')
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name) / 'workspace/src/Seedom'
        self.config = self.root / 'config'; self.config.mkdir(parents=True)
        self.runtime = self.root / 'runtime'
        self.source = self.runtime / 'vggt-omega'
        entry = self.source / 'vggt_omega/models/vggt_omega.py'
        entry.parent.mkdir(parents=True); entry.write_text('# fixture')
        self.default_weights = self.runtime / 'models/VGGT-Omega'
        self.weights(self.default_weights)
        for name, value in (('ROOT', self.root), ('CONFIG', self.config),
                            ('RUNTIME', self.runtime), ('CHECKPOINT_BYTES', 4)):
            handle = patch.object(runtime, name, value)
            handle.start(); self.addCleanup(handle.stop)
        environment = patch.dict(os.environ, {'SEEDOM_VGGT_SOURCE': '', 'SEEDOM_VGGT_CHECKPOINT': ''})
        environment.start(); self.addCleanup(environment.stop)

    def weights(self, folder, data=b'1234'):
        folder.mkdir(parents=True, exist_ok=True)
        path = folder / runtime.CHECKPOINT_NAME; path.write_bytes(data)
        return path

    def save(self, **values):
        (self.config / 'settings.json').write_text(json.dumps(values), encoding='utf-8')

    def test_automatic_discovery_and_shared_runtime_locator(self):
        report = runtime.inspect_assets()
        self.assertTrue(report['ready'])
        self.assertEqual(report['checkpoint_origin'], '自动查找')
        self.assertEqual(runtime.locate_assets(), (self.source.resolve(),
            (self.default_weights / runtime.CHECKPOINT_NAME).resolve()))

    def test_saved_directory_overrides_environment_and_reaches_worker(self):
        chosen = self.root / 'user models'; expected = self.weights(chosen)
        self.save(vggt_model_directory=str(chosen))
        with patch.dict(os.environ, {'SEEDOM_VGGT_CHECKPOINT': 'obsolete-environment.pt'}):
            report = runtime.inspect_assets()
            self.assertTrue(report['ready'])
            self.assertEqual(report['checkpoint_origin'], '设置中的模型目录')
            args = runtime.worker_args(Options(use_gpu=False), 'images', 'output')
        self.assertEqual(args[args.index('--checkpoint') + 1], str(expected.resolve()))

    def test_explicit_missing_directory_does_not_fall_back(self):
        missing = self.root / 'missing models'
        self.save(vggt_model_directory=str(missing))
        report = runtime.inspect_assets()
        self.assertFalse(report['ready'])
        self.assertIn(str(missing), report['checkpoint_error'])
        with self.assertRaisesRegex(FileNotFoundError, '模型文件不存在'):
            runtime.locate_assets()

    def test_incomplete_file_has_specific_size_error(self):
        chosen = self.root / 'partial models'; self.weights(chosen, b'1')
        report = runtime.inspect_assets(model_directory=str(chosen))
        self.assertFalse(report['ready'])
        self.assertIn('实际 1', report['checkpoint_error'])
        self.assertIn('应为 4', report['checkpoint_error'])

    def test_model_and_source_are_checked_independently(self):
        with patch.dict(os.environ, {'SEEDOM_VGGT_SOURCE': str(self.root / 'missing source')}):
            report = runtime.inspect_assets()
        self.assertFalse(report['ready'])
        self.assertTrue(report['checkpoint'])
        self.assertIn('source', report['source_error'])
        self.assertFalse(report['checkpoint_error'])

    def test_automatic_preview_ignores_unsaved_manual_preference(self):
        self.save(vggt_model_directory='missing models')
        self.assertFalse(runtime.inspect_assets()['ready'])
        self.assertTrue(runtime.inspect_assets(model_directory='')['ready'])

    def test_legacy_manifest_and_environment_still_work_without_manual_directory(self):
        chosen = self.root / 'legacy models'; expected = self.weights(chosen)
        (self.config / 'vggt-runtime.json').write_text(json.dumps({'checkpoint': str(expected)}))
        self.assertEqual(runtime.locate_assets()[1], expected.resolve())
        with patch.dict(os.environ, {'SEEDOM_VGGT_CHECKPOINT': 'missing.pt'}):
            self.assertFalse(runtime.inspect_assets()['ready'])

    def test_invalid_manifest_is_reported_without_crashing_detection(self):
        (self.config / 'vggt-runtime.json').write_text('[]')
        self.assertIn('配置无法读取', runtime.inspect_assets()['configuration_error'])
        with self.assertRaises(ValueError):
            runtime.locate_assets()


if __name__ == '__main__':
    unittest.main()
