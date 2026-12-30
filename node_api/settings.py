from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field

from pydantic import BaseModel, Field, TypeAdapter
from pydantic.config import ConfigDict

from _security import Access_Control, Power_Level
from node_auth import NodeApiScope
from apps._instances import as_json_mapping
from apps._setting_metadata import DEFAULT_HINTS, SETTING_SOURCE_LABEL, SettingHints, numeric_bounds, validate_input_unit
from apps._setting_models import NodeSettingChoice as NodeSettingChoice, NodeSettingForcedState as NodeSettingForcedState
from apps._setting_models import SettingCondition, StructuredSettings
from apps._settings import is_signed_int_text, setting_update_message, validate_slider_choices
from apps._node_api import (
    optional_int as _optional_int,
    optional_string as _optional_string,
    optional_text as _optional_text,
    required_bool as _required_bool,
    required_int as _required_int,
    required_string as _required_string,
    required_text as _required_text,
)


_CONDITIONS = TypeAdapter(tuple[SettingCondition, ...])
SECRET_MASK = "REDACTED"
HIDDEN_MASK = "Hidden"
RESTRICTED_MASKS = {level: f"{HIDDEN_MASK} (requires {level.name.title()})" for level in Power_Level}


def settings_scopes(*, write: bool) -> tuple[NodeApiScope, ...]:
    """Settings editors return the saved values, so writes also require read access."""
    return (NodeApiScope.SETTINGS_READ, NodeApiScope.SETTINGS_WRITE) if write else (NodeApiScope.SETTINGS_READ,)


class NodeSettingWriteRequest(BaseModel):
    value: str = Field(repr=False)

    model_config = ConfigDict(str_strip_whitespace=False, hide_input_in_errors=True)


