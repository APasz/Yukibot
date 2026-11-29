import os
from io import StringIO
from pathlib import Path

from dotenv import dotenv_values
from dotenv.parser import parse_stream

DEFAULT_ENV_FILE = Path(".env")
ENV_FILE_VARIABLE = "YUKIBOT_ENV_FILE"


def environment_file_path() -> Path | None:
    raw = os.getenv(ENV_FILE_VARIABLE)
    if raw is None:
        return DEFAULT_ENV_FILE
    return Path(raw).expanduser() if raw.strip() else None


def load_dotenv_values(path: Path | None) -> dict[str, str]:
    """Read standard dotenv syntax, rejecting malformed or valueless assignments."""
    if path is None or not path.exists():
        return {}

    with StringIO(path.read_text(encoding="utf-8")) as stream:
        for binding in parse_stream(stream):
            if binding.error or (binding.key is not None and binding.value is None):
                raise ValueError(f"{path}:{binding.original.line} must use valid KEY=VALUE syntax.")
        stream.seek(0)
        return {key: value for key, value in dotenv_values(stream=stream).items() if value is not None}
