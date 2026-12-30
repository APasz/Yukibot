"""Scalar and structured Settings fixtures for node and browser checks."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Annotated, Literal, NamedTuple
from unittest.mock import Mock

import hikari
from pydantic import BaseModel, Field, TypeAdapter

from _security import Access_Control, Power_Level
from apps._setting_metadata import SettingHints
from apps._setting_models import SettingsEdit
from apps._settings import (
    BoolSettingSpec,
    ChoiceOption,
    ChoiceSpec,
    FloatSettingSpec,
    ForcedSettingState,
    IntSettingSpec,
    Privacy,
    Setting,
    SettingStateForceRule,
    StringSettingSpec,
)
from apps._structured_settings import (
    MinMax,
    SetValue,
    StructuredEdits,
    StructuredField,
    project_setting_schema,
)
from apps.minecraft import Minecraft_Setting_Group, Minecraft_Settings
from checks.node_api_helpers import (
    NodeAppStub,
    SettingsAppStub,
    _attach_settings,
    _build_app,
    _setting,
)
from checks.settings_helpers import _write_computercraft_config
from checks.workspace_helpers import USER
from node_api.service import NodeApiService


def _submit_structured(node: NodeApiService, app: NodeAppStub, field: StructuredField, value: object) -> None:
    assert app.settings
    actor = USER.discord_id
    change = SetValue.model_validate({"op": "set", "value": value})
    edit = SettingsEdit(
        action="save",
        revision=app.settings.revision(actor),
        values={},
        structured=StructuredEdits(version=1, changes={field.key: change}),
    )
    asyncio.run(node._app_operations.edit_settings(app=app, actor_user_id=actor, edit=edit))


def range_fixture(*, maximum: float | None = None) -> StructuredField:
    schema = TypeAdapter(
        Annotated[
            MinMax[Annotated[float, Field(ge=0, le=maximum, multiple_of=0.5)]],
            Field(json_schema_extra={"x-unit": "seconds"}),
        ]
    ).json_schema()
    return StructuredField(
        key="timer",
        label="Delay",
        group_label="Timers",
        permission_level="user",
        can_edit=True,
        description="Random delay",
        shape=project_setting_schema(schema),
        value=[1.5, 3],
    )


class _Coordinates(NamedTuple):
    x: float
    y: float
    z: float


_Byte = Annotated[int, Field(ge=0, le=255)]


class _Marker(BaseModel):
    position: _Coordinates
    tint: tuple[_Byte, _Byte, _Byte, Annotated[float, Field(ge=0, le=1)]] = Field(
        json_schema_extra={"x-settings": {"editor": "colour"}},
    )
    offset: _Coordinates | None = None


def tuple_fixture() -> StructuredField:
    marker = _Marker(position=_Coordinates(12.5, -2, 7), tint=(255, 0, 128, 0.5))
    return StructuredField(
        key="map.marker",
        label="Map marker",
        group_label="Map",
        permission_level="user",
        can_edit=True,
        description="Position and tint",
        shape=project_setting_schema(_Marker.model_json_schema()),
        value=marker.model_dump(mode="json", exclude_unset=True),
    )


def conditional_fixture() -> StructuredField:
    row = {
        "type": "object",
        "required": ["item", "count", "enabled", "message"],
        "properties": {
            "item": {"type": "string", "x-settings": {"reference": {"source": "items"}}},
            "count": {"type": "integer", "minimum": 1},
            "enabled": {"type": "boolean"},
            "message": {"type": "string"},
        },
        "x-conditions": {
            "item": {"source": "enabled", "values": [True]},
            "count": {"source": "enabled", "values": [True]},
            "message": {"source": "enabled", "values": [False]},
        },
    }
    return StructuredField(
        key="rewards",
        label="Rewards",
        group_label="Example",
        permission_level="user",
        can_edit=True,
        description="",
        shape=project_setting_schema({"type": "array", "items": row, "x-item-label": "Rule"}),
        value=[{"enabled": True, "item": "retired", "count": 2}, {"enabled": False, "message": "None"}],
    )


def variant_fixture() -> StructuredField:
    class Existing(BaseModel):
        mode: Literal["existing"]
        name: str
        file: str

    class Generate(BaseModel):
        mode: Literal["generate"]
        name: str
        seed: str

    schema = TypeAdapter(list[Annotated[Existing | Generate, Field(discriminator="mode")]]).json_schema()
    return StructuredField(
        key="worlds",
        label="Worlds",
        group_label="Worlds",
        permission_level="user",
        can_edit=True,
        description="Existing or generated worlds.",
        shape=project_setting_schema(schema),
        value=[{"mode": "existing", "name": "Test", "file": "game.zip"}],
    )


def settings_fixture() -> tuple[NodeApiService, NodeAppStub]:
    app = _build_app(Mock())
    speed = Setting(
        IntSettingSpec(
            ChoiceSpec(
                ChoiceOption("50", "Half"), ChoiceOption("100", "Normal"), ChoiceOption("200", "Double"), strict=False
            ),
            min_value=0,
            slider=True,
            input_unit="%",
        ),
        "XP multiplier",
        "xp",
        [],
        default=100,
        desc="Experience gained from kills.",
        power_level=Power_Level.user,
        group=Minecraft_Setting_Group.GAMEPLAY,
    )
    speed.update("100")
    render = Setting(
        BoolSettingSpec(),
        "Map rendering",
        "map",
        [],
        default=False,
        power_level=Power_Level.user,
        forced_state_rules=(SettingStateForceRule(True, ForcedSettingState("dashboard", True)),),
    )
    _attach_settings(
        app,
        SettingsAppStub(
            Path(__file__),
            [
                _setting(str, "Server name", "name", value="Alpha"),
                _setting(
                    str, "Password", "password", value="sample-secret", privacy=Privacy.secret(Power_Level.user)
                ),
                _setting(int, "Max players", "max", value="8"),
                _setting(str, "Admin only", "admin", value="Locked", power_level=Power_Level.root),
                _setting(bool, "Webdashboard", "dashboard", value="false"),
                _setting(bool, "Auto Pause", "auto_pause", value="false"),
                _setting(
                    bool,
                    "Visibility",
                    "visible",
                    value="true",
                    choice_spec=ChoiceSpec(
                        ChoiceOption("true", "Public"),
                        ChoiceOption("false", "Private"),
                    ),
                ),
                _setting(
                    int,
                    "Server listing",
                    "listing",
                    value="2",
                    choice_spec=ChoiceSpec(
                        ChoiceOption("0", "Hidden"),
                        ChoiceOption("2", "Public"),
                    ),
                ),
                _setting(
                    str,
                    "Map selection",
                    "level",
                    value="level-0",
                    choice_spec=ChoiceSpec(
                        *(ChoiceOption(f"level-{index}", f"Map {index}") for index in range(20)),
                    ),
                ),
                Setting(
                    IntSettingSpec(
                        min_value=0, allow_negative=True, hints=SettingHints(special_values={"-1": "Unlimited"})
                    ),
                    "Quest limit",
                    "quests",
                    [],
                    default=-1,
                    value=-1,
                    power_level=Power_Level.user,
                ),
                Setting(
                    FloatSettingSpec(min_value=-1.5, max_value=2.5, hints=SettingHints(step="0.05", precision=2)),
                    "Gravity",
                    "gravity",
                    [],
                    default=1.0,
                    value=1.0,
                    power_level=Power_Level.user,
                ),
                Setting(
                    StringSettingSpec(max_length=63, allow_blank=True),
                    "Welcome",
                    "welcome",
                    [],
                    default="",
                    value="",
                    paragraph=True,
                    power_level=Power_Level.user,
                ),
                Setting(
                    IntSettingSpec(ChoiceSpec(ChoiceOption("60", "1h"), ChoiceOption("30", "30m")), slider=True),
                    "Duration",
                    "duration",
                    [],
                    default=60,
                    value=60,
                    power_level=Power_Level.user,
                ),
                render,
                speed,
            ],
        ),
    )
    assert app.settings
    optional = app.settings.app.get_setting("auto_pause")
    assert optional
    optional.value = hikari.UNDEFINED
    acl = Mock(spec=Access_Control, _guests_enabled=True, level_of=Mock(return_value=Power_Level.user))
    acl.can = Access_Control.can.__get__(acl)
    acl.perm_check = Access_Control.perm_check.__get__(acl)
    service = NodeApiService()
    service.set_acl(acl)
    return service, app


def minecraft_fixture(root: Path, sudo: int) -> tuple[NodeApiService, NodeAppStub, Path]:
    properties = root / "server.properties"
    properties.write_text("level-name=world\n")
    path = _write_computercraft_config(root)
    app = _build_app(Mock())
    _attach_settings(app, Minecraft_Settings(properties))
    users = root / "users.json"
    users.write_text(f'{{"sudo": [{sudo}], "admin": [124]}}')
    node = NodeApiService()
    node.set_acl(Access_Control(users))
    return node, app, path
