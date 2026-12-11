"""Headless command-line entry point for automation and smoke tests.

The desktop application is always PySide6. This module intentionally has no
widget toolkit imports, so command-line jobs do not load the removed Tk UI.
"""
import argparse
import json
from pathlib import Path

from app_info import APP_NAME, DEFAULT_SOLVER, SOLVER_CHOICES
from estimate import save_sample
from tracker_core import Options, Pipeline

BACKENDS = {label: key for key, label in SOLVER_CHOICES.items()}


def main(argv=None):
    parser = argparse.ArgumentParser(description=APP_NAME + ' headless pipeline')
    parser.add_argument('--scene', type=Path)
    parser.add_argument('--video', type=Path)
    parser.add_argument('--backend', choices=list(SOLVER_CHOICES), default=DEFAULT_SOLVER)
    parser.add_argument('--no-color', action='store_true')
    parser.add_argument('--calibrated', action='store_true')
    parser.add_argument('--gpu-min-images', type=int, default=50)
    parser.add_argument('--image-scale', type=float, default=1.0)
    args = parser.parse_args(argv)
    if not (args.scene or args.video):
        parser.error('命令行模式需要 --scene 或 --video；桌面模式请直接启动应用。')
    options = Options(backend=args.backend, color=not args.no_color,
                      camera_mode='calibrated' if args.calibrated else 'radial',
                      gpu_min_images=args.gpu_min_images,
                      image_scale=args.image_scale)

    def report(event):
        if event['type'] == 'log':
            print(event['text'], end='', flush=True)
        else:
            print(json.dumps(event, ensure_ascii=False), flush=True)

    result = Pipeline(options, report).run(args.scene or args.video,
                                           existing_scene=bool(args.scene))
    save_sample(result)
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == '__main__':
    main()
