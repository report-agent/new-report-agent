"""Operator-selected account stores, separate from agent runtime persistence."""

from __future__ import annotations

import importlib
import os


def create_user_repository(session_factory):
    selected = os.getenv("GATEWAY_USER_REPOSITORY", "").strip()
    if not selected:
        from app.gateway.auth.repositories.sqlite import SQLiteUserRepository

        return SQLiteUserRepository(session_factory)
    module, separator, name = selected.partition(":")
    if not separator or not module or not name:
        raise RuntimeError("GATEWAY_USER_REPOSITORY must be module:factory")
    factory = getattr(importlib.import_module(module), name)
    # Configured-store failure propagates; never fall back to runtime accounts.
    return factory()