@dataclass(frozen=True, slots=True)
class NodeSettingEntry:
    key: str
    label: str
    type_name: str
    permission_level: str
    permission_level_name: str
    default_text: str
    description: str | None
    paragraph: bool
    is_sensitive: bool
    value_text: str
    current_input_value: str
    has_pending_value: bool
    can_edit: bool
    value_is_hidden: bool
    can_reveal_hidden_text: bool
    allows_text_input: bool
    allows_blank_input: bool
    strict_choice: bool
    choices: tuple[NodeSettingChoice, ...]
    recent_inputs: tuple[str, ...]
    loaded_input_value: str | None = None
    default_input_value: str | None = field(default=None, kw_only=True)
    group_id: str | None = None
    group_label: str | None = None
    source_label: str | None = field(default=None, kw_only=True)
    forced_states: tuple[NodeSettingForcedState, ...] = ()
    swap_group: str | None = None
    uses_slider: bool = False
    input_unit: str | None = None
    min_value: str | None = None
    max_value: str | None = None
    max_length: int | None = None
    hints: SettingHints = field(default_factory=SettingHints)
    _slider_values: tuple[int | float, ...] = field(default=(), init=False, repr=False, compare=False)

    def __post_init__(self) -> None:
        self.hints.check_kind(self.type_name)
        if (self.is_sensitive or self.can_reveal_hidden_text) and not self.value_is_hidden:
            raise ValueError("Secret and revealable settings must be masked.")
        if self.default_input_value is not None and (self.value_is_hidden or not self.can_edit):
            raise ValueError("Reset values require a visible, non-sensitive editable setting.")
        if self.loaded_input_value is not None and (self.value_is_hidden or not self.has_pending_value):
            raise ValueError("Loaded inputs require a visible, non-sensitive pending value.")
        if self.value_is_hidden:
            if self.current_input_value or self.default_text or self.recent_inputs or self.forced_states:
                raise ValueError("Masked settings cannot expose inputs, defaults, history or forced states.")
            if self.is_sensitive or self.can_reveal_hidden_text:
                valid_mask = self.value_text == (SECRET_MASK if self.is_sensitive else HIDDEN_MASK)
            else:
                valid_mask = self.value_text in RESTRICTED_MASKS.values()
            if not valid_mask:
                raise ValueError("Masked settings require a matching display label.")
        if (self.group_id is None) != (self.group_label is None):
            raise ValueError("Node setting group id and label must either both be set or both be absent.")
        if self.source_label is not None:
            SETTING_SOURCE_LABEL.validate_python(self.source_label)
        if type(self.uses_slider) is not bool:
            raise ValueError("Node setting entry uses_slider is invalid.")
        validate_input_unit(self.input_unit)
        if self.max_length is not None and (self.type_name != "str" or self.max_length <= 0):
            raise ValueError("Text limits require a string setting and a positive length.")
        numeric_bounds(self.type_name, self.min_value, self.max_value)
        if self.uses_slider and (
            self.type_name not in {"int", "float"}
            or self.value_is_hidden or self.paragraph
        ):
            raise ValueError("Node setting sliders require visible numeric choices.")
        if self.uses_slider:
            if self.allows_text_input == self.strict_choice:
                raise ValueError("Slider numeric input must match the choice strictness.")
            values = validate_slider_choices(
                tuple((choice.label, choice.raw_value) for choice in self.choices),
                int if self.type_name == "int" else float,
            )
            object.__setattr__(self, "_slider_values", values)

    def check_random_extra(self, extra: NodeSettingEntry) -> None:
        """Both keys must support exact integer input under the same access rules."""
        if (
            extra.group_id != self.group_id or extra.group_label != self.group_label
            or extra.source_label != self.source_label or extra.input_unit != self.input_unit
            or extra.permission_level != self.permission_level or extra.min_value != "0"
            or any(
                item.type_name != "int" or item.value_is_hidden
                or item.strict_choice or not item.allows_text_input or item.allows_blank_input
                or item.hints.special_values or item.hints.max_value_key or item.swap_group
                or (item.choices and not item.uses_slider)
                for item in (self, extra)
            )
        ):
            raise ValueError(f"Incompatible random range: {self.key} -> {extra.key}.")

    @property
    def slider_values(self) -> tuple[int | float, ...]:
        """Return validated stop values independently of their storage spelling."""
        return self._slider_values

    def slider_index_for(self, value: str) -> int | None:
        """Resolve a numeric value or preset label without rounding custom values."""
        if not self.uses_slider:
            raise ValueError("Slider positions require a slider setting.")
        raw = value.strip()
        if self.type_name != "int" or is_signed_int_text(raw):
            try:
                return self._slider_values.index(int(raw) if self.type_name == "int" else float(raw))
            except ValueError:
                pass
        return next(
            (index for index, choice in enumerate(self.choices) if choice.label.casefold() == raw.casefold()),
            None,
        )

    def slider_input_value(self, value: str) -> str:
        index = self.slider_index_for(value)
        return self.choices[index].raw_value if index is not None else value.strip()

    @classmethod
    def from_mapping(cls, payload: Mapping[str, object]) -> NodeSettingEntry:
        raw_choices = payload.get("choices")
        if not isinstance(raw_choices, Sequence) or isinstance(raw_choices, (str, bytes)):
            raise ValueError("Node setting entry choices are invalid.")
        choices: list[NodeSettingChoice] = []
        for raw_choice in raw_choices:
            if (entry := as_json_mapping(raw_choice)) is None:
                raise ValueError("Node setting entry contained an invalid choice.")
            choices.append(NodeSettingChoice.from_mapping(entry))

        raw_recent_inputs = payload.get("recent_inputs")
        if not isinstance(raw_recent_inputs, Sequence) or isinstance(raw_recent_inputs, (str, bytes)):
            raise ValueError("Node setting entry recent inputs are invalid.")
        recent_inputs: list[str] = []
        for raw_recent_input in raw_recent_inputs:
            if not isinstance(raw_recent_input, str):
                raise ValueError("Node setting entry contained an invalid recent input.")
            recent_inputs.append(raw_recent_input)

        permission_level = _required_string(payload, "permission_level")
        permission_level_name = payload.get("permission_level_name")
        if not isinstance(permission_level_name, str) or not permission_level_name:
            parsed_permission_level = Access_Control.parse_level(permission_level)
            permission_level_name = (
                parsed_permission_level.name if parsed_permission_level is not None else permission_level
            )
        has_pending_value = payload.get("has_pending_value", False)
        if not isinstance(has_pending_value, bool):
            raise ValueError("Node setting entry has_pending_value is invalid.")
        group_id = _optional_string(payload, "group_id")
        group_label = _optional_string(payload, "group_label")
        raw_forced_states = payload.get("forced_states", ())
        if not isinstance(raw_forced_states, Sequence) or isinstance(raw_forced_states, (str, bytes)):
            raise ValueError("Node setting entry forced states are invalid.")
        forced_states: list[NodeSettingForcedState] = []
        for raw_state in raw_forced_states:
            if (entry := as_json_mapping(raw_state)) is None:
                raise ValueError("Node setting entry contained an invalid forced state.")
            forced_states.append(NodeSettingForcedState.from_mapping(entry))

        return cls(
            key=_required_string(payload, "key"),
            label=_required_string(payload, "label"),
            type_name=_required_string(payload, "type_name"),
            permission_level=permission_level,
            permission_level_name=permission_level_name,
            default_text=_required_text(payload, "default_text"),
            default_input_value=_optional_text(payload, "default_input_value"),
            description=_optional_string(payload, "description"),
            paragraph=_required_bool(payload, "paragraph"),
            is_sensitive=_required_bool(payload, "is_sensitive"),
            value_text=_required_text(payload, "value_text"),
            current_input_value=_required_text(payload, "current_input_value"),
            loaded_input_value=_optional_text(payload, "loaded_input_value"),
            has_pending_value=has_pending_value,
            can_edit=_required_bool(payload, "can_edit"),
            value_is_hidden=_required_bool(payload, "value_is_hidden"),
            can_reveal_hidden_text=_required_bool(payload, "can_reveal_hidden_text"),
            allows_text_input=_required_bool(payload, "allows_text_input"),
            allows_blank_input=_required_bool(payload, "allows_blank_input"),
            strict_choice=_required_bool(payload, "strict_choice"),
            choices=tuple(choices),
            recent_inputs=tuple(recent_inputs),
            group_id=group_id,
            group_label=group_label,
            source_label=_optional_string(payload, "source_label"),
            forced_states=tuple(forced_states),
            swap_group=_optional_string(payload, "swap_group"),
            uses_slider=_required_bool(payload, "uses_slider") if "uses_slider" in payload else False,
            input_unit=_optional_string(payload, "input_unit"),
            min_value=_optional_string(payload, "min_value"),
            max_value=_optional_string(payload, "max_value"),
            max_length=_optional_int(payload, "max_length"),
            hints=SettingHints.model_validate(payload["hints"]) if "hints" in payload else DEFAULT_HINTS,
        )

    def to_mapping(self) -> dict[str, object]:
        entry: dict[str, object] = {
            "key": self.key,
            "label": self.label,
            "type_name": self.type_name,
            "permission_level": self.permission_level,
            "permission_level_name": self.permission_level_name,
            "default_text": self.default_text,
            "description": self.description,
            "paragraph": self.paragraph,
            "is_sensitive": self.is_sensitive,
            "value_text": self.value_text,
            "current_input_value": self.current_input_value,
            "has_pending_value": self.has_pending_value,
            "can_edit": self.can_edit,
            "value_is_hidden": self.value_is_hidden,
            "can_reveal_hidden_text": self.can_reveal_hidden_text,
            "allows_text_input": self.allows_text_input,
            "allows_blank_input": self.allows_blank_input,
            "strict_choice": self.strict_choice,
            "choices": [choice.to_mapping() for choice in self.choices],
            "recent_inputs": list(self.recent_inputs),
            "group_id": self.group_id,
            "group_label": self.group_label,
            "forced_states": [state.to_mapping() for state in self.forced_states],
            "swap_group": self.swap_group,
            "uses_slider": self.uses_slider,
            "input_unit": self.input_unit,
            "min_value": self.min_value,
            "max_value": self.max_value,
            "max_length": self.max_length,
            "hints": self.hints.model_dump(mode="json", exclude_defaults=True),
        }
        if self.loaded_input_value is not None:
            entry["loaded_input_value"] = self.loaded_input_value
        if self.default_input_value is not None:
            entry["default_input_value"] = self.default_input_value
        if self.source_label is not None:
            entry["source_label"] = self.source_label
        return entry


