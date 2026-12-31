import json
import logging
import math
import secrets
from collections.abc import Callable, Generator, Iterable, KeysView, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field
from enum import StrEnum
from functools import cache, cached_property, lru_cache
from hashlib import blake2b, file_digest
from logging import Logger
from pathlib import Path
from threading import Lock
from types import MappingProxyType
from typing import ClassVar, Generic, Never, Protocol, TypeAlias, TypeVar, cast
from xml.etree.ElementTree import ParseError

import hikari
from pydantic import TypeAdapter

from _async_utils import run_blocking_owned
from _audit import audit_log
from _errors import require_type
from _file import FileStamp, atomic_write_files, file_stamp, optional_file_stamp
from _security import Access_Control, Power_Level
from apps._config import App_Config, AppVersion, normalise_app_version
from apps._save_transactions import RECOVERY_REQUIRED, pending_import
from apps._setting_metadata import (
    DEFAULT_HINTS, RESTART_HINTS, SETTING_SOURCE_LABEL, ReferenceOptions, ReferenceResolver, ReferenceSourceName, SettingHints,
    SettingsConflictError as SettingsConflictError, SettingValidationError, parse_setting_float, validate_input_unit,
)
from apps._setting_models import SettingCondition, StructuredSetting, validate_change
from apps._structured_settings import SettingChange

log: Logger = logging.getLogger(__name__)
DraftSettingValue: TypeAlias = object | hikari.UndefinedType
type DraftState = tuple[int, tuple[tuple[str, DraftSettingValue], ...]]
SettingStateValue: TypeAlias = str | bool | int | float
RECENT_INPUT_LIMIT = 25
_SOURCE_NAME = TypeAdapter(ReferenceSourceName)


def _setting_flag(value: object, name: str) -> bool:
    if not isinstance(value, bool):
        raise TypeError(f"Setting {name} must be a bool.")
    return value


class PrivacyKind(StrEnum):
    HIDDEN = "hidden"
    SECRET = "secret"


@dataclass(frozen=True, slots=True)
class Privacy:
    """Mask a setting and control who may reveal it independently of edit access."""

    kind: PrivacyKind
    reveal_level: Power_Level

    def __post_init__(self) -> None:
        require_type(self.kind, PrivacyKind, "Invalid setting privacy kind.")
        require_type(self.reveal_level, Power_Level, "Privacy requires a reveal level.")

    @classmethod
    def hidden(cls, level: Power_Level) -> "Privacy":
        return cls(PrivacyKind.HIDDEN, level)

    @classmethod
    def secret(cls, level: Power_Level) -> "Privacy":
        return cls(PrivacyKind.SECRET, level)


def _validate_reference_source(source: str, provider: object) -> None:
    _SOURCE_NAME.validate_python(source, strict=True)
    if not callable(provider):
        raise TypeError("A reference source requires a callable provider.")


def reference_ids(values: Iterable[str]) -> ReferenceOptions:
    """Use exact IDs as labels, with deterministic ordering even for case variants."""
    return {name: name for name in sorted(values, key=lambda name: (name.casefold(), name))}


@dataclass(frozen=True, slots=True)
class SettingsFiles:
    """Files with their own revision that participate in a Settings save."""

    contents: Mapping[Path, bytes]
    check: Callable[[], None]


def watch_settings_files(*paths: Path) -> Callable[[], None]:
    """Guard files merged from disk during a save, including optional sources."""
    originals = {path: optional_file_stamp(path) for path in paths}

    def check() -> None:
        if any(optional_file_stamp(path) != original for path, original in originals.items()):
            raise SettingsConflictError("Configuration changed on disk during the update. Reload and try again.")

    return check


def file_reference_source(
    path: Callable[[], Path], read: Callable[[Path], ReferenceOptions],
) -> Callable[[], ReferenceOptions]:
    """Keep only the current index per instance and invalidate it on replacement or edit."""
    lock = Lock()

    @lru_cache(maxsize=1)
    def index(pointer: Path, stamp: FileStamp) -> ReferenceOptions:
        options = read(pointer)
        if file_stamp(pointer) != stamp:
            raise ValueError("The catalogue changed while it was being read.")
        return MappingProxyType(options)

    def load() -> ReferenceOptions:
        # Concurrent searches should share the first parse of a large registry.
        with lock:
            pointer = path()
            return index(pointer, file_stamp(pointer))

    return load


class Setting_Label(StrEnum):
    serv_name = "Server Name"
    serv_desc = "Server Description"
    max_player = "Max Players"
    map_name = "Map"
    motd = "MOTD"
    visibility = "Public"
    password = "Password"
    difficulty = "Difficulty"


SERVER_ACCESS_GROUP_LABEL = "Server & Access"
PROGRESSION_GROUP_LABEL = "Progression"


class Setting_Group(StrEnum):
    """Extensible base for app-specific setting groups."""

    @cached_property
    def sort_order(self) -> int:
        """Return this group's declaration order within its app-specific enum."""
        return tuple(type(self)).index(self)


T = TypeVar("T", default=object)


def _is_non_negative_int_text(raw_value: str) -> bool:
    return raw_value.isdecimal()


def is_signed_int_text(raw_value: str) -> bool:
    """Recognise integer setting text with an optional leading minus."""
    return _is_non_negative_int_text(raw_value.removeprefix("-"))


def _compose_raw_validator(
    primary: Callable[[str], bool],
    secondary: Callable[[str], bool] | None,
) -> Callable[[str], bool]:
    if secondary is None:
        return primary
    return lambda raw_value: primary(raw_value) and secondary(raw_value)


@dataclass(frozen=True, slots=True)
class ChoiceOption:
    value: str
    label: str = ""

    def __init__(self, value: str, label: str = "") -> None:
        if not value:
            raise ValueError("ChoiceOption requires at least value")

        object.__setattr__(self, "value", value)
        object.__setattr__(self, "label", label or value)


@dataclass(frozen=True, slots=True, init=False)
class ChoiceSpec:
    options: tuple[ChoiceOption, ...]
    strict: bool = True
    _items: tuple[tuple[str, str], ...] = field(init=False, repr=False, compare=False)
    labels: Mapping[str, str] = field(init=False, repr=False, compare=False)

    def __init__(self, *options: ChoiceOption, strict: bool = True) -> None:
        if not options:
            raise ValueError("ChoiceSpec requires at least one option")

        object.__setattr__(self, "options", options)
        object.__setattr__(self, "strict", strict)
        object.__setattr__(self, "_items", tuple((option.label, option.value) for option in options))
        labels: dict[str, str] = {}
        for option in options:
            labels.setdefault(option.value, option.label)
        object.__setattr__(self, "labels", MappingProxyType(labels))

    @classmethod
    def discovered(cls, *options: ChoiceOption) -> "ChoiceSpec":
        """Keep filesystem-derived labels distinct from other labels and wire values."""
        reserved = {option.value for option in options}
        if len(reserved) != len(options):
            raise ValueError("Discovered choices require distinct values.")
        choices: list[ChoiceOption] = []
        for option in options:
            if option.label != option.value and option.label in reserved:
                label = f"{option.label} [{option.value}]"
                option = ChoiceOption(option.value, option.value if label in reserved else label)
            choices.append(option)
            reserved.add(option.label)
        return cls(*choices)

    def normalise_input(self, value: str) -> str:
        if value in self.labels:
            return value
        for option in self.options:
            if option.label == value:
                return option.value
        return value

    def choice_items(self) -> tuple[tuple[str, str], ...]:
        return self._items

    def raw_values(self) -> KeysView[str]:
        return self.labels.keys()


def validate_slider_choices(
    choices: Sequence[tuple[str, str]], parse_value: Callable[[str], object],
) -> tuple[int | float, ...]:
    """Validate ordered slider stops and return their numeric values."""
    if len(choices) < 2:
        raise ValueError("Sliders require at least two choices.")
    values: set[int | float] = set()
    labels: set[str] = set()
    parsed_values: list[int | float] = []
    for label, raw_value in choices:
        value = parse_value(raw_value)
        if (
            not isinstance(value, (int, float)) or isinstance(value, bool)
            or (isinstance(value, float) and not math.isfinite(value))
        ):
            raise ValueError("Slider choices must be finite numbers.")
        if not label.strip() or label != label.strip():
            raise ValueError("Slider labels must not be blank or contain surrounding whitespace.")
        if value in values or label.casefold() in labels:
            raise ValueError("Slider choices require distinct values and labels.")
        numeric_type = type(value)
        if numeric_type(raw_value) != value:
            raise ValueError("Slider labels must not shadow another numeric value.")
        try:
            numeric_label = int(label)
        except ValueError:
            try:
                numeric_label = float(label)
            except ValueError:
                numeric_label = None
        if numeric_label is not None and numeric_label != value:
            raise ValueError("Slider labels must not represent a different numeric value.")
        values.add(value)
        labels.add(label.casefold())
        parsed_values.append(value)
    return tuple(parsed_values)


