"""headless_books plugin — agent half.

The front end is a Hermes Desktop dashboard tab (see dashboard/manifest.json and
desktop/plugin.js); the read tools and the preview->Post gate live in
dashboard/plugin_api.py, mounted by Hermes at /api/plugins/headless_books/.
This module is the directory-plugin entry point; it registers no hooks and no
tools by itself (the dashboard owns the UI and its API surface).
"""
from __future__ import annotations


def register(ctx):
    """Hermes calls this when the plugin is enabled. No-op by design: the plugin
    contributes a Desktop dashboard tab and a FastAPI router, not agent hooks."""
    return None
