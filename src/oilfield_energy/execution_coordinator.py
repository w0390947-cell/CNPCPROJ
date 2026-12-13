"""Compatibility export for the Shancheng safety coordinator."""

from .bootstrap.adapters.shancheng_protection import (
    ShanchengSafetyCoordinator as ShanchengSafetyCoordinator,
)

__all__ = ["ShanchengSafetyCoordinator"]
