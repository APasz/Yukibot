"""Exercise the workspace Settings editor against an isolated node and game."""

from __future__ import annotations

import asyncio
import json
import logging
from pathlib import Path
from typing import Annotated, Literal, NamedTuple
from unittest.mock import AsyncMock, Mock, patch

import hikari
import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
from pydantic import BaseModel, Field, TypeAdapter, ValidationError

from _security import Access_Control, Power_Level
from apps._setting_metadata import SETTING_ISSUES, ApplyTiming, SettingHints, SettingValidationError
from apps._setting_models import SettingCondition, SettingsEdit, StructuredSettings, supports_edit
from apps._structured_settings import (
    MinMax, SettingShape, SettingValue, SetValue, StructuredEdits, StructuredField, project_setting_schema,
)
from apps._settings import (
    BoolSettingSpec, ChoiceOption, ChoiceSpec, FloatSettingSpec, ForcedSettingState, IntSettingSpec,
    Setting, SettingSpec, SettingStateForceRule, SettingsConflictError, StringSettingSpec,
)
from apps.minecraft import Minecraft_Setting_Group
from checks.node_api_check import _attach_settings, _build_app, _DummyApp, _DummySettingsApp, _setting
from checks.workspace_shell_check import APP_NAME, BASE, NODE, USER
from node_api.service import NodeApiService
from node_api.settings import NodeSettingEntry
from node_api.settings_routes import register_settings_routes
from node_auth import NodeApiScope
from web_api.workspace_routes import create_workspace_router
from web_api.workspace_shell import AppSettings
from web_dash.node_transport import NodeHttpError
from web_dash.service import ModWebService


def test_structured_edits_are_lossless_and_distinguish_removal() -> None:
    data = {"seed": "18446744073709551615", "items": [None, "", False, 0, 0.5, {"flag": True}]}
    payload = {
        "version": 1,
        "changes": {
            "mod.settings": {"op": "set", "value": data},
            "mod.optional": {"op": "remove"},
            "mod.nullable": {"op": "set", "value": None},
        },
    }
    edits = StructuredEdits.model_validate(payload)
    assert edits.model_dump(mode="json", exclude_unset=True) == payload
    assert StructuredEdits.model_validate_json(edits.model_dump_json()) == edits
    invalid_edits: tuple[dict[str, object], ...] = (
        {"version": True, "changes": payload["changes"]},
        {"version": 1.0, "changes": payload["changes"]},
        {"version": 2, "changes": payload["changes"]},
        {"version": 1, "changes": {}},
        {"version": 1, "changes": {"field": {"op": "remove", "value": None}}},
        {"version": 1, "changes": {"field": {"op": "set"}}},
    )
    for bad in invalid_edits:
        with pytest.raises(ValidationError):
            StructuredEdits.model_validate(bad)
    for number in (2**53, -(2**53), float("nan"), float("inf")):
        with pytest.raises(ValidationError):
            SetValue.model_validate({"op": "set", "value": [{"seed": number}]})
    with pytest.raises(ValidationError, match="Reload cannot include edits"):
        SettingsEdit(revision="0" * 64, action="reload", values={}, structured=edits)


def test_structured_projection_stops_at_unknown_or_recursive_shapes() -> None:
    schema = project_setting_schema({
        "$defs": {"cycle": {"type": "array", "items": {"$ref": "#/$defs/cycle"}}},
        "type": "object",
        "properties": {
            "cycle": {"$ref": "#/$defs/cycle"},
            "external": {"$ref": "other.json"},
            "unrestricted": {"type": "array", "items": True},
            "constant": {"type": "boolean", "const": False},
            "choice": {"oneOf": [{"type": "string"}, {"type": "number"}]},
            "rules": {"type": "array", "items": {"type": "string"}, "uniqueItems": True},
        },
    })
    assert not schema.supported
    assert not schema.fields["cycle"].supported
    assert schema.fields["external"].kind == "unknown"
    assert not schema.fields["unrestricted"].supported
    lookahead = project_setting_schema({"type": "string", "pattern": "(?=foo)foo"})
    assert not lookahead.supported
    with pytest.raises(SettingValidationError, match="Unsupported text constraints"):
        lookahead.validate_value("foo", "example", "Example", editing=True)
    assert schema.fields["constant"].choices == ("false",)
    assert schema.fields["choice"].kind == "variant" and not schema.fields["choice"].supported
    rules = schema.fields["rules"]
    assert rules.supported and rules.ordered and rules.unique


