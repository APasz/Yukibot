<script lang="ts">
  import { usePortalClock } from '../../portal-clock';
  import { untrack } from 'svelte';
  import { SvelteSet } from 'svelte/reactivity';
  import Icon from '../../Icon.svelte';
  import type { AppSettingsPageSize } from '../../user-settings';
  import { quantity } from '../files';
  import { types, type Schema } from './catalogue';
  import { launcher, matchingEntries, type Match } from './metadata';

  const clock = usePortalClock();
  let {
    review,
    pageSize,
    apply,
    scanLabel,
    discover,
    expires,
    disabled,
    expired,
  }: {
    review: Schema['MetadataReview'];
    pageSize: AppSettingsPageSize;
    apply: (ids: string[], typeIds: string[]) => void;
    scanLabel: string;
    discover: () => void;
    expires?: string | null;
    disabled: boolean;
    expired: boolean;
  } = $props();

  const entries = untrack(() => review.entries);
  const exact = entries.filter((entry) => entry.status === 'exact').map(({ id }) => id);
  let excluded = $state.raw(new SvelteSet<string>());
  const changes = new SvelteSet<string>();
  let query = $state('');
  let filter = $state<Match['status'] | 'all'>('all');
  let start = $state(0);
  const filtered = $derived(matchingEntries(entries, query, filter));
  const limit = $derived(pageSize === 'all' ? filtered.length : pageSize);
  const page = $derived(filtered.length <= limit ? filtered : filtered.slice(start, start + limit));
  const count = $derived(exact.length - excluded.size);

  function choose(id: string, include: boolean) {
    if (include) excluded.delete(id);
    else {
      excluded.add(id);
      changes.delete(id);
    }
  }
</script>

