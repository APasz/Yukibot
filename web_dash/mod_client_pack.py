from __future__ import annotations

from collections.abc import Awaitable, Callable
from urllib.parse import quote, urlencode

from nicegui.element import Element
from nicegui.elements.button import Button
from nicegui.elements.checkbox import Checkbox
from nicegui.elements.dialog import Dialog
from nicegui.elements.input import Input
from nicegui.elements.label import Label
from nicegui.elements.select import Select
from nicegui.elements.textarea import Textarea
from nicegui.events import ValueChangeEventArguments

from _security import Power_Level
from apps._config import (
    CLIENT_PACK_CHANGELOG_MAX_LENGTH,
    CLIENT_PACK_FILENAME_PLACEHOLDERS,
    CLIENT_PACK_FILENAME_TEMPLATE_MAX_LENGTH,
    CLIENT_PACK_METADATA_DESCRIPTION_MAX_LENGTH,
    CLIENT_PACK_METADATA_NAME_MAX_LENGTH,
    ClientPackConfig,
    ClientPackMetadataConfig,
    ClientPackPolicy,
)
from apps._mod_catalog import ModSourceKind
from apps.minecraft.pack_export import PackFormat, PackPurpose
from node_api.app_state import ClientPackFilePreview
from node_api.mod import NodeModEntry
from node_auth import NodeApiScope

from .constants import (
    _REMOTE_NODE_LONG_MUTATION_TIMEOUT_SECONDS,
    _REMOTE_NODE_REQUEST_TIMEOUT_SECONDS,
    _SEARCH_INPUT_DEBOUNCE_MILLISECONDS,
    log,
)
from .mod_page_context import VIRTUALIZED_LIST_MIN_ITEMS as _VIRTUALIZED_LIST_MIN_ITEMS
from .mod_page_context import ModPageContext
from .mod_page_services import ClientPackServices
from .nicegui_protocols import (
    ModWebEventArgumentsContainer,
    ModWebValueContainer,
    _event_args_as_text,
    _value_as_object,
    _value_as_text,
)
from .types import ModDownloadKind


