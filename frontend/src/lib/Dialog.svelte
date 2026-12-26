<script lang="ts">
  import { onMount, type Snippet } from 'svelte';
  import Icon from './Icon.svelte';

  let {
    title,
    titlePrefix,
    busy = false,
    layout = 'modal',
    expandable = false,
    reserveNotifications = false,
    flush = false,
    scrollBody = true,
    outsideScrollbar = false,
    closeLabel = 'Close dialog',
    footer,
    closeOnBackdrop = false,
    headerStart,
    headerActions,
    onclose,
    children,
  }: {
    title: string;
    titlePrefix?: string;
    busy?: boolean;
    layout?: 'modal' | 'drawer';
    expandable?: boolean;
    reserveNotifications?: boolean;
    flush?: boolean;
    scrollBody?: boolean;
    outsideScrollbar?: boolean;
    closeLabel?: string;
    footer?: Snippet;
    closeOnBackdrop?: boolean;
    headerStart?: Snippet;
    headerActions?: Snippet;
    onclose: () => void;
    children: Snippet;
  } = $props();
  let dialog: HTMLDialogElement;
  let pressedBackdrop = false;
  const titleId = $props.id();

  function isBackdrop(event: MouseEvent): boolean {
    if (event.composedPath()[0] !== dialog) return false;
    const bounds = dialog.getBoundingClientRect();
    return (
      event.clientX < bounds.left ||
      event.clientX > bounds.right ||
      event.clientY < bounds.top ||
      event.clientY > bounds.bottom
    );
  }

  onMount(() => {
    const root = dialog.getRootNode();
    const opener = root instanceof ShadowRoot ? root.activeElement : document.activeElement;
    dialog.showModal();
    return () => {
      dialog.close();
      // Removing an open dialog can discard the browser's saved focus target.
      if (
        opener instanceof HTMLElement &&
        opener.isConnected &&
        document.activeElement === document.body
      )
        opener.focus({ preventScroll: true });
    };
  });
</script>

<svelte:window
  onclick={(event) => {
    const shouldClose = pressedBackdrop && closeOnBackdrop && !busy && isBackdrop(event);
    pressedBackdrop = false;
    if (shouldClose) dialog.close();
  }}
/>

<dialog
  bind:this={dialog}
  class:drawer={layout === 'drawer'}
  class:flush
  class:expandable
  class:reserve-notifications={reserveNotifications}
  class:outside-scrollbar={outsideScrollbar && layout === 'modal'}
  aria-labelledby={titleId}
  aria-busy={busy}
  onpointerdown={(event) => {
    pressedBackdrop =
      closeOnBackdrop && !busy && event.isPrimary && event.button === 0 && isBackdrop(event);
  }}
  onpointercancel={() => {
    pressedBackdrop = false;
  }}
  oncancel={(event) => {
    if (busy) event.preventDefault();
  }}
  onclose={(event) => {
    // Teardown can queue a close event after a replacement drawer has already opened.
    if (event.currentTarget.isConnected) onclose();
  }}
