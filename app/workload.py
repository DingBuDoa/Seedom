"""Shared input metadata and cache accounting for execution and duration hints."""
from pathlib import Path
import hashlib
import json
import math
import os
import re
import sqlite3
import subprocess

from paths import BINARY_DIRS
from project_layout import cache_directory

IMAGE_EXTENSIONS = {'.jpg', '.jpeg', '.png', '.tif', '.tiff', '.webp', '.bmp', '.exr'}
VIDEO_EXTENSIONS = {'.mp4', '.mov', '.mkv', '.avi', '.m4v', '.webm', '.mts', '.m2ts', '.wmv', '.mpg', '.mpeg'}


def image_sort_key(path):
    return [int(part) if part.isdigit() else part.casefold()
            for part in re.split(r'(\d+)', path.name)]


def resolve_input_paths(paths, image_sequence=False):
    """Infer one queue batch's source kind from files and folder contents."""
    values, kinds = [], set()
    for value in paths:
        path = Path(str(value).strip().strip('"')).resolve()
        if path.is_dir():
            files = [p for p in path.iterdir() if p.is_file()]
            images = [p for p in files if p.suffix.lower() in IMAGE_EXTENSIONS]
            videos = [p for p in files if p.suffix.lower() in VIDEO_EXTENSIONS]
            if images and image_sequence:
                kinds.add('image_sequence')
                values.append(str(path))
            elif images and videos:
                raise ValueError('文件夹同时包含图片和视频，请分别选择素材，或使用只含序列图片的文件夹。')
            elif images:
                kinds.add('image')
                values.extend(str(p) for p in sorted(images, key=image_sort_key))
            elif videos:
                kinds.add('video')
                values.extend(str(p) for p in sorted(videos, key=image_sort_key))
            else:
                raise ValueError(f'文件夹内没有支持的图片或视频：{path.name}')
        elif not path.is_file():
            raise ValueError(f'素材不存在或无法读取：{path}')
        elif path.suffix.lower() in IMAGE_EXTENSIONS:
            kinds.add('image_sequence' if image_sequence else 'image')
            values.append(str(path.parent) if image_sequence else str(path))
        elif path.suffix.lower() in VIDEO_EXTENSIONS:
            kinds.add('video')
            values.append(str(path))
        else:
            raise ValueError(f'不支持的素材格式：{path.name}')
    if len(kinds) > 1:
        raise ValueError('请分别添加图片、视频和图像序列，不要混合选择。')
    return list(dict.fromkeys(values)), next(iter(kinds), 'video')


def source_signature(video, options):
    video = Path(video).resolve()
    if video.is_dir():
        files = sorted((path for path in video.iterdir()
                        if path.is_file() and path.suffix.lower() in IMAGE_EXTENSIONS),
                       key=image_sort_key)
        size = sum(path.stat().st_size for path in files)
        mtime_ns = max((path.stat().st_mtime_ns for path in files), default=video.stat().st_mtime_ns)
    else:
        stat = video.stat()
        files = None
        size, mtime_ns = stat.st_size, stat.st_mtime_ns
    signature = {'source': str(video), 'size': size, 'mtime_ns': mtime_ns,
                 'fps': float(options.fps), 'max_size': options.max_size, 'overlap': options.overlap}
    # Switching between the legacy GLOMAP and dynamic-focal COLMAP pipelines
    # must invalidate a failed task's cached database and solver output.
    signature['lens_solver'] = 'colmap_dynamic' if getattr(options, 'smart_lens', False) else 'glomap_legacy'
    if options.backend == 'vggt-omega':
        signature['lens_solver'] = 'vggt-omega-v1'
        signature['vggt_quality'] = options.solver_quality
        if options.input_type == 'image':
            signature['vggt_resolution'] = 'source-v1'
    if files is not None:
        signature.update(input_type='image_sequence', image_count=len(files))
    elif options.input_type == 'image':
        signature.update(input_type='image', image_count=1)
    # Preserve legacy cache identities when processing at the original size.
    if options.image_scale != 1:
        signature['image_scale'] = options.image_scale
    if getattr(options, 'initial_focal_length', 0):
        signature['initial_focal_length'] = options.initial_focal_length
    return signature


def video_scene(video, options):
    signature = source_signature(video, options)
    key = hashlib.sha256(json.dumps(signature, sort_keys=True).encode()).hexdigest()[:8]
    return Path(options.output_root).resolve() / f'{Path(video).stem}_{key}'


def image_info(path):
    """Decode a still image without probing it as a video stream."""
    from PIL import Image
    path = Path(path)
    if not path.is_file() or path.suffix.lower() not in IMAGE_EXTENSIONS:
        raise ValueError(f'图片路径无效或格式不受支持：{path}')
    try:
        with Image.open(path) as image:
            image.load()
            width, height = image.size
    except (OSError, ValueError) as error:
        raise ValueError(f'无法读取图片：{path.name}（{error}）') from error
    return dict(frames=1, width=width, height=height, codec='image', fps=0, duration=0,
                path=str(path.resolve()))