def test_structured_constraints_report_the_offending_member() -> None:
    shape = project_setting_schema({
        "type": "object", "required": ["enabled"],
        "properties": {
            "enabled": {"type": "boolean", "const": True},
            "level": {"type": "number", "enum": [0.5, 1.0]},
            "name": {"type": "string", "minLength": 2, "maxLength": 4, "pattern": "^[a-z]+$"},
            "mode": {"anyOf": [{"type": "string", "enum": ["auto", "manual"]}, {"type": "null"}]},
            "weights": {
                "type": "array", "minItems": 1, "maxItems": 2, "uniqueItems": True,
                "items": {
                    "type": "object", "minProperties": 1, "maxProperties": 2,
                    "propertyNames": {"pattern": "^[a-z]+$"}, "additionalProperties": {"type": "integer"},
                },
            },
            "source": {"type": "integer", "minimum": 0, "x-preserve": True},
        },
    })
    assert "source" not in shape.fields and "source" in shape.preserved_fields
    shape = SettingShape.model_validate_json(shape.model_dump_json())
    valid: dict[str, SettingValue] = {
        "enabled": True, "level": 1, "name": "test", "mode": None, "weights": [{"a": 1, "b": 2}], "source": 0,
    }
    shape.validate_value(valid, "game", "Game", editing=True)
    shape.validate_value({"enabled": True}, "game", "Game", editing=True)

    invalid: tuple[tuple[dict[str, SettingValue], tuple[str | int, ...]], ...] = (
        ({}, ("enabled",)), ({"enabled": False}, ("enabled",)), ({"enabled": 1}, ("enabled",)),
        ({"enabled": True, "extra": 1}, ("extra",)), ({**valid, "level": 2}, ("level",)),
        ({**valid, "name": None}, ("name",)), ({**valid, "name": "x"}, ("name",)),
        ({**valid, "name": "longer"}, ("name",)), ({**valid, "name": "AB"}, ("name",)),
        ({**valid, "mode": "other"}, ("mode",)), ({**valid, "source": -1}, ("source",)),
        ({**valid, "weights": {}}, ("weights",)), ({**valid, "weights": []}, ("weights",)),
        ({**valid, "weights": [{"a": 1}, {"b": 2}, {"c": 3}]}, ("weights",)),
        ({**valid, "weights": [{}]}, ("weights", 0)), ({**valid, "weights": [[]]}, ("weights", 0)),
        ({**valid, "weights": [{"a": 1, "b": 2, "c": 3}]}, ("weights", 0)),
        ({**valid, "weights": [{"A": 1}]}, ("weights", 0, "A")),
        ({**valid, "weights": [{"a": False}]}, ("weights", 0, "a")),
        ({**valid, "weights": [{"a": 1, "b": 2}, {"b": 2, "a": 1}]}, ("weights", 1)),
    )
    for value, path in invalid:
        with pytest.raises(SettingValidationError) as error:
            shape.validate_value(value, "game", "Game", editing=True)
        assert error.value.issues[0].loc == ("structured", "changes", "game", "value", *path)


def _submit_structured(node: NodeApiService, app: _DummyApp, field: StructuredField, value: object) -> None:
    assert app.settings
    actor = USER.discord_id
    change = SetValue.model_validate({"op": "set", "value": value})
    edit = SettingsEdit(
        action="save", revision=app.settings.revision(actor), values={},
        structured=StructuredEdits(version=1, changes={field.key: change}),
    )
    asyncio.run(node._app_operations.edit_settings(app=app, actor_user_id=actor, edit=edit))


def range_fixture(*, maximum: float | None = None) -> StructuredField:
    schema = TypeAdapter(Annotated[
        MinMax[Annotated[float, Field(ge=0, le=maximum, multiple_of=0.5)]],
        Field(json_schema_extra={"x-unit": "seconds"}),
    ]).json_schema()
    return StructuredField(
        key="timer", label="Delay", group_label="Timers", permission_level="user", can_edit=True,
        description="Random delay", shape=project_setting_schema(schema), value=[1.5, 3],
    )


def test_range_projection_preserves_units_and_validates_order_only_for_ranges() -> None:
    field = range_fixture()
    shape = field.shape
    assert shape.is_range and shape.input_unit == "seconds"
    with pytest.raises(ValidationError, match="unit must not be blank"):
        project_setting_schema({"type": "integer", "x-unit": "   "})
    assert StructuredField.model_validate_json(field.model_dump_json()) == field
    shape.validate_value([0, 0], field.key, field.label, editing=True)
    invalid: tuple[tuple[SettingValue, int], ...] = (([2, 1], 1), ([-1, 0], 0), ([0, 1.25], 1))
    for values, index in invalid:
        with pytest.raises(SettingValidationError) as error:
            shape.validate_value(values, field.key, field.label, editing=True)
        assert error.value.issues[0].loc == ("structured", "changes", "timer", "value", index)

    nested = project_setting_schema(TypeAdapter(list[MinMax[int] | None]).json_schema())
    nested.validate_value([None, [2, 3]], "counts", "Counts", editing=True)
    with pytest.raises(SettingValidationError, match="maximum") as error:
        nested.validate_value([None, [3, 2]], "counts", "Counts", editing=True)
    assert error.value.issues[0].loc[-2:] == (1, 1)
    plain = project_setting_schema(TypeAdapter(tuple[int, int]).json_schema())
    plain.validate_value([3, 2], "xy", "Coordinates", editing=True)


def test_range_projection_rejects_ambiguous_endpoints() -> None:
    for schema in (
        TypeAdapter(list[int]).json_schema(), TypeAdapter(tuple[int, int, int]).json_schema(),
        TypeAdapter(tuple[str, str]).json_schema(), TypeAdapter(tuple[int, float]).json_schema(),
        TypeAdapter(tuple[int | None, int | None]).json_schema(),
    ):
        with pytest.raises(ValueError, match="(?i)range"):
            project_setting_schema({**schema, "x-range": True})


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
        key="map.marker", label="Map marker", group_label="Map", permission_level="user", can_edit=True,
        description="Position and tint", shape=project_setting_schema(_Marker.model_json_schema()),
        value=marker.model_dump(mode="json", exclude_unset=True),
    )


def test_tuple_projection_round_trips_named_mixed_and_nullable_positions() -> None:
    field = tuple_fixture()
    assert StructuredField.model_validate_json(field.model_dump_json()) == field
    position = field.shape.fields["position"]
    assert position.kind == "tuple" and position.positions
    assert [item.label for item in position.positions] == ["X", "Y", "Z"]
    tint = field.shape.fields["tint"]
    assert tint.editor == "colour" and tint.positions
    assert [item.shape.maximum for item in tint.positions] == ["255", "255", "255", "1"]
    offset = field.shape.fields["offset"]
    assert offset.optional and offset.nullable and offset.positions == position.positions
    field.shape.validate_value(field.value, field.key, field.label, editing=True)

    nested = project_setting_schema(TypeAdapter(list[tuple[str, bool | None, _Coordinates]]).json_schema())
    nested.validate_value([["Home", None, [0, 2, -1]]], "markers", "Markers", editing=True)
    with pytest.raises(SettingValidationError) as error:
        nested.validate_value([["Home", True, [0, False, -1]]], "markers", "Markers", editing=True)
    assert error.value.issues[0].loc == ("structured", "changes", "markers", "value", 0, 2, 1)


