"""Parametric sizing, design-to-OD studies, diagnostics, and sensitivities.

See ``docs/adr/0011-f404-studio.md`` and ``docs/guide/studio.md``.
"""
from f404.studio.plot import carpet_plot, plot
from f404.studio.sensitivities import JacobianResult, jacobian, sensitivities
from f404.studio.session import ProblemSession
from f404.studio.study import (
    DesignStudy,
    save_study,
    specific_thrust,
    thermal_efficiency,
)

__all__ = [
    'DesignStudy',
    'JacobianResult',
    'ProblemSession',
    'carpet_plot',
    'jacobian',
    'plot',
    'save_study',
    'sensitivities',
    'specific_thrust',
    'thermal_efficiency',
]
