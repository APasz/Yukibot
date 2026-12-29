"""Deliver error content with the document, including an asset-independent fallback."""

from collections.abc import Mapping
from html import escape
from pathlib import Path

from fastapi.responses import HTMLResponse
from pydantic import TypeAdapter

from _api_forms import NO_STORE_HEADERS
from .browser_contracts import FRONTEND_ROOT
from .status_content import frontend_failure_configuration
from .status_models import StatusPageConfiguration, StatusPageDocument

STATUS_DOCUMENT_ID = "yukibot-status"
STATUS_PAGE_HEADER = "X-Yukibot-Status-Page"
_FALLBACK_START = "<!--yukibot-fallback-start-->"
_FALLBACK_END = "<!--yukibot-fallback-end-->"
_APPLICATION_ROOT = '<div id="app"></div>'
_DOCUMENT_ADAPTER = TypeAdapter(StatusPageDocument)
_FALLBACK_STYLE = (
    '<style>.status-fallback{box-sizing:border-box;max-width:var(--layout-max,80rem);margin:2rem auto;'
    'padding:clamp(16px,3vw,32px);display:grid;gap:12px;overflow-wrap:anywhere;font:1rem/1.6 system-ui,sans-serif}'
    '.status-fallback :is(h1,p){margin:0}.status-fallback h1{font-size:clamp(1.5rem,3vw,2.25rem);line-height:1.2}'
    '.status-fallback nav{display:flex;flex-wrap:wrap;gap:20px}.status-fallback pre{white-space:pre-wrap}</style>'
)


def json_script(identifier: str, payload: str) -> str:
    """Embed serialized JSON without letting its contents terminate the script element."""
    for character in ("<", ">", "&", "\u2028", "\u2029"):
        payload = payload.replace(character, f"\\u{ord(character):04x}")
    return f'<script id="{escape(identifier, quote=True)}" type="application/json">{payload}</script>'


def insert_frontend_bootstrap(html: str, bootstrap: str) -> str:
    if html.count(_APPLICATION_ROOT) != 1:
        raise ValueError("The frontend document must contain exactly one application root.")
    return html.replace(_APPLICATION_ROOT, bootstrap + _APPLICATION_ROOT)


def _fallback_html(page: StatusPageConfiguration) -> str:
    links = "".join(
        f'<a href="{escape(action.url, quote=True)}"'
        + (' target="_blank" rel="noopener"' if action.new_tab else '')
        + f'>{escape(action.label)}</a>'
        for action in page.actions
    )
    if page.retry_url is not None:
        links = f'<a data-retry href="{escape(page.retry_url, quote=True)}">Try again</a>' + links
    details = (
        f'<details{" hidden" if not page.detail_text else ""}><summary>Technical details</summary>'
        f'<pre>{escape(page.detail_text or "")}</pre></details>'
    )
    return (
        f'{_FALLBACK_START}<div id="yukibot-fallback">{_FALLBACK_STYLE}'
        '<main class="status-fallback">'
        f'<p>{escape(page.badge_text)}</p><h1>{escape(page.title)}</h1>'
        f'<p data-support>{escape(page.support_text)}</p><nav aria-label="Recovery actions">{links}</nav>'
        f'{details}</main></div>{_FALLBACK_END}'
    )


def frontend_fallback_html() -> str:
    """Build the initial recovery view from the same content as the Svelte failure page."""
    return _fallback_html(frontend_failure_configuration())


def status_page_response(
    document: StatusPageDocument,
    *,
    status_code: int,
    headers: Mapping[str, str] | None = None,
    frontend_root: Path = FRONTEND_ROOT,
) -> HTMLResponse:
    """Keep the original URL and HTTP status; rendering needs no configuration API."""
    page = document.page
    fallback = _fallback_html(page)
    bootstrap = json_script(STATUS_DOCUMENT_ID, _DOCUMENT_ADAPTER.dump_json(document).decode())
    index = frontend_root / "index.html"
    if index.is_file():
        html = index.read_text(encoding="utf-8")
        if _FALLBACK_START in html:
            start = html.index(_FALLBACK_START)
            end = html.index(_FALLBACK_END, start) + len(_FALLBACK_END)
            html = html[:start] + fallback + html[end:]
        else:
            bootstrap += fallback
        html = insert_frontend_bootstrap(html, bootstrap)
        html = html.replace("<title>Yukibot</title>", f"<title>{escape(page.title)} · Yukibot</title>")
    else:
        html = (
            '<!doctype html><html lang="en-AU"><head><meta charset="utf-8">'
            '<meta name="viewport" content="width=device-width, initial-scale=1">'
            '<meta name="color-scheme" content="dark">'
            '<meta name="darkreader-lock">'
            f'<title>{escape(page.title)} · Yukibot</title></head>'
            f'<body>{bootstrap}{fallback}</body></html>'
        )
    response = HTMLResponse(html, status_code=status_code, headers=headers)
    response.headers.update(NO_STORE_HEADERS)
    response.headers[STATUS_PAGE_HEADER] = "true"
    return response