type _Limit = Annotated[int | None, Field(json_schema_extra={"x-null-label": "Any"})]
type _Limits = list[_Limit]


def test_reusable_shapes_keep_field_specific_labels_without_mutating_the_alias() -> None:
    class Settings(BaseModel):
        delays: Annotated[_Limits | None, Field(json_schema_extra={"x-item-label": "Timer"})] = None
        retries: Annotated[_Limit, Field(json_schema_extra={"x-null-label": "Inherit"})]
        count: _Limit

    fields = project_setting_schema(Settings.model_json_schema()).fields
    delays = fields["delays"]
    assert delays.optional and delays.nullable and delays.item_label == "Timer"
    assert delays.items and delays.items.null_label == "Any"
    assert fields["retries"].null_label == "Inherit"
    assert fields["count"].null_label == "Any"
    with pytest.raises(ValueError, match="nullable"):
        project_setting_schema({"type": "string", "x-null-label": "Unset"})


def test_tuple_positions_enforce_strict_bounds_and_preserve_nullable_aliases() -> None:
    schema = TypeAdapter(tuple[
        Annotated[int, Field(gt=-2, lt=3)],
        Annotated[float, Field(gt=0, lt=1, multiple_of=0.25)],
        _Limit | None,
    ]).json_schema()
    shape = project_setting_schema(schema)
    assert shape.positions
    integer, fraction, limit = (position.shape for position in shape.positions)
    assert (integer.minimum, integer.maximum) == ("-1", "2")
    assert fraction.exclusive_minimum and fraction.exclusive_maximum
    assert limit.nullable and limit.null_label == "Any"
    shape.validate_value([-1, 0.25, None], "limits", "Limits", editing=True)
    for index, value in ((0, -2), (0, 3), (1, 0), (1, 1), (1, 0.125)):
        values: list[SettingValue] = [0, 0.5, 5]
        values[index] = value
        with pytest.raises(SettingValidationError) as error:
            shape.validate_value(values, "limits", "Limits", editing=True)
        assert error.value.issues[0].loc[-1] == index
    tighter = project_setting_schema({
        "type": "number", "minimum": 1, "exclusiveMinimum": 0, "maximum": 2, "exclusiveMaximum": 2,
    })
    tighter.validate_value(1, "rate", "Rate", editing=True)
    with pytest.raises(SettingValidationError, match="less than"):
        tighter.validate_value(2, "rate", "Rate", editing=True)


def test_tuple_projection_preserves_lists_and_rejects_ambiguous_layouts() -> None:
    fixed = {"type": "array", "prefixItems": [{"type": "integer"}], "minItems": 1, "items": False}
    assert project_setting_schema(fixed).kind == "tuple"
    assert project_setting_schema(TypeAdapter(tuple[int, ...]).json_schema()).kind == "list"
    empty = project_setting_schema(TypeAdapter(tuple[()]).json_schema())
    assert empty.kind == "tuple" and empty.positions == ()
    empty.validate_value([], "empty", "Empty", editing=True)
    for unsupported in (
        dict(fixed, items=True), dict(fixed, minItems=0), dict(fixed, items={"type": "string"}),
        dict(fixed, prefixItems=[{"type": "unknown"}]), dict(fixed, maxItems=0),
    ):
        assert not project_setting_schema(unsupported).supported
    invalid_shapes: tuple[dict[str, object], ...] = (
        {"kind": "tuple"}, {"kind": "tuple", "positions": [], "ordered": False},
        {"kind": "tuple", "positions": [{"shape": {"kind": "int", "optional": True}}]},
        {"kind": "str", "positions": []},
    )
    for malformed in invalid_shapes:
        with pytest.raises(ValidationError):
            SettingShape.model_validate(malformed)


def test_node_validates_tuple_positions_before_writing_and_keeps_bad_lengths_read_only() -> None:
    field = tuple_fixture()
    assert isinstance(field.value, dict)
    node, app = settings_fixture()
    manager = app.settings
    assert manager
    actor = USER.discord_id
    with (
        patch.object(manager.app, "structured_fields", return_value=(field,)) as fields,
        patch.object(manager.app, "save_structured") as write,
    ):
        listing = node.build_setting_list(app=app, actor_user_id=actor)
        assert listing.structured and listing.structured.fields[0].can_edit

        for channels, path in (
            ([0, 1, 2], ()), ([0, 1, 2, 1, 0], ()), ([0, 256, 2, 1], (1,)), ([0, 1, 2, 255], (3,)),
        ):
            with pytest.raises(HTTPException) as error:
                _submit_structured(node, app, field, {**field.value, "tint": channels})
            assert error.value.status_code == 400
            issue, = SETTING_ISSUES.validate_python(error.value.detail)
            assert issue.loc == ("structured", "changes", field.key, "value", "tint", *path)
        write.assert_not_called()
        _submit_structured(node, app, field, {
            **field.value, "position": [0, -1.125, 4], "tint": [0, 255, 32, 0.75], "offset": None,
        })
        write.assert_called_once()
        saved_change = SetValue.model_validate(write.call_args.args[0][field.key])
        saved = _Marker.model_validate(saved_change.value)
        assert saved.position == (0, -1.125, 4) and saved.tint == (0, 255, 32, 0.75)
        for bad in ([1, 2], [1, 2, 3, 4], None, "1,2,3"):
            fields.return_value = (field.model_copy(update={"value": {**field.value, "position": bad}}),)
            listing = node.build_setting_list(app=app, actor_user_id=actor)
            assert listing.structured and not listing.structured.fields[0].can_edit