@dataclass(frozen=True, slots=True)
class ForcedSettingState:
    setting_key: str
    value: SettingStateValue

    def __post_init__(self) -> None:
        if not self.setting_key.strip():
            raise ValueError("ForcedSettingState requires a setting_key.")


@dataclass(frozen=True, slots=True, init=False)
class SettingStateForceRule:
    when_value: SettingStateValue
    forced_states: tuple[ForcedSettingState, ...]

    def __init__(self, when_value: SettingStateValue, *forced_states: ForcedSettingState) -> None:
        if not forced_states:
            raise ValueError("SettingStateForceRule requires at least one forced state.")

        object.__setattr__(self, "when_value", when_value)
        object.__setattr__(self, "forced_states", tuple[ForcedSettingState, ...](forced_states))


class SettingSpec(Generic[T]):
    """Shared parsing, validation, and UI metadata for a setting type.

    Numeric sliders use choices as ordered stops; non-strict choices also allow numeric input.
    """

    def __init__(
        self,
        python_type: type[T],
        choice_spec: ChoiceSpec | None = None,
        *,
        hints: SettingHints = DEFAULT_HINTS,
        allow_blank: bool = False,
        privacy: Privacy | None = None,
        raw_validator: Callable[[str], bool] | None = None,
        slider: bool = False,
        input_unit: str | None = None,
    ) -> None:
        self.python_type: type[T] = python_type
        self.allow_blank: bool = allow_blank
        if privacy is not None:
            require_type(privacy, Privacy, "Invalid setting privacy policy.")
        self.privacy = privacy
        hints.check_kind(self.type_name)
        self.hints = hints
        if hints.reference is not None and privacy is not None:
            raise ValueError("Confidential settings cannot expose reference catalogues.")
        if hints.special_values:
            if choice_spec and choice_spec.raw_values() & hints.special_values.keys():
                raise ValueError("Special values already supply their own choices.")
            choice_spec = ChoiceSpec(
                *(ChoiceOption(raw, label) for raw, label in hints.special_values.items()),
                *(choice_spec.options if choice_spec else ()),
                strict=choice_spec.strict if choice_spec else False,
            )
        self.choice_spec = self._checked_choices(choice_spec)
        self.raw_validator: Callable[[str], bool] | None = raw_validator
        self.slider = _setting_flag(slider, "slider")
        validate_input_unit(input_unit)
        self.input_unit: str | None = input_unit
        if slider and (python_type not in {int, float} or privacy is not None):
            raise ValueError("Sliders require a visible numeric setting.")

    def _checked_choices(self, choices: ChoiceSpec | None) -> ChoiceSpec | None:
        reference = self.hints.reference
        if reference is not None and choices is not None and choices.strict != reference.strict:
            raise ValueError("Inline choices must match the reference policy.")
        return choices

    def read_choices(self) -> ChoiceSpec | None:
        """Return the catalogue for a lookup without modifying the editor's snapshot."""
        return self.choice_spec

    def _validate_slider_choices(self) -> None:
        if not self.slider:
            return
        validate_slider_choices(self.choice_items(), self.parse_input)

    @property
    def type_name(self) -> str:
        return getattr(self.python_type, "__name__", type(self.python_type).__name__)

    @property
    def supports_recent_inputs(self) -> bool:
        return self.privacy is None and self.python_type in {str, int} and not self.strict_choice and not (
            self.hints.reference and self.hints.reference.strict
        )

    @property
    def strict_choice(self) -> bool:
        return self.choice_spec.strict if self.choice_spec is not None else False

    @property
    def choices(self) -> ChoiceSpec | None:
        return self.choice_spec

    def normalise_input(self, value: str) -> str:
        if self.choice_spec is None or (self.hints.reference and not self.choice_spec.strict):
            return value
        normalised = self.choice_spec.normalise_input(value)
        if (
            self.slider and self.choice_spec.strict
            and normalised not in self.choice_spec.raw_values()
            and (self.raw_validator is None or self.raw_validator(normalised))
        ):
            try:
                parsed = self.parse(normalised)
            except ValueError:
                return normalised
            for option in self.choice_spec.options:
                if self.parse(option.value) == parsed:
                    return option.value
        return normalised

    def choice_items(self) -> tuple[tuple[str, str], ...]:
        if self.choice_spec is None:
            return ()
        return self.choice_spec.choice_items()

    def _parse_input(self, value: str, *, loading: bool = False) -> T:
        if value == "" and self.allow_blank:
            return self.blank_value()
        if self.raw_validator is not None and not self.raw_validator(value):
            raise ValueError(f"`{value}` not valid")
        if (
            self.choice_spec is not None and self.choice_spec.strict
            and not (loading and self.hints.reference) and value not in self.choice_spec.raw_values()
        ):
            raise IndexError(f"{value} must match provided choices")
        parsed = self.parse(value)
        self.validate_value(parsed)
        return parsed

    def parse_input(self, raw_value: str, *, allow_reference_labels: bool = True) -> T:
        if allow_reference_labels or self.hints.reference is None:
            raw_value = self.normalise_input(raw_value)
        return self._parse_input(raw_value)

    def parse_loaded_input(self, raw_value: str) -> T:
        # Stored IDs can outlive their catalogue entry and coincide with another entry's label.
        if self.hints.reference is None:
            raw_value = self.normalise_input(raw_value)
        return self._parse_input(raw_value, loading=True)

    def choice_label_for_value(self, value: T | hikari.UndefinedType) -> str | None:
        if self.choice_spec is None or isinstance(value, hikari.UndefinedType):
            return None
        if isinstance(value, str) and self.hints.reference:
            return self.choice_spec.labels.get(value)
        if type(value) is int and (label := self.choice_spec.labels.get(str(value))) is not None:
            return label
        for option in self.choice_spec.options:
            try:
                if self.parse(option.value) == value:
                    return option.label
            except Exception:
                continue
        return None

    def display_value(self, value: T | hikari.UndefinedType) -> str:
        if isinstance(value, hikari.UndefinedType):
            return "undefined"
        label = self.choice_label_for_value(value)
        raw_value = str(value)
        if label is None or label == raw_value:
            return raw_value
        return f"{label} ({raw_value})"

    def serialise_value(self, value: T | hikari.UndefinedType) -> str:
        if isinstance(value, hikari.UndefinedType):
            return ""
        if isinstance(value, str):
            return value
        if type(value) is not self.python_type and not (self.python_type is float and type(value) is int):
            raise TypeError(f"Expected a {self.python_type.__name__} value.")
        if isinstance(value, bool):
            return "true" if value else "false"
        return str(value)

    def input_text(self, value: T | hikari.UndefinedType) -> str:
        label = self.choice_label_for_value(value)
        return label if label is not None else self.serialise_value(value)

    def label_text(self, value: T | hikari.UndefinedType) -> str:
        label = self.choice_label_for_value(value)
        return label if label is not None else self.display_value(value)

    def blank_value(self) -> T:
        raise ValueError("Blank input is not supported for this setting type.")

    def parse(self, raw_value: str) -> T:
        del raw_value
        raise NotImplementedError

    def validate_value(self, value: T) -> None:
        del value


class StringSettingSpec(SettingSpec[str]):
    def __init__(
        self,
        choice_spec: ChoiceSpec | None = None,
        *,
        hints: SettingHints = DEFAULT_HINTS,
        discover_choices: Callable[[], ChoiceSpec] | None = None,
        allow_blank: bool = False,
        max_length: int | None = None,
        privacy: Privacy | None = None,
        raw_validator: Callable[[str], bool] | None = None,
    ) -> None:
        super().__init__(
            str,
            choice_spec,
            allow_blank=allow_blank,
            hints=hints,
            privacy=privacy,
            raw_validator=raw_validator,
        )
        if max_length is not None and max_length <= 0:
            raise ValueError("Setting maximum length must be positive.")
        self.max_length = max_length
        if discover_choices is not None and (hints.reference is None or choice_spec is not None):
            raise ValueError("Discovered choices require a reference source without fixed choices.")
        self.discover_choices = discover_choices

    def read_choices(self) -> ChoiceSpec | None:
        if self.discover_choices is None:
            return self.choice_spec
        return self._checked_choices(self.discover_choices())

    def validate_value(self, value: str) -> None:
        if self.max_length is not None and len(value) > self.max_length:
            raise ValueError(f"must be at most {self.max_length} characters")
        if not value.isascii():
            # Escaped properties can contain unpaired surrogates that cannot cross the Settings API.
            value.encode("utf-8")

    def blank_value(self) -> str:
        return ""

    def parse(self, raw_value: str) -> str:
        return raw_value


