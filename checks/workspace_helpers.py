"""Shared workspace identity, permissions, runtime state and artwork."""

from __future__ import annotations

from io import BytesIO
from pathlib import Path
from unittest.mock import Mock, patch

from PIL import ExifTags, Image

import config
from _security import Access_Control, Power_Level
from apps._app import ChatRelaySupport
from apps._config import App_Config, AppVersion
from apps.sevendays import SevenDays
from checks.settings_helpers import _write_sevendays_xml_files
from mod_web_auth import ModWebUser
from node_api.app_state import NodeAppRuntimeSummary
from profile_models import AccessSnapshot
from web_dash.service import ModWebService
from web_dash.types import ModWebNodeLink

USER = ModWebUser(42, "Tester", None, None)
NODE = ModWebNodeLink("erin", "Erin", "/", "/", "/", False)
APP_NAME = "example"
BASE = f"/api/workspace/{NODE.node_name}/{APP_NAME}"


def runtime_summary() -> NodeAppRuntimeSummary:
    return NodeAppRuntimeSummary(
        running=False,
        enabled=True,
        version="1.0",
        player_count=0,
        player_capacity=8,
        relay_support=ChatRelaySupport.BIDIRECTIONAL,
        storage_percent=None,
        storage_free_bytes=None,
        storage_total_bytes=None,
    )


def isolated_acl(roles: dict[int, Power_Level]) -> Access_Control:
    """Load a test snapshot without reading or publishing the host's permissions."""
    with patch.object(Access_Control, "_load_snapshot", return_value=AccessSnapshot(roles)):
        return Access_Control(Path("users.json"))


def adjustable_acl(level: Power_Level) -> Mock:
    """Keep the actor level adjustable while exercising the real permission checks."""
    acl = Mock(spec=Access_Control, _guests_enabled=True, _managed=False, _snapshot=AccessSnapshot())
    acl.level_of.return_value = level
    acl._assigned_level = acl.level_of
    acl.can = Access_Control.can.__get__(acl)
    acl.perm_check = Access_Control.perm_check.__get__(acl)
    return acl


def _workspace_acl(service: ModWebService) -> Access_Control:
    acl = isolated_acl({USER.discord_id: Power_Level.visitor})
    service._acl = acl
    return acl


def workspace_map_app(root: Path) -> SevenDays:
    """Use the actual map provider even before rendering is enabled."""
    mods = root / "Mods"
    mods.mkdir()
    _write_sevendays_xml_files(root, server_properties={"EnableMapRendering": "false"})
    cfg = App_Config(
        name="sevendays_alpha",
        instance_key="alpha",
        scope="sevendays",
        version=AppVersion(main="3.5"),
        directory=root,
        apps_dir=root / "apps",
        mods_dir=mods,
    )
    with patch.object(config, "DIR_LOG", root / "logs"):
        return SevenDays(Mock(), Mock(), cfg)


_MARK = '<g opacity="0.4" data-yk-channel="lights"><circle cx="300" cy="100" r="4" fill="#fc3"/></g>'


def svg(body: str = _MARK, box: str = "1280 256") -> bytes:
    return f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {box}">{body}</svg>'.encode()


def raster(fmt: str, size: tuple[int, int] = (1280, 256), *, rotate: bool = False) -> bytes:
    buf = BytesIO()
    image = Image.new("RGB", size, "#123456")
    if rotate:
        exif = Image.Exif()
        exif[ExifTags.Base.Orientation] = 6
        image.save(buf, fmt, exif=exif)
    else:
        image.save(buf, fmt)
    return buf.getvalue()
