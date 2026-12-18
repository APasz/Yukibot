<script lang="ts">
  import { readFrontendFailurePreview } from './lib/frontend-failure';
  import AppShell from './lib/AppShell.svelte';

  const phase = readFrontendFailurePreview()?.phase;
  let triggered = $state(false);
  if (phase === 'render') throw new Error('Dev preview simulated a component render failure.');
  $effect(() => {
    if (phase === 'effect' && triggered)
      throw new Error('Dev preview simulated a component effect failure.');
  });
</script>

<AppShell identity={null}>
  <section class="panel">
    <h1>Frontend effect preview</h1>
    <p>Trigger a rendering effect failure after the page has finished loading.</p>
    <button onclick={() => (triggered = true)}>Trigger failure</button>
  </section>
</AppShell>
