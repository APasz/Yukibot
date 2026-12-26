<script lang="ts">
  import { onMount, untrack, type Snippet } from 'svelte';
  import NotificationCard from './NotificationCard.svelte';
  import NotificationHistory from './NotificationHistory.svelte';
  import type { NotificationCenter, NotificationView } from './center';
  import { notificationReflow } from './motion';

  let {
    center,
    content,
    style,
    bottomBar,
    dialogBar,
    onBottomInsetChange,
  }: {
    center: NotificationCenter;
    content?: Snippet<[NotificationView]>;
    style?: string;
    bottomBar?: HTMLElement;
    dialogBar?: (dialog: HTMLDialogElement) => HTMLElement | undefined;
    onBottomInsetChange?: (inset: number) => void;
  } = $props();
  let layer: HTMLDivElement;
  let modal = $state<HTMLDialogElement>();
  let stack = $state<HTMLElement>();
  let scroll: HTMLDivElement;
  let stackHeight = $state(0);
  let barOffset = $state(0);
  const position = $derived($center.settings.position);
  const enterFromTop = $derived(position.startsWith('top'));
  const showing = $derived(!$center.history_open && $center.visible.length > 0);
  const bottomPosition = $derived(showing && !enterFromTop ? position : null);
  const activeBar = $derived(modal ? dialogBar?.(modal) : bottomBar);

  $effect(() => {
    const owner = modal;
    if (!owner || !stack || !showing) return;
    const edge = enterFromTop ? 'top' : 'bottom';
    const property = `--dialog-stack-${edge}`;
    const offset = parseFloat(getComputedStyle(stack)[edge]);
    owner.style.setProperty(property, `${stackHeight + offset}px`);
    return () => owner.style.removeProperty(property);
  });

  $effect(() => {
    const bar = activeBar;
    const region = stack;
    if (!bar || !region || !bottomPosition) return;
    const measure = () => {
      const bounds = bar.getBoundingClientRect();
      const area = region.getBoundingClientRect();
      // Test the unshifted stack, including any content clipped by the current bar.
      const top = area.top + barOffset - (scroll.scrollHeight - scroll.clientHeight);
      const overlaps = bounds.right > area.left && bounds.left < area.right && bounds.bottom > top;
      barOffset = overlaps ? Math.max(0, window.innerHeight - bounds.top) : 0;
    };
    const observer = new ResizeObserver(measure);
    observer.observe(region);
    observer.observe(bar);
    if (bar.parentElement) observer.observe(bar.parentElement);
    window.addEventListener('scroll', measure, { passive: true });
    window.addEventListener('resize', measure);
    untrack(measure);
    return () => {
      observer.disconnect();
      window.removeEventListener('scroll', measure);
      window.removeEventListener('resize', measure);
      barOffset = 0;
    };
  });

  $effect(() => {
    const inset =
      stack && bottomPosition
        ? stackHeight + (bottomBar ? 0 : parseFloat(getComputedStyle(stack).bottom))
        : 0;
    onBottomInsetChange?.(inset);
    return () => onBottomInsetChange?.(0);
  });

  $effect(() => {
    const current = center;
    const visibility = (): void => {
      current.pauseAll('document-hidden', document.hidden);
      if (document.hidden) current.flushHistory();
    };
    visibility();
    const detach = current.attach();
    const pagehide = (): void => current.flushHistory();
    document.addEventListener('visibilitychange', visibility);
    window.addEventListener('pagehide', pagehide);
    return () => {
      document.removeEventListener('visibilitychange', visibility);
      window.removeEventListener('pagehide', pagehide);
      detach();
      current.pauseAll('document-hidden', false);
    };
  });

  onMount(() => {
    // The innermost modal owns focus, and fullscreen elements sit above earlier popovers.
    const focusedModal = () => document.activeElement?.closest('dialog:modal');
    const baseLayer = () => document.fullscreenElement ?? document.body;
    const placeLayer = (): void => {
      const parent =
        focusedModal() ?? [...document.querySelectorAll('dialog:modal')].at(-1) ?? baseLayer();
      if (layer.parentElement !== parent) parent.append(layer);
      modal = parent instanceof HTMLDialogElement ? parent : undefined;
      if (!layer.matches(':popover-open')) layer.showPopover();
      // Only a temporary host can disappear. Ignore live feed DOM churn on the page.
      observer.observe(document.body, {
        subtree: true,
        childList: parent !== document.body,
        attributeFilter: ['open'],
      });
    };
    const observer = new MutationObserver((mutations) => {
      if (
        !layer.isConnected ||
        mutations.some(
          (mutation) =>
            mutation.type === 'attributes' && mutation.target instanceof HTMLDialogElement,
        )
      )
        placeLayer();
    });
    placeLayer();
    const focusChanged = (): void => {
      if (layer.parentElement !== (focusedModal() ?? baseLayer())) placeLayer();
    };
    document.addEventListener('focusin', focusChanged);
    document.addEventListener('fullscreenchange', placeLayer);
    return () => {
      observer.disconnect();
      document.removeEventListener('focusin', focusChanged);
      document.removeEventListener('fullscreenchange', placeLayer);
      layer.remove();
    };
  });
