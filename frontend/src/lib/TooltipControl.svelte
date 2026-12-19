<script lang="ts">
  import { onDestroy, type Snippet } from 'svelte';
  import { observePopoverPosition } from './popover';

  let {
    tooltip,
    href,
    label,
    aboveOnTouch,
    children,
    class: className,
    tone,
    style,
  }: {
    class: string;
    tone?: 'negative' | 'warning' | 'neutral';
    style?: string;
    href?: string;
    tooltip: string | Snippet;
    label?: string;
    aboveOnTouch: boolean;
    children: Snippet;
  } = $props();

  let trigger: HTMLElement;
  let hint: HTMLSpanElement;
  const id = $props.id();
  let open = $state(false);
  let above = $state(true);
  let scrollable = false;
  let dismissal: ReturnType<typeof setTimeout> | undefined;
  const gap = 6;
  const hoverGraceMs = 150;
  const holdMs = 450;
  let hold: ReturnType<typeof setTimeout> | undefined;
  let held = false;
  const accessibleName = $derived(
    label ?? (!href && typeof tooltip === 'string' ? tooltip : undefined),
  );

  function cancelDismissal(): void {
    clearTimeout(dismissal);
  }

  function cancelHold(): void {
    clearTimeout(hold);
  }

  onDestroy(() => {
    cancelDismissal();
    cancelHold();
  });

  function press(event: PointerEvent): void {
    cancelHold();
    held = false;
    if (!href || event.pointerType !== 'touch') return;
    hold = setTimeout(() => {
      held = true;
      show(true);
    }, holdMs);
  }

  function activate(event: MouseEvent): void {
    if (!href) {
      show(event instanceof PointerEvent && event.pointerType === 'touch');
    } else if (held && event.detail) {
      event.preventDefault();
      // A touch release can light-dismiss the popover before its synthetic click.
      show(true);
    }
    held = false;
  }

  function leave(event: PointerEvent): void {
    cancelHold();
    if (event.pointerType !== 'mouse' || trigger.matches(':focus-visible')) return;
    if (!scrollable) return hint.hidePopover();
    // Let the pointer cross the gap to a scrollable player list.
    cancelDismissal();
    dismissal = setTimeout(() => hint.hidePopover(), hoverGraceMs);
  }

  function show(touch: boolean): void {
    cancelDismissal();
    above = !touch || aboveOnTouch;
    if (!open) {
      // Older engines map unknown popover modes to manual, which loses Escape dismissal.
      if (hint.popover === 'manual') hint.popover = 'auto';
      hint.showPopover();
      hint.scrollTop = 0;
    }
  }

  function scroll(event: KeyboardEvent): void {
    if (!open || !scrollable) return;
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
  }

  function position(): void {
    const viewport = window.visualViewport;
    const left = viewport?.offsetLeft ?? 0;
    const top = viewport?.offsetTop ?? 0;
    const width = viewport?.width ?? document.documentElement.clientWidth;
    const height = viewport?.height ?? innerHeight;
    const bounds = trigger.getBoundingClientRect();
    if (
      bounds.bottom <= top ||
      bounds.top >= top + height ||
      bounds.right <= left ||
      bounds.left >= left + width
    ) {
      hint.hidePopover();
      return;
    }
    const availableAbove = bounds.top - top - 2 * gap;
    const availableBelow = top + height - bounds.bottom - 2 * gap;
    hint.style.maxWidth = `min(26rem, ${width - 2 * gap}px)`;
    const desired = hint.scrollHeight + hint.offsetHeight - hint.clientHeight;
    const useTop = above
      ? availableAbove >= Math.min(desired, availableBelow)
      : availableBelow < Math.min(desired, availableAbove);
    hint.style.maxHeight = `${Math.max(0, useTop ? availableAbove : availableBelow)}px`;
    scrollable = hint.scrollHeight > hint.clientHeight;
    hint.style.pointerEvents = scrollable ? 'auto' : 'none';
    const centered = bounds.left + (bounds.width - hint.offsetWidth) / 2;
    const rightLimit = left + width - hint.offsetWidth - gap;
    hint.style.left = `${Math.max(left + gap, Math.min(centered, rightLimit))}px`;
    hint.style.top = `${useTop ? bounds.top - hint.offsetHeight - gap : bounds.bottom + gap}px`;
  }

  $effect(() => {
    if (open) return observePopoverPosition(hint, trigger, position);
  });
</script>

<svelte:element
  this={href ? 'a' : 'button'}
  role={href ? 'link' : 'button'}
  {href}
  type={href ? undefined : 'button'}
  class={className}
  data-tone={tone}
  {style}
  bind:this={trigger}
  aria-label={accessibleName}
  aria-describedby={accessibleName !== tooltip ? id : undefined}
  onpointerenter={(event: PointerEvent) => {
    if (event.pointerType === 'mouse') show(false);
  }}
  onpointerleave={leave}
  onpointerdown={press}
  onpointerup={cancelHold}
  onpointercancel={cancelHold}
  oncontextmenu={(event: MouseEvent) => {
    if (held) event.preventDefault();
  }}
  onkeydown={scroll}
  onfocus={() => {
    if (trigger.matches(':focus-visible')) show(false);
  }}
  onblur={() => hint.hidePopover()}
  onclick={activate}>{@render children()}</svelte:element
>
<span
  bind:this={hint}
  {id}
  role="tooltip"
  popover="hint"
  onpointerenter={cancelDismissal}
  onpointerleave={leave}
  onpointerdown={(event) => event.preventDefault()}
  onbeforetoggle={(event) => (open = event.newState === 'open')}
>
  {#if typeof tooltip === 'string'}{tooltip}{:else}{@render tooltip()}{/if}
</span>

<style>
  [popover] {
    position: fixed;
    inset: auto;
    margin: 0;
    width: max-content;
    overscroll-behavior: contain;
    overflow: auto;
    padding: 7px 11px;
    background: var(--mod-card-2);
    color: var(--mod-text);
    border: 1px solid var(--mod-border-hot);
    border-top: 2px solid var(--mod-accent);
    box-shadow: 0 3px 14px #0009;
    font-size: 0.8rem;
    white-space: pre-line;
  }
</style>
