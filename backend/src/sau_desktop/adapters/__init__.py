"""Pluggable publishing engine adapter interfaces."""

from sau_desktop.adapters.base import EngineAdapter, RunnerResult
from sau_desktop.adapters.native_api import NativeApiAdapter
from sau_desktop.adapters.sau_adapter import SauAdapter

__all__ = ["EngineAdapter", "NativeApiAdapter", "RunnerResult", "SauAdapter"]
