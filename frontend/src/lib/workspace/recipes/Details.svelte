<script lang="ts">
  import { draftFor, filterKeys, filterLabels, kinds, token, type Recipe } from './model';
  let { entry }: { entry: Recipe } = $props();
  const d = $derived(draftFor(entry));
</script>

<dl>
  <dt>Recipe type</dt>
  <dd>{kinds[entry.kind]}</dd>
  {#if entry.id}<dt>Managed ID</dt>
    <dd><code>{entry.id}</code></dd>{/if}
  {#if entry.kind === 'remove'}
    {#each filterKeys as key}
      {#if d.filter[key]}<dt>{filterLabels[key]}</dt>
        <dd><code>{d.filter[key]}</code></dd>{/if}
    {/each}
  {:else}
    <dt>Output</dt>
    <dd>{entry.output.count} × <code>{entry.output.item}</code></dd>
    {#if entry.kind === 'shaped'}
      <dt>Pattern</dt>
      <dd><pre>{entry.pattern.join('\n')}</pre></dd>
      {#each Object.entries(entry.key) as [symbol, cell]}<dt>{symbol}</dt>
        <dd><code>{token(cell)}</code></dd>{/each}
    {:else if entry.kind === 'shapeless'}
      <dt>Ingredients</dt>
      <dd>
        {#each entry.ingredients as ingredient}<div>
            {ingredient.count} × <code>{token(ingredient)}</code>
          </div>{/each}
      </dd>
    {:else}
      <dt>Input</dt>
      <dd><code>{token(entry.ingredient)}</code></dd>
      {#if entry.kind !== 'stonecutting'}
        <dt>Experience</dt>
        <dd>{entry.experience ?? 'Default'}</dd>
        <dt>Time in ticks</dt>
        <dd>{entry.cooking_time_ticks ?? 'Default'}</dd>
      {/if}
    {/if}
  {/if}
</dl>

<style>
  dl {
    display: grid;
    grid-template-columns: max-content minmax(0, 1fr);
    gap: 7px 14px;
    font-size: 0.82rem;
  }
  dt {
    color: var(--mod-muted);
  }
  dd,
  pre {
    margin: 0;
  }
  pre {
    letter-spacing: 0.35em;
  }
</style>
