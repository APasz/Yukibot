"""NiceGUI bridge for shared per-user appearance and touch tooltips."""

from __future__ import annotations

from typing import Final

from mod_web_theme import DEFAULT_MOD_WEB_THEME
from user_appearance import appearance_css_variables, resolved_appearance_colors
from user_preferences import ModWebAppearanceSettings

from .nicegui_protocols import ModWebUi
from .runtime_imports import ModWebUser, json
from .service_base import ModWebServiceSupport

_USER_ACCENT_STYLE_ELEMENT_ID = "mod-web-user-accent-style"
_TOOLTIP_PLACEMENT_CONTROLLER_KEY = "modWebTooltipPlacement"
_TOUCH_TOOLTIP_HIDE_DELAY_MILLISECONDS: Final[int] = 2_000


class ModWebUserAppearanceMixin(ModWebServiceSupport):
    """Apply and transform persisted user-specific dashboard appearance."""

    def _apply_theme_for_user(self, *, ui: ModWebUi, user: ModWebUser) -> None:
        self._apply_theme(ui=ui)
        self._apply_user_appearance_palette(ui=ui, user=user)

    def _apply_user_appearance_palette(self, *, ui: ModWebUi, user: ModWebUser) -> None:
        settings = self._backend.user_settings_for(user_id=user.discord_id)
        colors = resolved_appearance_colors(settings.appearance)
        ui.colors(
            primary=colors["primary_color_hex"],
            secondary=DEFAULT_MOD_WEB_THEME.palette.nicegui.secondary,
            accent=colors["primary_color_hex"],
            positive=colors["positive_color_hex"],
            negative=colors["negative_color_hex"],
            info=colors["info_color_hex"],
            warning=colors["warning_color_hex"],
        )
        ui.add_head_html(self._user_appearance_style_html(settings.appearance))
        ui.run_javascript(
            self._user_tooltip_placement_javascript(settings.appearance.tooltip_above_on_touch_device),
            timeout=0.1,
        )

    @classmethod
    def _user_appearance_style_html(cls, appearance: ModWebAppearanceSettings) -> str:
        variables = appearance_css_variables(appearance)
        declarations = " ".join(
            f"{variable_name}: {color_hex};" for variable_name, color_hex in sorted(variables.items())
        )
        return (
            f'<style id="{_USER_ACCENT_STYLE_ELEMENT_ID}">:root {{ {declarations} }}</style>'
            "<script>(() => {"
            f"const variables = {json.dumps(variables)};"
            "const root = document.documentElement;"
            f"{cls._appearance_css_variable_assignment_javascript()}"
            "})()</script>"
        )

    @staticmethod
    def _appearance_css_variable_assignment_javascript() -> str:
        return (
            "const targets = [root, document.body].filter(Boolean);"
            "for (const target of targets) {"
            "for (const [name, value] of Object.entries(variables)) { target.style.setProperty(name, value); }"
            "}"
        )

    @staticmethod
    def _user_tooltip_placement_javascript(tooltip_above_on_touch_device: bool) -> str:
        encoded_enabled = json.dumps(tooltip_above_on_touch_device)
        encoded_controller_key = json.dumps(_TOOLTIP_PLACEMENT_CONTROLLER_KEY)
        encoded_hide_delay_milliseconds = json.dumps(_TOUCH_TOOLTIP_HIDE_DELAY_MILLISECONDS)
        return (
            "(() => {"
            f"const enabled = {encoded_enabled};"
            f"const controllerKey = {encoded_controller_key};"
            f"const tapHideDelayMilliseconds = {encoded_hide_delay_milliseconds};"
            "const controller = window[controllerKey] || {"
            "placementOriginalPropsById: {}, tapOriginalPropsById: {}, tapHandlersById: {}, watcherInstalled: false"
            "};"
            "window[controllerKey] = controller;"
            "controller.enabled = enabled;"
            "const isTouchClient = () => {"
            "const hasCoarsePrimaryPointer = window.matchMedia?.('(pointer: coarse)').matches === true;"
            "const primaryPointerCanHover = window.matchMedia?.('(hover: hover)').matches === true;"
            "return hasCoarsePrimaryPointer && !primaryPointerCanHover;"
            "};"
            "const setProp = (props, name, value) => { if (props[name] !== value) { props[name] = value; } };"
            "const restoreProp = (props, name, hadOriginalValue, originalValue) => {"
            "if (hadOriginalValue) { setProp(props, name, originalValue); }"
            "else if (Object.hasOwn(props, name)) { delete props[name]; }"
            "};"
            "const tooltipComponent = (id) => {"
            "const element = mounted_app.$refs?.[`r${id}`];"
            "return element?.$refs?.qRef || element;"
            "};"
            "const tooltipTarget = (id, element) => {"
            "const target = element.props?.target;"
            "if (typeof target === 'string') {"
            "try { return document.querySelector(target); } catch (_error) { return null; }"
            "}"
            "const parentEntry = Object.entries(mounted_app.elements).find(([, candidate]) => {"
            "if (candidate?.children?.some((childId) => String(childId) === id)) { return true; }"
            "return Object.values(candidate?.slots || {}).some((slot) => slot?.ids?.some((childId) => String(childId) === id));"
            "});"
            "return parentEntry ? document.getElementById(`c${parentEntry[0]}`) : null;"
            "};"
            "const removeTapHandler = (id) => {"
            "const state = controller.tapHandlersById[id];"
            "if (!state) { return; }"
            "state.target.removeEventListener('pointerup', state.handler);"
            "if (state.hideTimerId !== null) { window.clearTimeout(state.hideTimerId); }"
            "delete controller.tapHandlersById[id];"
            "};"
            "const addTapHandler = (id, element) => {"
            "const target = tooltipTarget(id, element);"
            "const existing = controller.tapHandlersById[id];"
            "if (!target) { removeTapHandler(id); return; }"
            "if (existing?.target === target) { return; }"
            "removeTapHandler(id);"
            "const state = { target, handler: null, hideTimerId: null };"
            "state.handler = (event) => {"
            "if (event.pointerType !== 'touch') { return; }"
            "const tooltip = tooltipComponent(id);"
            "if (typeof tooltip?.show !== 'function' || typeof tooltip?.hide !== 'function') { return; }"
            "tooltip.show(event);"
            "if (state.hideTimerId !== null) { window.clearTimeout(state.hideTimerId); }"
            "state.hideTimerId = window.setTimeout(() => { tooltip.hide(); state.hideTimerId = null; }, tapHideDelayMilliseconds);"
            "};"
            "target.addEventListener('pointerup', state.handler, { passive: true });"
            "controller.tapHandlersById[id] = state;"
            "};"
            "const applyPlacement = () => {"
            "if (controller.applying || typeof mounted_app === 'undefined' || !mounted_app?.elements) { return; }"
            "controller.applying = true;"
            "try {"
            "const isTouch = isTouchClient();"
            "const placeAbove = controller.enabled && isTouch;"
            "const activeTooltipIds = new Set();"
            "for (const [id, element] of Object.entries(mounted_app.elements)) {"
            "if (element?.tag !== 'q-tooltip') { continue; }"
            "activeTooltipIds.add(id);"
            "const props = element.props || (element.props = {});"
            "if (isTouch) {"
            "const tapOriginal = controller.tapOriginalPropsById[id] || {"
            "hasHideDelay: Object.hasOwn(props, 'hide-delay'), hideDelay: props['hide-delay']"
            "};"
            "controller.tapOriginalPropsById[id] = tapOriginal;"
            "setProp(props, 'hide-delay', tapHideDelayMilliseconds);"
            "addTapHandler(id, element);"
            "} else {"
            "const tapOriginal = controller.tapOriginalPropsById[id];"
            "if (tapOriginal) {"
            "restoreProp(props, 'hide-delay', tapOriginal.hasHideDelay, tapOriginal.hideDelay);"
            "delete controller.tapOriginalPropsById[id];"
            "}"
            "removeTapHandler(id);"
            "}"
            "if (placeAbove) {"
            "const original = controller.placementOriginalPropsById[id] || {"
            "hasAnchor: Object.hasOwn(props, 'anchor'), anchor: props.anchor,"
            "hasSelf: Object.hasOwn(props, 'self'), self: props.self"
            "};"
            "controller.placementOriginalPropsById[id] = original;"
            "setProp(props, 'anchor', 'top middle');"
            "setProp(props, 'self', 'bottom middle');"
            "} else {"
            "const original = controller.placementOriginalPropsById[id];"
            "if (!original) { continue; }"
            "restoreProp(props, 'anchor', original.hasAnchor, original.anchor);"
            "restoreProp(props, 'self', original.hasSelf, original.self);"
            "delete controller.placementOriginalPropsById[id];"
            "}"
            "}"
            "for (const id of Object.keys(controller.placementOriginalPropsById)) {"
            "if (!activeTooltipIds.has(id)) { delete controller.placementOriginalPropsById[id]; }"
            "}"
            "for (const id of Object.keys(controller.tapOriginalPropsById)) {"
            "if (!activeTooltipIds.has(id)) { delete controller.tapOriginalPropsById[id]; }"
            "}"
            "for (const id of Object.keys(controller.tapHandlersById)) {"
            "if (!activeTooltipIds.has(id)) { removeTapHandler(id); }"
            "}"
            "} finally { controller.applying = false; }"
            "};"
            "applyPlacement();"
            "if (!controller.watcherInstalled && typeof mounted_app !== 'undefined' && mounted_app?.$watch) {"
            "controller.watcherInstalled = true;"
            "mounted_app.$watch(() => mounted_app.elements, applyPlacement, { deep: true });"
            "}"
            "})()"
        )