_DEFAULT_BOOL_CHOICE_SPEC = ChoiceSpec(
    ChoiceOption("true", "Enabled"),
    ChoiceOption("false", "Disabled"),
)


class BoolSettingSpec(SettingSpec[bool]):
    def __init__(
        self,
        choice_spec: ChoiceSpec | None = None,
        *,
        hints: SettingHints = DEFAULT_HINTS,
        privacy: Privacy | None = None,
        raw_validator: Callable[[str], bool] | None = None,
    ) -> None:
        super().__init__(
            bool,
            choice_spec or _DEFAULT_BOOL_CHOICE_SPEC,
            hints=hints,
            privacy=privacy,
            raw_validator=raw_validator,
        )

    def parse(self, raw_value: str) -> bool:
        lowered = raw_value.strip().lower()
        if lowered in {"1", "true", "yes", "on"}:
            return True
        if lowered in {"0", "false", "no", "off"}:
            return False
        raise ValueError(f"{raw_value} is not recognisable bool equivalent")


class IntSettingSpec(SettingSpec[int]):
    @staticmethod
    def _unit_suffix(unit: str | None) -> str:
        if unit is None:
            return ""
        return "%" if unit == "%" else f" {unit}"

    @classmethod
    def with_slider(
        cls,
        stops: Sequence[int],
        *,
        hints: SettingHints = DEFAULT_HINTS,
        min_value: int | None = None,
        max_value: int | None = None,
        allow_negative: bool = False,
        input_unit: str | None = None,
    ) -> "IntSettingSpec":
        """Build integer slider presets while preserving custom numeric input."""
        suffix = cls._unit_suffix(input_unit)
        return cls(
            ChoiceSpec(*(ChoiceOption(str(value), f"{value}{suffix}") for value in stops), strict=False),
            hints=hints,
            min_value=min_value,
            max_value=max_value,
            allow_negative=allow_negative,
            slider=True,
            input_unit=input_unit,
        )

    def __init__(
        self,
        choice_spec: ChoiceSpec | None = None,
        *,
        hints: SettingHints = DEFAULT_HINTS,
        min_value: int | None = None,
        max_value: int | None = None,
        allow_negative: bool = False,
        privacy: Privacy | None = None,
        raw_validator: Callable[[str], bool] | None = None,
        slider: bool = False,
        input_unit: str | None = None,
    ) -> None:
        if not allow_negative and any(raw.startswith("-") for raw in hints.special_values):
            raise ValueError("Negative special values require signed integer input.")
        self.allow_negative = allow_negative
        builtin_validator = is_signed_int_text if allow_negative else _is_non_negative_int_text
        super().__init__(
            int,
            choice_spec,
            hints=hints,
            privacy=privacy,
            raw_validator=_compose_raw_validator(builtin_validator, raw_validator),
            slider=slider,
            input_unit=input_unit,
        )
        self.min_value = min_value
        self.max_value = max_value
        self._validate_slider_choices()

    def normalise_input(self, value: str) -> str:
        # Labels from earlier preset lists remain valid custom inputs after the stops change.
        raw = super().normalise_input(value)
        if raw == value and self.slider and not self.strict_choice and self.input_unit:
            raw = raw.removesuffix(self._unit_suffix(self.input_unit))
        return raw

    def parse(self, raw_value: str) -> int:
        return int(raw_value)

    def validate_value(self, value: int) -> None:
        self.hints.check_number(value, self.min_value, self.max_value)


class FloatSettingSpec(SettingSpec[float]):
    def __init__(
        self,
        choice_spec: ChoiceSpec | None = None,
        *,
        hints: SettingHints = DEFAULT_HINTS,
        min_value: float | None = None,
        max_value: float | None = None,
        privacy: Privacy | None = None,
        raw_validator: Callable[[str], bool] | None = None,
        slider: bool = False,
        input_unit: str | None = None,
    ) -> None:
        super().__init__(
            float,
            choice_spec,
            hints=hints,
            privacy=privacy,
            raw_validator=raw_validator,
            slider=slider,
            input_unit=input_unit,
        )
        self.min_value = min_value
        self.max_value = max_value
        self._validate_slider_choices()

    def parse(self, raw_value: str) -> float:
        return parse_setting_float(raw_value)

    def validate_value(self, value: float) -> None:
        if not math.isfinite(value):
            raise ValueError("Values must be finite numbers.")
        self.hints.check_number(value, self.min_value, self.max_value)


class _SettingRegistration(Protocol):
    """Register heterogeneous settings without making mutable Setting[T] covariant."""

    def _as_option(self) -> "Setting[object]": ...


def setting_update_message(app_name: str, label: str, display_value: str | None = None) -> str:
    detail = "" if display_value is None else f": {display_value}"
    return f"{app_name} setting `{label}` updated{detail}. Use Save Settings to apply your changes."