def image_sequence_info(sequence, minimum_frames=3):
    sequence = Path(sequence)
    if not sequence.is_dir():
        raise ValueError('图像序列目录不存在')
    files = sorted((path for path in sequence.iterdir()
                    if path.is_file() and path.suffix.lower() in IMAGE_EXTENSIONS),
                   key=image_sort_key)
    if len(files) < minimum_frames:
        raise ValueError(f'图像序列至少需要 {minimum_frames} 张图片，当前只有 {len(files)} 张')
    return {'frames': len(files), 'width': None, 'height': None, 'codec': 'image-sequence',
            'fps': 0, 'duration': 0, 'path': str(sequence.resolve())}


def video_info(video, fps):
    probe = subprocess.run([str(BINARY_DIRS['03 FFMPEG'] / 'ffprobe.exe'), '-v', 'error',
                            '-select_streams', 'v:0', '-show_entries',
                            'stream=nb_frames,avg_frame_rate,duration,width,height,codec_name:'
                            'stream_tags=rotate:stream_side_data=rotation:format=duration',
                            '-of', 'json', str(video)], capture_output=True, text=True, encoding='utf-8',
                           timeout=8, creationflags=subprocess.CREATE_NO_WINDOW if os.name == 'nt' else 0)
    if probe.returncode:
        raise ValueError('无法读取视频信息')
    info = json.loads(probe.stdout)
    stream = info['streams'][0]
    def positive(value):
        try:
            number = float(value)
            return number if math.isfinite(number) and number > 0 else 0
        except (ValueError, TypeError):
            return 0
    duration = positive(stream.get('duration')) or positive(info.get('format', {}).get('duration'))
    count = positive(stream.get('nb_frames'))
    width = int(positive(stream.get('width')))
    height = int(positive(stream.get('height')))
    numerator, _, denominator = str(stream.get('avg_frame_rate', '0/1')).partition('/')
    rate = positive(numerator) / (positive(denominator) or 1)
    if not duration and count and rate:
        duration = count / rate
    rotation = 0
    try:
        rotation = float(stream.get('tags', {}).get('rotate') or 0)
    except (TypeError, ValueError):
        rotation = 0
    for side_data in stream.get('side_data_list', []):
        try:
            rotation = float(side_data.get('rotation', rotation))
            break
        except (TypeError, ValueError):
            continue
    # FFmpeg applies the display matrix while extracting frames.  Report the
    # displayed dimensions too, otherwise portrait phone footage is treated
    # as 16:9 and the preview canvas stays short.
    if abs(int(round(rotation)) % 180) == 90:
        width, height = height, width
    frames = duration * fps if fps else count or duration * rate
    if not math.isfinite(frames) or frames <= 0:
        raise ValueError('视频缺少有效帧数')
    return {'frames': frames, 'width': width, 'height': height,
            'codec': stream.get('codec_name'), 'fps': rate, 'duration': duration,
            'rotation': rotation}


def describe_workload(source, options, existing_scene=False, resume_scene=None):
    # New video jobs own a fresh project; only an explicit resume can reuse it.
    scene = cache_directory(source) if existing_scene else (
        cache_directory(resume_scene) if resume_scene else Path(options.output_root) / '_new_job_')
    database = scene / 'database.db'
    ready = False
    images, pairs = 0, 0
    if database.is_file():
        with sqlite3.connect(database.resolve().as_uri() + '?mode=ro', uri=True) as db:
            images = db.execute('SELECT COUNT(*) FROM images').fetchone()[0]
            pairs = db.execute('SELECT COUNT(*) FROM two_view_geometries WHERE rows>0').fetchone()[0]
            ready = existing_scene and pairs > 0
    work = {'extract': not existing_scene and not ((scene / '.frames-complete').exists()
                                                 and any((scene / 'images').glob('frame_*.jpg'))),
            'features': not ready and not ((scene / '.features-complete').exists() and database.is_file()),
            'matching': not ready and not (scene / '.matching-complete').exists()}
    if existing_scene:
        info = {'frames': images, 'width': None, 'height': None, 'codec': None}
        if options.backend == 'vggt-omega':
            info['frames'] = sum(p.is_file() and p.suffix.lower() in IMAGE_EXTENSIONS
                                 for p in (scene / 'images').iterdir())
    elif options.input_type == 'image_sequence':
        info = image_sequence_info(source, 1 if options.backend == 'vggt-omega' else 3)
    elif options.input_type == 'image':
        info = image_info(source)
    else:
        info = video_info(source, options.fps)
    if options.backend == 'vggt-omega':
        work.update(features=False, matching=False, omega=True)
        pairs = 0
    return {**info, 'stages': work, 'existing_scene': existing_scene,
            'pairs': pairs if not work['matching'] else None}
