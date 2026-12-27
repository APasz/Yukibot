from __future__ import annotations

from apps._config import (
    ClientPackConfig,
    ModPageLink,
    ModPlacement,
    ModType,
    is_client_pack_candidate,
)
from apps._mod_catalog import ModAction, ModSourceKind, ModSourceStatus
from node_api.mod import NodeModEntry, NodeModList, NodeModSummary


def mod_entry(
    *,
    name: str,
    friendly: str | None = None,
    description: str | None = None,
    enabled: bool = True,
    mod_type: ModType = ModType.REGULAR,
    coremod: bool = False,
    downloadable: bool = True,
    download_block_reason: str | None = None,
    download_block_label: str | None = None,
    origin: str = "manual",
    version: str | None = "1.0.0",
    added: str = "2026-06-04T20:00:00",
    size_bytes: int = 128,
    size_text: str = "128B",
    client_pack: ClientPackConfig | None = None,
    placement: ModPlacement | None = None,
    source: ModSourceKind = ModSourceKind.LOCAL,
    source_key: str | None = None,
    mod_pages: tuple[ModPageLink, ...] = (),
    available_actions: tuple[ModAction, ...] = (),
    artifact_available: bool = True,
    client_required: bool = False,
    client_pack_eligible: bool | None = None,
) -> NodeModEntry:
    resolved_placement = placement or (
        ModPlacement.SERVER_ENABLED if enabled else ModPlacement.SERVER_DISABLED
    )
    resolved_client_pack = client_pack or ClientPackConfig(
        included_in_client=mod_type.included_in_client_by_default
    )
    return NodeModEntry(
        name=name,
        friendly=friendly or name,
        description=description,
        enabled=enabled,
        mod_type=mod_type,
        coremod=coremod,
        downloadable=downloadable,
        download_block_reason=download_block_reason,
        download_block_label=download_block_label,
        origin=origin,
        version=version,
        added=added,
        size_bytes=size_bytes,
        size_text=size_text,
        placement=resolved_placement,
        server_loadable=resolved_placement.server_loadable,
        client_pack_eligible=(
            is_client_pack_candidate(resolved_placement, mod_type.side)
            and resolved_client_pack.included_in_client
            and downloadable
            if client_pack_eligible is None
            else client_pack_eligible
        ),
        archive_name=name,
        source_path=(
            f"/mods/{name}"
            if source is ModSourceKind.LOCAL
            else f"{source.value}:{source_key if source_key is not None else name}"
        ),
        mod_pages=mod_pages,
        client_pack=resolved_client_pack,
        source=source,
        source_key=source_key,
        available_actions=available_actions,
        artifact_available=artifact_available,
        client_required=client_required,
    )


def mod_list(
    *,
    app_name: str = "minecraft_alpha",
    mods: tuple[NodeModEntry, ...] = (),
    source_statuses: tuple[ModSourceStatus, ...] = (),
) -> NodeModList:
    return NodeModList(
        app_name=app_name,
        app_friendly="Minecraft Alpha",
        node="yuki",
        summary=NodeModSummary(
            total_count=len(mods),
            enabled_count=sum(1 for mod in mods if mod.enabled),
            disabled_count=sum(1 for mod in mods if not mod.enabled),
            coremod_count=sum(1 for mod in mods if mod.coremod),
            downloadable_count=sum(1 for mod in mods if mod.downloadable),
            non_downloadable_count=sum(1 for mod in mods if not mod.downloadable),
        ),
        mods=mods,
        app_stats=None,
        source_statuses=source_statuses,
    )
