import { DRAG_THRESHOLD_PX } from './gestures';
import { observePopoverPosition, positionTooltip, showTooltip } from './popover';

const HOLD_MS = 450;
const HOVER_GRACE_MS = 150;
const triggers = '[data-tooltip-id], [data-tooltip], :is(button, a, summary)[aria-label]';
type Trigger = HTMLElement | SVGElement;

/** Omit final full stops in hints. Keep ellipses and punctuation inside sentences. */
export function tooltipText(value: string): string {
  return value.replace(/(?<!\.)\.$/gm, '');
}

function triggerFor(target: EventTarget | null): Trigger | null {
  if (!(target instanceof Element)) return null;
  const trigger = target.closest<Trigger>(triggers);
  if (target.closest('[aria-invalid="true"]')) return null;
  if (trigger?.dataset.tooltipId || trigger?.dataset.tooltip) return trigger;
  if (
    trigger instanceof HTMLElement &&
    trigger.ariaLabel &&
    (!trigger.firstElementChild || trigger.querySelector('svg, img')) &&
    !trigger.innerText.trim()
  )
    return trigger;
  if (
    target instanceof HTMLElement &&
    target.firstChild &&
    getComputedStyle(target).textOverflow === 'ellipsis' &&
    target.scrollWidth > target.clientWidth
  )
    return target;
  return null;
}

/** A label anchors the hint while its control owns focus and the description. */
function focusTarget(trigger: Trigger): Trigger {
  return trigger instanceof HTMLLabelElement ? (trigger.control ?? trigger) : trigger;
}

/** Restore a light-dismissed switch hint while the pointer or keyboard focus remains on it. */
function clickTrigger(event: MouseEvent, touch: boolean): Trigger | null {
  const control = event.target instanceof Element ? event.target.closest('button, input') : null;
  if (control instanceof HTMLButtonElement && control.dataset.tooltipId) return control;
  if (
    !event.isTrusted ||
    touch ||
    !control?.matches('input[type="checkbox"], button:has(> .toggle-rail)')
  )
    return null;
  const trigger = triggerFor(control);
  return control.matches(':focus-visible') || trigger?.matches(':hover') ? trigger : null;
}

function hintText(trigger: Trigger): string | null {
  if (trigger instanceof SVGElement)
    return trigger.dataset.tooltip ? tooltipText(trigger.dataset.tooltip) : null;
  const text = trigger.innerText.trim();
  const hint = trigger.dataset.tooltip ?? (text || trigger.ariaLabel);
  if (
    !hint ||
    (hint === text &&
      trigger.scrollWidth <= trigger.clientWidth &&
      trigger.scrollHeight <= trigger.clientHeight)
  )
    return null;
  return hint === text ? hint : tooltipText(hint);
}