</script>

<div class="notification-layer" popover="manual" bind:this={layer} {style}>
  <div class="sr-only" aria-live="polite" aria-atomic="true">
    {#if $center.announcement?.role === 'status'}{#key $center.announcement.sequence}{$center
          .announcement.text}{/key}{/if}
  </div>
  <div class="sr-only" aria-live="assertive" aria-atomic="true">
    {#if $center.announcement?.role === 'alert'}{#key $center.announcement.sequence}{$center
          .announcement.text}{/key}{/if}
  </div>
  <section
    class="notification-stack"
    class:anchored={!!activeBar}
    style:--bar-offset={activeBar ? barOffset + 'px' : undefined}
    hidden={$center.history_open}
    bind:this={stack}
    bind:clientHeight={stackHeight}
    data-position={position}
    aria-label="Notifications"
    tabindex="-1"
  >
    <div class="notification-scroll" bind:this={scroll}>
      {#each $center.history_open ? [] : $center.visible as notification (notification.id)}
        <div animate:notificationReflow>
          <NotificationCard {center} {notification} {content} {enterFromTop} />
        </div>
      {/each}
    </div>
  </section>
</div>
{#if $center.history_open}<NotificationHistory {center} />{/if}

<style>
  :global(:root) {
    --notification-inset: 4px;
  }
  .notification-layer {
    position: fixed;
    inset: 0;
    margin: 0;
    padding: 0;
    width: 100%;
    height: 100%;
    max-width: none;
    max-height: none;
    border: 0;
    background: transparent;
    color: var(--mod-text);
    pointer-events: none;
    overflow: visible;
  }
  .notification-layer::backdrop {
    pointer-events: none;
    background: transparent;
  }
  .notification-stack {
    --notification-overflow-space: 16px;
    --toast-width: var(--notification-width, 420px);
    --toast-inset: var(--notification-inset);
    --scrollbar: max(0px, 100vw - 100%);
    --left-inset: var(--toast-inset);
    --right-inset: var(--toast-inset);
    --edge-to-edge: 0;
    position: fixed;
    display: grid;
    container-type: inline-size;
    left: calc(var(--left-inset) * (1 - var(--edge-to-edge)) + env(safe-area-inset-left, 0px));
    right: calc(var(--right-inset) * (1 - var(--edge-to-edge)) + env(safe-area-inset-right, 0px));
    margin-inline: auto;
    max-width: max(var(--toast-width), 100% * var(--edge-to-edge));
    max-height: min(
      var(--notification-max-height, 100dvh),
      100dvh - 2 * var(--toast-inset) - env(safe-area-inset-top, 0px) -
        env(safe-area-inset-bottom, 0px) - var(--notification-top-offset, 0px) -
        var(--notification-bottom-offset, 0px)
    );
    outline: none;
  }
  /* Keep the stack centred on the screen when a desktop scrollbar appears. */
  .notification-stack[data-position$='center'] {
    --left-inset: max(var(--toast-inset), var(--scrollbar));
    --right-inset: max(0px, var(--toast-inset) - var(--scrollbar));
  }
  @supports (width: calc(sign(1px) * 1px)) {
    .notification-stack {
      --available-width: calc(
        100% - env(safe-area-inset-left, 0px) - env(safe-area-inset-right, 0px)
      );
      --edge-to-edge: max(
        0,
        sign(var(--toast-width) + var(--left-inset) + var(--right-inset) - var(--available-width))
      );
    }
  }
  .notification-scroll {
    display: grid;
    gap: var(--notification-gap, 4px);
    min-height: 0;
    max-height: inherit;
    box-sizing: content-box;
    /* Leave room for entrances and shadows inside the scroll boundary. */
    margin: calc(-1 * var(--notification-overflow-space));
    padding-block: var(--notification-overflow-space);
    grid-template-columns: min(100%, 100cqi);
    justify-content: center;
    scrollbar-gutter: stable both-edges;
    overflow-y: auto;
    overscroll-behavior: contain;
  }
  .notification-stack[hidden] {
    display: none;
  }
  .notification-stack[data-position^='bottom'] {
    bottom: calc(
      var(--toast-inset) + env(safe-area-inset-bottom, 0px) + var(--notification-bottom-offset, 0px)
    );
  }
  .anchored[data-position^='bottom'] {
    --notification-bottom-offset: max(0px, var(--bar-offset) - env(safe-area-inset-bottom, 0px));
  }
  .notification-stack[data-position^='top'] {
    top: calc(
      var(--toast-inset) + env(safe-area-inset-top, 0px) + var(--notification-top-offset, 0px)
    );
  }
  .notification-stack[data-position$='left'] {
    margin-left: 0;
  }
  .notification-stack[data-position$='right'] {
    margin-right: 0;
  }
</style>
