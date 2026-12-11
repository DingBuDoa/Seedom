"""Native solver presets used by the current reconstruction routes."""

OPTIMIZATION_REVISION = 'native-solver-budget-v1'
SOLVER_PROFILES = {
    'high': {
        'title': '高 · 更充分优化', 'max_iterations': 30000,
        'max_seconds': 180, 'epipolar_seconds': 1200,
        'relative_tolerance': 0.0001, 'patience': 1000,
    },
    'balanced': {
        'title': '中 · 平衡速度与精度', 'max_iterations': 15000,
        'max_seconds': 90, 'epipolar_seconds': 600,
        'relative_tolerance': 0.0005, 'patience': 500,
    },
    'fast': {
        'title': '低 · 更快结束', 'max_iterations': 5000,
        'max_seconds': 45, 'epipolar_seconds': 240,
        'relative_tolerance': 0.002, 'patience': 250,
    },
}


def quality_note(profile):
    limits = SOLVER_PROFILES[profile]
    return (f"求解预算：最多 {limits['max_iterations']:,} 次迭代 / {limits['max_seconds']} 秒；"
            f"整体优化预算 {limits['epipolar_seconds'] // 60} 分钟。"
            '这是停止条件，不保证轨迹质量；原生求解器仍按自身收敛条件结束。')