class Setting(Generic[T]):
    """Represents a config option with metadata, current value, and a typed spec."""

    label: str
    key: str
    path: tuple[str, ...]
    spec: SettingSpec[T]
    value: T | hikari.UndefinedType
    default: T
    power_level: Power_Level
    group: Setting_Group | None
    source_label: str | None
    desc: str | None
    edit_block_reason: str | None
    paragraph: bool
    min_app_version: AppVersion | None
    max_app_version: AppVersion | None
    forced_state_rules: tuple[SettingStateForceRule, ...]
    show_in_settings: bool
    _recent_inputs: dict[int | None, tuple[str, ...]]

    def __init__(
        self,
        value_type: SettingSpec[T],
        label: str | Setting_Label,
        key: str,
        path: Sequence[str],
        *,
        default: T,
        value: T | hikari.UndefinedType = hikari.UNDEFINED,
        power_level: Power_Level = Power_Level.admin,
        group: Setting_Group | None = None,
        source_label: str | None = None,
        desc: str | None = None,
        paragraph: bool = False,
        min_app_version: AppVersion | str | None = None,
        max_app_version: AppVersion | str | None = None,
        forced_state_rules: Sequence[SettingStateForceRule] = (),
        swap_group: str | None = None,
        show_in_settings: bool = True,
    ) -> None:
        self.spec = value_type
        self.path = tuple(path)
        self.key = key
        self.default = self.normalise_declared_value(default)
        if not isinstance(value, hikari.UndefinedType):
            self.value = self.normalise_declared_value(value)
        else:
            self.value = value
        if isinstance(label, Setting_Label):
            label = label.value
        self.label = label.title()
        self.power_level = power_level
        if group is not None:
            require_type(group, Setting_Group, "Setting group must be a Setting_Group value or None.")
        self.group = group
        self.source_label = SETTING_SOURCE_LABEL.validate_python(source_label) if source_label is not None else None
        self.desc = desc
        self.edit_block_reason = None
        if paragraph and self.spec.slider:
            raise ValueError("Slider settings cannot use paragraph input.")
        self.paragraph = paragraph
        self.min_app_version = normalise_app_version(min_app_version)
        self.max_app_version = normalise_app_version(max_app_version)
        self.forced_state_rules = tuple(forced_state_rules)
        self.swap_group = swap_group
        self.show_in_settings = _setting_flag(show_in_settings, "show_in_settings")
        if (
            self.min_app_version is not None
            and self.max_app_version is not None
            and not self.min_app_version.is_at_most(self.max_app_version)
        ):
            raise ValueError("Setting minimum app version must not exceed maximum app version.")
        self._recent_inputs = {}

    @property
    def value_type(self) -> type[T]:
        return self.spec.python_type

    def normalise_declared_value(self, value: T) -> T:
        """Defaults and dependency rules use exact IDs, even for retired entries."""
        if self.spec.hints.reference and not isinstance(value, str):
            raise ValueError("References require string identifiers.")
        raw = self.spec.serialise_value(value)
        return self.spec.parse_loaded_input(raw) if self.spec.hints.reference else self.spec.parse_input(raw)

    def _as_option(self) -> "Setting[object]":
        return cast(Setting[object], self)

    def _section(self, data: dict[str, object], *, create: bool) -> dict[str, object]:
        for key in self.path:
            child = data.setdefault(key, {}) if create else data[key]
            if not isinstance(child, dict):
                raise ValueError(f"Expected an object at {key!r} while accessing setting {self.key!r}.")
            data = cast(dict[str, object], child)
        return data

    def get(self, data: dict[str, object]) -> T | hikari.UndefinedType:
        try:
            raw_value = self._section(data, create=False).get(self.key, hikari.UNDEFINED)
        except KeyError:
            raw_value = hikari.UNDEFINED
        if isinstance(raw_value, hikari.UndefinedType):
            log.warning("App setting missing, using default @ %s", "/".join((*self.path, self.key)))
            self.value = self.default
            return self.default
        try:
            text = self.spec.serialise_value(cast(T, raw_value))
        except Exception as error:
            self._raise_invalid_value(error, stored=True)
        self.load_value(text)
        return self.value

    def set(self, data: dict[str, object]) -> None:
        self._section(data, create=True)[self.key] = self.require_value()

    def normalise_input(self, value: str) -> str:
        return self.spec.normalise_input(value)

    def choice_items(self) -> tuple[tuple[str, str], ...]:
        return self.spec.choice_items()

    def choice_label_for_value(self, value: T | hikari.UndefinedType | None = None) -> str | None:
        current_value = self.value if value is None else value
        if current_value is None:
            return None
        return self.spec.choice_label_for_value(current_value)

    def display_value(self) -> str:
        return self.spec.display_value(self.value)

    def serialise_value(self) -> str:
        return self.spec.serialise_value(self.require_value())

    def require_value(self) -> T:
        if isinstance(self.value, hikari.UndefinedType):
            raise ValueError(f"Setting {self.key!r} has not been loaded.")
        return self.value

    @property
    def recent_inputs(self) -> tuple[str, ...]:
        """History from direct updates, separate from every actor's history."""
        return self.recent_inputs_for(None)

    def recent_inputs_for(self, actor_user_id: int | None) -> tuple[str, ...]:
        if not self.supports_recent_inputs:
            return ()
        return self._recent_inputs.get(actor_user_id, ())

    @property
    def supports_recent_inputs(self) -> bool:
        return self.spec.supports_recent_inputs

    def can_reveal(self, acl: Access_Control, actor_user_id: int) -> bool:
        privacy = self.privacy
        return self.show_in_settings and privacy is not None and acl.can(actor_user_id, privacy.reveal_level)

    @property
    def redact_value(self) -> bool:
        """Exclude confidential values from messages and history regardless of reveal access."""
        return self.privacy is not None

    def update_message(self, app_name: str, value: T | hikari.UndefinedType) -> str:
        display_value = None if self.redact_value else self.spec.display_value(value)
        return setting_update_message(app_name, self.label, display_value)

    @property
    def allows_blank_input(self) -> bool:
        return self.spec.allow_blank

    @property
    def privacy(self) -> Privacy | None:
        return self.spec.privacy

    @property
    def strict_choice(self) -> bool:
        return self.spec.strict_choice

    @property
    def choices(self) -> ChoiceSpec | None:
        return self.spec.choices

    @property
    def validator(self) -> Callable[[str], bool] | None:
        return self.spec.raw_validator

    @property
    def type_name(self) -> str:
        return self.spec.type_name

    def supports_app_version(self, app_version: AppVersion | None) -> bool:
        if self.min_app_version is None and self.max_app_version is None:
            return True
        if app_version is None:
            return False
        if self.min_app_version is not None and not app_version.is_at_least(self.min_app_version):
            return False
        if self.max_app_version is not None and not app_version.is_at_most(self.max_app_version):
            return False
        return True

    def _remember_input(self, value: T | hikari.UndefinedType, *, actor_user_id: int | None = None) -> None:
        if not self.supports_recent_inputs:
            return
        recent_value = self.spec.hints.submitted_text(self.spec.serialise_value(value))
        if not recent_value:
            return
        previous = self._recent_inputs.get(actor_user_id, ())
        if previous and previous[0] == recent_value:
            return
        self._recent_inputs[actor_user_id] = (
            recent_value, *(item for item in previous if item != recent_value),
        )[:RECENT_INPUT_LIMIT]

    def parse_input(self, value: str, *, resolve: ReferenceResolver | None = None) -> T:
        """Validate an edit without changing the loaded value or draft state."""
        parsed = self.parse_candidate(value)
        if parsed != self.value:
            self.check_reference(parsed, resolve)
        return parsed

    def parse_candidate(self, value: str, *, allow_reference_labels: bool = True) -> T:
        """Check local constraints before a batch's selectors determine catalogue access."""
        if self.edit_block_reason:
            raise ValueError(self.edit_block_reason)
        if self.spec.hints.reference and isinstance(self.value, str) and self.value == value:
            return self.value
        try:
            parsed_value = self.spec.parse_input(value, allow_reference_labels=allow_reference_labels)
        except Exception as error:
            self._raise_invalid_value(error, stored=False)
        if not value.strip() and not self.allows_blank_input:
            raise ValueError("Setting value must not be empty.")
        return parsed_value

    def check_reference(self, value: object, resolve: ReferenceResolver | None) -> None:
        reference = self.spec.hints.reference
        if reference is None or self.choices is not None or (value == "" and self.allows_blank_input):
            return
        if not isinstance(value, str):
            raise ValueError("References require string identifiers.")
        reference.check_value(value, resolve)

    def update(self, value: str, *, remember_input: bool = False) -> None:
        self.value = self.parse_input(value)
        if remember_input:
            self._remember_input(self.value)

    def load_value(self, value: str) -> None:
        try:
            self.value = self.spec.parse_loaded_input(value)
        except Exception as error:
            self._raise_invalid_value(error, stored=True)

    def _raise_invalid_value(self, error: Exception, *, stored: bool) -> Never:
        reason = "Invalid stored value" if stored else "Invalid value"
        log.warning("%s: key=%s type=%s", reason, self.key, self.type_name)
        if self.redact_value:
            raise ValueError(f"{reason} for {self.label}.") from None
        raise ValueError(f"{reason} for {self.label}: {error}") from error

    def __str__(self) -> str:
        return self.label

    def __repr__(self) -> str:
        return self.key

    def __eq__(self, other: object) -> bool:
        if not isinstance(other, Setting):
            return NotImplemented
        return self.value == cast(Setting[object], other).value

    def __lt__(self, other: object) -> bool:
        if not isinstance(other, Setting):
            return NotImplemented
        return self._sort_key < other._sort_key

    @property
    def _sort_key(self) -> tuple[int, str, int, str, str]:
        if self.group is None:
            return (0, "", 0, self.label.casefold(), self.key.casefold())
        group_type = type(self.group)
        group_type_id = f"{group_type.__module__}.{group_type.__qualname__}"
        return (1, group_type_id, self.group.sort_order, self.label.casefold(), self.key.casefold())


