from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

import pytest


_PROJECT_ROOT = Path(__file__).resolve().parent.parent


def _run_isolated(code: str, directory: str) -> subprocess.CompletedProcess[str]:
    env = {
        "PATH": os.environ.get("PATH", ""),
        "PYTHONPATH": str(_PROJECT_ROOT),
        "YUKIBOT_ENV_FILE": "",
        "HOME": directory,
        "BOT_PROFILE": "yuki",
        "DISCORD_GUILD": "123456789012345678",
        "DIR_APP": str(Path(directory) / "apps"),
        "DIR_TMP": str(Path(directory) / "tmp"),
        "DIR_OPT": str(Path(directory) / "opt"),
        "PUBLIC_BASE_URL": "https://example.test",
    }
    if os.name == "nt":
        # Winsock needs SystemRoot when asyncio imports _overlapped.
        env["SYSTEMROOT"] = os.environ["SYSTEMROOT"]
        env["USERPROFILE"] = directory
    return subprocess.run(
        [sys.executable, "-c", code],
        cwd=directory,
        env=env,
        text=True,
        capture_output=True,
        check=True,
        timeout=30,
    )


def test_config_import_does_not_start_process() -> None:
    with TemporaryDirectory() as directory:
        for first_module in ("config", "identity", "authority_service"):
            _run_isolated(
                """
import importlib
import logging.config
import tempfile
import sys
from pathlib import Path
from unittest.mock import patch
import requests

original_tempdir = tempfile.tempdir
original_handlers = tuple(logging.root.handlers)
with patch.object(requests, "get", side_effect=AssertionError("network access")), \\
     patch.object(Path, "mkdir", side_effect=AssertionError("directory creation")), \\
     patch.object(Path, "write_text", side_effect=AssertionError("file write")), \\
     patch.object(logging.config, "dictConfig", side_effect=AssertionError("logging setup")):
    importlib.import_module(FIRST_MODULE)
    if FIRST_MODULE == "config":
        assert "identity" not in sys.modules
        assert "authority_service" not in sys.modules
    import config
    import identity
    import authority_service
assert identity.Name_Cache.__module__ == "identity"
assert authority_service.authority_client.__module__ == "authority_service"
assert tempfile.tempdir == original_tempdir
assert tuple(logging.root.handlers) == original_handlers
assert "PUBLIC_IP" not in vars(config)
""".replace("FIRST_MODULE", repr(first_module)),
                directory,
            )
        assert list(Path(directory).iterdir()) == []


def test_importing_entry_points_defers_network_storage_and_logging(tmp_path: Path) -> None:
    _run_isolated(
        """
import sys
from unittest.mock import patch

hook = sys.excepthook
with patch("config.public_ip", side_effect=AssertionError("public IP lookup")), \\
     patch("identity.Name_Cache._read", side_effect=AssertionError("name cache read")):
    import main
    import reset_gcmds
    import config
    assert "PUBLIC_IP" not in vars(config)
    assert sys.excepthook is hook
""",
        str(tmp_path),
    )
    assert list(tmp_path.iterdir()) == []


@pytest.mark.skipif(os.name != "nt", reason="Native Windows startup guard")
@pytest.mark.parametrize("module", ["main", "reset_gcmds"])
def test_windows_launch_stops_before_runtime_setup(module: str) -> None:
    with TemporaryDirectory() as directory:
        result = _run_isolated(
            f"""
import os
import runpy
import sys

del os.environ["BOT_PROFILE"]
try:
    runpy.run_module({module!r}, run_name="__main__")
except SystemExit as exc:
    assert exc.code == 2
    assert "config" not in sys.modules
else:
    raise AssertionError("Windows startup was allowed")
""",
            directory,
        )
        assert "Windows not supported!" in result.stdout
        assert list(Path(directory).iterdir()) == []


@pytest.mark.parametrize(("raw", "expected"), [(None, True), ("", True), ("true", True), ("false", False), ("1", True), ("0", False)])
def test_factorio_sudo_copy_flag_loads_from_environment(raw: str | None, expected: bool) -> None:
    with TemporaryDirectory() as directory:
        _run_isolated(
            f"""
import os
raw = {raw!r}
if raw is not None:
    os.environ["FACTORIO_ALLOW_SUDO_CREDENTIAL_COPY"] = raw
import config
assert config.FACTORIO_ALLOW_SUDO_CREDENTIAL_COPY is {expected!r}
assert config.INDEV is False
""",
            directory,
        )


def test_factorio_sudo_copy_flag_rejects_invalid_environment_values() -> None:
    with TemporaryDirectory() as directory:
        _run_isolated(
            """
import os
os.environ["FACTORIO_ALLOW_SUDO_CREDENTIAL_COPY"] = "sometimes"
try:
    import config
except ValueError as error:
    assert "FACTORIO_ALLOW_SUDO_CREDENTIAL_COPY must be a boolean flag" in str(error)
else:
    raise AssertionError("Invalid credential-copy policy was accepted")
""",
            directory,
        )


def test_runtime_configuration_publishes_only_after_success() -> None:
    with TemporaryDirectory() as directory:
        _run_isolated(
            """
import config

config.public_ip = lambda: "203.0.113.7"
config._env_settings = config._env_settings.model_copy(update={"node_api_port": "3180"})
try:
    config.initialise_runtime_config()
except ValueError as exc:
    assert "NODE_API_PORT must differ" in str(exc)
else:
    raise AssertionError("invalid configuration was accepted")
assert not (config._RUNTIME_CONFIG_NAMES & vars(config).keys())
config._env_settings = config._env_settings.model_copy(update={"node_api_port": None})
config.initialise_runtime_config()
assert config.PUBLIC_IP == "203.0.113.7"
assert config.MOD_WEB_SERVER.public_base_url == "https://example.test"
""",
            directory,
        )


def test_startup_initialises_process_once() -> None:
    with TemporaryDirectory() as directory:
        _run_isolated(
            """
import json
import logging
import tempfile
import config
from runtime_startup import initialise_process

config.public_ip = lambda: "203.0.113.7"
initialise_process()
handlers = tuple(logging.root.handlers)
assert handlers
assert tempfile.tempdir == str(config.DIR_TMP.resolve())
assert config.DIR_UPLOAD.is_dir() and config.DIR_ZIPS.is_dir()
assert json.loads(config.FILE_USERS.read_text()) == {"sudo": [], "user": [], "visitor": []}
initialise_process()
assert tuple(logging.root.handlers) == handlers
""",
            directory,
        )
