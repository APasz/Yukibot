<script lang="ts">
  import type { ComponentProps } from 'svelte';
  import type Console from './Console.svelte';
  import DeferredPanel from './DeferredPanel.svelte';
  import { sectionLoaders } from './sections';

  let props: ComponentProps<typeof Console> = $props();
</script>

<DeferredPanel active={props.active} label="Console" load={sectionLoaders.console}>
  {#snippet children(Panel)}
    <Panel {...props} />
  {/snippet}
</DeferredPanel>
