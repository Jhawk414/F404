"""Parametric sizing, design-to-OD studies, diagnostics, and sensitivities.

See ``docs/adr/0011-f404-studio.md`` and ``docs/guide/studio.md``.
"""
from f404.studio.calibration import (
    CalibrationConfig,
    CalibrationResult,
    CalibrationTarget,
    ParameterSpec,
    SVDReport,
    TargetCondition,
    calibrate,
    load_targets,
    save_calibration,
)
from f404.studio.plot import carpet_plot, plot
from f404.studio.sensitivities import JacobianResult, TableKnotWarning, jacobian, sensitivities
from f404.studio.session import ProblemSession
from f404.studio.study import (
    DesignStudy,
    save_study,
    specific_thrust,
    thermal_efficiency,
)

__all__ = [
    'CalibrationConfig',
    'CalibrationResult',
    'CalibrationTarget',
    'DesignStudy',
    'JacobianResult',
    'ParameterSpec',
    'ProblemSession',
    'SVDReport',
    'TableKnotWarning',
    'TargetCondition',
    'calibrate',
    'carpet_plot',
    'jacobian',
    'load_targets',
    'plot',
    'save_calibration',
    'save_study',
    'sensitivities',
    'specific_thrust',
    'thermal_efficiency',
]