<div class="overview">
  <div>
    <strong>Latest scan</strong>
    {#if expires && !expired}<span>Review by {clock().timeWithSeconds(expires)}</span>{/if}
  </div>
  <div class="counts">
    <strong>{exact.length} exact</strong>
    <span>{entries.length - exact.length} unmatched</span>
  </div>
</div>
{#if review.provider_errors.length}
  <details>
    <summary
      >Unavailable providers · {review.provider_errors
        .map((issue) => launcher(issue.provider).label)
        .join(', ')}</summary
    >
    {#each review.provider_errors as issue}
      <p>{launcher(issue.provider).label} · {issue.message}</p>
    {/each}
  </details>
{/if}
{#if entries.length}
  <div class="bar">
    <input
      type="search"
      aria-label="Search scan results"
      placeholder="Search mods…"
      bind:value={query}
      oninput={() => (start = 0)}
    />
    <select aria-label="Match status" bind:value={filter} onchange={() => (start = 0)}>
      <option value="all">All results</option>
      <option value="exact">Exact</option>
      <option value="unmatched">Unmatched</option>
    </select>
  </div>
  {#if exact.length}
    <div
      class="bar selection"
      data-dialog-draft={!expired && (excluded.size > 0 || changes.size > 0)}
    >
      <label>
        <input
          type="checkbox"
          checked={excluded.size === 0}
          indeterminate={excluded.size > 0 && count > 0}
          disabled={disabled || expired}
          onchange={(event) => {
            if (event.currentTarget.checked) excluded.clear();
            else {
              excluded = new SvelteSet(exact);
              changes.clear();
            }
          }}
        />
        All exact matches
      </label>
      <span aria-live="polite">{count} selected · {quantity(changes.size, 'type change')}</span>
    </div>
  {/if}
  {#each page as entry (entry.id)}
    {@const unmatched = entry.status === 'unmatched'}
    {@const checked = !unmatched && !excluded.has(entry.id)}
    <div class="entry" class:checked>
      <label>
        <input
          type="checkbox"
          {checked}
          disabled={unmatched || disabled || expired}
          onchange={(event) => choose(entry.id, event.currentTarget.checked)}
        />
        <span>
          <strong>{entry.friendly || entry.name}</strong>
          {#if entry.friendly && entry.friendly !== entry.name}<small>{entry.name}</small>{/if}
        </span>
      </label>
      <div class="links">
        {#if unmatched}Unmatched{/if}
        {#each entry.matched_providers as provider}
          {@const { label, field } = launcher(provider)}
          {@const project = entry.mod_pages.find((link) => link.name === label)}
          <div class="provider">
            <a
              href={entry.launcher_urls[field] ?? undefined}
              target="_blank"
              rel="noreferrer"
              aria-label={label + ' file'}>{label}<Icon name="external" /></a
            >
            {#if project}
              <a
                class="project"
                href={project.url}
                target="_blank"
                rel="noreferrer"
                aria-label={'Add ' + label + ' project page'}>+ page</a
              >
            {/if}
          </div>
        {/each}
      </div>
      {#if entry.can_apply_type && entry.suggested_mod_type && !unmatched}
        <label class="change">
          <input
            type="checkbox"
            checked={changes.has(entry.id)}
            disabled={!checked || disabled || expired}
            aria-label={`Set ${entry.friendly || entry.name} to ${types[entry.suggested_mod_type]}`}
            onchange={(event) =>
              event.currentTarget.checked ? changes.add(entry.id) : changes.delete(entry.id)}
          />
          Set to {types[entry.suggested_mod_type]}
        </label>
      {/if}
    </div>
  {:else}
    <p>No matching results.</p>
  {/each}
  {#if filtered.length > limit}
    <div class="bar">
      <span>{start + 1}–{start + page.length} of {filtered.length}</span>
      <button aria-label="Previous results" disabled={!start} onclick={() => (start -= limit)}
        ><Icon name="arrow-left" /></button
      >
      <button
        aria-label="Next results"
        disabled={start + limit >= filtered.length}
        onclick={() => (start += limit)}><Icon name="arrow-right" /></button
      >
    </div>
  {/if}
{:else}
  <p>No local files need metadata.</p>
{/if}
<div class="action-group">
  <button {disabled} onclick={discover}><Icon name="search" />{scanLabel}</button>
  <button
    class="primary"
    disabled={disabled || expired || !count}
    onclick={() =>
      apply(
        exact.filter((id) => !excluded.has(id)),
        [...changes],
      )}
  >
    <Icon name="save" />Apply to {quantity(count, 'mod')}
  </button>
</div>

<style>
  .overview,
  .entry,
  .bar,
  summary,
  p {
    font-size: 0.78rem;
    color: var(--mod-muted);
    padding: 10px 14px;
    border-bottom: 1px solid var(--mod-border);
    overflow-wrap: anywhere;
  }
  .overview,
  .bar,
  .provider,
  label,
  a {
    display: flex;
    align-items: center;
    gap: 8px;
  }
  .overview,
  .selection {
    justify-content: space-between;
    flex-wrap: wrap;
  }
  .overview > div,
  label span {
    display: grid;
    gap: 3px;
    min-width: 0;
  }
  summary {
    cursor: pointer;
    color: var(--mod-warning-text);
  }
  .counts {
    text-align: end;
  }
  .counts strong {
    color: var(--mod-positive-text);
  }
  .overview,
  .bar,
  .action-group {
    background: var(--mod-card-2);
  }
  .bar:not(.selection) {
    padding: 0;
    gap: 0;
  }
  .bar span {
    margin-right: auto;
  }
  .bar:not(.selection) span {
    padding: 0 12px;
  }
  .bar :is(select, button, input[type='search']) {
    font-size: 0.8rem;
    border: 0;
    outline-offset: -2px;
  }
  .bar :is(select, button) {
    width: auto;
    flex: none;
    border-left: 1px solid var(--mod-border);
  }
  .entry {
    display: grid;
    grid-template-columns: minmax(0, 1fr) minmax(0, 12rem) 9rem;
    gap: 6px 12px;
    align-items: center;
  }
  .checked {
    box-shadow: inset 3px 0 var(--mod-accent);
  }
  label {
    cursor: pointer;
    min-height: 28px;
    color: var(--mod-text);
  }
  label:has(input:disabled) {
    cursor: default;
    color: var(--mod-muted);
  }
  label.change {
    font-size: 0.74rem;
  }
  small {
    color: var(--mod-muted);
    font-size: 0.72rem;
  }
  .links {
    display: grid;
    gap: 4px;
  }
  .project {
    font-size: 0.74rem;
  }
  a {
    color: var(--mod-accent-text);
    gap: 4px;
  }
  a:hover {
    text-decoration: underline;
  }
  a :global(svg) {
    width: 0.8rem;
    height: 0.8rem;
  }
  .action-group {
    border-width: 1px 0 0;
    position: sticky;
    bottom: 0;
  }
  @media (max-width: 680px) {
    .entry {
      grid-template-columns: minmax(0, 1fr) auto;
    }
    .entry > label:first-child {
      grid-column: 1/-1;
    }
    .links {
      padding-left: 26px;
    }
    .bar:not(.selection) input[type='search'] {
      font-size: 1rem;
    }
  }
</style>
