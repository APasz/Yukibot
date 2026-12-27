<script lang="ts">
  import Icon from '../../Icon.svelte';
  import Artwork from './Artwork.svelte';
  import Multiplier from './Multiplier.svelte';
  import type { Draft } from './draft.svelte';
  import type { Category, Control } from './model';
  let {
    draft,
    category,
    rows,
    all,
  }: { draft: Draft; category: Category; rows: [string, Control][]; all: boolean } = $props();
  const labels = $derived(Object.entries(draft.form.control_labels[category]!));
  const headings = { resources: 'Resource', terrain: 'Feature', cliffs: 'Feature', enemy: 'Enemy' };
</script>

<div class="table" class:all style:--count={labels.length}>
  <div class="headings" aria-hidden="true">
    <span>{headings[category]}</span>
    {#if all}<span class="where">Appears on</span>{/if}
    {#each labels as [, name]}<span>{name}</span>{/each}
    <span></span>
  </div>
  {#each rows as [id, row] (id)}
    {@const title = [row.planet, row.label].filter(Boolean).join(' · ')}
    <div class="row" class:edited={draft.controls.has(id)} class:off={!draft.enabled(id)}>
      <label class="name" data-tooltip={id}>
        <input
          type="checkbox"
          aria-label={title}
          checked={draft.enabled(id)}
          onchange={(e) => draft.setEnabled(id, e.currentTarget.checked)}
        />
        <Artwork name={id} planet={row.planet} />{row.label}
      </label>
      {#if all}
        <div class="planet" data-tooltip={row.planet ?? id}>
          {#if row.planet}<Artwork name={row.planet} /><span>{row.planet}</span>{:else}Custom{/if}
        </div>
      {/if}
      {#each labels as [field, label] (field)}
        {#if Object.hasOwn(row.values, field)}
          <Multiplier {draft} {id} {field} {label} />
        {:else}
          <span>—</span>
        {/if}
      {/each}
      <button
        aria-label={'Restore ' + title + ' defaults'}
        data-tooltip="Restore defaults"
        onclick={() => draft.resetControl(id)}><Icon name="undo" /></button
      >
    </div>
  {/each}
</div>

<style>
  .table {
    --leading: 1.25fr;
    padding: 2px;
    background: var(--cut);
    box-shadow:
      0 1px var(--lip),
      inset 0 2px 4px #000a;
  }
  .all {
    --leading: 1.25fr 0.92fr;
  }
  .row,
  .headings {
    display: grid;
    grid-template-columns: var(--leading) repeat(var(--count), minmax(0, 1.43fr)) 36px;
    gap: 1px;
    align-items: stretch;
  }
  .headings span,
  .name,
  .planet {
    display: flex;
    align-items: center;
    padding-inline: 9px;
    min-width: 0;
  }
  .headings span {
    justify-content: center;
    min-height: 37px;
    font-weight: 700;
    color: #e2ded7;
    background: #313032;
    box-shadow: inset 0 -1px #ffffff0b;
  }
  .headings span:first-child {
    justify-content: flex-start;
    padding-left: 12px;
  }
  .row {
    min-height: 46px;
    margin-top: 1px;
  }
  .row > :global(*) {
    background: var(--surface, #403f41);
    box-shadow:
      inset 1px 1px #ffffff0f,
      inset 0 -1px #0002;
  }
  .row:nth-child(odd) {
    --surface: #3c3b3d;
  }
  .row:hover {
    --surface: #51483d;
  }
  .name,
  .planet {
    gap: 8px;
    overflow-wrap: anywhere;
    line-height: 1.25;
    font-weight: 650;
  }
  .name {
    color: inherit;
    padding-block: 4px;
    cursor: pointer;
  }
  .planet {
    --sprite: 28px;
    color: var(--dim);
    font-size: 11.5px;
    font-weight: 500;
  }
  .off .name {
    color: var(--dim);
  }
  .edited .name {
    box-shadow:
      inset 3px 0 var(--amber),
      inset 1px 1px #ffffff14;
  }
  button {
    border: none;
    min-width: 0;
    color: var(--dim);
    padding: 0;
  }
  button:hover:enabled {
    background: var(--amber);
    color: #20170c;
  }
  @container generation (max-width:900px) {
    .name,
    .planet,
    .headings span {
      padding-inline: 6px;
      gap: 5px;
      --sprite: 22px;
    }
  }
  @container generation (max-width:807px) {
    .all {
      --leading: 1.25fr 0.59fr;
    }
    .headings {
      font-size: 11px;
    }
    .where {
      font-size: 0;
    }
    .where:after {
      content: 'Planet';
      font-size: 11px;
    }
    .planet {
      justify-content: center;
    }
    .planet span {
      display: none;
    }
  }
  @container generation (max-width:669px) {
    .headings {
      display: none;
    }
    .row {
      grid-template-columns: repeat(var(--count), minmax(0, 1fr));
      grid-template-rows: auto auto;
      margin: 0 0 3px;
    }
    .row:last-child {
      margin-bottom: 0;
    }
    .name {
      grid-area: 1/1/2/-1;
      gap: 8px;
      padding-inline: 8px 44px;
    }
    .all .name {
      padding-right: 130px;
    }
    .row .planet {
      grid-area: 1/1/2/-1;
      justify-self: end;
      margin-right: 42px;
      background: transparent;
      box-shadow: none;
      pointer-events: none;
    }
    .planet span {
      display: block;
    }
    button {
      grid-area: 1/-2/2/-1;
      justify-self: end;
      width: 40px;
    }
  }
</style>
