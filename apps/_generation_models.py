"""Shared Factorio Generation contracts. Only the node owns the two JSON documents."""

import base64
from enum import StrEnum
from typing import Annotated, Final, Literal, Self

from pydantic import AfterValidator, AwareDatetime, Field, StrictBool, StrictFloat, StrictInt, model_validator

from ._config_models import ConfigModel, ConfigRevision

GENERATION_ROUTE: Final = "/factorio/generation"
_MAX_EXCHANGE_LENGTH = 262_144
# Factorio stores autoplace control values as single-precision floats.
_FLOAT32_MAX = float.fromhex("0x1.fffffep+127")
_FLOAT32_MIN_SUBNORMAL = 2.0**-149


type PreviewSource = Literal["exchange", "running-world", "repair"]


class GenerationPath(StrEnum):
    SETTINGS = ""
    EXCHANGE = "/map-exchange-string"
    EXPORT = "/map-exchange-string/export"
    RUNNING_WORLD = "/running-world"
    REPAIR = "/repair"
    APPLY = "/apply"

    @property
    def preview_source(self) -> PreviewSource:
        match self:
            case GenerationPath.EXCHANGE:
                return "exchange"
            case GenerationPath.RUNNING_WORLD:
                return "running-world"
            case GenerationPath.REPAIR:
                return "repair"
            case _:
                raise ValueError("This route cannot produce a generation preview.")


def normalise_factorio_map_exchange_string(raw_value: str) -> str:
    normalised = "".join(raw_value.split())
    if not normalised.startswith(">>>") or not normalised.endswith("<<<"):
        raise ValueError("Factorio map exchange strings must start with `>>>` and end with `<<<`.")
    if not 7 <= len(normalised) <= _MAX_EXCHANGE_LENGTH:
        raise ValueError("Factorio map exchange string has an invalid length.")
    try:
        base64.b64decode(normalised[3:-3], validate=True)
    except ValueError:
        raise ValueError("Factorio map exchange string is not valid base64 data.") from None
    return normalised


type ExchangeText = Annotated[str, AfterValidator(normalise_factorio_map_exchange_string)]
type ControlField = Literal["frequency", "size", "richness"]
type ControlCategory = Literal["resources", "terrain", "cliffs", "enemy"]
type GenerationValue = StrictInt | Annotated[StrictFloat, Field(allow_inf_nan=False)]
type ControlValue = Annotated[StrictFloat, Field(ge=0, allow_inf_nan=False)]
type GenerationNumberKind = Literal["integer", "number", "minutes", "scale", "bias"]


class FactorioGenerationRevision(ConfigModel):
    """Both map files and the installed defaults used for resets and repairs."""

    map_settings: ConfigRevision
    map_gen_settings: ConfigRevision
    map_settings_example: ConfigRevision | None


class GenerationRange(ConfigModel):
    """Display units and slider bounds. Loaded values are never clamped."""

    minimum: float
    maximum: float
    step: float
    default: float | None


class GenerationNumber(GenerationRange):
    group: str
    label: str
    kind: GenerationNumberKind
    reset: Literal["remove", "installed"] = "remove"
    hint: str | None = None
    value: GenerationValue | None = None
    expression: str | None = None


class GenerationToggle(ConfigModel):
    group: str
    label: str
    value: StrictBool


class GenerationControl(ConfigModel):
    planet: str | None
    category: ControlCategory
    configured: StrictBool
    label: str
    enabled: StrictBool
    values: dict[ControlField, ControlValue | None]


class GenerationForm(ConfigModel):
    missing_world_settings: tuple[str, ...]
    numbers: dict[str, GenerationNumber]
    toggles: dict[str, GenerationToggle]
    elevation: str
    elevation_choices: dict[str, str]
    controls: dict[str, GenerationControl]
    control_ranges: dict[ControlField, GenerationRange]
    control_labels: dict[ControlCategory, dict[ControlField, str]]


class GenerationState(ConfigModel):
    app_name: str
    space_age_enabled: StrictBool
    map_exchange_available: StrictBool
    offline_parser_available: StrictBool
    running_world_mapgen_available: StrictBool
    revision: FactorioGenerationRevision | None
    form: GenerationForm | None
    load_error: str | None

    @model_validator(mode="after")
    def _consistent_state(self) -> Self:
        loaded = self.load_error is None
        if (self.form is not None) != loaded or (self.revision is not None) != loaded:
            raise ValueError("Generation requires a complete form and revision or a load error.")
        if self.running_world_mapgen_available and not self.map_exchange_available:
            raise ValueError("A running-world snapshot requires a running game.")
        return self


class GenerationControlEdit(ConfigModel):
    enabled: StrictBool | None = None
    values: dict[ControlField, ControlValue | None] = Field(default_factory=dict)

    @model_validator(mode="after")
    def _validate_edit(self) -> Self:
        if self.enabled is None and not self.values:
            raise ValueError("Specify a control change.")
        if self.enabled is False and self.values:
            raise ValueError("A disabled control cannot also set values.")
        for value in self.values.values():
            if value and not _FLOAT32_MIN_SUBNORMAL <= value <= _FLOAT32_MAX:
                raise ValueError("Control value is outside Factorio's numeric range.")
        if self.values.get("frequency") == 0:
            raise ValueError("Frequency must be positive. Disable the control to set its size to zero.")
        if self.enabled and self.values.get("size") == 0:
            raise ValueError("An enabled control requires a positive size or the game default.")
        return self


class GenerationSelection(ConfigModel):
    revision: FactorioGenerationRevision


class GenerationUpdate(GenerationSelection):
    """Only supplied keys change. Null numbers reset to game defaults."""

    numbers: dict[str, GenerationValue | None] = Field(default_factory=dict)
    toggles: dict[str, StrictBool] = Field(default_factory=dict)
    elevation: str | None = None
    controls: dict[str, GenerationControlEdit] = Field(default_factory=dict)

    @model_validator(mode="after")
    def _require_edit(self) -> Self:
        if not (self.numbers or self.toggles or self.controls or self.elevation is not None):
            raise ValueError("Specify at least one generation change.")
        return self


class MapExchangeString(ConfigModel):
    map_exchange_string: ExchangeText


class MapExchangeConsent(ConfigModel):
    """Allow console Lua for this request only. The online-player gate still applies."""

    allow_disabling_achievements: StrictBool = False


class MapExchangeSelection(GenerationSelection, MapExchangeConsent):
    pass


class MapExchangeImport(MapExchangeSelection, MapExchangeString):
    pass


class GenerationApply(GenerationSelection):
    preview_id: str = Field(pattern=r"^[0-9a-f]{32}$")


class GenerationFiles(ConfigModel):
    """Exact file text for reviewing replacements, including unrecognised mod data."""

    map_gen_settings: str
    map_settings: str


class GenerationPreview(GenerationApply):
    app_name: str
    source: PreviewSource
    expires_at: AwareDatetime
    before: GenerationFiles
    after: GenerationFiles
