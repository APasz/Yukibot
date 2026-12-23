class Unparseable(Exception): ...


class Unsupported(Exception): ...


class Missing(Exception): ...


class UnsupportedUpdate(Unsupported): ...


class UnsupportedModManager(Unsupported): ...


def require_type(value: object, expected: type[object], message: str) -> None:
    """Check a runtime contract even when callers declare the expected type."""
    if not isinstance(value, expected):
        raise TypeError(message)
