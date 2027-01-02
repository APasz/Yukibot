<script lang="ts">
  import Icon from './Icon.svelte';

  let { provider, identifier }: { provider: string; identifier: string } = $props();
  let code: HTMLElement;
  let result = $state<'copied' | 'failed'>();
  async function copy() {
    try {
      await navigator.clipboard.writeText(identifier);
      result = 'copied';
    } catch {
      window.getSelection()?.selectAllChildren(code);
      result = 'failed';
    }
  }
</script>

<div class="account-id">
  <div>
    <span>{provider}</span>
    <code bind:this={code}>{identifier}</code>
  </div>
  <button
    type="button"
    aria-label={`Copy ${provider} ID`}
    title={`Copy ${provider} ID`}
    onclick={copy}
    onblur={() => (result = undefined)}
  >
    <Icon name={result === 'copied' ? 'check' : 'copy'} />
  </button>
  <small role="status" class:sr-only={result !== 'failed'}>
    {#if result === 'failed'}Copy the selected ID manually.{:else if result === 'copied'}Copied{/if}
  </small>
</div>

<style>
  .account-id {
    display: grid;
    grid-template-columns: minmax(0, 1fr) auto;
    align-items: center;
    column-gap: 4px;
  }
  span,
  small {
    display: block;
    font-size: 0.76rem;
    font-weight: 600;
    color: var(--mod-muted);
  }
  span {
    text-transform: capitalize;
  }
  code {
    user-select: all;
    font-size: 0.76rem;
    overflow-wrap: anywhere;
    color: var(--mod-text);
  }
  button {
    width: var(--control-height);
    padding: 0;
    color: var(--mod-muted);
    border-color: transparent;
    background: transparent;
  }
  small {
    grid-column: 1/-1;
    color: var(--mod-accent-text);
  }
</style>
