<script lang="ts">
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
  }: {
    config: Configuration;
    unit: string;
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
  const compact = $derived(comparisonRows(config, unit));
  const countries = $derived(showAll ? config.definitions : compact);
</script>

<div class="panel-heading">
  <h3>Country comparison</h3>
  {#if config.definitions.length > compact.length}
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
<table aria-label="Country comparison">
  <colgroup>
    <col class="country" />
    <col class="basis" />
    <col class="grams" />
    <col class="drinks" />
  </colgroup>
  <thead>
    <tr><th>Country</th><th class="basis">Basis</th><th>g / drink</th><th>Drinks</th></tr>
  </thead>
  <tbody>
    {#each countries as definition (definition.unit)}
      {@const code = definition.unit}
      {@const open = expanded === code}
      <tr class:selected={unit === code} class="country-row">
        <th scope="row">
          <button
            aria-expanded={open}
            aria-label={definition.country_name + ' source'}
            onclick={() => (expanded = open ? undefined : code)}
          >
            <Icon name="chevron-down" />
            <span class="code">{code}</span>
            <span
              >{definition.country_name}<small class={definition.kind}
                >{basis[definition.kind]}</small
              ></span
            >
          </button>
        </th>
        <td class="basis {definition.kind}">{basis[definition.kind]}</td>
        <td>{gramLabel(definition)}</td>
        <td>{rangeLabel(amounts.get(code))}</td>
      </tr>
      {#if open}
        <tr>
          <td colspan="4" class="source">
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
  .panel-heading {
    margin: 0;
    border-top: 1px solid var(--mod-border);
  }
  h3 {
    align-self: center;
    font-size: 0.92rem;
  }
  .toggle-label {
    display: grid;
  }
  .toggle-label > span {
    grid-area: 1 / 1;
  }
  .inactive {
    visibility: hidden;
  }
  .panel-actions button[aria-expanded='true'] :global(svg) {
    transform: rotate(180deg);
  }
  table {
    table-layout: fixed;
    font-size: 0.78rem;
  }
  col.country {
    width: 40%;
  }
  col.grams {
    width: 18%;
  }
  col.drinks {
    width: 23%;
  }
  thead,
  .source {
    color: var(--mod-muted);
    background: var(--mod-card-2);
  }
  td,
  th {
    white-space: normal;
    padding: 7px 12px;
  }
  th:first-child,
  td:first-child {
    padding-left: 12px;
  }
  th:last-child,
  td:last-child {
    padding-right: 16px;
  }
  thead th {
    font-size: 0.75rem;
    font-weight: 700;
  }
  tr > :nth-last-child(-n + 2):not(.source) {
    text-align: right;
  }
  .country-row {
    position: relative;
  }
  .country-row th {
    padding: 0;
  }
  .country-row button {
    width: 100%;
    gap: 9px;
    justify-content: flex-start;
    background: transparent;
    border: 0;
    padding: 8px 12px;
    font: inherit;
    text-align: left;
    white-space: normal;
  }
  .country-row button::after {
    content: '';
    position: absolute;
    inset: 0;
  }
  .country-row button:focus-visible {
    outline: none;
  }
  .country-row button:focus-visible::after {
    outline: 2px solid var(--mod-accent);
    outline-offset: -2px;
  }
  .country-row :global(svg) {
    width: 13px;
    height: 13px;
    color: var(--mod-muted);
  }
  .country-row button[aria-expanded='false'] :global(svg) {
    transform: rotate(-90deg);
  }
  .code {
    flex: 0 0 1.4rem;
    white-space: nowrap;
  }
  .code,
  .basis {
    color: var(--mod-muted);
  }
  .range {
    color: var(--mod-info);
  }
  .estimate {
    color: var(--mod-warning);
  }
  .country-row td:last-child {
    font-size: 0.86rem;
    font-weight: 700;
  }
  .selected {
    background: var(--mod-accent-wash);
  }
  .selected .code,
  .selected button,
  .selected td:last-child {
    color: var(--mod-accent-text);
  }
  .country-row:hover {
    background: var(--mod-accent-faint);
  }
  .source {
    font-size: 0.75rem;
  }
  .source a {
    color: var(--mod-accent-text);
    text-decoration: underline;
    margin-right: 10px;
  }
  .source :global(svg) {
    width: 13px;
    height: 13px;
    vertical-align: middle;
  }
  .source span {
    white-space: nowrap;
  }
  small {
    display: none;
  }

  @container (max-width: 460px) {
    .code {
      display: none;
    }
    .panel-heading > h3 {
      padding-inline: 10px;
      font-size: 0.82rem;
    }
    .panel-actions button {
      padding-inline: 8px;
    }
    .basis {
      display: none;
    }
    small {
      display: block;
    }
    col.country {
      width: 48%;
    }
    col.grams {
      width: 22%;
    }
    col.drinks {
      width: 30%;
    }
    th,
    td {
      padding: 6px 3px;
    }
    th:last-child,
    td:last-child {
      padding-right: 8px;
    }
    .country-row button {
      padding: 7px 4px;
      gap: 4px;
    }
    .country-row td:last-child {
      font-size: 0.78rem;
    }
  }
</style>
