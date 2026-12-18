<script lang="ts">
  import { onMount } from 'svelte';
  import AppShell from './lib/AppShell.svelte';
  import StatusPage from './lib/StatusPage.svelte';
  import { frontendFailurePage } from './lib/frontend-failure';

  let { details, onready }: { details: string; onready: () => void } = $props();
  const configuration = $derived(frontendFailurePage(details));
  onMount(() => onready());
</script>

<svelte:head><title>{configuration.title} · Yukibot</title></svelte:head>
<AppShell identity={null} connectHeader>
  <StatusPage {configuration} />
</AppShell>
