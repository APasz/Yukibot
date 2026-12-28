<script lang="ts" generics="T">
  import type { ComponentProps, Snippet } from 'svelte';
  import Dialog from '../Dialog.svelte';
  import type { PanelLoader } from './sections';

  let {
    active,
    label,
    load,
    dialog,
    children,
  }: {
    active: boolean;
    label: string;
    load: PanelLoader<T>;
    dialog?: Pick<ComponentProps<typeof Dialog>, 'layout' | 'onclose'>;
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
        <button type="button" onclick={() => location.reload()}>Reload page</button>
      </div>
    {/if}
  {/snippet}
  {#if active}
    {#if dialog}
      <Dialog
        title={label}
        closeLabel={dialog.layout === 'drawer' ? `Close ${label.toLowerCase()}` : undefined}
        {...dialog}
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