def conditional_fixture() -> StructuredField:
    row = {
        "type": "object", "required": ["item", "count", "enabled", "message"],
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
        key="rewards", label="Rewards", group_label="Example", permission_level="user", can_edit=True,
        description="", shape=project_setting_schema({"type": "array", "items": row, "x-item-label": "Rule"}),
        value=[{"enabled": True, "item": "retired", "count": 2}, {"enabled": False, "message": "None"}],
    )


def test_conditional_members_follow_each_row_before_validation_and_write() -> None:
    node, app = settings_fixture()
    assert app.settings
    settings = app.settings.app
    field = conditional_fixture()
    provider = Mock(return_value={"stone": "Stone"})
    settings.register_reference_source("items", provider)
    with (
        patch.object(settings, "structured_fields", return_value=(field,)),
        patch.object(settings, "save_structured") as write,
    ):
        listing = node.build_setting_list(app=app, actor_user_id=USER.discord_id)
        assert listing.structured and listing.structured.fields[0].can_edit
        assert StructuredSettings.model_validate_json(listing.structured.model_dump_json()) == listing.structured
        valid = {"enabled": True, "item": "retired", "count": 4}
        disabled = {"enabled": False, "message": "Off"}
        for row, member in (
            ({**disabled, "item": "stone"}, "item"), ({"enabled": False}, "message"),
            ({"enabled": True, "count": 1}, "item"), ({**disabled, "count": None}, "count"),
            ({**disabled, "enabled": 0}, "enabled"), ({"item": "stone"}, "enabled"),
        ):
            with pytest.raises(HTTPException) as error:
                _submit_structured(node, app, field, [valid, row])
            issue, = SETTING_ISSUES.validate_python(error.value.detail)
            assert issue.loc == ("structured", "changes", "rewards", "value", 1, member)
        write.assert_not_called()
        _submit_structured(node, app, field, [valid, disabled])
        provider.assert_not_called()
        changed = [disabled, {**valid, "item": "stone"}]
        _submit_structured(node, app, field, changed)
        provider.assert_called_once()
        assert SetValue.model_validate(write.call_args.args[0][field.key]).value == changed


def test_sibling_conditions_distinguish_absent_null_and_typed_values() -> None:
    schema = {
        "type": "object", "required": ["note"],
        "properties": {
            "mode": {"anyOf": [{"type": "integer", "enum": [0, 1, 2]}, {"type": "null"}]},
            "note": {"type": "string"},
            "internal": {"type": "boolean", "x-preserve": True},
        },
    }
    rule = {"source": "mode", "values": [0, 2, None]}
    shape = project_setting_schema({**schema, "x-conditions": {"note": rule}})
    valid: tuple[SettingValue, ...] = (
        {}, {"mode": 1}, {"mode": 0, "note": ""}, {"mode": 2, "note": ""}, {"mode": None, "note": ""},
    )
    for value in valid:
        shape.validate_value(value, "example", "Example", editing=True)
    for invalid in (False, "0", 3):
        field = conditional_fixture().model_copy(update={"shape": shape, "value": {"mode": invalid}})
        assert not supports_edit(field)
    invalid_values: tuple[list[object], ...] = ([], [0, 0], [False], ["0"], [3], [0.5], [{}])
    invalid_conditions: tuple[dict[str, object], ...] = (
        {"missing": rule}, {"internal": rule}, {"note": {**rule, "source": "missing"}},
        {"note": {**rule, "source": "internal"}}, {"mode": rule},
        {"note": rule, "mode": {"source": "note", "values": ["on"]}},
        *({"note": {**rule, "values": values}} for values in invalid_values),
    )
    for conditions in invalid_conditions:
        with pytest.raises(ValueError):
            project_setting_schema({**schema, "x-conditions": conditions})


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
        key="worlds", label="Worlds", group_label="Worlds", permission_level="user", can_edit=True,
        description="Existing or generated worlds.", shape=project_setting_schema(schema),
        value=[{"mode": "existing", "name": "Test", "file": "game.zip"}],
    )


def test_tagged_variants_validate_the_selected_layout_before_writing() -> None:
    field = variant_fixture()
    assert field.shape.supported and field.shape.items
    assert list(field.shape.items.variant_branches) == ["existing", "generate"]
    node, app = settings_fixture()
    manager = app.settings
    assert manager
    actor = USER.discord_id
    with (
        patch.object(manager.app, "structured_fields", return_value=(field,)),
        patch.object(manager.app, "save_structured") as write,
    ):
        valid = {"mode": "generate", "name": "Test", "seed": "18446744073709551615"}
        for row in (
            dict(valid, mode="unknown"), dict(valid, file="old.zip"), {"mode": "generate"}, {**valid, "seed": 42},
        ):
            with pytest.raises(HTTPException) as invalid:
                _submit_structured(node, app, field, [row])
            assert invalid.value.status_code == 400
            assert SETTING_ISSUES.validate_python(invalid.value.detail)[0].loc[:5] == ("structured", "changes", "worlds", "value", 0)
        write.assert_not_called()
        _submit_structured(node, app, field, [valid])
        write.assert_called_once()
        for row in ({"mode": "future"}, {"mode": "generate"}, dict(valid, file="old.zip")):
            malformed = field.model_copy(update={"value": [row]})
            with patch.object(manager.app, "structured_fields", return_value=(malformed,)):
                listing = node.build_setting_list(app=app, actor_user_id=actor)
                assert listing.structured and not listing.structured.fields[0].can_edit


