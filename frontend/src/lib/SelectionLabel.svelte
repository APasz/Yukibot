<script lang="ts">
  import type { Snippet } from 'svelte';
  import Icon from './Icon.svelte';

  let { text, children }: { text: string; children?: Snippet } = $props();
</script>

<span class="selection-text" data-text={text}>
  <span>{text}</span>
  {@render children?.()}
</span>
<span class="selection-check" aria-hidden="true"><Icon name="check" /></span>

<style>
  .selection-text {
    display: inline-grid;
    min-width: 0;
  }
  .selection-text > span:first-child,
  .selection-text::after {
    grid-area: 1 / 1;
  }
  .selection-text::after {
    /* Reserve the checked text's dimensions without duplicating its accessible name. */
    content: attr(data-text);
    visibility: hidden;
    font-weight: var(--selection-checked-weight);
  }
  .selection-check {
    display: flex;
    flex-shrink: 0;
    margin-inline-start: auto;
    visibility: hidden;
  }
  :global(.selection-row:has(input:checked)) > .selection-check {
    visibility: visible;
  }
</style>
