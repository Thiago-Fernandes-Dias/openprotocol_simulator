"""Simulador de controladoras Open Protocol 2.8.0 em Python."""

from .controller import ControllerConfig, SimulatedController
from .generator import (
    RandomTighteningGenerator,
    TighteningResult,
    TraceCurveData,
    generate_trace_curve,
)
from .protocol import OpenProtocolFrame, OpenProtocolHeader

__all__ = [
    "ControllerConfig",
    "OpenProtocolFrame",
    "OpenProtocolHeader",
    "RandomTighteningGenerator",
    "SimulatedController",
    "TighteningResult",
    "TraceCurveData",
    "generate_trace_curve",
]
