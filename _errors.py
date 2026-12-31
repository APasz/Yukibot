class Unparseable(Exception): ...


class Unsupported(Exception): ...


class Missing(Exception): ...


class UnsupportedUpdate(Unsupported): ...


class UnsupportedModManager(Unsupported): ...


def require_type(
    value: object, expected: type[object], message: str, *, error: type[TypeError | ValueError] = TypeError,
) -> None:
    """Check a runtime contract even when callers declare the expected type."""
    if not isinstance(value, expected):
        raise error(message)


def is_subclass(value: object, base: type[object]) -> bool:
    """Check an adapter's class declaration before constructing it."""
    return isinstance(value, type) and issubclass(value, base)


def is_nonempty_text(value: object) -> bool:
    return isinstance(value, str) and bool(value)
