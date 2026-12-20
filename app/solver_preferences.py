"""Independent new-task defaults; historical task Options stay unchanged."""
from dataclasses import asdict, replace

from tracker_core import Options

SOLVER_KEYS = {
    'glomap': ('max_size', 'overlap', 'gpu_min_images', 'camera_mode', 'smart_lens', 'color'),
    'vggt-omega': ('solver_quality', 'overlap', 'color'),
}


def load_solver_defaults(config):
    saved = config.get('solver_defaults')
    saved = saved if isinstance(saved, dict) else {}
    result = {}
    for backend, keys in SOLVER_KEYS.items():
        defaults = asdict(Options(backend=backend))
        legacy = {key: config[key] for key in keys if key in config}
        if backend == 'glomap' and 'smart_lens' not in legacy:
            legacy['smart_lens'] = config.get('auto_focal', False)
        own = saved.get(backend, {})
        if not isinstance(own, dict): own = {}
        values = {key: own.get(key, legacy.get(key, defaults[key])) for key in keys}
        try:
            validated = asdict(Options(backend=backend, **values).validate())
        except (TypeError, ValueError):
            validated = defaults
        result[backend] = {key: validated[key] for key in keys}
    return result


def options_for_solver(base, defaults, backend):
    values = {key: defaults.get(backend, {}).get(key, getattr(base, key))
              for key in SOLVER_KEYS.get(backend, ())}
    if backend == 'glomap' and base.backend != 'glomap':
        values['solver_quality'] = 'balanced'
    return replace(base, backend=backend, **values).validate()