>
  <div class="dialog-heading">
    {@render headerStart?.()}
    <h2 id={titleId} class:prefixed={!!titlePrefix}>
      {#if titlePrefix}
        <span class="title-prefix" title={titlePrefix}>{titlePrefix}</span>
        <span class="header-separator" aria-hidden="true">/</span>
      {/if}
      {title}
    </h2>
    <div class="dialog-actions action-group">
      {@render headerActions?.()}
      <button type="button" aria-label={closeLabel} disabled={busy} onclick={() => dialog.close()}
        ><Icon name="close" />{#if layout === 'modal' && !flush}Close{/if}</button
      >
    </div>
  </div>
  <div class="dialog-body" class:drawer-scroll={layout === 'drawer' && scrollBody}>
    {@render children()}
  </div>
  {@render footer?.()}
</dialog>

<style>
  dialog {
    --dialog-inset: 12px;
    width: min(680px, calc(100% - 2 * var(--dialog-inset)));
    max-height: calc(100dvh - 2 * var(--dialog-inset));
    margin: auto;
    padding: 0;
    color: var(--mod-text);
    background: var(--mod-card);
    border: 1px solid var(--mod-border-hot);
    overflow: hidden;
  }
  dialog.reserve-notifications:not(.drawer) {
    --notification-max-height: 40dvh;
    inset-block: var(--dialog-stack-top, 0px) var(--dialog-stack-bottom, 0px);
    max-height: calc(
      100dvh - 2 * var(--dialog-inset) - var(--dialog-stack-top, 0px) -
        var(--dialog-stack-bottom, 0px)
    );
  }
  dialog[open] {
    display: flex;
    flex-direction: column;
  }
  dialog::backdrop {
    background: rgb(0 0 0 / 72%);
  }
  dialog.expandable:not(.drawer),
  dialog:not(.drawer):has(.dialog-body :global(details)) {
    margin-block: var(--dialog-inset) auto;
  }
  .dialog-heading {
    display: flex;
    align-items: stretch;
    justify-content: space-between;
    flex-wrap: wrap;
    flex-shrink: 0;
    border-bottom: 1px solid var(--mod-border);
    background: var(--mod-card-2);
  }
  .dialog-body {
    --body-padding: var(--panel-padding);
    min-height: 0;
    padding: var(--body-padding);
  }
  dialog:where(:not(.drawer)) .dialog-body {
    overflow-y: auto;
    scrollbar-gutter: stable both-edges;
  }
  .outside-scrollbar {
    container-type: inline-size;
    overflow: visible;
  }
  .outside-scrollbar .dialog-body {
    /* Extend only the scrollport into the safe part of the viewport gutter. */
    margin-inline-end: min(0px, env(safe-area-inset-right, 0px) - var(--dialog-inset));
    display: grid;
    grid-template-columns: min(100%, 100cqi - 2 * var(--body-padding));
    scrollbar-gutter: stable;
    overscroll-behavior: contain;
  }
  @container (max-width: 400px) {
    .outside-scrollbar h2 {
      padding-inline: 10px;
      font-size: 1rem;
    }
  }
  h2 {
    flex: 1 1 var(--dialog-title-basis, 8rem);
    min-width: 0;
    margin: 0;
    padding: 12px var(--panel-padding);
    font-size: 1.2rem;
  }
  .prefixed {
    overflow-wrap: normal;
    display: flex;
    align-items: center;
    gap: 0.4em;
  }
  .title-prefix {
    min-width: 0;
    overflow-wrap: anywhere;
    display: -webkit-box;
    -webkit-box-orient: vertical;
    -webkit-line-clamp: 2;
    line-clamp: 2;
    overflow: hidden;
  }
  .dialog-actions {
    margin-left: auto;
    border-width: 0 0 0 1px;
  }
  .dialog-actions > :global(button) {
    flex: 1 1 auto;
  }
  .drawer {
    container: drawer / inline-size;
    overflow: visible;
    position: fixed;
    inset: 0 0 0 auto;
    width: min(480px, 100%);
    max-width: none;
    height: 100dvh;
    max-height: 100dvh;
    margin: 0;
    border-width: 0 0 0 1px;
  }
  .drawer::backdrop {
    background: rgb(0 0 0 / 35%);
  }
  .drawer .dialog-heading {
    position: relative;
    z-index: 2;
  }
  .drawer h2 {
    font-size: 1rem;
  }
  .drawer .dialog-actions > button {
    width: 44px;
    height: 44px;
    padding: 0;
    background: transparent;
    color: var(--mod-muted);
  }
  .drawer .dialog-body {
    --body-padding: 16px;
    flex: 1;
  }
  .drawer :global(.drawer-scroll) {
    overflow-y: auto;
    overscroll-behavior: contain;
  }
  /* Keep the native scrollbar outside the left border only when the viewport has room. */
  @container drawer (width <= calc(100vw - 24px)) {
    .drawer :global(.drawer-scroll) {
      direction: rtl;
      margin-left: calc(-1 * var(--dialog-inset));
      display: grid;
      grid-template-columns: min(100%, 100cqi - 2 * var(--body-padding));
      align-content: start;
    }
    .drawer :global(.drawer-scroll > *) {
      direction: ltr;
    }
  }
  @media (max-width: 600px) {
    .drawer {
      inset: 8px;
      width: calc(100vw - 16px);
      height: calc(100dvh - 16px);
      max-height: calc(100dvh - 16px);
      border-width: 1px;
    }
  }
  .drawer.flush {
    inset: 0 0 0 auto;
    width: min(var(--drawer-width, 716px), 100%);
    height: 100dvh;
    max-height: 100dvh;
    border-width: 0 0 0 1px;
  }
  .flush .dialog-actions > button {
    min-width: 44px;
    white-space: nowrap;
  }
  .flush .dialog-body {
    --mod-accent-wash: color-mix(in srgb, var(--mod-accent) 8%, var(--mod-card));
    --body-padding: 0px;
  }
  .drawer.flush h2 {
    font-size: 1.125rem;
  }
  .drawer.flush .dialog-actions > button {
    height: 100%;
  }
</style>
