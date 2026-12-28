<script lang="ts" generics="T">
  import type { Snippet } from 'svelte';
  import Dialog from '../Dialog.svelte';
  import type { PanelLoader } from './sections';

  let {
    active,
    label,
    load,
    closeDrawer,
    children,
  }: {
    active: boolean;
    label: string;
    load: PanelLoader<T>;
    closeDrawer?: () => void;
    children: Snippet<[T]>;
  } = $props();

  // Keep the mounted editor and its draft when switching tabs.
  let panel = $state.raw<ReturnType<typeof load>>();
  $effect(() => {
    if (active) panel ??= load();
  });
</script>

{#snippet feedback(state: 'loading' | 'failed')}
  {#snippet message()}
    {#if state === 'loading'}
      <p class="panel muted" role="status">Loading {label}…</p>
    {:else}
      <div class="notice error" role="alert">
        Could not load {label}.
        <button onclick={() => location.reload()}>Reload page</button>
      </div>
    {/if}
  {/snippet}
  {#if active}
    {#if closeDrawer}
      <Dialog
        title={label}
        layout="drawer"
        closeLabel={`Close ${label.toLowerCase()}`}
        onclose={closeDrawer}
      >
        {@render message()}
      </Dialog>
    {:else}
      {@render message()}
    {/if}
  {/if}
{/snippet}

{#if panel}
  {#await panel}
    {@render feedback('loading')}
  {:then component}
    {@render children(component.default)}
  {:catch}
    {@render feedback('failed')}
  {/await}
{/if}
