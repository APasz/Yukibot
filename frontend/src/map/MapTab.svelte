<script lang="ts">
  import DeferredPanel from '../lib/workspace/DeferredPanel.svelte';
  import type { InstancePath } from '../lib/workspace/api';

  export interface Props {
    path: InstancePath;
    userId: string;
    active: boolean;
    unavailable: boolean;
    popout?: boolean;
    openSettings?: () => void;
  }
  let props: Props = $props();
</script>

<DeferredPanel active={props.active} label="Map" load={() => import('./MapPanel.svelte')}>
  {#snippet children(Panel)}
    <Panel {...props} />
  {/snippet}
</DeferredPanel>