class ClientPackPanel:
    """Edit, publish, and download a page's client-pack configuration."""

    def __init__(self, *, page: ModPageContext, services: ClientPackServices) -> None:
        self.page = page
        self.services: ClientPackServices = services
        self.show_client_pack_kubejs_toggle: bool = (
            self.services._show_client_pack_kubejs_toggle(
                self.page.model.app_scope,
                self.page.model.client_pack_kubejs_scripts,
            )
        )
        self.client_pack_metadata: ClientPackMetadataConfig = (
            self.page.model.client_pack_metadata
            or ClientPackMetadataConfig(
                name=self.page.model.app_friendly,
            )
        )
        self.optional_client_entries: tuple[NodeModEntry, ...] = tuple(
            entry
            for entry in self.page.model.mods.mods
            if entry.source is ModSourceKind.LOCAL
            and entry.client_pack_eligible
            and entry.client_pack.policy is ClientPackPolicy.OPTIONAL
        )
        self.client_choice_groups: dict[str, list[NodeModEntry]] = {}
        for entry in self.page.model.mods.mods:
            client_pack = entry.client_pack
            if (
                entry.source is not ModSourceKind.LOCAL
                or not entry.client_pack_eligible
                or client_pack.policy is not ClientPackPolicy.ALTERNATIVE
            ):
                continue
            if client_pack.choice_group is None:
                raise ValueError(
                    f"Alternative client-pack mod {entry.name!r} has no choice group."
                )
            if client_pack.choice_group not in self.client_choice_groups:
                self.client_choice_groups[client_pack.choice_group] = []
            self.client_choice_groups[client_pack.choice_group].append(entry)
        self.supports_client_pack: bool = self.page.capabilities.supports_client_pack
        self.client_choice_defaults: dict[str, str] = {}
        for group_name, choices in self.client_choice_groups.items():
            defaults: tuple[NodeModEntry, ...] = tuple(
                entry for entry in choices if entry.client_pack.default_choice
            )
            if len(choices) < 2 or len(defaults) != 1:
                raise ValueError(
                    f"Client-pack choice group {group_name!r} requires at least two mods and exactly one default."
                )
            self.client_choice_defaults[group_name] = defaults[0].id
        self.optional_client_checkboxes: dict[str, Checkbox] = {}
        self.client_choice_selects: dict[str, Select] = {}
        self.client_pack_format_select: Select | None = None
        self.include_kubejs_scripts_checkbox: Checkbox | None = None
        self.include_servers_dat_checkbox: Checkbox | None = None
        self.include_options_txt_checkbox: Checkbox | None = None
        self.client_pack_file_previews: dict[str, ClientPackFilePreview] = {
            preview.path: preview
            for preview in self.page.model.client_pack_file_previews
        }
        self.client_pack_file_preview_title: Label | None = None
        self.client_pack_file_preview_content: Textarea | None = None
        self.client_pack_file_preview_dialog: Dialog | None = None
        self.configurable_client_entries: tuple[NodeModEntry, ...] = tuple(
            entry
            for entry in self.page.model.mods.mods
            if entry.source is ModSourceKind.LOCAL
            and entry.client_pack_eligible
            and not self.services._is_builtin_mod(entry)
        )
        self.config_policy_selects: dict[str, Select] = {}
        self.config_group_inputs: dict[str, Input] = {}
        self.config_group_names: dict[str, str] = {
            entry.id: entry.client_pack.choice_group or ""
            for entry in self.configurable_client_entries
        }
        self.config_default_selects: dict[str, Select] = {}
        self.config_rows: dict[str, Element] = {}
        self.config_search_text = {
            entry.id: f"{entry.friendly} {entry.name} {entry.id}".casefold()
            for entry in self.configurable_client_entries
        }
        self.config_kubejs_script_checkboxes: dict[str, Checkbox] = {}
        self.client_pack_name_input: Input | None = None
        self.client_pack_description_input: Textarea | None = None
        self.client_pack_filename_template_input: Input | None = None
        self.client_pack_include_servers_dat_checkbox: Checkbox | None = None
        self.client_pack_include_options_txt_checkbox: Checkbox | None = None
        self.client_pack_changelog_draft: str = (
            self.page.model.client_pack_changelog or ""
        )
        self.client_pack_changelog_input: Textarea | None = None
        self.client_pack_config_save_button: Button | None = None
        self.client_pack_publish_button: Button | None = None
        self._saving_configuration = False
        self.config_default_ids: dict[str, str] = {
            entry.client_pack.choice_group: entry.id
            for entry in self.configurable_client_entries
            if entry.client_pack.policy is ClientPackPolicy.ALTERNATIVE
            and entry.client_pack.choice_group is not None
            and entry.client_pack.default_choice
        }
        self.client_pack_config_dialog = self.page.ui.dialog()
        self.can_configure_client_pack: bool = (
            self.supports_client_pack
            and self.services._user_has_level(
                self.page.user,
                Power_Level.admin,
            )
        )
        self.client_pack_config_rendered = False
        self.client_pack_release_changes: tuple[tuple[str, str], ...] = tuple(
            (release.version, release.changelog)
            for release in self.page.model.client_pack_releases
        )
        if not self.client_pack_release_changes and (
            self.page.model.client_pack_published_version is not None
            and self.page.model.client_pack_published_changelog is not None
        ):
            self.client_pack_release_changes = (
                (
                    self.page.model.client_pack_published_version,
                    self.page.model.client_pack_published_changelog,
                ),
            )

        self.client_pack_changes_dialog = self.page.ui.dialog()
        self.client_pack_changes_rendered = False
        self.client_pack_dialog = self.page.ui.dialog()
        self.client_pack_dialog_rendered = False

    def ensure_client_pack_file_preview_dialog(self) -> None:
        if self.client_pack_file_preview_dialog is not None:
            return
        self.client_pack_file_preview_dialog = self.page.ui.dialog()
        with self.client_pack_file_preview_dialog:
            with self.page.ui.card().classes("mod-card mod-dialog-card"):
                with self.page.ui.column().classes("w-full gap-4 p-5"):
                    self.client_pack_file_preview_title = self.page.ui.label(
                        "View client file"
                    ).classes("text-xl font-black mod-title-small")
                    self.client_pack_file_preview_content = (
                        self.page.ui.textarea(
                            "Content",
                            value="",
                        )
                        .props(
                            "filled square readonly hide-bottom-space color=accent rows=12"
                        )
                        .classes("w-full mod-config-input")
                    )
                    with self.page.ui.row().classes("w-full justify-end gap-2"):
                        self.page.ui.button(
                            "Close", on_click=self.client_pack_file_preview_dialog.close
                        ).classes("mod-list-button secondary")

    def open_client_pack_file_preview(self, preview: ClientPackFilePreview) -> None:
        self.ensure_client_pack_file_preview_dialog()
        if (
            self.client_pack_file_preview_title is None
            or self.client_pack_file_preview_content is None
        ):
            raise RuntimeError("Client pack file preview dialog was not rendered.")
        self.client_pack_file_preview_title.set_text(f"View {preview.display_name}")
        self.client_pack_file_preview_content.set_value(preview.content_text)
        if self.client_pack_file_preview_dialog is None:
            raise RuntimeError("Client pack file preview dialog was not rendered.")
        self.client_pack_file_preview_dialog.open()

    def _normalised_client_pack_node_label(self, node_name: str) -> str:
        text = node_name.strip()
        if not text:
            return "Node"
        if text.casefold() == text:
            return text.title()
        return text

    def _fallback_servers_dat_preview(self) -> ClientPackFilePreview:
        server_address = (
            self.page.model.join_direct_ip_address or self.page.model.join_address
        )
        if server_address is None:
            content_text = "No join address is configured, so overrides/servers.dat will not be generated."
        else:
            node_label = self._normalised_client_pack_node_label(
                self.page.model.node_name
            )
            server_base = (
                "".join(character for character in node_label if character.isalnum())
                or "Node"
            )
            content_text = (
                "Minecraft servers.dat entry\n"
                f"name={server_base}Server\n"
                f"ip={server_address}\n"
            )
        return ClientPackFilePreview(
            path="overrides/servers.dat",
            display_name="servers.dat",
            content_text=content_text,
        )

    def client_pack_file_preview(
        self, path: str, display_name: str
    ) -> ClientPackFilePreview:
        preview = self.client_pack_file_previews.get(path)
        if preview is not None:
            return preview
        if path == "overrides/servers.dat":
            return self._fallback_servers_dat_preview()
        return ClientPackFilePreview(
            path=path,
            display_name=display_name,
            content_text=f"No preview is available for {display_name}.",
        )

    def render_client_pack_file_option(
        self,
        *,
        label: str,
        value: bool,
        preview_path: str,
        preview_display_name: str,
    ) -> Checkbox:
        preview = self.client_pack_file_preview(preview_path, preview_display_name)
        with self.page.ui.row().classes(
            "mod-client-pack-file-option w-full items-center gap-2"
        ):
            checkbox = (
                self.page.ui.checkbox(label, value=value)
                .props("dense color=accent keep-color")
                .classes("mod-client-pack-checkbox grow")
            )
            with (
                self.page.ui.button(
                    icon="visibility",
                    on_click=lambda file_preview=preview: (
                        self.open_client_pack_file_preview(file_preview)
                    ),
                )
                .props(
                    f"flat round dense color=accent aria-label=View {preview_display_name}"
                )
                .classes("mod-client-pack-file-view-button")
            ):
                self.page.ui.tooltip(f"View {preview_display_name}")
            return checkbox

    def selected_client_pack_format(self) -> PackFormat:
        return (
            self.services._default_client_pack_format(self.page.model.app_scope)
            if self.client_pack_format_select is None
            else PackFormat(_value_as_text(self.client_pack_format_select))
        )

    async def start_client_pack_download(
        self,
        *,
        mod_names: tuple[str, ...],
    ) -> None:
        if self.page.model.client_pack_content_dirty:
            self.page.ui.notify(
                "Publish the client-pack configuration before downloading it.",
                type="warning",
            )
            return
        pack_format = self.selected_client_pack_format()
        self.client_pack_dialog.close()
        query: str = urlencode(
            self.services._download_query(
                enabled_only=False,
                selected_only=True,
                mod_names=mod_names,
                pack_purpose=PackPurpose.CLIENT,
                pack_format=pack_format,
                publish_client_pack=False,
                include_kubejs_scripts=(
                    True
                    if self.include_kubejs_scripts_checkbox is None
                    else bool(_value_as_object(self.include_kubejs_scripts_checkbox))
                ),
                include_servers_dat=(
                    True
                    if self.include_servers_dat_checkbox is None
                    else bool(_value_as_object(self.include_servers_dat_checkbox))
                ),
                include_options_txt=(
                    True
                    if self.include_options_txt_checkbox is None
                    else bool(_value_as_object(self.include_options_txt_checkbox))
                ),
            ),
            doseq=True,
        )
        await self.services._start_download(
            ui=self.page.ui,
            user=self.page.user,
            model=self.page.model,
            url=f"{self.services._download_base_url(self.page.model)}?{query}",
            message=self.services._download_feedback_message(
                kind=ModDownloadKind.CLIENT_PACK,
                app_friendly=self.page.model.app_friendly,
            ),
            filenames=(f"{self.page.model.app_name}-client-pack{pack_format.suffix}",),
        )

    async def download_configured_client_pack(self) -> None:
        optional_ids: frozenset[str] = frozenset(
            mod_id
            for mod_id, checkbox in self.optional_client_checkboxes.items()
            if bool(_value_as_object(checkbox))
        )
        choice_ids: dict[str, str] = {}
        for group_name, select in self.client_choice_selects.items():
            selected_id: str = _value_as_text(select)
            choice_ids[group_name] = selected_id
        try:
            mod_names: tuple[str, ...] = self.services._resolve_client_pack_mod_names(
                mods=self.page.model.mods.mods,
                optional_ids=optional_ids,
                choice_ids=choice_ids,
            )
        except ValueError as xcp:
            self.page.ui.notify(str(xcp), type="warning")
            return
        if not mod_names:
            self.page.ui.notify(
                "Select at least one mod for the client pack.", type="warning"
            )
            return
        explicitly_selected_ids = optional_ids.union(choice_ids.values())
        selected_client_pack_mod_names = tuple(
            entry.name
            for entry in self.page.model.mods.mods
            if entry.source is ModSourceKind.LOCAL
            and entry.id in explicitly_selected_ids
        )
        await self.start_client_pack_download(mod_names=selected_client_pack_mod_names)

    def configured_choice_groups(self) -> dict[str, list[NodeModEntry]]:
        groups: dict[str, list[NodeModEntry]] = {}
        for entry in self.configurable_client_entries:
            policy_select = self.config_policy_selects[entry.id]
            if (
                ClientPackPolicy(_value_as_text(policy_select))
                is not ClientPackPolicy.ALTERNATIVE
            ):
                continue
            group_name = self.config_group_names[entry.id]
            if not group_name or any(character.isspace() for character in group_name):
                continue
            if group_name not in groups:
                groups[group_name] = []
            groups[group_name].append(entry)
        return groups

    def filter_client_pack_config_rows(
        self, event: ModWebEventArgumentsContainer
    ) -> None:
        query_tokens: tuple[str, ...] = tuple(
            token for token in _event_args_as_text(event).casefold().split() if token
        )
        for entry in self.configurable_client_entries:
            search_text = self.config_search_text[entry.id]
            self.config_rows[entry.id].set_visibility(
                all(token in search_text for token in query_tokens)
            )

    def update_client_pack_changelog_draft(
        self,
        event: ModWebValueContainer,
    ) -> None:
        self.client_pack_changelog_draft = _value_as_text(event)

    def client_pack_automated_changelog_to_append(self) -> str:
        text = self.page.model.client_pack_automated_changelog.strip()
        if not text or text == "No automated client-pack changes detected.":
            return ""
        if text.startswith("Automated client-pack changelog is unavailable:"):
            return ""
        return text

    def client_pack_publish_changelog(self) -> str:
        changelog = self.client_pack_changelog_draft.strip()
        automated_changelog = self.client_pack_automated_changelog_to_append()
        if not automated_changelog:
            return changelog
        return (
            f"{changelog}\n\n{automated_changelog}"
            if changelog
            else automated_changelog
        )

    def client_pack_publish_reasons_from_automated_changelog(
        self, text: str
    ) -> tuple[str, ...]:
        if not text:
            return ()
        reasons: list[str] = []
        current_heading: str | None = None
        for raw_line in text.splitlines():
            line = raw_line.strip()
            if not line:
                current_heading = None
                continue
            if line.endswith(":"):
                current_heading = line[:-1]
                continue
            if line.startswith("- "):
                item = line[2:].strip()
                reasons.append(
                    f"{current_heading}: {item}"
                    if current_heading is not None
                    else item
                )
                continue
            current_heading = None
            reasons.append(line)
        return tuple(reasons)

    def client_pack_publish_reasons(self) -> tuple[str, ...]:
        automated_changelog = self.client_pack_automated_changelog_to_append()
        reasons: list[str] = []
        if self.page.model.client_pack_published_version is None:
            reasons.append("This client pack has not been published yet.")
        if self.page.model.client_pack_content_dirty:
            reasons.append(
                "Saved client-pack configuration changes are waiting to be published."
            )
        reasons.extend(
            self.client_pack_publish_reasons_from_automated_changelog(
                automated_changelog
            )
        )
        if not reasons:
            return ("No unpublished client-pack changes are currently detected.",)
        return tuple(dict.fromkeys(reasons))

    def client_pack_configuration_updates(
        self,
    ) -> tuple[tuple[NodeModEntry, ClientPackConfig], ...]:
        choice_groups = self.configured_choice_groups()
        for group_name, entries in choice_groups.items():
            if len(entries) < 2:
                raise ValueError(
                    f"Choice group {group_name!r} requires at least two mods."
                )
            selected_default = _value_as_text(self.config_default_selects[group_name])
            if selected_default not in {entry.id for entry in entries}:
                raise ValueError(
                    f"Choice group {group_name!r} requires a default from its members."
                )
            self.config_default_ids[group_name] = selected_default

        updates: list[tuple[NodeModEntry, ClientPackConfig]] = []
        for entry in self.configurable_client_entries:
            policy = ClientPackPolicy(
                _value_as_text(self.config_policy_selects[entry.id])
            )
            if policy is ClientPackPolicy.REQUIRED:
                client_pack = ClientPackConfig(
                    included_in_client=entry.client_pack.included_in_client,
                    policy=policy,
                )
            elif policy is ClientPackPolicy.OPTIONAL:
                client_pack = ClientPackConfig(
                    included_in_client=entry.client_pack.included_in_client,
                    policy=policy,
                    default_selected=(
                        entry.client_pack.default_selected
                        if entry.client_pack.policy is ClientPackPolicy.OPTIONAL
                        else True
                    ),
                )
            else:
                group_name = self.config_group_names[entry.id]
                if not group_name:
                    raise ValueError(
                        f"{entry.friendly} requires an alternative group ID."
                    )
                client_pack = ClientPackConfig(
                    included_in_client=entry.client_pack.included_in_client,
                    policy=policy,
                    choice_group=group_name,
                    default_choice=self.config_default_ids.get(group_name) == entry.id,
                )
            updates.append((entry, client_pack))
        return tuple(updates)

    def configured_client_pack_metadata(self) -> ClientPackMetadataConfig | None:
        if not self.page.is_minecraft_app:
            return None
        if (
            self.client_pack_name_input is None
            or self.client_pack_description_input is None
            or self.client_pack_filename_template_input is None
            or self.client_pack_include_servers_dat_checkbox is None
            or self.client_pack_include_options_txt_checkbox is None
        ):
            raise RuntimeError(
                "Minecraft client-pack metadata controls are unavailable."
            )
        return ClientPackMetadataConfig(
            name=_value_as_text(self.client_pack_name_input),
            description=_value_as_text(self.client_pack_description_input),
            filename_template=_value_as_text(self.client_pack_filename_template_input),
            include_servers_dat=bool(
                _value_as_object(self.client_pack_include_servers_dat_checkbox)
            ),
            include_options_txt=bool(
                _value_as_object(self.client_pack_include_options_txt_checkbox)
            ),
        )

    async def persist_client_pack_configuration(self) -> None:
        updates = self.client_pack_configuration_updates()
        metadata = self.configured_client_pack_metadata()
        changelog = self.client_pack_changelog_draft
        await self.services._remote_json_async(
            node=self.services._remote_node_link(self.page.model.node_name),
            app_name=self.page.model.app_name,
            path=f"/apps/{quote(self.page.model.app_name, safe='')}/mods/client-pack-config",
            scopes=(NodeApiScope.MODS_WRITE,),
            user=self.page.user,
            method="PUT",
            json_payload={
                "mods": [
                    {
                        "mod_name": entry.name,
                        "client_pack": client_pack.model_dump(mode="json"),
                    }
                    for entry, client_pack in updates
                ],
                **(
                    {
                        "kubejs_scripts": [
                            {
                                "relative_path": script.relative_path,
                                "included": bool(
                                    _value_as_object(
                                        self.config_kubejs_script_checkboxes[
                                            script.relative_path
                                        ]
                                    )
                                ),
                            }
                            for script in self.page.model.client_pack_kubejs_scripts
                        ]
                    }
                    if self.page.is_minecraft_app
                    else {}
                ),
                **(
                    {"metadata": metadata.model_dump(mode="json")}
                    if metadata is not None
                    else {}
                ),
            },
        )
        self.services._backend.set_client_pack_changelog_draft(
            node_name=self.page.model.node_name,
            app_name=self.page.model.app_name,
            changelog=changelog,
        )

    async def _save_client_pack_configuration(self) -> None:
        try:
            await self.persist_client_pack_configuration()
        except Exception as xcp:
            log.warning(
                "Client-pack configuration update failed for %s: %s",
                self.page.model.app_name,
                xcp,
            )
            self.page.ui.notify(
                f"Client-pack configuration failed: {xcp}",
                type="negative",
                multi_line=True,
            )
            return

        self.client_pack_config_dialog.close()
        self.page.ui.notify("Saved client-pack configuration.", type="positive")
        self.services._guarded_reload(ui=self.page.ui)

    async def save_client_pack_configuration(self) -> None:
        if self.client_pack_config_save_button is None:
            raise RuntimeError("Client-pack Save button was not rendered.")
        await self._run_configuration_action(
            button=self.client_pack_config_save_button,
            action=self._save_client_pack_configuration,
        )

    async def _publish_client_pack_configuration(self) -> None:
        changelog = self.client_pack_publish_changelog()
        if not changelog:
            self.page.ui.notify(
                "Add a changelog before publishing the client pack.", type="warning"
            )
            return
        try:
            await self.persist_client_pack_configuration()
            result = await self.services._remote_json_async(
                node=self.services._remote_node_link(self.page.model.node_name),
                app_name=self.page.model.app_name,
                path=f"/apps/{quote(self.page.model.app_name, safe='')}/mods/client-pack-config/publish",
                scopes=(NodeApiScope.MODS_WRITE,),
                user=self.page.user,
                method="POST",
                json_payload={"changelog": changelog},
                timeout=(
                    _REMOTE_NODE_REQUEST_TIMEOUT_SECONDS,
                    _REMOTE_NODE_LONG_MUTATION_TIMEOUT_SECONDS,
                ),
            )
        except Exception as xcp:
            log.warning(
                "Client-pack publication failed for %s: %s",
                self.page.model.app_name,
                xcp,
            )
            self.page.ui.notify(
                f"Client-pack publication failed: {xcp}",
                type="negative",
                multi_line=True,
            )
            return

        self.client_pack_config_dialog.close()
        self.services._backend.clear_client_pack_changelog_draft(
            node_name=self.page.model.node_name,
            app_name=self.page.model.app_name,
        )
        self.page.ui.notify(
            str(result.get("message") or "Published client pack."), type="positive"
        )
        self.services._guarded_reload(ui=self.page.ui)

    async def publish_client_pack_configuration(self) -> None:
        if self.client_pack_publish_button is None:
            raise RuntimeError("Client-pack Publish button was not rendered.")
        await self._run_configuration_action(
            button=self.client_pack_publish_button,
            action=self._publish_client_pack_configuration,
        )

    async def _run_configuration_action(
        self, *, button: Button, action: Callable[[], Awaitable[None]]
    ) -> None:
        if self._saving_configuration:
            return
        self._saving_configuration = True
        buttons = (
            self.client_pack_config_save_button,
            self.client_pack_publish_button,
        )
        try:
            for control in buttons:
                if control is not None:
                    control.set_enabled(False)
            await self.services._run_with_loading_button(button=button, action=action)
        finally:
            self._saving_configuration = False
            for control in buttons:
                if control is not None and not control.is_deleted:
                    control.set_enabled(True)

    def ensure_client_pack_config_dialog(self) -> None:

        def config_option_classes(policy: ClientPackPolicy) -> str:
            classes = "mod-client-pack-option mod-client-pack-config-option w-full items-center gap-2"
            if policy is ClientPackPolicy.ALTERNATIVE:
                return f"{classes} mod-client-pack-config-option-alt"
            return classes

        if self.client_pack_config_rendered:
            return
        if not self.can_configure_client_pack:
            raise PermissionError("Client-pack configuration requires admin access.")
        self.client_pack_config_rendered = True
        with self.client_pack_config_dialog:
            with self.page.ui.card().classes(
                "mod-card mod-dialog-card mod-client-pack-dialog-card"
            ):
                with self.page.ui.column().classes("mod-client-pack-body w-full"):
                    with self.page.ui.column().classes("mod-client-pack-header w-full"):
                        self.page.ui.label("Configure Client Pack").classes(
                            "text-xl font-black mod-title-small"
                        )
                        self.page.ui.label(
                            "Save configuration changes independently, then publish them with release notes."
                        ).classes("mod-subtitle text-sm")
                    with self.page.ui.row().classes(
                        "mod-client-pack-config-layout w-full"
                    ):
                        with self.page.ui.column().classes(
                            "mod-client-pack-config-column mod-client-pack-config-column-left"
                        ):
                            with self.page.ui.column().classes(
                                "mod-client-pack-section mod-client-pack-config-mods-section w-full"
                            ):
                                self.page.ui.label("Mods").classes("mod-stat-label")
                                self.page.ui.label(
                                    "Choose which mods are required, optional, or alternatives."
                                ).classes("mod-client-pack-section-hint mod-subtitle")
                                with self.page.ui.column().classes(
                                    "mod-client-pack-config-mod-list w-full"
                                ):
                                    (
                                        self.page.ui.input(
                                            placeholder="Search pack mods"
                                        )
                                        .props(
                                            "filled square dense clearable hide-bottom-space color=accent "
                                            f"debounce={_SEARCH_INPUT_DEBOUNCE_MILLISECONDS}"
                                        )
                                        .classes(
                                            "mod-config-search mod-client-pack-config-search w-full"
                                        )
                                        .on(
                                            "update:model-value",
                                            self.filter_client_pack_config_rows,
                                        )
                                    )
                                    with self.page.ui.column().classes(
                                        "mod-client-pack-option-list w-full"
                                    ):
                                        for entry in self.configurable_client_entries:
                                            with self.page.ui.row().classes(
                                                config_option_classes(
                                                    entry.client_pack.policy
                                                )
                                            ) as config_row:
                                                self.config_rows[entry.id] = config_row
                                                self.page.ui.label(
                                                    entry.friendly
                                                ).classes(
                                                    "mod-client-pack-option-label"
                                                )
                                                self.config_group_inputs[entry.id] = (
                                                    self.page.ui.input(
                                                        "Group ID",
                                                        value=self.config_group_names[
                                                            entry.id
                                                        ],
                                                        placeholder="e.g. minimap",
                                                    )
                                                    .props(
                                                        "filled square dense hide-bottom-space color=accent debounce=150"
                                                    )
                                                    .classes(
                                                        "mod-config-input mod-client-pack-select "
                                                        "mod-client-pack-config-control mod-client-pack-config-group"
                                                    )
                                                )
                                                self.config_policy_selects[entry.id] = (
                                                    self.page.ui.select(
                                                        {
                                                            policy.value: policy.label
                                                            for policy in ClientPackPolicy
                                                        },
                                                        value=entry.client_pack.policy.value,
                                                    )
                                                    .props(
                                                        "filled square dense hide-bottom-space color=accent options-dark"
                                                    )
                                                    .classes(
                                                        "mod-config-select mod-client-pack-select "
                                                        "mod-client-pack-config-control mod-client-pack-config-policy"
                                                    )
                                                )

                        with self.page.ui.column().classes(
                            "mod-client-pack-config-column mod-client-pack-config-column-right"
                        ):

                            @self.page.ui.refreshable
                            def render_config_default_choices() -> None:
                                self.config_default_selects.clear()
                                groups = self.configured_choice_groups()
                                if not groups:
                                    return
                                with self.page.ui.column().classes(
                                    "mod-client-pack-section w-full"
                                ):
                                    self.page.ui.label("Default alternatives").classes(
                                        "mod-stat-label"
                                    )
                                    self.page.ui.label(
                                        "Choose the default mod for each alternative group."
                                    ).classes(
                                        "mod-client-pack-section-hint mod-subtitle"
                                    )
                                    for group_name, entries in groups.items():
                                        member_ids = {entry.id for entry in entries}
                                        default_id = self.config_default_ids.get(
                                            group_name
                                        )
                                        if default_id not in member_ids:
                                            default_id = entries[0].id
                                            self.config_default_ids[group_name] = (
                                                default_id
                                            )

                                        def remember_default(
                                            event: ValueChangeEventArguments[str],
                                            group_name: str = group_name,
                                        ) -> None:
                                            self.config_default_ids[group_name] = (
                                                _value_as_text(event.sender)
                                            )

                                        self.config_default_selects[group_name] = (
                                            self.page.ui.select(
                                                {
                                                    entry.id: entry.friendly
                                                    for entry in entries
                                                },
                                                value=default_id,
                                                label=group_name,
                                                on_change=remember_default,
                                            )
                                            .props(
                                                "filled square dense hide-bottom-space color=accent options-dark"
                                            )
                                            .classes(
                                                "mod-config-select mod-client-pack-select w-full"
                                            )
                                        )

                            if self.page.is_minecraft_app:
                                with self.page.ui.column().classes(
                                    "mod-client-pack-section w-full"
                                ):
                                    self.page.ui.label("Pack metadata").classes(
                                        "mod-stat-label"
                                    )
                                    self.page.ui.label(
                                        "Used for launcher manifests and the downloaded archive filename."
                                    ).classes(
                                        "mod-client-pack-section-hint mod-subtitle"
                                    )
                                    self.client_pack_name_input = (
                                        self.page.ui.input(
                                            "Name",
                                            value=self.client_pack_metadata.name,
                                        )
                                        .props(
                                            "filled square dense hide-bottom-space color=accent "
                                            f"maxlength={CLIENT_PACK_METADATA_NAME_MAX_LENGTH}"
                                        )
                                        .classes("w-full mod-config-input")
                                    )
                                    self.client_pack_description_input = (
                                        self.page.ui.textarea(
                                            "Description",
                                            value=self.client_pack_metadata.description,
                                        )
                                        .props(
                                            "filled square stack-label hide-bottom-space color=accent rows=2 "
                                            f"maxlength={CLIENT_PACK_METADATA_DESCRIPTION_MAX_LENGTH}"
                                        )
                                        .classes("w-full mod-config-input")
                                    )
                                    self.client_pack_filename_template_input = (
                                        self.page.ui.input(
                                            "Filename stem",
                                            value=self.client_pack_metadata.filename_template,
                                        )
                                        .props(
                                            "filled square dense hide-bottom-space color=accent "
                                            f"maxlength={CLIENT_PACK_FILENAME_TEMPLATE_MAX_LENGTH}"
                                        )
                                        .classes("w-full mod-config-input")
                                    )
                                    self.page.ui.label(
                                        "Placeholders: "
                                        + ", ".join(
                                            f"{{{placeholder}}}"
                                            for placeholder in CLIENT_PACK_FILENAME_PLACEHOLDERS
                                        )
                                        + ". The file extension is added automatically."
                                    ).classes(
                                        "mod-client-pack-section-hint mod-subtitle text-xs"
                                    )
                                    self.client_pack_include_servers_dat_checkbox = self.render_client_pack_file_option(
                                        label="Include servers.dat",
                                        value=self.client_pack_metadata.include_servers_dat,
                                        preview_path="overrides/servers.dat",
                                        preview_display_name="servers.dat",
                                    )
                                    self.client_pack_include_options_txt_checkbox = self.render_client_pack_file_option(
                                        label="Include options.txt",
                                        value=self.client_pack_metadata.include_options_txt,
                                        preview_path="overrides/options.txt",
                                        preview_display_name="options.txt",
                                    )
                            if self.page.is_minecraft_app:
                                with self.page.ui.column().classes(
                                    "mod-client-pack-section w-full"
                                ):
                                    self.page.ui.label("KubeJS scripts").classes(
                                        "mod-stat-label"
                                    )
                                    self.page.ui.label(
                                        "Choose which server and startup scripts are included in the client pack."
                                    ).classes(
                                        "mod-client-pack-section-hint mod-subtitle"
                                    )
                                    if self.page.model.client_pack_kubejs_scripts:
                                        with self.page.ui.column().classes(
                                            "mod-client-pack-option-list w-full"
                                        ):
                                            for script in self.page.model.client_pack_kubejs_scripts:
                                                self.config_kubejs_script_checkboxes[
                                                    script.relative_path
                                                ] = (
                                                    self.page.ui.checkbox(
                                                        script.relative_path,
                                                        value=script.included,
                                                    )
                                                    .props(
                                                        "dense color=accent keep-color"
                                                    )
                                                    .classes(
                                                        "mod-client-pack-checkbox w-full"
                                                    )
                                                )
                                    else:
                                        self.page.ui.label(
                                            "No KubeJS server or startup scripts were found."
                                        ).classes(
                                            "mod-client-pack-section-hint mod-subtitle text-sm"
                                        )
                            with self.page.ui.column().classes(
                                "mod-client-pack-section mod-client-pack-release-section w-full"
                            ):
                                self.page.ui.label("Release").classes("mod-stat-label")
                                with self.page.ui.row().classes(
                                    "mod-client-pack-release-versions w-full flex-wrap"
                                ):
                                    with self.page.ui.column().classes(
                                        "mod-client-pack-release-version"
                                    ):
                                        self.page.ui.label("Current version").classes(
                                            "mod-subtitle text-xs"
                                        )
                                        self.page.ui.label(
                                            self.page.model.client_pack_published_version
                                            or "Unpublished"
                                        ).classes("mod-stat-value")
                                    with self.page.ui.column().classes(
                                        "mod-client-pack-release-version"
                                    ):
                                        self.page.ui.label(
                                            "Proposed next version"
                                        ).classes("mod-subtitle text-xs")
                                        self.page.ui.label(
                                            self.page.model.client_pack_next_version
                                            or "Unavailable"
                                        ).classes("mod-stat-value")
                                with self.page.ui.column().classes(
                                    "mod-client-pack-changelog-block w-full"
                                ):
                                    self.client_pack_changelog_input = (
                                        self.page.ui.textarea(
                                            "Changelog",
                                            value=self.client_pack_changelog_draft,
                                            placeholder="Describe client-pack changes in this release…",
                                            on_change=self.update_client_pack_changelog_draft,
                                        )
                                        .props(
                                            "filled square stack-label hide-bottom-space color=accent rows=3 "
                                            f"maxlength={CLIENT_PACK_CHANGELOG_MAX_LENGTH}"
                                        )
                                        .classes(
                                            "w-full mod-config-input mod-client-pack-changelog"
                                        )
                                    )
                                    self.page.ui.textarea(
                                        "Automated append",
                                        value=self.page.model.client_pack_automated_changelog
                                        or "No automated client-pack changes detected.",
                                    ).props(
                                        "filled square stack-label readonly hide-bottom-space color=accent rows=6"
                                    ).classes(
                                        "w-full mod-config-input mod-client-pack-changelog-automation"
                                    )
                                    self.page.ui.label(
                                        "Draft notes are shared when this configuration is saved."
                                    ).classes(
                                        "mod-client-pack-section-hint mod-client-pack-changelog-hint "
                                        "mod-subtitle text-xs"
                                    )
                                with self.page.ui.column().classes(
                                    "mod-client-pack-publish-reasons w-full"
                                ):
                                    self.page.ui.label("Publish reasons").classes(
                                        "mod-stat-label"
                                    )
                                    for reason in self.client_pack_publish_reasons():
                                        self.page.ui.label(reason).classes(
                                            "mod-client-pack-publish-reason"
                                        )
                                with self.page.ui.row().classes(
                                    "mod-client-pack-actions w-full"
                                ):
                                    self.page.ui.button(
                                        "Cancel",
                                        on_click=self.client_pack_config_dialog.close,
                                    ).classes("mod-list-button secondary")
                                    self.client_pack_config_save_button = self.page.ui.button(
                                        "Save",
                                        on_click=self.save_client_pack_configuration,
                                    ).classes("mod-list-button secondary")
                                    self.client_pack_publish_button = self.page.ui.button(
                                        "Publish",
                                        on_click=self.publish_client_pack_configuration,
                                    ).classes("mod-list-button")

                    def refresh_config_row(entry: NodeModEntry) -> None:
                        is_alternative = (
                            ClientPackPolicy(
                                _value_as_text(self.config_policy_selects[entry.id])
                            )
                            is ClientPackPolicy.ALTERNATIVE
                        )
                        self.config_group_inputs[entry.id].set_visibility(
                            is_alternative
                        )
                        self.config_rows[entry.id].classes(
                            config_option_classes(
                                ClientPackPolicy.ALTERNATIVE
                                if is_alternative
                                else ClientPackPolicy.REQUIRED
                            )
                        )
                        render_config_default_choices.refresh()

                    def create_config_policy_handler(
                        entry: NodeModEntry,
                    ) -> Callable[[ModWebEventArgumentsContainer], None]:
                        def handle_policy_change(
                            _event: ModWebEventArgumentsContainer,
                        ) -> None:
                            refresh_config_row(entry)

                        return handle_policy_change

                    def create_config_group_handler(
                        entry: NodeModEntry,
                    ) -> Callable[[ModWebEventArgumentsContainer], None]:
                        def handle_group_change(
                            event: ModWebEventArgumentsContainer,
                        ) -> None:
                            raw_group_name = _event_args_as_text(event)
                            self.config_group_names[entry.id] = raw_group_name
                            invalid = any(
                                character.isspace() for character in raw_group_name
                            )
                            if invalid:
                                self.config_group_inputs[entry.id].classes(
                                    add="mod-client-pack-config-invalid"
                                )
                            else:
                                self.config_group_inputs[entry.id].classes(
                                    remove="mod-client-pack-config-invalid"
                                )
                            render_config_default_choices.refresh()

                        return handle_group_change

                    for entry in self.configurable_client_entries:
                        self.config_policy_selects[entry.id].on(
                            "update:model-value",
                            create_config_policy_handler(entry),
                        )
                        self.config_group_inputs[entry.id].on(
                            "update:model-value",
                            create_config_group_handler(entry),
                        )
                        self.config_group_inputs[entry.id].set_visibility(
                            entry.client_pack.policy is ClientPackPolicy.ALTERNATIVE
                        )
                    render_config_default_choices()

    def open_client_pack_configuration(self) -> None:
        self.ensure_client_pack_config_dialog()
        shared_draft = self.services._backend.client_pack_changelog_draft(
            node_name=self.page.model.node_name,
            app_name=self.page.model.app_name,
        )
        if shared_draft is not None:
            self.client_pack_changelog_draft = shared_draft
            if self.client_pack_changelog_input is not None:
                self.client_pack_changelog_input.set_value(shared_draft)
        self.client_pack_config_dialog.open()

    def ensure_client_pack_changes_dialog(self) -> None:
        if self.client_pack_changes_rendered:
            return
        if not self.supports_client_pack:
            raise RuntimeError("Client-pack changes are unavailable for this app.")
        self.client_pack_changes_rendered = True
        with self.client_pack_changes_dialog:
            with self.page.ui.card().classes(
                "mod-card mod-dialog-card mod-client-pack-dialog-card"
            ):
                with self.page.ui.column().classes("mod-client-pack-body w-full"):
                    with self.page.ui.column().classes("mod-client-pack-header w-full"):
                        self.page.ui.label("Client Pack Changes").classes(
                            "text-xl font-black mod-title-small"
                        )
                        self.page.ui.label("Published versions, newest first.").classes(
                            "mod-subtitle text-sm"
                        )
                    if self.client_pack_release_changes:
                        for version, changelog in reversed(
                            self.client_pack_release_changes
                        ):
                            with self.page.ui.column().classes(
                                "mod-client-pack-section w-full"
                            ):
                                self.page.ui.label(version).classes("mod-stat-label")
                                self.page.ui.label(changelog).classes(
                                    "mod-client-pack-changelog-content"
                                )
                    else:
                        self.page.ui.label("No changelog is available.").classes(
                            "mod-client-pack-changelog-content"
                        )
                    with self.page.ui.row().classes("mod-client-pack-actions w-full"):
                        self.page.ui.button(
                            "Close", on_click=self.client_pack_changes_dialog.close
                        ).classes("mod-list-button secondary")

    def open_client_pack_changes_dialog(self) -> None:
        self.ensure_client_pack_changes_dialog()
        self.client_pack_changes_dialog.open()

    def open_client_pack_dialog(self) -> None:
        if not self.client_pack_dialog_rendered:
            if not self.supports_client_pack:
                raise RuntimeError("Client packs are unavailable for this app.")
            self.client_pack_dialog_rendered = True
            self.render_client_pack_dialog()
        self.client_pack_dialog.open()

    def render_client_pack_dialog(self) -> None:
        with self.client_pack_dialog:
            with self.page.ui.card().classes(
                "mod-card mod-dialog-card mod-client-pack-dialog-card"
            ):
                with self.page.ui.column().classes("mod-client-pack-body w-full"):
                    with self.page.ui.column().classes("mod-client-pack-header w-full"):
                        self.page.ui.label("Download Client Pack").classes(
                            "text-xl font-black mod-title-small"
                        )
                        self.page.ui.label(
                            "Required mods are always included. Choose which optional mods to add."
                        ).classes("mod-subtitle text-sm")
                    if self.page.capabilities.supports_launcher_formats:
                        with self.page.ui.column().classes(
                            "mod-client-pack-section w-full"
                        ):
                            self.page.ui.label("Pack format").classes("mod-stat-label")
                            self.client_pack_format_select = (
                                self.page.ui.select(
                                    self.services._client_pack_format_options(
                                        self.page.model.app_scope
                                    ),
                                    value=self.services._default_client_pack_format(
                                        self.page.model.app_scope
                                    ).value,
                                )
                                .props(
                                    "filled square dense hide-bottom-space color=accent options-dark"
                                )
                                .classes(
                                    "mod-config-select mod-client-pack-select w-full"
                                )
                            )
                            if self.page.is_minecraft_app:
                                self.page.ui.label(
                                    "If you choose CurseForge and it warns about bundled local files, choose "
                                    "All Files only when you obtained the ZIP from this trusted server."
                                ).classes(
                                    "mod-client-pack-section-hint mod-subtitle text-xs"
                                )
                    if self.show_client_pack_kubejs_toggle:
                        with self.page.ui.column().classes(
                            "mod-client-pack-section w-full"
                        ):
                            self.page.ui.label("KubeJS").classes("mod-stat-label")
                            self.include_kubejs_scripts_checkbox = (
                                self.page.ui.checkbox(
                                    "Include configured KubeJS scripts",
                                    value=True,
                                )
                                .props("dense color=accent keep-color")
                                .classes("mod-client-pack-checkbox w-full")
                            )
                    if self.page.is_minecraft_app:
                        with self.page.ui.column().classes(
                            "mod-client-pack-section w-full"
                        ):
                            self.page.ui.label("Client files").classes("mod-stat-label")
                            self.include_servers_dat_checkbox = (
                                self.render_client_pack_file_option(
                                    label="Include servers.dat",
                                    value=self.client_pack_metadata.include_servers_dat,
                                    preview_path="overrides/servers.dat",
                                    preview_display_name="servers.dat",
                                )
                            )
                            self.include_options_txt_checkbox = (
                                self.render_client_pack_file_option(
                                    label="Include options.txt",
                                    value=self.client_pack_metadata.include_options_txt,
                                    preview_path="overrides/options.txt",
                                    preview_display_name="options.txt",
                                )
                            )
                    required_entries: tuple[NodeModEntry, ...] = tuple(
                        entry
                        for entry in self.page.model.mods.mods
                        if entry.source is ModSourceKind.LOCAL
                        and entry.client_pack_eligible
                        and entry.client_pack.policy is ClientPackPolicy.REQUIRED
                    )
                    if self.optional_client_entries:
                        with self.page.ui.column().classes(
                            "mod-client-pack-section w-full"
                        ):
                            self.page.ui.label("Optional mods").classes(
                                "mod-stat-label"
                            )
                            self.page.ui.label(
                                "Checked mods will be included in the pack."
                            ).classes("mod-client-pack-section-hint mod-subtitle")
                            with self.page.ui.column().classes(
                                "mod-client-pack-option-list w-full"
                            ):
                                for entry in self.optional_client_entries:
                                    self.optional_client_checkboxes[entry.id] = (
                                        self.page.ui.checkbox(
                                            entry.friendly,
                                            value=entry.client_pack.default_selected,
                                        )
                                        .props("dense color=accent keep-color")
                                        .classes("mod-client-pack-checkbox w-full")
                                    )
                    if self.client_choice_groups:
                        with self.page.ui.column().classes(
                            "mod-client-pack-section w-full"
                        ):
                            self.page.ui.label("Choose one").classes("mod-stat-label")
                            self.page.ui.label(
                                "Select one mutually exclusive option from each group."
                            ).classes("mod-client-pack-section-hint mod-subtitle")
                            with self.page.ui.column().classes(
                                "mod-client-pack-choice-list w-full"
                            ):
                                for (
                                    group_name,
                                    choices,
                                ) in self.client_choice_groups.items():
                                    group_label: str = (
                                        group_name.replace("_", " ")
                                        .replace("-", " ")
                                        .strip()
                                        .title()
                                    )
                                    with self.page.ui.column().classes(
                                        "mod-client-pack-choice w-full"
                                    ):
                                        self.client_choice_selects[group_name] = (
                                            self.page.ui.select(
                                                {
                                                    entry.id: entry.friendly
                                                    for entry in choices
                                                },
                                                value=self.client_choice_defaults[
                                                    group_name
                                                ],
                                                label=group_label,
                                            )
                                            .props(
                                                "filled square dense hide-bottom-space color=accent options-dark"
                                            )
                                            .classes(
                                                "mod-config-select mod-client-pack-select w-full"
                                            )
                                        )
                    with self.page.ui.row().classes("mod-client-pack-actions w-full"):
                        self.page.ui.button(
                            "Cancel", on_click=self.client_pack_dialog.close
                        ).classes("mod-list-button secondary")
                        self.page.ui.button(
                            "Changes", on_click=self.open_client_pack_changes_dialog
                        ).classes("mod-list-button secondary")
                        client_pack_download_button = self.page.ui.button(
                            "Download",
                            on_click=self.download_configured_client_pack,
                        ).classes("mod-list-button")
                        client_pack_download_button.set_enabled(
                            not self.page.model.client_pack_content_dirty
                        )
                    if self.page.model.client_pack_content_dirty:
                        self.page.ui.label(
                            "This client pack has unpublished changes. Publish them before downloading."
                        ).classes("mod-client-pack-section-hint mod-subtitle text-sm")
                    if required_entries:
                        with self.page.ui.column().classes(
                            "mod-client-pack-section w-full"
                        ):
                            self.page.ui.label("Required").classes("mod-stat-label")
                            self.page.ui.label(
                                "These mods are always included."
                            ).classes("mod-client-pack-section-hint mod-subtitle")
                            if len(required_entries) >= _VIRTUALIZED_LIST_MIN_ITEMS:
                                required_rows: list[dict[object, object]] = [
                                    {
                                        "id": entry.id,
                                        "name": entry.name,
                                        "friendly": entry.friendly,
                                    }
                                    for entry in required_entries
                                ]
                                (
                                    self.page.ui.table(
                                        rows=required_rows,
                                        columns=[
                                            {
                                                "name": "friendly",
                                                "label": "Mod",
                                                "field": "friendly",
                                                "align": "left",
                                            },
                                            {
                                                "name": "name",
                                                "label": "File",
                                                "field": "name",
                                                "align": "left",
                                            },
                                        ],
                                        row_key="id",
                                        pagination=0,
                                    )
                                    .props(
                                        "flat dark virtual-scroll virtual-scroll-item-size=42 "
                                        ':rows-per-page-options="[0]"'
                                    )
                                    .classes(
                                        "mod-virtual-list mod-client-pack-required-table w-full"
                                    )
                                )
                            else:
                                with self.page.ui.column().classes(
                                    "mod-client-pack-option-list w-full"
                                ):
                                    for entry in required_entries:
                                        with self.page.ui.row().classes(
                                            "mod-client-pack-option w-full items-center"
                                        ):
                                            self.page.ui.label(entry.friendly).classes(
                                                "mod-client-pack-option-label"
                                            )
