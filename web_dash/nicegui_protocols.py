from __future__ import annotations

from web_api.notification_models import ModWebNotificationType

from .runtime_imports import (
    TYPE_CHECKING,
    Callable,
    Coroutine,
    ParamSpec,
    Protocol,
    TypeVar,
    cast,
)

if TYPE_CHECKING:
    from nicegui.element import Element
    from nicegui.elements.button import Button
    from nicegui.elements.card import Card
    from nicegui.elements.checkbox import Checkbox
    from nicegui.elements.codemirror.codemirror import CodeMirror
    from nicegui.elements.column import Column
    from nicegui.elements.dialog import Dialog
    from nicegui.elements.grid import Grid
    from nicegui.elements.html import Html
    from nicegui.elements.input import Input
    from nicegui.elements.label import Label
    from nicegui.elements.link import Link
    from nicegui.elements.notification import Notification
    from nicegui.elements.row import Row
    from nicegui.elements.scroll_area import ScrollArea
    from nicegui.elements.select import Select
    from nicegui.elements.slider import Slider
    from nicegui.elements.switch import Switch
    from nicegui.elements.table import Table
    from nicegui.elements.tabs import Tab, TabPanel, TabPanels, Tabs
    from nicegui.elements.textarea import Textarea
    from nicegui.elements.timer import Timer
    from nicegui.elements.tooltip import Tooltip
    from nicegui.elements.upload import Upload

RefreshableFunction = TypeVar("RefreshableFunction", bound=Callable[..., object])
RefreshableParams = ParamSpec("RefreshableParams")
RefreshableReturn = TypeVar("RefreshableReturn", covariant=True)
RefreshableValue = TypeVar("RefreshableValue")
type AsyncRefresh = Callable[[], Coroutine[None, None, None]]


class ModWebNavigate(Protocol):
    def reload(self) -> None: ...

    def to(self, target: str) -> None: ...


class ModWebRefreshable(Protocol[RefreshableParams, RefreshableReturn]):
    def __call__(self, *args: RefreshableParams.args, **kwargs: RefreshableParams.kwargs) -> RefreshableReturn: ...

    def refresh(self, *args: RefreshableParams.args, **kwargs: RefreshableParams.kwargs) -> None: ...


class ModWebValueContainer(Protocol):
    @property
    def value(self) -> object: ...


class ModWebEventArgumentsContainer(Protocol):
    @property
    def args(self) -> object: ...


class ModWebUi(Protocol):
    @property
    def navigate(self) -> ModWebNavigate: ...

    def notify(
        self,
        message: str,
        *,
        close_button: bool | str = False,
        multi_line: bool = False,
        type: ModWebNotificationType | None = None,
        timeout: int | None = None,
    ) -> None: ...

    def notification(
        self,
        message: str,
        *,
        type: ModWebNotificationType | None = None,
        spinner: bool = False,
        timeout: float | None = 5.0,
        close_button: bool | str = False,
    ) -> Notification: ...

    def download(self, src: object, filename: str | None = None, media_type: str = "") -> None: ...

    def colors(
        self,
        *,
        primary: str,
        secondary: str,
        accent: str,
        positive: str,
        negative: str,
        info: str,
        warning: str,
    ) -> None: ...

    def add_head_html(self, html: str) -> None: ...

    def run_javascript(self, code: str, *, timeout: float = 1.0) -> object: ...

    def refreshable(
        self, func: Callable[RefreshableParams, RefreshableReturn]
    ) -> ModWebRefreshable[RefreshableParams, RefreshableReturn]: ...

    def card(self, *args: object, **kwargs: object) -> "Card": ...

    def column(self, *args: object, **kwargs: object) -> "Column": ...

    def row(self, *args: object, **kwargs: object) -> "Row": ...

    def scroll_area(self, *args: object, **kwargs: object) -> "ScrollArea": ...

    def grid(self, *args: object, **kwargs: object) -> "Grid": ...

    def label(self, text: str = "", *args: object, **kwargs: object) -> "Label": ...

    def html(self, content: str = "", *args: object, **kwargs: object) -> Html: ...

    def element(self, tag: str = "div", *args: object, **kwargs: object) -> "Element": ...

    def teleport(self, to: str) -> "Element": ...

    def input(self, *args: object, **kwargs: object) -> "Input": ...

    def textarea(self, *args: object, **kwargs: object) -> "Textarea": ...

    def select(self, *args: object, **kwargs: object) -> "Select": ...

    def slider(self, *args: object, **kwargs: object) -> "Slider": ...

    def table(self, *args: object, **kwargs: object) -> "Table": ...

    def pagination(self, *args: object, **kwargs: object) -> "Element": ...

    def checkbox(self, *args: object, **kwargs: object) -> "Checkbox": ...

    def switch(self, *args: object, **kwargs: object) -> "Switch": ...

    def codemirror(self, *args: object, **kwargs: object) -> "CodeMirror": ...

    def dialog(self, *args: object, **kwargs: object) -> "Dialog": ...

    def link(self, *args: object, **kwargs: object) -> "Link": ...

    def button(self, *args: object, **kwargs: object) -> "Button": ...

    def icon(self, *args: object, **kwargs: object) -> "Element": ...

    def item_section(self, *args: object, **kwargs: object) -> "Element": ...

    def tabs(self, *args: object, **kwargs: object) -> "Tabs": ...

    def tab(self, *args: object, **kwargs: object) -> "Tab": ...

    def tab_panels(self, *args: object, **kwargs: object) -> "TabPanels": ...

    def tab_panel(self, *args: object, **kwargs: object) -> "TabPanel": ...

    def tooltip(self, text: str = "", *args: object, **kwargs: object) -> "Tooltip": ...

    def upload(self, *args: object, **kwargs: object) -> "Upload": ...

    def timer(self, *args: object, **kwargs: object) -> "Timer": ...

    def menu(self, *args: object, **kwargs: object) -> "Element": ...

    def context_menu(self, *args: object, **kwargs: object) -> "Element": ...

    def menu_item(self, *args: object, **kwargs: object) -> "Element": ...


def _cast_mod_web_route_ui(value: object) -> ModWebUi:
    return cast(ModWebUi, value)


def _event_args_as_text(container: ModWebEventArgumentsContainer) -> str:
    return _value_as_text(container)


def _value_as_object(container: object) -> object:
    if hasattr(container, "value"):
        return cast(object, getattr(container, "value"))
    if hasattr(container, "args"):
        return cast(object, getattr(container, "args"))
    raise AttributeError(f"{type(container).__name__!r} does not expose a recognised value payload.")


def _value_as_text(container: object) -> str:
    value = _value_as_object(container)
    return "" if value is None else str(value)


def _value_as_bool(container: object) -> bool:
    value = _value_as_object(container)
    if not isinstance(value, bool):
        raise TypeError(f"{type(container).__name__!r} does not contain a boolean value.")
    return value


__all__: tuple[str, ...] = (
    "AsyncRefresh",
    "ModWebEventArgumentsContainer",
    "ModWebNotificationType",
    "ModWebNavigate",
    "ModWebRefreshable",
    "ModWebUi",
    "ModWebValueContainer",
    "RefreshableFunction",
    "RefreshableParams",
    "RefreshableReturn",
    "RefreshableValue",
    "_cast_mod_web_route_ui",
    "_event_args_as_text",
    "_value_as_bool",
    "_value_as_object",
    "_value_as_text",
)
