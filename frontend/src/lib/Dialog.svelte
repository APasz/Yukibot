<script lang="ts">
  import { onMount, type Snippet } from 'svelte';
  import Icon from './Icon.svelte';

  let {
    title,
    busy = false,
    onclose,
    children,
  }: {
    title: string;
    busy?: boolean;
    onclose: () => void;
    children: Snippet;
  } = $props();
  let dialog: HTMLDialogElement;
  const titleId = $props.id();
  onMount(() => {
    dialog.showModal();
  });
</script>

<dialog
  bind:this={dialog}
  aria-labelledby={titleId}
  aria-busy={busy}
  oncancel={(event) => {
    if (busy) event.preventDefault();
  }}
  {onclose}
>
  <div class="dialog-heading">
    <h2 id={titleId}>{title}</h2>
    <button type="button" aria-label="Close dialog" disabled={busy} onclick={() => dialog.close()}
      ><Icon name="close" />Close</button
    >
  </div>
  <div class="dialog-body">{@render children()}</div>
</dialog>

<style>
  dialog {
    width: min(680px, calc(100% - 24px));
    max-height: calc(100dvh - 24px);
    margin: auto;
    padding: 0;
    color: var(--mod-text);
    background: var(--mod-card);
    border: 1px solid var(--mod-border-hot);
    overflow: hidden;
  }
  dialog[open] {
    display: flex;
    flex-direction: column;
  }
  dialog::backdrop {
    background: rgb(0 0 0 / 72%);
  }
  .dialog-heading {
    display: flex;
    align-items: start;
    justify-content: space-between;
    gap: 16px;
    flex-shrink: 0;
    padding: var(--panel-padding);
    border-bottom: 1px solid var(--mod-border);
  }
  .dialog-body {
    overflow-y: auto;
    padding: var(--panel-padding);
  }
  h2 {
    margin: 0;
    font-size: 1.2rem;
  }
</style>
