<script lang="ts">
  import type { ComponentProps } from 'svelte';
  import type Console from './Console.svelte';
  import DeferredPanel from './DeferredPanel.svelte';

  let props: ComponentProps<typeof Console> = $props();
</script>

<DeferredPanel active={props.active} label="Console" load={() => import('./Console.svelte')}>
  {#snippet children(Panel)}
    <Panel {...props} />
  {/snippet}
</DeferredPanel>
