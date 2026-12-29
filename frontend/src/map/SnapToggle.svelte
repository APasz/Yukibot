<script lang="ts">
  import EdgeLatch from '../lib/EdgeLatch.svelte';
  import type { MapPreferences } from './preferences.svelte';

  let { prefs }: { prefs: MapPreferences } = $props();
</script>

<EdgeLatch
  label="45° snap"
  bind:checked={() => prefs.data.snap, (snap) => prefs.update({ snap })}
/>