def test_unknown_renderer_uses_generic_form_but_malformed_known_fields_fail() -> None:
    raw = {
        "key": "mod.color", "label": "Colour", "description": "Accent", "group_label": "Interface",
        "permission_level": "admin", "shape": {"kind": "str"}, "value": "blue", "renderer": "future-color",
    }
    listing = StructuredSettings.model_validate({"version": 1, "fields": [raw]})
    field, = listing.fields
    assert field.renderer == "generic" and field.value == "blue"
    for malformed in ("spawn-pools", "", 42):
        with pytest.raises(ValidationError):
            StructuredSettings.model_validate({"version": 1, "fields": [dict(raw, renderer=malformed)]})


def settings_fixture() -> tuple[NodeApiService, _DummyApp]:
    app = _build_app(Mock())
    speed = Setting(
        IntSettingSpec(ChoiceSpec(ChoiceOption("50", "Half"), ChoiceOption("100", "Normal"),
                                  ChoiceOption("200", "Double"), strict=False), min_value=0, slider=True, input_unit="%"),
        "XP multiplier", "xp", [], default=100, desc="Experience gained from kills.",
        power_level=Power_Level.user,
        group=Minecraft_Setting_Group.GAMEPLAY,
    )
    speed.update("100")
    render = Setting(
        BoolSettingSpec(), "Map rendering", "map", [], default=False, power_level=Power_Level.user,
        forced_state_rules=(SettingStateForceRule(True, ForcedSettingState("dashboard", True)),),
    )
    _attach_settings(app, _DummySettingsApp(Path(__file__), [
        _setting(str, "Server name", "name", value="Alpha"),
        _setting(str, "Password", "password", value="sample-secret", is_sensitive=True, do_hide=Power_Level.user),
        _setting(int, "Max players", "max", value="8"),
        _setting(str, "Admin only", "admin", value="Locked", power_level=Power_Level.root),
        _setting(bool, "Webdashboard", "dashboard", value="false"),
        _setting(bool, "Auto Pause", "auto_pause", value="false"),
        _setting(bool, "Visibility", "visible", value="true", choice_spec=ChoiceSpec(
            ChoiceOption("true", "Public"), ChoiceOption("false", "Private"),
        )),
        _setting(int, "Server listing", "listing", value="2", choice_spec=ChoiceSpec(
            ChoiceOption("0", "Hidden"), ChoiceOption("2", "Public"),
        )),
        _setting(str, "Map selection", "level", value="level-0", choice_spec=ChoiceSpec(
            *(ChoiceOption(f"level-{index}", f"Map {index}") for index in range(20)),
        )),
        Setting(
            IntSettingSpec(min_value=0, allow_negative=True, hints=SettingHints(special_values={"-1": "Unlimited"})),
            "Quest limit", "quests", [], default=-1, value=-1, power_level=Power_Level.user,
        ),
        Setting(
            FloatSettingSpec(min_value=-1.5, max_value=2.5, hints=SettingHints(step="0.05", precision=2)),
            "Gravity", "gravity", [], default=1.0, value=1.0, power_level=Power_Level.user,
        ),
        Setting(
            StringSettingSpec(max_length=63, allow_blank=True),
            "Welcome", "welcome", [], default="", value="", paragraph=True, power_level=Power_Level.user,
        ),
        Setting(
            IntSettingSpec(ChoiceSpec(ChoiceOption("60", "1h"), ChoiceOption("30", "30m")), slider=True),
            "Duration", "duration", [], default=60, value=60, power_level=Power_Level.user,
        ),
        render, speed,
    ]))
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


@pytest.mark.parametrize(("sensitive", "hidden"), [(True, False), (False, True), (True, True), (False, False)])
def test_setting_notifications_respect_both_privacy_flags(sensitive: bool, hidden: bool) -> None:
    node, app = settings_fixture()
    item = _setting(
        str, "Example", "example", value="original", is_sensitive=sensitive,
        do_hide=Power_Level.user if hidden else None,
    )
    _attach_settings(app, _DummySettingsApp(Path(__file__), [item]))
    actor = USER.discord_id
    result = asyncio.run(node.update_setting(app=app, actor_user_id=actor, setting_key=item.key, value="submitted"))
    private = sensitive or hidden
    assert item.label in result.message
    assert ("submitted" in result.message) is not private
    assert result.setting.recent_inputs == (() if private else ("submitted",))
    assert result.setting.current_input_value == ("" if hidden else "submitted")
    assert result.setting.loaded_input_value == (None if private else "original")
    assert ("loaded_input_value" in result.setting.to_mapping()) is not private
    assert ("default_input_value" in result.setting.to_mapping()) is not private


def test_settings_transport_preserves_blank_defaults_and_omitted_metadata() -> None:
    node, app = settings_fixture()
    listing = node.build_setting_list(app=app, actor_user_id=USER.discord_id)
    welcome = next(item for item in listing.settings if item.key == "welcome")
    data = welcome.to_mapping()
    assert NodeSettingEntry.from_mapping(data).default_input_value == ""
    del data["default_input_value"]
    legacy = NodeSettingEntry.from_mapping(data)
    assert legacy.default_input_value is None and legacy.source_label is None
    with pytest.raises(ValueError, match="default_input_value"):
        NodeSettingEntry.from_mapping({**data, "default_input_value": False})


def test_nested_setting_distinguishes_missing_and_malformed_sections() -> None:
    setting = Setting(IntSettingSpec(), "Max players", "max", ["server", "limits"], default=8)
    data: dict[str, object] = {"server": {"name": "Alpha"}}
    assert setting.get(data) == 8
    assert data == {"server": {"name": "Alpha"}}
    setting.update("12")
    setting.set(data)
    assert data == {"server": {"name": "Alpha", "limits": {"max": 12}}}
    assert setting.get(data) == 12

    data["server"] = {"limits": "invalid"}
    for action in (setting.get, setting.set):
        with pytest.raises(ValueError, match="limits.*max"):
            action(data)
    assert data["server"] == {"limits": "invalid"}