class App_Settings:
    mutations_require_event_loop: ClassVar[bool] = False
    _loaded_files: tuple[bytes, ...] = ()
    _live_update: Callable[[Callable[[], None]], None] | None = None
    config_warning: str | None = None
    _settings_by_label: dict[str, Setting[object]]
    _settings_by_key: dict[str, Setting[object]]
    conditions: tuple[SettingCondition, ...] = ()
    default_hints = RESTART_HINTS

    def hints_for(self, spec: SettingSpec[T]) -> SettingHints:
        if spec.hints is DEFAULT_HINTS:
            return self.default_hints
        if spec.hints.applies is not None:
            return spec.hints
        return spec.hints.model_copy(update={"applies": self.default_hints.applies})

    def __init__(
        self,
        pointer: Path,
        options: Sequence[_SettingRegistration],
        *,
        version_getter: Callable[[], AppVersion | None] | None = None,
        allow_incompatible: bool = False,
    ) -> None:
        self.pointer = pointer
        self.allow_incompatible = allow_incompatible
        if not pointer.exists():
            raise FileNotFoundError("App_Settings file missing")
        self._settings_by_label = {}
        self._settings_by_key = {}
        self._choice_specs: list[StringSettingSpec] = []
        self._reference_sources: dict[str, Callable[[], ReferenceOptions]] = {}
        self._swap_groups: dict[str, list[Setting[object]]] = {}
        self._version_getter = version_getter

        self._options = sorted((option._as_option() for option in options), key=lambda setting: setting._sort_key)
        for setting in self._options:
            key = setting.key.casefold()
            if not key.strip() or key in self._settings_by_key:
                raise ValueError(f"Empty or duplicate setting key: {setting.key!r}.")
            self._settings_by_key[key] = setting
            self._settings_by_label.setdefault(setting.label.casefold(), setting)
            if isinstance(setting.spec, StringSettingSpec) and setting.spec.discover_choices is not None:
                self._choice_specs.append(setting.spec)
            if setting.swap_group is not None:
                self._swap_groups.setdefault(setting.swap_group, []).append(setting)
        self._linked_maximums: list[tuple[Setting[object], Setting[object]]] = []
        self._loaded_limits: dict[str, tuple[object, object]] = {}
        for item in self._options:
            if not (key := item.spec.hints.max_value_key):
                continue
            source = self._setting_for_exact_key(key)
            if (
                source is None or source.key != key or source is item or source.value_type is not int
                or source.redact_value or not source.show_in_settings
            ):
                raise ValueError(f"Invalid maximum source for {item.key}: {key}.")
            self._linked_maximums.append((item, source))
        for key, members in self._swap_groups.items():
            first = members[0]
            if not key.strip() or len(members) < 2 or any(
                item.value_type is not str or not item.strict_choice or item.redact_value
                or not item.show_in_settings or item.power_level != first.power_level
                or item.min_app_version != first.min_app_version or item.max_app_version != first.max_app_version
                or item.spec.choices != first.spec.choices
                for item in members
            ):
                raise ValueError(f"Swap group {key!r} requires matching visible choices, versions and permissions.")
        self._validate_forced_state_rules()
        if allow_incompatible:
            self.load_from_config()
        else:
            self.load()

    def register_reference_source(self, source: str, provider: Callable[[], ReferenceOptions]) -> None:
        """Register a lazy ID-to-label mapping. A field must opt in before clients can query it."""
        _validate_reference_source(source, provider)
        if source in self._reference_sources:
            raise ValueError(f"Duplicate setting reference source: {source}.")
        self._reference_sources[source] = provider

    def reference_options(self, source: str) -> ReferenceOptions:
        provider = self._reference_sources.get(source)
        if provider is None:
            raise ValueError(f"Unknown setting reference source: {source}.")
        try:
            return provider()
        except (OSError, ValueError) as error:
            # Adapter exceptions can include local paths and configuration contents.
            log.warning("Cannot read setting reference source %s: %s", source, type(error).__name__)
            raise SettingsConflictError(f"Reference source {source} is unavailable.") from None

    def set_version_getter(self, version_getter: Callable[[], AppVersion | None] | None) -> None:
        self._version_getter = version_getter

    @property
    def has_version_getter(self) -> bool:
        return self._version_getter is not None

    @property
    def app_version(self) -> AppVersion | None:
        if self._version_getter is None:
            return None
        return self._version_getter()

    @property
    def available_options(self) -> list[Setting[object]]:
        """Return supported settings without discovering maps or saves for their controls."""
        app_version = self.app_version
        return [setting for setting in self._options if setting.supports_app_version(app_version)]

    @property
    def options(self) -> list[Setting[object]]:
        """Return available settings with up-to-date controls for editing."""
        self.refresh_choices()
        return self.available_options

    def refresh_choices(self) -> None:
        """Refresh any inline choices that depend on this instance's installed content."""
        for spec in self._choice_specs:
            spec.choice_spec = spec.read_choices()

    @property
    def settings_page_options(self) -> list[Setting[object]]:
        """Return settings intentionally exposed on the ordinary Settings page."""

        return [setting for setting in self.options if setting.show_in_settings]

    def load(self) -> set[str]:
        if self.allow_incompatible or self.config_warning:
            changed = self.load_from_config()
            self.require_loaded()
            return changed
        return self._reload()

    def _reload(self, live_update: Callable[[], None] | None = None) -> set[str]:
        """Reload as a unit and report changes for reconciling pending edits."""
        previous = [(item, item.value, item.desc, item.edit_block_reason) for item in self._options]
        conditions = self.conditions
        try:
            if live_update is None:
                loaded = self._file_digests()
                self._load()
                self._loaded_files = loaded
            else:
                # Live adapters record the new digests when writing the cache.
                live_update()
        except Exception:
            for item, value, description, reason in previous:
                item.value, item.desc, item.edit_block_reason = value, description, reason
            self.conditions = conditions
            raise
        self._remember_linked_values()
        self.config_warning = None
        return {item.key for item, value, _, reason in previous if item.value != value or item.edit_block_reason != reason}

    def require_loaded(self) -> None:
        if self.config_warning:
            raise SettingsConflictError(self.config_warning)

    def uses_config_file(self, path: Path) -> bool:
        """Adapters can include additional files merged into the structured editor."""
        return any(source.resolve() == path for source in self.scalar_files)

    def load_from_config(self) -> set[str]:
        """Keep raw configuration accessible when a game outgrows the Settings schema."""
        try:
            return self._reload()
        except (ValueError, TypeError, LookupError, ParseError) as error:
            self.config_warning = "Settings cannot load the current configuration. Repair it in Configs to resume editing."
            log.warning("Settings unavailable after config load: file=%s error=%s", self.pointer, type(error).__name__)
            return set()

    def _load(self) -> None:
        raise NotImplementedError

    async def prepare_live_reload(self) -> Callable[[], None] | None:
        """Fetch live values before reserving storage. Commit them only after checking the revision."""
        return None

    def _commit_live_update(self, update: Callable[[], None]) -> None:
        """Publish background readbacks under the same reservation as editor writes."""
        if self._live_update is None:
            self._reload(update)
        else:
            self._live_update(update)

    def save(self) -> object:
        raise NotImplementedError

    def save_scalars(self, keys: set[str]) -> None:
        """Adapters can narrow a write when the edited fields are independent."""
        del keys
        self.save()

    @property
    def scalar_files(self) -> tuple[Path, ...]:
        """Files rewritten from loaded values. Adapters check other sources when merging edits."""
        return (self.pointer,)

    def _file_digests(self) -> tuple[bytes, ...]:
        """An identical atomic rewrite or rollback must not invalidate a later save."""
        digests: list[bytes] = []
        for path in self.scalar_files:
            with path.open("rb") as source:
                digests.append(file_digest(source, blake2b).digest())
        return tuple(digests)

    def _write_settings_files(
        self, contents: Mapping[Path, bytes], *, check_merged: Callable[[], None] | None = None,
        extra: SettingsFiles | None = None,
    ) -> None:
        """Track successful writes from every entry point, including game startup and live refresh."""
        self.require_loaded()
        if extra and extra.contents:
            if contents.keys() & extra.contents.keys():
                raise ValueError("Multiple settings target the same file.")
            contents = {**contents, **extra.contents}
        digests = tuple(
            blake2b(contents[path]).digest() if path in contents else previous
            for path, previous in zip(self.scalar_files, self._loaded_files, strict=True)
        )

        def check_sources() -> None:
            self.check_files_current()
            if check_merged is not None:
                check_merged()
            if extra:
                extra.check()

        atomic_write_files(contents, before_replace=check_sources)
        self._loaded_files = digests
        self._remember_linked_values()

    def files_changed(self) -> bool:
        return self._loaded_files != self._file_digests()

    def check_files_current(self) -> None:
        self.require_loaded()
        try:
            changed = self.files_changed()
        except (FileNotFoundError, IsADirectoryError):
            raise SettingsConflictError("Settings file missing. Restore the file and reload settings.") from None
        if changed:
            raise SettingsConflictError("Settings files changed on disk. Reload from disk before saving.")

    def structured_fields(self) -> tuple[StructuredSetting, ...]:
        """Return the adapter's current non-secret structured fields, before applying caller permissions."""
        return ()

    def structured_by_key(self) -> Mapping[str, StructuredSetting]:
        """Use the same unambiguous field for authorisation, validation and persistence."""
        fields: dict[str, StructuredSetting] = {}
        for item in self.structured_fields():
            if item.key in fields or item.key.casefold() in self._settings_by_key:
                raise ValueError(f"Duplicate structured setting key: {item.key!r}.")
            fields[item.key] = item
        return MappingProxyType(fields)

    def save_structured(
        self, changes: Mapping[str, SettingChange], *, snapshot: SettingsSnapshot | None = None,
    ) -> None:
        """Persist structured changes and the prepared scalar values in the same transaction."""
        del changes, snapshot
        raise ValueError("This app does not support structured edits.")

    def apply_draft_update(
        self,
        *,
        setting: Setting[T],
        value: object,
        drafts: dict[str, DraftSettingValue],
    ) -> None:
        if setting.swap_group is not None:
            previous = drafts.get(setting.key, setting.value)
            if previous != value:
                for other in self._swap_groups[setting.swap_group]:
                    if other is not setting and drafts.get(other.key, other.value) == value:
                        self._set_draft(other, previous, drafts)
                        break
        self._set_draft(setting, value, drafts)

    @staticmethod
    def _set_draft(setting: Setting[T], value: object, drafts: dict[str, DraftSettingValue]) -> None:
        if value == setting.value:
            drafts.pop(setting.key, None)
            return
        drafts[setting.key] = value

    def _remember_linked_values(self) -> None:
        for item, source in self._linked_maximums:
            self._loaded_limits[item.key] = (item.value, source.value)

    def validate_draft(self, resolved: Mapping[str, object], edits: Mapping[str, object]) -> None:
        """Check relationships after all edits, implicit changes and forced values have settled."""
        for item, source in self._linked_maximums:
            if not item.supports_app_version(self.app_version):
                continue
            value = resolved.get(item.key, item.value)
            maximum = resolved.get(source.key, source.value)
            # Preserve pre-existing mismatches on unrelated writes, including direct adapter saves.
            if item.key not in edits and source.key not in edits and (value, maximum) == self._loaded_limits[item.key]:
                continue
            if type(value) is not int or type(maximum) is not int:
                raise TypeError("Linked maximums require integer values.")
            if value > maximum:
                raise SettingValidationError.scalar(
                    item.key, f"{item.label} cannot exceed {source.label} ({maximum}).", source.key,
                )

    def _setting_for_exact_key(self, setting_key: str) -> Setting[object] | None:
        return self._settings_by_key.get(setting_key.casefold())

    def inactive_conditions(self, resolved: Mapping[str, object]) -> tuple[SettingCondition, ...]:
        inactive: list[SettingCondition] = []
        for condition in self.conditions:
            source = self.get_setting(condition.source)
            if source is None or source.redact_value or not source.show_in_settings or source.key != condition.source:
                raise ValueError(f"Invalid conditional setting source {condition.source!r}.")
            current = resolved.get(source.key, source.value)
            if source.spec.serialise_value(current) not in condition.values:
                inactive.append(condition)
        return tuple(inactive)

    @staticmethod
    def _normalise_declared_setting_value(
        setting: Setting[object],
        value: SettingStateValue,
        *,
        context: str,
    ) -> object:
        try:
            return setting.normalise_declared_value(value)
        except Exception as xcp:
            raise ValueError(f"{context}: {xcp}") from xcp

    def _validate_forced_state_rules(self) -> None:
        for setting in self._options:
            for rule in setting.forced_state_rules:
                self._normalise_declared_setting_value(
                    setting,
                    rule.when_value,
                    context=f"Invalid forced-state trigger for {setting.key}",
                )
                seen_target_keys: set[str] = set[str]()
                for forced_state in rule.forced_states:
                    target_setting = self._setting_for_exact_key(forced_state.setting_key)
                    if target_setting is None:
                        raise ValueError(
                            f"Forced-state rule for {setting.key} references unknown setting {forced_state.setting_key!r}."
                        )
                    target_key = target_setting.key.casefold()
                    if target_key == setting.key.casefold():
                        raise ValueError(f"Forced-state rule for {setting.key} cannot target itself.")
                    if target_key in seen_target_keys:
                        raise ValueError(
                            f"Forced-state rule for {setting.key} targets {target_setting.key!r} more than once."
                        )
                    seen_target_keys.add(target_key)
                    if setting.power_level < target_setting.power_level:
                        raise ValueError(
                            f"Forced-state rule for {setting.key} cannot target higher-permission setting "
                            f"{target_setting.key}."
                        )
                    self._normalise_declared_setting_value(
                        target_setting,
                        forced_state.value,
                        context=f"Invalid forced-state value for {setting.key} -> {target_setting.key}",
                    )

    def resolve_draft_values(
        self, drafts: Mapping[str, DraftSettingValue], *, options: Sequence[Setting[object]] | None = None,
    ) -> dict[str, object]:
        supported_settings = self.options if options is None else options
        explicit = {
            item.key: drafts[item.key] for item in supported_settings
            if item.key in drafts and drafts[item.key] is not hikari.UNDEFINED
        }
        sources = [item for item in supported_settings if item.forced_state_rules]
        if not sources:
            return explicit
        max_iterations = len(supported_settings) * sum(len(item.forced_state_rules) for item in sources)
        resolved = explicit

        for _ in range(max_iterations):
            # A rule can disable another trigger. Retain only the effects of still-active rules.
            next_resolved = explicit.copy()
            forced_assignments: dict[str, tuple[object, str]] = {}
            for setting in sources:
                effective_value = resolved.get(setting.key, setting.value)
                if isinstance(effective_value, hikari.UndefinedType):
                    continue
                for rule in setting.forced_state_rules:
                    rule_value = self._normalise_declared_setting_value(
                        setting,
                        rule.when_value,
                        context=f"Invalid forced-state trigger for {setting.key}",
                    )
                    if effective_value != rule_value:
                        continue
                    for forced_state in rule.forced_states:
                        target_setting = self.get_setting(forced_state.setting_key)
                        if target_setting is None:
                            continue
                        forced_value = self._normalise_declared_setting_value(
                            target_setting,
                            forced_state.value,
                            context=f"Invalid forced-state value for {setting.key} -> {target_setting.key}",
                        )
                        existing_assignment = forced_assignments.get(target_setting.key)
                        if existing_assignment is not None and existing_assignment[0] != forced_value:
                            raise ValueError(
                                "Conflicting forced-state rules for "
                                f"{target_setting.key}: {existing_assignment[1]} vs {setting.key}."
                            )
                        forced_assignments[target_setting.key] = (forced_value, setting.key)

            for target_key, (forced_value, _) in forced_assignments.items():
                target_setting = self.get_setting(target_key)
                if target_setting is None:
                    continue
                if forced_value == target_setting.value:
                    next_resolved.pop(target_key, None)
                    continue
                next_resolved[target_key] = forced_value

            if next_resolved == resolved:
                return next_resolved
            resolved = next_resolved

        raise ValueError("Forced setting-state rules did not converge.")

    @property
    def friendly_options(self) -> list[str]:
        return [s.label for s in self.options]

    def get_setting(self, ident: str) -> Setting[object] | None:
        ident = ident.casefold()
        setting = self._settings_by_key.get(ident) or self._settings_by_label.get(ident)
        if setting is None or not setting.supports_app_version(self.app_version):
            return None
        return setting

    @property
    def max_player(self) -> int | None:
        setting = self.get_setting(Setting_Label.max_player)
        if setting and isinstance(setting.value, int):
            return setting.value
        return None

    @property
    def server_name(self) -> str | None:
        setting = self.get_setting(Setting_Label.serv_name)
        if setting and isinstance(setting.value, str):
            return setting.value
        return None


