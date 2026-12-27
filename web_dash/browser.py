"""Shared runtime metadata for standalone browser pages."""

from datetime import datetime, timezone

import config
from web_api.browser import BrowserDeployment

_INDEV_DEPLOYMENT = BrowserDeployment(
    revision="deadbeef" * 5,
    deployed_at=datetime(2000, 1, 1, tzinfo=timezone.utc),
    version="INDEV preview (dummy)",
)


def browser_deployment(*, include_preview: bool = True) -> BrowserDeployment | None:
    metadata = config.MOD_WEB_DEPLOYMENT_METADATA
    if metadata is not None:
        return BrowserDeployment(
            revision=metadata.revision,
            deployed_at=metadata.deployed_at,
            version=metadata.version,
        )
    if config.MOD_WEB_BUILD_SHA is not None:
        return BrowserDeployment(revision=config.MOD_WEB_BUILD_SHA)
    return _INDEV_DEPLOYMENT if include_preview and config.INDEV else None