@pytest.mark.parametrize("sensitive", [True, False])
def test_hidden_input_and_load_errors_do_not_echo_values(sensitive: bool, caplog: pytest.LogCaptureFixture) -> None:
    item = Setting(
        StringSettingSpec(
            raw_validator=lambda text: not text, is_sensitive=sensitive, do_hide=None if sensitive else Power_Level.root,
        ),
        "Password", "password", [], default="",
    )
    for parse in (item.parse_input, item.load_value):
        with pytest.raises(ValueError, match="Password") as error:
            parse("rejected-secret")
        assert "rejected-secret" not in str(error.value)
        assert error.value.__suppress_context__
    with pytest.raises(ValueError, match="Password") as error:
        item.get({"password": "rejected-secret"})
    assert "rejected-secret" not in str(error.value)
    assert error.value.__suppress_context__
    assert "rejected-secret" not in caplog.text


@pytest.mark.parametrize("invalid", ["nan", "-inf", "1e999", "-1e-999"])
def test_plain_float_settings_reject_unrepresentable_values(invalid: str) -> None:
    spec = FloatSettingSpec()
    for parse in (spec.parse_input, spec.parse_loaded_input):
        with pytest.raises(ValueError, match="finite"):
            parse(invalid)
        assert parse("0e-999") == 0


def test_setting_keys_are_unique_under_the_same_lookup_used_for_edits() -> None:
    first = _setting(str, "Name", "Straße", value="One")
    other = _setting(str, "Name", "other", value="Two")
    settings = _DummySettingsApp(Path(__file__), [first, other])
    assert settings.get_setting("STRASSE") is first
    assert settings.get_setting("Other") is other
    for key in ("STRASSE", "   "):
        duplicate = _setting(str, "Another", key, value="Three")
        with pytest.raises(ValueError, match="setting key"):
            _DummySettingsApp(Path(__file__), [first, duplicate])


def test_conditions_require_visible_independent_selectors_and_unique_known_targets() -> None:
    node, app = settings_fixture()
    assert app.settings

    def condition(source: str, target: str) -> SettingCondition:
        return SettingCondition(source=source, values=("true",), targets=(target,), reason="Enable the selector.")

    valid = condition("visible", "name")
    for rules in (
        (condition("password", "xp"),), (condition("visible", "missing"),),
        (valid, condition("map", "name")), (valid, condition("name", "xp")),
    ):
        with patch.object(app.settings.app, "conditions", rules), pytest.raises(ValueError, match="condition|Conditional"):
            node.build_setting_list(app=app, actor_user_id=USER.discord_id)


def test_forced_dependencies_retract_and_preserve_another_users_masked_edit() -> None:
    app = _build_app(Mock())
    first = Setting(
        BoolSettingSpec(), "First", "first", [], default=False, value=False,
        forced_state_rules=(SettingStateForceRule(True, ForcedSettingState("middle", False)),),
    )
    middle = Setting(
        BoolSettingSpec(), "Middle", "middle", [], default=True, value=True,
        forced_state_rules=(SettingStateForceRule(True, ForcedSettingState("last", True)),),
    )
    last = Setting(BoolSettingSpec(), "Last", "last", [], default=False, value=False)
    _attach_settings(app, _DummySettingsApp(Path(__file__), [first, middle, last]))
    manager = app.settings
    assert manager
    manager.update_setting(1, first, "true")
    assert manager.snapshot(1).pending_keys == {"first", "middle"}
    assert manager.value_for(last, 1) is False

    # Once the trigger is saved, its target is masked for anyone with an explicit draft.
    manager.save(1)
    manager.update_setting(2, middle, "true")
    assert manager.value_for(middle, 2) is False
    manager.save(1)
    manager.update_setting(2, first, "false")
    assert manager.value_for(middle, 2) is True
    assert manager.value_for(last, 2) is True


def test_history_is_scoped_to_actor_and_instance_across_drafts_and_saves() -> None:
    node, app = settings_fixture()
    _, other = settings_fixture()
    actor = USER.discord_id
    manager = app.settings
    assert manager
    name = manager.app.get_setting("name")
    assert name
    manager.update_setting(actor, name, "Draft", remember_input=True)
    manager.update_setting(77, name, "Independent", remember_input=True)
    saved = asyncio.run(node._app_operations.edit_settings(
        app=app, actor_user_id=actor,
        edit=SettingsEdit(action="save", revision=manager.revision(actor), values={"name": "Web"}),
    ))
    assert next(item for item in saved.settings if item.key == "name").recent_inputs == ("Web", "Draft")
    assert not name.recent_inputs
    for instance, user, expected in ((app, 77, ("Independent",)), (other, actor, ())):
        listing = node.build_setting_list(app=instance, actor_user_id=user)
        assert next(item for item in listing.settings if item.key == "name").recent_inputs == expected