/** Share one text popover across the shell, including dialogs and full-screen panels. */
export function installTooltips(id: string, aboveOnTouch: () => boolean): () => void {
  const text = document.createElement('span');
  text.className = 'tooltip';
  text.role = 'tooltip';
  text.id = id;
  text.popover = 'hint';
  const listeners = new AbortController();
  function listen<K extends keyof DocumentEventMap>(
    type: K,
    listener: (event: DocumentEventMap[K]) => void,
  ) {
    document.addEventListener(type, listener, { capture: true, signal: listeners.signal });
  }
  let active: Trigger | undefined;
  let hint: HTMLElement | undefined;
  let stopPositioning: (() => void) | undefined;
  let focusFrame = 0;
  let dismissal: ReturnType<typeof setTimeout> | undefined;
  let touchPress: { start: PointerEvent; timer: ReturnType<typeof setTimeout> } | undefined;
  let longPress: { trigger: Trigger; dragged: boolean } | undefined;

  function reset() {
    clearTimeout(dismissal);
    stopPositioning?.();
    stopPositioning = undefined;
    changes.disconnect();
    hint?.removeEventListener('beforetoggle', reset);
    if (active && hint === text) {
      const target = focusTarget(active);
      const remaining = target
        .getAttribute('aria-describedby')
        ?.split(/\s+/)
        .filter((key) => key !== id);
      if (remaining?.length) target.setAttribute('aria-describedby', remaining.join(' '));
      else target.removeAttribute('aria-describedby');
      // Let the native close operation finish before detaching its popover.
      queueMicrotask(() => {
        if (hint !== text) text.remove();
      });
    }
    hint = active = undefined;
  }

  function hide() {
    hint?.hidePopover();
    if (hint) reset();
  }

  const changes = new MutationObserver(() => {
    if (!active || hint !== text) return;
    if (active.matches('[aria-invalid="true"]')) return hide();
    const value = hintText(active);
    if (!value) return hide();
    if (text.textContent !== value) text.textContent = value;
  });

  function show(trigger: Trigger, touch = false) {
    clearTimeout(dismissal);
    // A hover hint must never dismiss a field's validation message.
    if (
      active === trigger ||
      !trigger.isConnected ||
      document.querySelector('[role="alert"]:popover-open')
    )
      return;
    hide();
    const targetId = trigger.dataset.tooltipId;
    const popup = targetId ? document.getElementById(targetId) : text;
    if (!popup) throw new Error('Missing tooltip ' + targetId);
    if (popup === text) {
      const value = hintText(trigger);
      if (!value) return;
      text.textContent = value;
      (trigger.closest('dialog[open]') ?? document.fullscreenElement ?? document.body).append(text);
      const target = focusTarget(trigger);
      if (value !== target.ariaLabel) {
        const description = target.getAttribute('aria-describedby');
        target.setAttribute('aria-describedby', description ? description + ' ' + id : id);
      }
      // Live values can change without resizing their clipped container.
      changes.observe(trigger, {
        attributeFilter: ['data-tooltip', 'aria-label', 'aria-invalid'],
        childList: true,
        characterData: true,
        subtree: true,
      });
    }
    showTooltip(popup);
    active = trigger;
    hint = popup;
    popup.addEventListener('beforetoggle', reset);
    const above = !touch || aboveOnTouch();
    const anchor = trigger.querySelector('[data-tooltip-anchor]') ?? trigger;
    const stop = observePopoverPosition(popup, anchor, () => {
      if (!trigger.isConnected || !trigger.getClientRects().length) return hide();
      // A resize can reveal a collapsed label or remove ellipsis without a DOM mutation.
      if (popup === text && !hintText(trigger)) return hide();
      positionTooltip(popup, anchor, above);
    });
    // The first measurement can close a hint outside the viewport.
    if (hint === popup) stopPositioning = stop;
    else stop();
  }

  function inside(target: EventTarget | null): boolean {
    return target instanceof Node && !!(active?.contains(target) || hint?.contains(target));
  }

  listen('pointerover', (event) => {
    if (event.pointerType !== 'mouse' || event.buttons) return;
    if (inside(event.target)) clearTimeout(dismissal);
    else {
      const trigger = triggerFor(event.target);
      if (
        trigger &&
        !(event.relatedTarget instanceof Node && trigger.contains(event.relatedTarget))
      )
        show(trigger);
    }
  });
  listen('pointerout', (event) => {
    if (
      event.pointerType !== 'mouse' ||
      !inside(event.target) ||
      inside(event.relatedTarget) ||
      (active && focusTarget(active).matches(':focus-visible'))
    )
      return;
    // Give the pointer time to cross the gap to the hint.
    clearTimeout(dismissal);
    dismissal = setTimeout(hide, HOVER_GRACE_MS);
  });
  listen('focusin', (event) => {
    const trigger = triggerFor(event.target);
    // Opening a dialog or another popover can move focus during its own show operation.
    if (trigger)
      focusFrame = requestAnimationFrame(() => {
        if (focusTarget(trigger).matches(':focus-visible')) show(trigger);
      });
  });
  listen('focusout', (event) => {
    cancelAnimationFrame(focusFrame);
    if (active && focusTarget(active) === event.target) hide();
  });
  listen('keydown', (event) => {
    // Let Escape reach the enclosing dialog or menu on the same key press.
    if (event.key === 'Escape' && (hint === text || active instanceof HTMLInputElement))
      return hide();
    if (
      !hint ||
      !active ||
      active.matches('input, textarea, select, [contenteditable]') ||
      event.target !== active ||
      hint.scrollHeight <= hint.clientHeight
    )
      return;
    switch (event.key) {
      case 'PageDown':
      case 'PageUp':
        hint.scrollTop += (event.key === 'PageDown' ? 1 : -1) * hint.clientHeight;
        break;
      case 'Home':
        hint.scrollTop = 0;
        break;
      case 'End':
        hint.scrollTop = hint.scrollHeight;
        break;
      default:
        return;
    }
    event.preventDefault();
  });

  function stopTrackingTouch() {
    if (!touchPress) return;
    clearTimeout(touchPress.timer);
    touchPress = undefined;
    document.removeEventListener('pointermove', cancelOnDrag, true);
  }
  function cancelOnDrag(event: PointerEvent) {
    if (event.pointerId !== touchPress?.start.pointerId) return;
    const dx = Math.abs(event.clientX - touchPress.start.clientX);
    const dy = Math.abs(event.clientY - touchPress.start.clientY);
    if (Math.max(dx, dy) < DRAG_THRESHOLD_PX) return;
    stopTrackingTouch();
    if (longPress) {
      longPress.dragged = true;
      if (active === longPress.trigger) hide();
    }
  }
  listen('pointerdown', (event) => {
    stopTrackingTouch();
    longPress = undefined;
    if (event.target instanceof Node && hint?.contains(event.target)) {
      event.preventDefault();
      return;
    }
    if (!inside(event.target)) hide();
    if (event.pointerType !== 'touch' || !event.isPrimary) return;
    const trigger = triggerFor(event.target);
    if (
      !trigger ||
      trigger.matches('input:not([type="checkbox"]), textarea, select, button[data-tooltip-id]')
    )
      return;
    const timer = setTimeout(() => {
      show(trigger, true);
      if (active === trigger) longPress = { trigger, dragged: false };
    }, HOLD_MS);
    touchPress = { start: event, timer };
    document.addEventListener('pointermove', cancelOnDrag, { capture: true, passive: true });
  });
  listen('pointerup', stopTrackingTouch);
  listen('pointercancel', () => {
    stopTrackingTouch();
    if (longPress && active === longPress.trigger) hide();
    longPress = undefined;
  });
  listen('contextmenu', (event) => {
    if (longPress && event.target instanceof Node && longPress.trigger.contains(event.target))
      event.preventDefault();
  });
  listen('click', (event) => {
    cancelAnimationFrame(focusFrame);
    if (
      longPress &&
      event.detail &&
      event.target instanceof Node &&
      longPress.trigger.contains(event.target)
    ) {
      // A long press must not also follow the link or run the action.
      event.preventDefault();
      event.stopImmediatePropagation();
      if (!longPress.dragged) show(longPress.trigger, true);
    } else if (!(event.target instanceof Node && hint?.contains(event.target))) {
      const touch = event instanceof PointerEvent && event.pointerType === 'touch';
      const trigger = clickTrigger(event, touch);
      if (trigger) show(trigger, touch);
      else hide();
    }
    longPress = undefined;
  });

  return () => {
    listeners.abort();
    cancelAnimationFrame(focusFrame);
    stopTrackingTouch();
    hide();
  };
}
