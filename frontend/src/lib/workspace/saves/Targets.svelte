<script lang="ts">
  import Icon from '../../Icon.svelte';
  import { difference, fullName, type Row } from './catalogue';

  let { current, proposed }: { current?: Row; proposed: Row } = $props();
</script>

{#snippet target(isCurrent: boolean, row?: Row, other?: Row)}
  <div class:current={isCurrent}>
    <Icon name="marker" />
    <span
      >{isCurrent ? 'Next start' : 'Proposed'}
      <strong>
        {#if row}
          {@const diff = difference(row, other)}
          {#if diff}{diff.before}<mark>{diff.char}</mark>{diff.after}{:else}{fullName(row)}{/if}
        {:else}See Settings{/if}
      </strong>
    </span>
  </div>
{/snippet}

<div class="targets" aria-live="polite">
  {@render target(true, current, proposed)}
  {@render target(false, proposed, current)}
</div>

<style>
  .targets {
    display: grid;
    grid-template-columns: repeat(2, minmax(0, 1fr));
    flex: 1;
    min-width: 0;
  }
  .targets > div {
    display: flex;
    align-items: flex-start;
    gap: 10px;
    padding: 9px 12px;
    color: var(--save-pending);
    font-size: 0.75rem;
  }
  .targets > .current {
    color: var(--save-current);
    border-inline-end: 1px solid var(--mod-border);
  }
  strong {
    display: block;
    color: var(--mod-text);
    font-size: 0.8125rem;
    overflow-wrap: anywhere;
  }
  mark {
    color: var(--mod-warning-text);
    background: var(--mod-warning-surface);
    text-decoration: underline;
  }
  @media (max-width: 480px) {
    .targets > div {
      padding: 7px 9px;
    }
    .targets :global(.icon) {
      display: none;
    }
  }
</style>
