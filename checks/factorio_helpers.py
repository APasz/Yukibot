"""Factorio test instances that do not need a running bot."""

from pathlib import Path

from apps._config import App_Config
from apps.factorio import Factorio


def factorio_app(directory: Path) -> Factorio:
    """Set up the instance paths without starting the bot or loading a server."""
    cfg = App_Config(
        name="factorio_alpha", scope="factorio", instance_key="alpha",
        directory=directory, apps_dir=directory,
    )
    app = object.__new__(Factorio)
    object.__setattr__(app, "cfg", cfg)
    app.directory = directory
    app.friendly = "Factorio"
    return app
