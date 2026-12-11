"""GPU selection through the current VGGT and GLOMAP routes."""
from dataclasses import asdict
import json
from pathlib import Path
import subprocess
import sys
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'app'))
from hardware import get_hardware, hardware_summary, settings_signature
from tracker_core import Options, Pipeline


class GpuSelectionTests(unittest.TestCase):
    def test_probe_and_history_are_separate_for_each_gpu(self):
        profiles = [dict(gpu_index=index, fingerprint=f'gpu-{index}', cuda_usable=True,
                         devices=[dict(index=0, name='GPU A', total_bytes=8 * 2**30),
                                  dict(index=1, name='GPU B', total_bytes=24 * 2**30)])
                    for index in (0, 1)]

        def probe(args, **kwargs):
            index = int(args[-1])
            return subprocess.CompletedProcess(args, 0, json.dumps(profiles[index]), '')

        with patch('hardware.subprocess.run', side_effect=probe) as called:
            first = get_hardware('test-gpu-runtime.exe', force=True, gpu_index=0)
            second = get_hardware('test-gpu-runtime.exe', force=True, gpu_index=1)
            self.assertEqual(get_hardware('test-gpu-runtime.exe', gpu_index=0), first)
            self.assertEqual(get_hardware('test-gpu-runtime.exe', gpu_index=1), second)
            self.assertGreaterEqual(called.call_count, 2)
        self.assertEqual(second.get('gpu_index'), 1)
        self.assertNotEqual(settings_signature(Options()), settings_signature(Options(gpu_index=1)))
        self.assertNotIn('gpu_index', settings_signature(Options()))
        self.assertEqual(Options(**asdict(Options(gpu_index=1))).validate().gpu_index, 1)

    def test_missing_selected_gpu_stops_before_processing(self):
        pipeline = Pipeline(Options(gpu_index=1))
        with patch.object(pipeline, 'preflight'), patch.object(pipeline, 'prepare_video') as prepare, \
             patch('tracker_core.get_hardware', return_value=dict(cuda_usable=True, devices=[dict(index=0)])):
            with self.assertRaisesRegex(RuntimeError, 'GPU 1 不可用'):
                pipeline.run('unused.mp4')
            prepare.assert_not_called()


if __name__ == '__main__':
    unittest.main()
