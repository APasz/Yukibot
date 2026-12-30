<script lang="ts">
  import type { Component } from 'svelte';

  let {
    content,
    boot,
    onfailure,
  }: {
    content: { kind: 'page'; page: Component } | { kind: 'failure'; details: string };
    boot: FrontendBootController;
    onfailure: () => void;
  } = $props();
  let details = $state<string | null>(null);
  let fatal = false;
  function fail(cause: unknown): void {
    onfailure();
    details = boot.fail(cause);
    console.error('The page could not be rendered.', cause);
  }

  function terminalFailure(cause: unknown): void {
    fatal = true;
    boot.fail(cause);
    onfailure();
    console.error('The frontend recovery view could not render.', cause);
  }

  async function loadRecovery() {
    try {
      return (await import('./FrontendFailure.svelte')).default;
    } catch (cause) {
      console.error('The enhanced recovery view could not load.', cause);
      return null;
    }
  }

  function ready(): void {
    if (!fatal) boot.ready();
  }
</script>

{#if content.kind === 'page' && details === null}
  <svelte:boundary onerror={fail}>
    {@const Page = content.page}
    <Page />
  </svelte:boundary>
{:else}
  <!-- Keep the inline HTML usable until the enhanced recovery view mounts. -->
  {#await loadRecovery() then FrontendFailure}
    {#if FrontendFailure}
      <svelte:boundary onerror={terminalFailure}>
        <FrontendFailure
          details={content.kind === 'failure' ? content.details : (details ?? '')}
          onready={ready}
        />
      </svelte:boundary>
    {/if}
  {/await}
{/if}
