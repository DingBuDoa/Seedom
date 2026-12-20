"""Locate optional VGGT assets without importing torch in the desktop process."""
import json
import os
from pathlib import Path

from paths import ROOT, CONFIG, RUNTIME, python_runtime_path

UPSTREAM_REVISION = '48b23c8ce72c9a8fcf987f0d7f43d8e4870759f6'
CHECKPOINT_NAME = 'vggt_omega_1b_512.pt'
CHECKPOINT_SHA256 = 'c02da418b18bb01d0392598d3f6147366bcde1bb70fd08a5e3bf7925b0667934'
CHECKPOINT_BYTES = 4576706117


def _read_config(path):
    if not path.is_file():
        return {}
    try:
        config = json.loads(path.read_text(encoding='utf-8'))
        if not isinstance(config, dict):
            raise ValueError('需要 JSON 对象')
        return config
    except (OSError, ValueError) as exc:
        raise ValueError(f'VGGT 配置无法读取：{path}：{exc}') from exc


def inspect_assets(model_directory=None, config_dir=None):
    """Inspect paths and file size only; never import torch or load weights.

    Passing an empty directory previews automatic lookup. None reads the saved
    preference, so the UI and both solver preflight/worker use one resolver.
    """
    directory = Path(config_dir) if config_dir is not None else CONFIG
    report = dict(ready=False, source='', checkpoint='', source_error='', checkpoint_error='',
                  checkpoint_origin='', configuration_error='')
    try:
        config = _read_config(directory / 'vggt-runtime.json')
        if model_directory is None:
            model_directory = _read_config(directory / 'settings.json').get('vggt_model_directory', '')
        if not isinstance(model_directory, str):
            raise ValueError('VGGT 模型目录必须是路径字符串。')
    except ValueError as error:
        report['configuration_error'] = str(error)
        return report
    development = ROOT.parents[1] / 'third_party'

    def select(key, environment, candidates, check, preference=None):
        explicit = preference or os.environ.get(environment) or config.get(key)
        origin = ('设置中的模型目录' if preference else '环境变量' if os.environ.get(environment)
                  else '已有运行配置' if config.get(key) else '自动查找')
        if explicit:
            if not isinstance(explicit, str):
                raise ValueError(f'VGGT {key} 配置必须是路径字符串。')
            path = Path(explicit).expanduser()
            path = path if path.is_absolute() else ROOT / path
            check(path)
            return str(path.resolve()), origin
        for path in candidates:
            try:
                check(path)
                return str(path.resolve()), origin
            except OSError:
                pass
        # Report an incomplete default weight rather than treating it as absent.
        if key == 'checkpoint':
            for path in candidates:
                if path.is_file():
                    check(path)
        raise FileNotFoundError(
            'VGGT source 源码缺失，请恢复软件的 VGGT-Omega 运行组件。' if key == 'source' else
            f'未找到模型 {CHECKPOINT_NAME}。请在设置 → 解算 → VGGT-Omega 中选择模型目录。')

    def check_source(path):
        if not (path / 'vggt_omega/models/vggt_omega.py').is_file():
            raise FileNotFoundError(f'VGGT source 源码路径无效：{path}')

    def check_checkpoint(path):
        if not path.is_file():
            raise FileNotFoundError(f'模型文件不存在：{path}。请在设置 → 解算 → VGGT-Omega 中选择模型目录。')
        size = path.stat().st_size
        if size != CHECKPOINT_BYTES:
            raise OSError(f'模型文件大小不符，可能未下载完成：{path}（实际 {size:,}，应为 {CHECKPOINT_BYTES:,} 字节）。')

    try:
        report['source'], _ = select('source', 'SEEDOM_VGGT_SOURCE',
            (RUNTIME / 'vggt-omega', development / 'vggt-omega'), check_source)
    except (OSError, ValueError) as error:
        report['source_error'] = str(error)
    try:
        model_directory = model_directory.strip()
        preferred = str(Path(model_directory) / CHECKPOINT_NAME) if model_directory else None
        report['checkpoint'], report['checkpoint_origin'] = select('checkpoint', 'SEEDOM_VGGT_CHECKPOINT',
            (RUNTIME / 'models/VGGT-Omega' / CHECKPOINT_NAME,
             development / 'models/VGGT-Omega' / CHECKPOINT_NAME), check_checkpoint, preferred)
    except (OSError, ValueError) as error:
        report['checkpoint_error'] = str(error)
    report['ready'] = bool(report['source'] and report['checkpoint'])
    return report


def locate_assets():
    report = inspect_assets()
    if report['configuration_error']:
        raise ValueError(report['configuration_error'])
    if not report['ready']:
        raise FileNotFoundError(report['source_error'] or report['checkpoint_error'])
    return Path(report['source']), Path(report['checkpoint'])


def profile(quality):
    # Bound activation memory. Every source frame is inferred, never interpolated.
    return {'fast': (384, 8), 'balanced': (512, 12), 'high': (512, 20)}[quality]


def worker_args(options, images, output):
    source, checkpoint = locate_assets()
    resolution, window = profile(options.solver_quality)
    if options.input_type == 'image':
        resolution = 0  # Full source image; only patch-grid alignment in worker.
    # More shared context reduces a visible gauge correction at batch seams.
    # Keep at least half a window for new frames so 8 GB cards do not degrade
    # into one-frame inference batches.
    overlap = min(max(4, int(getattr(options, 'overlap', 15))), max(4, window // 2))
    from paths import APP
    # The embedded Python ignores PYTHONPATH and the script directory.
    bootstrap = (f"import runpy,sys; sys.path.insert(0,{str(APP)!r}); "
                 f"runpy.run_path({str(APP / 'vggt_worker.py')!r},run_name='__main__')")
    return [str(python_runtime_path(options.python)), '-X', 'utf8', '-u', '-c', bootstrap,
            '--source', str(source), '--checkpoint', str(checkpoint),
            '--images', str(images), '--output', str(output),
            '--device', f'cuda:{options.gpu_index}' if options.use_gpu else 'cpu',
            '--resolution', str(resolution), '--window', str(window),
            '--overlap', str(overlap),
            '--color', '1' if options.color else '0']