@dataclass(frozen=True, slots=True)
class SettingsSnapshot:
    """An actor's effective values and pending changes from one dependency resolution."""

    values: Mapping[str, DraftSettingValue] = field(repr=False)
    pending_originals: Mapping[str, DraftSettingValue] = field(repr=False)
    required_level: Power_Level
    revision: str
    options: tuple[Setting[object], ...]
    structured_by_key: Mapping[str, StructuredSetting]

    @property
    def pending_keys(self) -> KeysView[str]:
        return self.pending_originals.keys()

    @property
    def page_options(self) -> tuple[Setting[object], ...]:
        return tuple(item for item in self.options if item.show_in_settings)

    @property
    def structured(self) -> tuple[StructuredSetting, ...]:
        return tuple(self.structured_by_key.values())

    def structured_field(self, key: str) -> StructuredSetting:
        try:
            return self.structured_by_key[key]
        except KeyError:
            raise ValueError(f"Unknown structured setting {key!r}.") from None

    def value_for(self, setting: Setting[T]) -> T | hikari.UndefinedType:
        return cast(T | hikari.UndefinedType, self.values[setting.key])

    def loaded_value_for(self, setting: Setting[T]) -> T | hikari.UndefinedType:
        """Keep saved values and their revision consistent across concurrent edits."""
        return cast(T | hikari.UndefinedType, self.pending_originals.get(setting.key, self.values[setting.key]))