@dataclass(frozen=True, slots=True)
class NodeSettingList:
    app_name: str
    app_friendly: str
    node: str
    editable_count: int
    restricted_count: int
    has_pending_changes: bool
    pending_change_count: int
    required_save_level_name: str
    required_reload_level_name: str
    settings: tuple[NodeSettingEntry, ...]
    revision: str | None = None
    structured: StructuredSettings | None = None
    conditions: tuple[SettingCondition, ...] = ()

    def __post_init__(self) -> None:
        by_key = {setting.key: setting for setting in self.settings}
        if len(by_key) != len(self.settings) or (
            self.structured and any(field.key in by_key for field in self.structured.fields)
        ):
            raise ValueError("Node setting list contains duplicate setting keys.")
        paired: dict[str, str] = {}
        for setting in self.settings:
            if maximum_key := setting.hints.max_value_key:
                source = by_key.get(maximum_key)
                if (
                    source is None or source is setting or source.type_name != "int"
                    or source.value_is_hidden
                ):
                    raise ValueError(f"Invalid maximum source for {setting.key}: {maximum_key}.")
            if extra_key := setting.hints.random_extra_key:
                extra = by_key.get(extra_key)
                if extra is None or extra is setting or extra_key in paired or setting.key in paired:
                    raise ValueError(f"Invalid random range: {setting.key} -> {extra_key}.")
                setting.check_random_extra(extra)
                paired[setting.key] = extra_key
                paired[extra_key] = setting.key
            for state in setting.forced_states:
                if state.setting_key not in by_key or state.setting_key == setting.key:
                    raise ValueError(f"Invalid setting dependency: {setting.key} -> {state.setting_key}.")
        if self.conditions:
            keys = set(by_key)
            sources = {item.key for item in self.settings if not item.value_is_hidden}
            if self.structured:
                keys.update(field.key for field in self.structured.fields)
            targets: set[str] = set()
            for rule in self.conditions:
                if rule.source not in sources or not keys.issuperset(rule.targets) or targets.intersection(rule.targets):
                    raise ValueError(f"Invalid setting condition for {rule.source}.")
                if any(key in paired and paired[key] not in rule.targets for key in rule.targets):
                    raise ValueError(f"Condition for {rule.source} must cover both keys of a random range.")
                targets.update(rule.targets)
            if any(rule.source in targets for rule in self.conditions):
                raise ValueError("Conditional settings cannot be selectors.")

    @classmethod
    def from_mapping(cls, payload: Mapping[str, object]) -> NodeSettingList:
        raw_settings = payload.get("settings")
        if not isinstance(raw_settings, Sequence) or isinstance(raw_settings, (str, bytes)):
            raise ValueError("Node setting list settings are invalid.")
        settings: list[NodeSettingEntry] = []
        for raw_setting in raw_settings:
            if (entry := as_json_mapping(raw_setting)) is None:
                raise ValueError("Node setting list contained an invalid setting entry.")
            settings.append(NodeSettingEntry.from_mapping(entry))
        has_pending_changes = payload.get("has_pending_changes", False)
        if not isinstance(has_pending_changes, bool):
            raise ValueError("Node setting list has_pending_changes is invalid.")
        pending_change_count = payload.get("pending_change_count", 0)
        if isinstance(pending_change_count, bool) or not isinstance(pending_change_count, int):
            raise ValueError("Node setting list pending_change_count is invalid.")
        required_save_level_name = payload.get("required_save_level_name", Power_Level.user.name)
        if not isinstance(required_save_level_name, str) or not required_save_level_name:
            raise ValueError("Node setting list required_save_level_name is invalid.")
        required_reload_level_name = payload.get("required_reload_level_name", Power_Level.user.name)
        if not isinstance(required_reload_level_name, str) or not required_reload_level_name:
            raise ValueError("Node setting list required_reload_level_name is invalid.")
        return cls(
            app_name=_required_string(payload, "app_name"),
            app_friendly=_required_string(payload, "app_friendly"),
            node=_required_string(payload, "node"),
            editable_count=_required_int(payload, "editable_count"),
            restricted_count=_required_int(payload, "restricted_count"),
            has_pending_changes=has_pending_changes,
            pending_change_count=pending_change_count,
            required_save_level_name=required_save_level_name,
            required_reload_level_name=required_reload_level_name,
            settings=tuple(settings),
            revision=_optional_string(payload, "revision"),
            structured=StructuredSettings.model_validate(payload["structured"]) if payload.get("structured") is not None else None,
            conditions=_CONDITIONS.validate_python(payload.get("conditions", ())),
        )

    def to_mapping(self) -> dict[str, object]:
        return {
            "app_name": self.app_name,
            "app_friendly": self.app_friendly,
            "node": self.node,
            "editable_count": self.editable_count,
            "restricted_count": self.restricted_count,
            "has_pending_changes": self.has_pending_changes,
            "pending_change_count": self.pending_change_count,
            "required_save_level_name": self.required_save_level_name,
            "required_reload_level_name": self.required_reload_level_name,
            "settings": [setting.to_mapping() for setting in self.settings],
            "revision": self.revision,
            "structured": self.structured.model_dump(mode="json") if self.structured is not None else None,
            "conditions": [condition.model_dump(mode="json") for condition in self.conditions],
        }


