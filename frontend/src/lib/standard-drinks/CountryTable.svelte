<script lang="ts">
  import ComparisonRow from '../ComparisonRow.svelte';
  import type { ComparisonPins } from '../comparison-pins.svelte';
  import Icon from '../Icon.svelte';
  import {
    comparisonRows,
    gramLabel,
    rangeLabel,
    type Calculation,
    type Configuration,
    type Definition,
  } from './model';

  let {
    config,
    unit,
    amounts,
    pins,
  }: {
    config: Configuration;
    unit: string;
    pins: ComparisonPins<'pinned_drink_units'>;
    amounts: ReadonlyMap<string, Calculation['equivalents'][number]['amount']>;
  } = $props();

  const basis = {
    official: 'Official',
    range: 'Range',
    estimate: 'Estimate',
    unavailable: 'Unavailable',
  } satisfies Record<Definition['kind'], string>;
  let showAll = $state(false);
  let expanded = $state<string>();
  const countries = $derived(comparisonRows(config, unit, pins.visible, showAll));
</script>

<div class="panel-heading">
  <h3>Standard drinks by country</h3>
  {#if showAll || countries.length < config.definitions.length}
    <div class="panel-actions action-group">
      <button aria-expanded={showAll} onclick={() => (showAll = !showAll)}>
        <span class="toggle-label">
          <span class:inactive={showAll}>Show all {config.definitions.length}</span>
          <span class:inactive={!showAll}>Show fewer</span>
        </span>
        <Icon name="chevron-down" />
      </button>
    </div>
  {/if}
</div>
<table aria-label="Standard drinks by country">
  <colgroup><col /><col class="grams" /><col class="drinks" /><col class="pin" /></colgroup>
  <thead>
    <tr><th>Country</th><th>g per drink</th><th>Standard drinks</th><th aria-label="Pin"></th></tr>
  </thead>
  <tbody>
    {#each countries as definition, index (definition.unit)}
      {@const code = definition.unit}
      {@const open = expanded === code}
      <ComparisonRow
        {pins}
        {code}
        {index}
        selected={unit === code}
        pinnable={definition.is_convertible}
      >
        {#snippet children(movable)}
          <th scope="row">
            <div class="country">
              <button
                aria-expanded={open}
                aria-label={definition.country_name + ' source'}
                onclick={() => (expanded = open ? undefined : code)}
              >
                <Icon name="chevron-down" />
                <span class="code">{code}</span>
                {definition.country_name}
              </button>
              {#if movable}<span class="grip"><Icon name="grip" /></span>{/if}
            </div>
          </th>
          <td><span>{gramLabel(definition)}</span></td>
          <td class="amount"><span>{rangeLabel(amounts.get(code))}</span></td>
        {/snippet}
      </ComparisonRow>
      {#if open}
        <tr data-row-detail>
          <td colspan="4" class="source">
            <strong>{basis[definition.kind]}</strong>
            <a href={definition.source_url} target="_blank" rel="noopener noreferrer">
              {definition.source_name}
              <Icon name="external" />
            </a>
            <span
              >Checked <time datetime={definition.source_checked_on}
                >{definition.source_checked_on}</time
              ></span
            >
          </td>
        </tr>
      {/if}
    {/each}
  </tbody>
</table>

<style>
  .toggle-label {
    display: grid;
  }
  .toggle-label > span {
    grid-area: 1/1;
  }
  .inactive {
    visibility: hidden;
  }
  .panel-heading {
    margin: 0;
    border-top: 1px solid var(--mod-border);
  }
  h3 {
    align-self: center;
    font-size: 0.91rem;
  }
  .panel-actions button[aria-expanded='true'] :global(svg) {
    transform: rotate(180deg);
  }
  table {
    table-layout: fixed;
    font-size: 0.8rem;
    --inset: 12px;
  }
  col.grams {
    width: 21%;
  }
  col.drinks {
    width: 27%;
  }
  col.pin {
    width: 44px;
  }
  td,
  th {
    white-space: normal;
    padding: 0 var(--inset);
    text-align: right;
    color: var(--mod-muted);
  }
  thead th {
    background: var(--mod-card-2);
    font-size: 0.75rem;
    padding-block: 8px;
  }
  th:first-child {
    text-align: left;
    padding-left: var(--inset);
  }
  tbody th:first-child {
    padding: 0;
  }
  .country {
    display: flex;
    align-items: center;
  }
  .country button {
    flex: 1;
    gap: 9px;
    min-width: 0;
    justify-content: flex-start;
    background: transparent;
    border: 0;
    padding: 8px var(--inset);
    font: inherit;
    font-weight: 550;
    text-align: left;
    white-space: normal;
    --focus-outline-offset: -2px;
  }
  .country :global(svg) {
    width: 13px;
    height: 13px;
    color: var(--mod-muted);
    flex: none;
  }
  .grip {
    display: grid;
    place-content: center;
    min-width: 32px;
    min-height: 44px;
    touch-action: none;
    user-select: none;
  }
  .grip :global(svg) {
    stroke-width: 3;
    width: 17px;
    height: 17px;
  }
  .country button[aria-expanded='false'] :global(svg) {
    transform: rotate(-90deg);
  }
  .code {
    flex: 0 0 1.4rem;
    color: var(--mod-muted);
  }
  td.amount {
    font-weight: 700;
    font-size: 0.94rem;
    color: var(--mod-text);
    overflow-wrap: anywhere;
  }
  table :global(.selected) {
    background: var(--mod-accent-wash);
  }
  :global(.selected) .country {
    box-shadow: inset 3px 0 var(--mod-accent);
  }
  :global(.selected) :is(.amount, .code, button) {
    color: var(--mod-accent-text);
  }
  tbody :global(tr:hover) {
    background: var(--mod-accent-faint);
  }
  td.source {
    padding: 8px var(--inset);
    text-align: left;
    background: var(--mod-card-2);
    font-size: 0.75rem;
  }
  .source a {
    color: var(--mod-accent-text);
    text-decoration: underline;
    margin-inline: 10px;
  }
  .source :global(svg) {
    width: 13px;
    height: 13px;
    vertical-align: middle;
  }
  .source span {
    white-space: nowrap;
  }
  @container (max-width: 515px) {
    .code {
      display: none;
    }
    .panel-heading > h3 {
      padding-inline: 8px;
      font-size: 0.8rem;
    }
    .panel-actions button {
      padding-inline: 7px;
      font-size: 0.74rem;
      gap: 4px;
    }
    table {
      --inset: 4px;
      font-size: 0.75rem;
    }
    thead th {
      font-size: 0.7rem;
    }
    .country button {
      gap: 4px;
    }
    .grip {
      min-width: 24px;
    }
    td.amount {
      font-size: 0.8rem;
    }
    col.drinks {
      width: 25%;
    }
    col.grams {
      width: 18%;
    }
  }
  @container (max-width:340px) {
    .country button {
      padding-inline: 2px;
      gap: 2px;
    }
    .country button :global(svg) {
      width: 11px;
    }
    .grip {
      min-width: 20px;
    }
    .panel-actions button {
      padding-inline: 4px;
    }
    .panel-heading > h3 {
      font-size: 0.75rem;
      padding-inline: 5px;
    }
    thead th {
      padding-block: 5px;
    }
  }
</style>