def test_batch_validation_permissions_disk_failure_and_conflicts() -> None:
    node, app = settings_fixture()
    manager = app.settings
    assert manager
    actor = USER.discord_id
    name = manager.app.get_setting("name")
    assert name
    manager.update_setting(actor, name, "Pending")
    manager.update_setting(77, name, "Independent")
    revision = manager.revision(actor)

    def save(**values: str) -> None:
        asyncio.run(node._app_operations.edit_settings(
            app=app, actor_user_id=actor, edit=SettingsEdit(revision=revision, action="save", values=values)
        ))

    with pytest.raises(HTTPException) as invalid:
        save(name="Wrong", xp="invalid")
    assert invalid.value.status_code == 400
    assert SETTING_ISSUES.validate_python(invalid.value.detail)[0].loc == ("values", "xp")
    password = manager.app.get_setting("password")
    assert password
    with (
        patch.object(password.spec, "raw_validator", return_value=False),
        pytest.raises(HTTPException) as secret,
    ):
        save(password="reject-secret")
    assert SETTING_ISSUES.validate_python(secret.value.detail)[0].loc == ("values", "password")
    assert "reject-secret" not in str(secret.value.detail)
    with pytest.raises(HTTPException) as denied:
        save(admin="No")
    assert denied.value.status_code == 403
    with patch.object(manager.app, "save", side_effect=OSError("disk failed")):
        with pytest.raises(HTTPException) as failure:
            save(name="Attempted")
        assert failure.value.status_code == 500
    assert manager.revision(actor) == revision
    assert name.value == "Alpha" and manager.value_for(name, actor) == "Pending"
    assert not name.recent_inputs_for(actor)
    save(map="true", xp="125")
    assert name.value == "Pending" and manager.value_for(name, 77) == "Independent"
    assert not manager.has_pending_changes(actor)
    assert manager.snapshot(actor).values["dashboard"] is True
    assert manager.snapshot(actor).values["xp"] == 125
    with pytest.raises(HTTPException) as stale:
        save(name="Stale")
    assert stale.value.status_code == 412
    assert name.value == "Pending"
    manager.update_setting(actor, name, "Discard this")
    result = asyncio.run(node._app_operations.edit_settings(
        app=app, actor_user_id=actor,
        edit=SettingsEdit(revision=manager.revision(actor), action="reload", values={}),
    ))
    assert result.pending_change_count == 0
    assert manager.value_for(name, actor) == "Pending"
    assert manager.value_for(name, 77) == "Independent"


def _settings_api(node: NodeApiService, app: _DummyApp) -> FastAPI:
    server = FastAPI()
    actor = Mock(require_actor_user_id=Mock(return_value=USER.discord_id))
    auth = Mock(require_actor=Mock(return_value=actor))
    register_settings_routes(
        server, auth=auth, resolve_app=lambda _: app, operations=node._app_operations,
        api_prefix="/api", traffic_log=logging.getLogger(__name__),
    )
    return server


def test_settings_listing_keeps_choices_and_metadata_together_off_the_event_loop() -> None:
    node, app = settings_fixture()
    manager = app.settings
    assert manager
    hints_for = manager.app.hints_for

    def read_hints(spec: SettingSpec[object]) -> SettingHints:
        try:
            asyncio.get_running_loop()
        except RuntimeError:
            pass
        else:
            raise AssertionError("Settings discovery ran on the event loop")
        try:
            manager.snapshot(USER.discord_id)
        except SettingsConflictError:
            return hints_for(spec)
        raise AssertionError("Choices could change while rendering the response")

    with (
        TestClient(_settings_api(node, app)) as client,
        patch.object(manager.app, "hints_for", side_effect=read_hints) as read,
    ):
        response = client.get("/api/apps/example/settings")
        assert response.status_code == 200 and read.called
    assert manager.snapshot(USER.discord_id).revision == response.json()["revision"]


@pytest.mark.parametrize("action", ["save", "reload"])
def test_file_edits_and_returned_settings_run_off_the_event_loop(action: Literal["save", "reload"]) -> None:
    node, app = settings_fixture()
    manager = app.settings
    assert manager
    actor = USER.discord_id
    edit = SettingsEdit(
        revision=manager.revision(actor), action=action, values={"name": "New"} if action == "save" else {},
    )
    refresh = manager.app.refresh_choices

    def discover() -> None:
        with pytest.raises(RuntimeError, match="no running event loop"):
            asyncio.get_running_loop()
        refresh()

    with patch.object(manager.app, "refresh_choices", side_effect=discover) as discovery:
        result = asyncio.run(node._app_operations.edit_settings(app=app, actor_user_id=actor, edit=edit))
    assert discovery.called and manager.snapshot(actor).revision == result.revision


def test_direct_node_routes_never_return_submitted_values_on_bad_requests() -> None:
    url = "/api/apps/example/settings"
    with TestClient(_settings_api(*settings_fixture())) as client:
        listing = client.get(url)
        assert listing.status_code == 200 and "no-store" in listing.headers["cache-control"]
        payload = {"action": "reload", "revision": listing.json()["revision"], "values": {"password": "private-input"}}
        for response in (client.post(url, json=payload), client.put(url + "/password", json={"value": ["private-input"]})):
            assert response.status_code == 422 and "private-input" not in response.text
            assert "no-store" in response.headers["cache-control"]
        bad = client.post(url, json=payload | {"action": "save", "values": {"gravity": "0.33"}})
        assert bad.status_code == 400 and bad.json()["detail"][0]["loc"] == ["values", "gravity"]
        assert "no-store" in bad.headers["cache-control"]


