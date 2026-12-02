"""Shared rendering for voice link previews and speech."""

from __future__ import annotations

import re
from urllib.parse import ParseResult, unquote, urlparse

_SPOKEN_LINK_HOST_ALIASES = {"youtu.be": "youtube", "youtube.com": "youtube"}


def parse_voice_link_url(url: str) -> ParseResult | None:
    """Parse message links, including malformed URLs that should only be spoken as 'link'."""
    try:
        return urlparse(url if "://" in url else f"https://{url}")
    except ValueError:
        return None


def voice_link_host_candidates(hostname: str) -> tuple[str, ...]:
    normalised_host = hostname.lower()
    if normalised_host.startswith("www."):
        return (normalised_host, normalised_host.removeprefix("www."))
    return (normalised_host,)


def render_voice_link_template(template: str, hostname: str, match: re.Match[str]) -> str | None:
    values: dict[str, str] = {"host": spoken_voice_link_host(hostname)}
    for key, value in match.groupdict().items():
        decoded = unquote(value).strip() if value is not None else ""
        normalised = normalise_voice_link_template_value(decoded)
        values[key] = decoded
        values[f"{key}_norm"] = normalised
        values[f"{key}_words"] = normalised

    try:
        rendered = template.format_map(values)
    except KeyError, ValueError:
        return None
    return re.sub(r"\s+", " ", rendered).strip() or None


def normalise_voice_link_template_value(value: str) -> str:
    cleaned = value.strip().strip("/")
    cleaned = re.sub(r"[_\-]+", " ", cleaned)
    cleaned = re.sub(r"\s+", " ", cleaned)
    return cleaned.strip()


def spoken_voice_link_host(hostname: str) -> str:
    normalised_host = hostname.lower()
    if normalised_host.startswith("www."):
        normalised_host = normalised_host.removeprefix("www.")
    alias = _SPOKEN_LINK_HOST_ALIASES.get(normalised_host)
    if alias is not None:
        return alias
    if normalised_host.endswith(".com"):
        root = normalised_host[: -len(".com")]
        if "." not in root:
            return root
    return normalised_host
