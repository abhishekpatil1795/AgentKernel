"""Deterministic hostile API simulator for EffectPlane tests and benchmarks."""

from .app import FAULT_NAMES, FaultController, create_chaos_app

__all__ = ["FAULT_NAMES", "FaultController", "create_chaos_app"]
