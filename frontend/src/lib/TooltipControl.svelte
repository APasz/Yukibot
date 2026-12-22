<script lang="ts">
  import { onDestroy, type Snippet } from 'svelte';
  import { observePopoverPosition, positionTooltip, showTooltip } from './popover';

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
    if (!open) showTooltip(hint);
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
    scrollable = positionTooltip(hint, trigger, above);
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
  class="tooltip"
  role="tooltip"
  popover="hint"
  onpointerenter={cancelDismissal}
  onpointerleave={leave}
  onpointerdown={(event) => event.preventDefault()}
  onbeforetoggle={(event) => (open = event.newState === 'open')}
>
  {#if typeof tooltip === 'string'}{tooltip}{:else}{@render tooltip()}{/if}
</span>
