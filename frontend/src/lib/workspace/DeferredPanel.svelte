<script lang="ts" generics="T">
  import type { Snippet } from 'svelte';

  let {
    active,
    label,
    load,
    children,
  }: {
    active: boolean;
    label: string;
    load: () => Promise<{ default: T }>;
    children: Snippet<[T]>;
  } = $props();

  // Keep the mounted editor and its draft when switching tabs.
  let panel = $state.raw<ReturnType<typeof load>>();
  $effect(() => {
    if (active) panel ??= load();
  });
</script>

{#if panel}
  {#await panel}
    <p class="panel muted" role="status">Loading {label}…</p>
  {:then component}
    {@render children(component.default)}
  {:catch}
    <div class="notice error" role="alert">
      Could not load the {label} tab.
      <button onclick={() => location.reload()}>Reload page</button>
    </div>
  {/await}
{/if}
