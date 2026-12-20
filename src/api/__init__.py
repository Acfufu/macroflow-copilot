"""Strictly read-only FastAPI backend for the MacroFlow Copilot Web Cockpit."""

from src.api.app import create_app

__all__ = ["create_app"]