def test_settings_routes_redact_until_reveal_and_check_origin() -> None:
    node, app = settings_fixture()
    service = ModWebService()
    portal = FastAPI()
    portal.include_router(create_workspace_router(service))
    url = BASE + "/settings"
    listing = node.build_setting_list(app=app, actor_user_id=USER.discord_id)
    payload = listing.to_mapping() | {"app_name": APP_NAME}
    with (
        TestClient(portal) as client,
        patch.object(service, "_require_http_user", return_value=USER) as auth,
        patch.object(service, "_remote_node_link", return_value=NODE),
        patch.object(service, "_remote_app_entry_async", AsyncMock()) as properties,
        patch.object(service, "_user_has_level", return_value=True),
        patch.object(service, "_remote_json_async", AsyncMock(return_value=payload)) as remote,
    ):
        response = client.get(url)
        assert response.status_code == 200
        remote.assert_awaited_once()
        assert remote.call_args.kwargs["path"] == f"/apps/{APP_NAME}/settings"
        assert remote.call_args.kwargs["scopes"] == (NodeApiScope.SETTINGS_READ,)
        assert "sample-secret" not in response.text
        settings = AppSettings.model_validate_json(response.content)
        fields = {field.key: field for field in settings.settings}
        assert fields["password"].is_sensitive and fields["password"].value_is_hidden
        assert all("loaded_input_value" not in item.model_fields_set for item in fields.values())
        assert "default_input_value" not in fields["password"].model_fields_set
        assert "default_input_value" not in fields["admin"].model_fields_set
        assert fields["xp"].default_input_value == "100"
        assert fields["visible"].current_input_value == fields["listing"].current_input_value == "Public"
        assert fields["visible"].choices[0].raw_value == "true"
        assert fields["listing"].choices[1].raw_value == "2"
        assert fields["xp"].allows_text_input and fields["xp"].max_value is None
        assert not fields["duration"].allows_text_input
        assert fields["max"].min_value == "0" and fields["quests"].min_value == "0"
        assert fields["quests"].hints.special_values == {"-1": "Unlimited"}
        hints = fields["gravity"].hints
        assert hints.applies == ApplyTiming.RESTART and hints.step == "0.05" and hints.precision == 2
        assert (fields["gravity"].min_value, fields["gravity"].max_value) == ("-1.5", "2.5")
        assert fields["welcome"].max_length == 63
        assert "no-store" in response.headers["cache-control"]
        assert auth.call_args.kwargs["required_level"] == Power_Level.user
        reveal = {"key": "password", "revision": listing.revision}
        response = client.post(url + "/reveal", json=reveal)
        assert response.json() == "sample-secret"
        assert "no-store" in response.headers["cache-control"]
        assert client.post(url + "/reveal", json=reveal | {"key": "name"}).status_code == 403
        assert client.post(url + "/reveal", json=reveal | {"revision": "old"}).status_code == 412
        save = {"action": "save", "revision": listing.revision, "values": {"max": "10"}}
        assert client.post(url, json=save, headers={"Origin": "https://foreign.test"}).status_code == 403
        invalid = client.post(url, json=save | {"action": "reload", "values": {"password": "private-input"}})
        assert invalid.status_code == 422 and "private-input" not in invalid.text
        assert "no-store" in invalid.headers["cache-control"]
        response = client.post(url, json=save)
        assert response.status_code == 200 and "sample-secret" not in response.text
        assert remote.call_args.kwargs["scopes"] == (NodeApiScope.SETTINGS_READ, NodeApiScope.SETTINGS_WRITE)
        assert remote.call_args.kwargs["json_payload"] == save
        properties.assert_not_awaited()
        remote.return_value = payload | {"app_name": "other"}
        for response in (client.get(url), client.post(url + "/reveal", json=reveal), client.post(url, json=save)):
            assert response.status_code == 502 and "sample-secret" not in response.text

        issue = {"loc": ["structured", "changes", "app.rules", "value", 1, "port"], "msg": "Invalid port."}
        upstream_text = AsyncMock(return_value=json.dumps({"detail": [issue]}))
        upstream = Mock(status=400, text=upstream_text)
        remote.side_effect = asyncio.run(NodeHttpError.from_response(url, upstream))
        failure = client.post(url, json=save)
        assert failure.status_code == 400 and failure.json() == {"detail": [issue]}
        assert "no-store" in failure.headers["cache-control"]
        upstream_text.return_value = json.dumps({"detail": [issue | {"input": "private-input"}]})
        remote.side_effect = asyncio.run(NodeHttpError.from_response(url, upstream))
        assert "private-input" not in client.post(url, json=save).text


@pytest.mark.parametrize("step", ["0", "-1", "NaN", "1e-999999", "abc"])
def test_invalid_setting_step(step: str) -> None:
    with pytest.raises(ValueError):
        SettingHints(step=step)


def test_step_metadata_matches_the_numeric_value_of_multiple_of() -> None:
    schema = {"type": "number", "multipleOf": 0.05}
    for step in ("0.050", "5e-2", None):
        shape = project_setting_schema({**schema, "x-settings": {"step": step}})
        shape.validate_value(0.15, "rate", "Rate", editing=True)
        with pytest.raises(SettingValidationError, match="multiples"):
            shape.validate_value(0.16, "rate", "Rate", editing=True)
    with pytest.raises(ValueError, match="conflicts"):
        project_setting_schema({**schema, "x-settings": {"step": "0.5"}})


@pytest.mark.parametrize("labels", [{"0": "Same", "1": "Same"}, {"1": " Same "}, {"0": ""}])
def test_special_value_labels_must_round_trip(labels: dict[str, str]) -> None:
    with pytest.raises(ValueError, match="labels"):
        SettingHints(special_values=labels)


def test_numeric_hints_validate_scalar_and_structured_edits() -> None:
    hints = SettingHints(
        step="0.05", precision=2, special_values={"-1": "Disabled"}, applies=ApplyTiming.IMMEDIATE, editor="custom-rate",
    )
    spec = FloatSettingSpec(min_value=0, max_value=10, hints=hints)
    shape = project_setting_schema({
        "type": "array", "items": {
            "type": "number", "minimum": 0, "maximum": 10, "multipleOf": 0.05,
            "x-settings": hints.model_dump(mode="json", exclude={"step"}),
        },
    })
    assert shape.items and shape.items.editor == "custom-rate" and shape.items.applies == ApplyTiming.IMMEDIATE
    for number in (0.3, -1, 1.25, 0):
        assert spec.parse_input(str(number)) == number
        shape.validate_value([number], "rates", "Rates", editing=True)
    for number in (-2, 10.05, 0.31, 0.301):
        with pytest.raises(ValueError):
            spec.parse_input(str(number))
        with pytest.raises(SettingValidationError) as invalid:
            shape.validate_value([0, number], "rates", "Rates", editing=True)
        assert invalid.value.issues[0].loc == ("structured", "changes", "rates", "value", 1)
    with pytest.raises(ValueError):
        IntSettingSpec(hints=hints)
    with pytest.raises(ValueError):
        StringSettingSpec(hints=hints)
