<script lang="ts">
  import type { Component } from 'svelte';
  import FrontendFailure from './FrontendFailure.svelte';

  let {
    content,
    boot,
    onfatal,
  }: {
    content: { kind: 'page'; page: Component } | { kind: 'failure'; details: string };
    boot: FrontendBootController;
    onfatal: () => void;
  } = $props();
  let details = $state('');
  let fatal = false;
  function fail(cause: unknown): void {
    details = boot.fail(cause);
    console.error('The page could not be rendered.', cause);
  }

  function terminalFailure(cause: unknown): void {
    fatal = true;
    boot.fail(cause);
    onfatal();
    console.error('The frontend recovery view could not render.', cause);
  }

  function ready(): void {
    if (!fatal) boot.ready();
  }
</script>

<svelte:boundary onerror={terminalFailure}>
  <svelte:boundary onerror={fail}>
    {#if content.kind === 'page'}
      {@const Page = content.page}
      <Page />
    {:else}
      <FrontendFailure details={content.details} onready={ready} />
    {/if}
    {#snippet failed()}
      <FrontendFailure {details} onready={ready} />
    {/snippet}
  </svelte:boundary>
</svelte:boundary>