@dataclass(frozen=True, slots=True)
class NodeSettingMutationResult:
    app_name: str
    app_friendly: str
    node: str
    setting_key: str
    message: str
    setting: NodeSettingEntry

    def __post_init__(self) -> None:
        if self.setting_key != self.setting.key:
            raise ValueError("Setting update returned an inconsistent key.")
        if self.setting.value_is_hidden and self.message != setting_update_message(self.app_friendly, self.setting.label):
            raise ValueError("Masked settings require a redacted update message.")

    @classmethod
    def from_mapping(cls, payload: Mapping[str, object]) -> NodeSettingMutationResult:
        raw_setting = as_json_mapping(payload.get("setting"))
        if raw_setting is None:
            raise ValueError("Node setting mutation result setting is invalid.")
        return cls(
            app_name=_required_string(payload, "app_name"),
            app_friendly=_required_string(payload, "app_friendly"),
            node=_required_string(payload, "node"),
            setting_key=_required_string(payload, "setting_key"),
            message=_required_string(payload, "message"),
            setting=NodeSettingEntry.from_mapping(raw_setting),
        )

    def to_mapping(self) -> dict[str, object]:
        return {
            "app_name": self.app_name,
            "app_friendly": self.app_friendly,
            "node": self.node,
            "setting_key": self.setting_key,
            "message": self.message,
            "setting": self.setting.to_mapping(),
        }


@dataclass(frozen=True, slots=True)
class NodeSettingsActionResult:
    app_name: str
    app_friendly: str
    node: str
    message: str

    @classmethod
    def from_mapping(cls, payload: Mapping[str, object]) -> NodeSettingsActionResult:
        return cls(
            app_name=_required_string(payload, "app_name"),
            app_friendly=_required_string(payload, "app_friendly"),
            node=_required_string(payload, "node"),
            message=_required_string(payload, "message"),
        )

    def to_mapping(self) -> dict[str, object]:
        return {
            "app_name": self.app_name,
            "app_friendly": self.app_friendly,
            "node": self.node,
            "message": self.message,
        }
