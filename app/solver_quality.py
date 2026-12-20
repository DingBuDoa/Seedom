"""Shared quality identifiers; each solver owns its actual processing policy."""

OPTIMIZATION_REVISION = 'native-solver-budget-v1'
SOLVER_PROFILES = {
    'high': {'title': '高'},
    'balanced': {'title': '中'},
    'fast': {'title': '低'},
}


def quality_note(profile):
    SOLVER_PROFILES[profile]  # Validate stored profile names.
    return 'GLOMAP 档位通过特征尺寸和匹配范围调整；优化迭代与收敛由求解器控制。'