class Settings_Manager:
    def __init__(self, config: App_Config, settings: App_Settings) -> None:
        self.config = config
        self.app = settings
        self._drafts: dict[int, dict[str, object | hikari.UndefinedType]] = {}
        self._revision_key = secrets.token_bytes(32)
        self._config_generation = 0
        self._draft_conflicts: dict[int, set[str]] = {}
        self._storage_lock = Lock()
        self.app._live_update = self._commit_live_update
        had_version_getter = self.app.has_version_getter
        self.app.set_version_getter(lambda: self.config.version)
        if not had_version_getter and not self.app.config_warning:
            self.app.load()

    def _current_options(self) -> list[Setting[object]]:
        """Discover choices and prune unavailable drafts under the storage reservation."""
        options = self.app.options
        if not self._drafts:
            return options
        supported_keys = {setting.key for setting in options if setting.edit_block_reason is None}
        for actor_key, drafts in tuple(self._drafts.items()):
            unsupported_keys = drafts.keys() - supported_keys
            for setting_key in unsupported_keys:
                drafts.pop(setting_key)
            if unsupported_keys:
                log.info(
                    "Discarded unavailable setting drafts: app=%s actor=%s setting_keys=%s",
                    self.config.name, actor_key, sorted(unsupported_keys),
                )
            self._sync_drafts(actor_key, drafts)
        return options

    def _actor_key(self, actor_user_id: int) -> int:
        return int(actor_user_id)

    def draft_state(self, actor_user_id: int) -> DraftState:
        """Capture only what can change during authorisation, without scanning game catalogues."""
        drafts = self._drafts.get(self._actor_key(actor_user_id))
        return self._config_generation, tuple(drafts.items()) if drafts else ()

    def _reconcile_drafts(self, changed: set[str], previous_conditions: tuple[SettingCondition, ...]) -> None:
        """Keep independent edits, retire redundant ones and flag overlapping writes."""
        self._config_generation += 1
        if not self._drafts:
            return
        # A reload may replace world-specific settings with identically named fields from another world.
        expired = {
            key for rule in previous_conditions
            if rule.on_inactive == "block" and rule not in self.app.conditions
            for key in rule.targets
        }
        for actor_key, drafts in tuple(self._drafts.items()):
            for key, value in tuple(drafts.items()):
                setting = self.app.get_setting(key)
                if key in expired or setting is None or setting.edit_block_reason or value == setting.value:
                    del drafts[key]
            self._sync_drafts(actor_key, drafts)
            if conflicts := changed.intersection(drafts):
                self._draft_conflicts.setdefault(actor_key, set()).update(conflicts)

    def _sync_drafts(self, actor: int, drafts: dict[str, DraftSettingValue]) -> None:
        if drafts:
            self._drafts[actor] = drafts
        else:
            self._drafts.pop(actor, None)
        if (conflicts := self._draft_conflicts.get(actor)) is not None:
            conflicts.intersection_update(drafts)
            if not conflicts:
                del self._draft_conflicts[actor]

    def has_pending_changes(self, actor_user_id: int) -> bool:
        return bool(self._resolved_drafts(actor_user_id))

    def pending_change_count(self, actor_user_id: int) -> int:
        return len(self._resolved_drafts(actor_user_id))

    def has_pending_value(self, actor_user_id: int, setting: Setting[T]) -> bool:
        return setting.key in self._resolved_drafts(actor_user_id)

    def pending_change_level(self, actor_user_id: int) -> Power_Level | None:
        options = self.app.available_options
        return self._draft_change_level(self._resolved_drafts(actor_user_id, options), options)

    @staticmethod
    def _draft_change_level(
        drafts: Mapping[str, object], options: Sequence[Setting[object]],
    ) -> Power_Level | None:
        return max((setting.power_level for setting in options if setting.key in drafts), default=None)

    def required_save_level(self, actor_user_id: int) -> Power_Level:
        return self.pending_change_level(actor_user_id) or Power_Level.user

    def required_reload_level(self, actor_user_id: int) -> Power_Level:
        return self.pending_change_level(actor_user_id) or Power_Level.user

    def value_for(self, setting: Setting[T], actor_user_id: int) -> T | hikari.UndefinedType:
        drafts = self._resolved_drafts(actor_user_id)
        draft_value = drafts.get(setting.key, hikari.UNDEFINED)
        if isinstance(draft_value, hikari.UndefinedType):
            return setting.value
        return cast(T, draft_value)

    def _resolved_drafts(
        self, actor_user_id: int, options: Sequence[Setting[object]] | None = None,
    ) -> dict[str, object]:
        if options is None:
            options = self.app.available_options
        return self.app.resolve_draft_values(self._drafts.get(self._actor_key(actor_user_id), {}), options=options)

    def is_active(self, actor_user_id: int, key: str) -> bool:
        """Use the actor's current selector values for conditional lookups."""
        if not any(key in rule.targets for rule in self.app.conditions):
            return True
        inactive = self.app.inactive_conditions(self._resolved_drafts(actor_user_id, self.app.available_options))
        return not any(key in rule.targets for rule in inactive)

    def snapshot(self, actor_user_id: int) -> SettingsSnapshot:
        with self.read_snapshot(actor_user_id) as snapshot:
            return snapshot

    @contextmanager
    def read_snapshot(self, actor_user_id: int) -> Generator[SettingsSnapshot]:
        """Keep mutable choices and conditions stable while rendering a snapshot."""
        with self.reserve_storage(read_only=True):
            self.app.require_loaded()
            yield self._snapshot(actor_user_id)

    def _snapshot(self, actor_user_id: int) -> SettingsSnapshot:
        options = self._current_options()
        drafts = self._resolved_drafts(actor_user_id, options)
        structured = self.app.structured_by_key()
        values = {setting.key: setting.value for setting in options}
        originals = {key: values[key] for key in drafts}
        values.update(drafts)
        return SettingsSnapshot(
            values=MappingProxyType(values),
            pending_originals=MappingProxyType(originals),
            required_level=self._draft_change_level(drafts, options) or Power_Level.user,
            revision=self.revision(actor_user_id, options=options, structured=structured.values()),
            options=tuple(options),
            structured_by_key=structured,
        )

    def revision(
        self, actor_user_id: int, *, options: Sequence[Setting[object]] | None = None,
        structured: Iterable[StructuredSetting] | None = None,
    ) -> str:
        """Bind the editor to loaded values, choices and this actor's drafts without exposing secrets."""
        drafts = self._drafts.get(self._actor_key(actor_user_id), {})
        state = [
            (setting.key, setting.spec.serialise_value(setting.value),
             setting.spec.serialise_value(drafts[setting.key]) if setting.key in drafts else None,
             setting.choice_items(), setting.swap_group, setting.edit_block_reason)
            for setting in (self.app.options if options is None else options)
        ]
        if structured is None:
            structured = self.app.structured_fields()
        nested = [
            (item.key, item.renderer, item.unavailable, item.source_revision or item.model_dump(mode="json"))
            for item in structured
        ]
        conditions = [condition.model_dump() for condition in self.app.conditions]
        payload = json.dumps((actor_user_id, self._config_generation, state, nested, conditions)).encode()
        return blake2b(payload, key=self._revision_key, digest_size=32).hexdigest()

    def current_input_value(self, setting: Setting[T], actor_user_id: int) -> str:
        return setting.spec.input_text(self.value_for(setting, actor_user_id))

    def display_value(self, setting: Setting[T], actor_user_id: int) -> str:
        return setting.spec.display_value(self.value_for(setting, actor_user_id))

    def label_text(self, setting: Setting[T], actor_user_id: int) -> str:
        return setting.spec.label_text(self.value_for(setting, actor_user_id))

    def _prepare_edits(
        self, actor_key: int, edits: Sequence[tuple[Setting[T], str]], options: Sequence[Setting[object]],
        *, allow_reference_labels: bool, saving: bool = False, structured: Mapping[str, SettingChange] | None = None,
        snapshot: SettingsSnapshot | None = None,
    ) -> tuple[dict[str, DraftSettingValue], dict[str, object]]:
        """Keep explicit drafts separate from derived values so cancelling a trigger undoes its effects."""
        proposed = self._drafts.get(actor_key, {}).copy()
        parsed: dict[str, T] = {}
        for setting, text in edits:
            if self.app.get_setting(setting.key) is not setting:
                raise ValueError(f"Setting {setting.key!r} is no longer available. Reload settings.")
            if setting.key in parsed:
                raise ValueError(f"Duplicate edit for {setting.label}.")
            try:
                value = setting.parse_candidate(text, allow_reference_labels=allow_reference_labels)
                self.app.apply_draft_update(setting=setting, value=value, drafts=proposed)
            except (SettingsConflictError, SettingValidationError):
                raise
            except ValueError as error:
                message = f"Invalid value for {setting.label}." if setting.redact_value else str(error)
                raise SettingValidationError.scalar(setting.key, message) from None
            parsed[setting.key] = value
        resolved = self.app.resolve_draft_values(proposed, options=options)
        discarded = False
        inactive = self.app.inactive_conditions(resolved)
        for condition in inactive:
            for key in condition.targets:
                submitted = key in parsed or (structured is not None and key in structured)
                if condition.on_inactive == "block":
                    if saving and (submitted or key in proposed):
                        raise SettingsConflictError(condition.reason)
                elif submitted:
                    if key in parsed:
                        raise SettingValidationError.scalar(key, condition.reason)
                    raise SettingValidationError.structured(key, condition.reason)
                elif key in proposed:
                    del proposed[key]
                    discarded = True
        if discarded:
            resolved = self.app.resolve_draft_values(proposed, options=options)
        resolve = self.app.reference_options
        if saving and (structured or len(resolved) > 1):
            resolve = cache(resolve)
        for key, value in resolved.items():
            if not saving and (key not in parsed or any(key in rule.targets for rule in inactive)):
                continue
            setting = self.app.get_setting(key)
            if setting is None:
                continue
            if setting.edit_block_reason:
                raise SettingValidationError.scalar(key, setting.edit_block_reason)
            # Pending choices can outlive a save file or an installed map.
            if (
                saving and setting.strict_choice and parsed.get(key) != value
                and not (value == "" and setting.allows_blank_input)
                and setting.spec.choice_label_for_value(value) is None
            ):
                raise SettingsConflictError(
                    f"The selected value for {setting.label} is no longer available. Choose another value or reload settings."
                )
            try:
                setting.check_reference(value, resolve)
            except SettingsConflictError:
                raise
            except ValueError as error:
                raise SettingValidationError.scalar(key, str(error)) from None
        if structured:
            available = snapshot.structured_by_key if snapshot else self.app.structured_by_key()
            for key, change in structured.items():
                field = available.get(key)
                if field is None:
                    raise ValueError("Unknown or unavailable structured setting.")
                validate_change(field, change, resolve)
        self.app.validate_draft(resolved, parsed)
        return proposed, resolved

    def update_setting(
        self,
        actor_user_id: int,
        setting: Setting[T],
        value: str,
        *,
        remember_input: bool = False,
        allow_reference_labels: bool = True,
        expected: DraftState | None = None,
    ) -> None:
        actor_key = self._actor_key(actor_user_id)
        with self.reserve_storage():
            self.app.require_loaded()
            self._check_snapshot(actor_key, expected)
            proposed, resolved = self._prepare_edits(
                actor_key, [(setting, value)], self._current_options(), allow_reference_labels=allow_reference_labels,
            )
            if conflicts := self._draft_conflicts.get(actor_key):
                conflicts.discard(setting.key)
            self._sync_drafts(actor_key, proposed)
            if remember_input:
                setting._remember_input(cast(T, proposed.get(setting.key, setting.value)), actor_user_id=actor_key)
        audit_log(
            "setting.draft_updated",
            actor_user_id=actor_key,
            app_name=self.config.name,
            setting_key=setting.key,
            setting_label=setting.label,
            power_level=setting.power_level.name,
            has_pending_value=setting.key in resolved,
            pending_change_count=len(resolved),
        )

    @contextmanager
    def reserve_storage(self, *, read_only: bool = False) -> Generator[None]:
        """Exclude cross-thread saves and settings changes without waiting on another loop."""
        if not self._storage_lock.acquire(blocking=False):
            raise SettingsConflictError("A save or settings change is already in progress.")
        try:
            if not read_only and pending_import(self.config.directory):
                raise SettingsConflictError(RECOVERY_REQUIRED)
            yield
        finally:
            self._storage_lock.release()

    def _refresh_loaded_settings(
        self, *, allow_incompatible: bool = False, live_update: Callable[[], None] | None = None,
    ) -> None:
        conditions = self.app.conditions
        if live_update is None:
            changed = self.app.load_from_config() if allow_incompatible else self.app.load()
        else:
            changed = self.app._reload(live_update)
        if not self.app.config_warning and (changed or live_update is None):
            self._reconcile_drafts(changed, conditions)

    def _commit_live_update(self, update: Callable[[], None]) -> None:
        with self.reserve_storage():
            self._refresh_loaded_settings(live_update=update)

    def refresh_from_config(self, paths: tuple[Path, ...]) -> str | None:
        """Refresh under the writer's reservation without applying another actor's draft."""
        try:
            if any(map(self.app.uses_config_file, paths)):
                self._refresh_loaded_settings(allow_incompatible=True)
        except Exception as error:
            # The raw commit is already durable. Never offer a retry of the write itself.
            self.app.config_warning = "Settings could not refresh from disk. Check the files and reload Settings."
            log.warning("Settings refresh failed: app=%s error=%s", self.config.name, type(error).__name__)
        return self.app.config_warning

    def refresh_from_disk(self, *, force: bool = False) -> None:
        """Reconcile startup or recovery with disk without writing files or applying drafts."""
        with self.reserve_storage():
            if force or self.app.config_warning or self.app.files_changed():
                self._refresh_loaded_settings(
                    allow_incompatible=self.app.allow_incompatible or self.app.config_warning is not None,
                )

    def _check_snapshot(self, actor: int, snapshot: SettingsSnapshot | DraftState | None) -> None:
        # Access checks can yield between taking the snapshot and reserving storage.
        if snapshot is None:
            return
        if isinstance(snapshot, SettingsSnapshot):
            # A world, map or supported game version can change without a settings write.
            changed = snapshot.revision != self.revision(actor)
        else:
            changed = snapshot != self.draft_state(actor)
        if changed:
            raise SettingsConflictError("Configuration changed. Review the latest settings before continuing.")

    async def run_mutation[R, **P](self, operation: Callable[P, R], /, *args: P.args, **kwargs: P.kwargs) -> R:
        """Keep file I/O off the event loop and retain ownership through cancellation."""
        if self.app.mutations_require_event_loop:
            return operation(*args, **kwargs)
        return await run_blocking_owned(operation, *args, **kwargs)

    async def reload(self, actor_user_id: int, *, snapshot: SettingsSnapshot | DraftState) -> None:
        update = await self.app.prepare_live_reload()
        await self.run_mutation(self.load, actor_user_id, snapshot=snapshot, live_update=update)

    def load(
        self, actor_user_id: int | None = None, *, snapshot: SettingsSnapshot | DraftState | None = None,
        live_update: Callable[[], None] | None = None,
    ) -> None:
        with self.reserve_storage():
            if actor_user_id is None:
                self.app.load()
                self._config_generation += 1
                self._drafts.clear()
                self._draft_conflicts.clear()
                return
            actor = self._actor_key(actor_user_id)
            self._check_snapshot(actor, snapshot)
            draft_count = len(self._drafts.get(actor, ()))
            self._refresh_loaded_settings(live_update=live_update)
            self._draft_conflicts.pop(actor, None)
            self._drafts.pop(actor, None)
            audit_log(
                "setting.drafts_reloaded",
                actor_user_id=self._actor_key(actor_user_id),
                app_name=self.config.name,
                discarded_draft_count=draft_count,
            )

    def save(
        self, actor_user_id: int, *, edits: Sequence[tuple[Setting[T], str]] = (),
        structured: Mapping[str, SettingChange] | None = None,
        snapshot: SettingsSnapshot | None = None, allow_reference_labels: bool = True,
        return_snapshot: bool = False, persist: Callable[[bool], None] | None = None,
    ) -> SettingsSnapshot | None:
        """Validate the entire batch before committing any of the actor's drafts."""
        with self.reserve_storage():
            actor_key = self._actor_key(actor_user_id)
            self.app.require_loaded()
            self._check_snapshot(actor_key, snapshot)
            conflicts = self._draft_conflicts.get(actor_key)
            if conflicts and conflicts.difference(item.key for item, _ in edits):
                raise SettingsConflictError("Another edit changed a pending setting. Re-enter the affected values or reload.")
            options = snapshot.options if snapshot else self._current_options()
            _, drafts = self._prepare_edits(
                actor_key, edits, options, saving=True, structured=structured, snapshot=snapshot,
                allow_reference_labels=allow_reference_labels,
            )
            self.app.check_files_current()
            # A separate list write has its own revision and does not invalidate other Settings drafts.
            if persist is not None and not (edits or structured or drafts):
                persist(False)
                return self._snapshot(actor_key) if return_snapshot else None
            previous_conditions = self.app.conditions
            previous_values = [(setting, setting.value) for setting in self.app._options]
            for setting in options:
                draft_value = drafts.get(setting.key, hikari.UNDEFINED)
                if isinstance(draft_value, hikari.UndefinedType):
                    continue
                setting.value = draft_value
            try:
                if persist is not None:
                    persist(True)
                elif structured:
                    self.app.save_structured(structured, snapshot=snapshot)
                else:
                    self.app.save_scalars(drafts.keys() | {setting.key for setting, _ in edits})
            except Exception:
                for setting, previous_value in previous_values:
                    setting.value = previous_value
                log.error(
                    "Settings save failed; restored loaded values and retained drafts: app=%s file=%s setting_keys=%s",
                    self.config.name, self.app.pointer, sorted(drafts),
                )
                raise
            self._drafts.pop(actor_key, None)
            self._draft_conflicts.pop(actor_key, None)
            changed = {item.key for item, previous in previous_values if item.value != previous}
            self._reconcile_drafts(changed, previous_conditions)
            for setting, _ in edits:
                setting._remember_input(setting.value, actor_user_id=actor_key)
            audit_log(
                "setting.drafts_saved",
                actor_user_id=actor_key,
                app_name=self.config.name,
                saved_setting_keys=sorted(drafts.keys() | (structured or {}).keys()),
                saved_setting_count=len(drafts) + len(structured or ()),
            )
            # A response must describe this write even if another actor saves immediately afterwards.
            return self._snapshot(actor_key) if return_snapshot else None


# AiviA APasz
