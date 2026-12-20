<script lang="ts">
  import { onMount } from 'svelte';
  import Dialog from '../Dialog.svelte';
  import Icon from '../Icon.svelte';
  import SelectionLabel from '../SelectionLabel.svelte';
  import ConsoleSearch from './ConsoleSearch.svelte';
  import type { Action } from './console';
  import type { ConsolePreferences } from './console-preferences.svelte';

  let {
    actions,
    selected,
    prefs,
    mode,
    choose,
    close,
  }: {
    actions: Action[];
    selected: Action;
    prefs: ConsolePreferences;
    mode: 'actions' | 'history';
    choose: (action: Action, value?: string) => void;
    close: () => void;
  } = $props();
  let search = $state('');
  let searchBox = $state<HTMLInputElement>();
  let clearing = $state(false);
  const query = $derived(search.trim().toLowerCase());
  const groups = $derived.by(() => {
    const result = new Map<Action['hints']['category'], Action[]>();
    for (const item of actions) {
      const name = item.hints.category;
      if (
        query &&
        ![name, item.description, item.label].some((text) => text.toLowerCase().includes(query))
      )
        continue;
      const group = result.get(name);
      if (group) group.push(item);
      else result.set(name, [item]);
    }
    return result;
  });
  const history = $derived.by(() => {
    const available = new Map(
      actions
        .filter((item) => item.can_run && item.parameter?.allows_text_input)
        .map((item) => [item.key, item]),
    );
    return prefs.data.history
      .flatMap((entry) => {
        const item = available.get(entry.key);
        return item &&
          (entry.value.toLowerCase().includes(query) || item.label.toLowerCase().includes(query))
          ? [{ item, entry }]
          : [];
      })
      .sort((a, b) => Number(b.entry.favourite) - Number(a.entry.favourite));
  });
  onMount(() => searchBox?.focus());
</script>

<Dialog
  title={mode === 'actions' ? 'Console actions' : 'Input history'}
  onclose={close}
  closeOnBackdrop
  expandable
  flush
>
  <div class="search">
    <ConsoleSearch
      bind:input={searchBox}
      bind:value={search}
      label={mode === 'actions' ? 'Search actions' : 'Search history'}
      placeholder={mode === 'actions' ? 'Find an action…' : 'Search saved inputs…'}
    />
  </div>
  {#if mode === 'actions'}
    {#each groups as [name, group] (name)}
      <h3>{name}</h3>
      {#each group as item (item.key)}
        <div class="option">
          <button
            class="select"
            aria-label={item.label}
            aria-current={item === selected ? 'true' : undefined}
            disabled={!item.can_run}
            onclick={() => choose(item)}
          >
            <Icon name={item.hints.icon} />
            <span
              >{item.label}<small>{item.description}</small>
              {#if !item.can_run}<small>Requires {item.power_level_label} access.</small>
              {:else if item.hints.confirm}<small class="review">Confirmation required</small>{/if}
            </span>
            {#if item === selected}<Icon name="check" />{/if}
          </button>
          <button
            class="toggle"
            title={(prefs.isPinned(item) ? 'Unpin ' : 'Pin ') + item.label}
            aria-label={'Pin ' + item.label}
            aria-pressed={prefs.isPinned(item)}
            disabled={!item.can_run}
            onclick={() => prefs.togglePin(item, actions)}><Icon name="pin" /></button
          >
        </div>
      {/each}
    {:else}<p>No matching actions.</p>{/each}
  {:else}
    {#if selected.parameter?.allows_text_input}
      <label class="selection-row">
        <input
          type="checkbox"
          checked={prefs.records(selected)}
          onchange={(event) => prefs.setRecording(selected, event.currentTarget.checked)}
        />
        <Icon name="history" />
        <SelectionLabel text={'Save “' + selected.label + '” inputs here'} />
        {#if !prefs.records(selected)}<span class="muted" aria-hidden="true">Off</span>{/if}
      </label>
      {#if !selected.hints.save_history}<p>
          These inputs can contain secrets. Saved values are stored as plain text on this device.
        </p>{/if}
    {/if}
    {#each history as { item, entry } (entry)}
      <div class="option">
        <button class="select" onclick={() => choose(item, entry.value)}>
          <Icon name={item.hints.icon} />
          <span><small>{item.label}</small><span class="value">{entry.value}</span></span>
        </button>
        <button
          class="toggle"
          title={entry.favourite ? 'Remove from favourites' : 'Add to favourites'}
          aria-label="Favourite input"
          aria-pressed={entry.favourite}
          disabled={!prefs.canFavourite(entry)}
          onclick={() => prefs.toggleFavourite(entry)}><Icon name="star" /></button
        >
        <button
          class="toggle"
          aria-label="Forget input"
          title="Forget input"
          onclick={() => prefs.remove(entry)}><Icon name="close" /></button
        >
      </div>
    {:else}<p>{query ? 'No matching inputs.' : 'No saved inputs for this app.'}</p>{/each}
  {/if}
  {#snippet footer()}
    <div class="action-group footer">
      {#if mode === 'actions'}
        <button disabled={prefs.data.pins === null} onclick={() => prefs.resetPins()}
          ><Icon name="undo" />Reset pins</button
        >
      {:else if clearing}
        <button onclick={() => (clearing = false)}>Cancel</button>
        <button
          class="danger"
          onclick={() => {
            prefs.clearHistory();
            clearing = false;
          }}>Remove all including favourites</button
        >
      {:else}
        <button disabled={!prefs.data.history.length} onclick={() => (clearing = true)}
          >Clear history</button
        >
      {/if}
    </div>
  {/snippet}
</Dialog>

<style>
  .search {
    position: sticky;
    top: 0;
    display: grid;
    z-index: 1;
    border-bottom: 1px solid var(--mod-border);
  }
  .option {
    display: flex;
    align-items: stretch;
    border-bottom: 1px solid var(--mod-border);
  }
  .selection-row .muted {
    flex: none;
  }
  .select:disabled {
    opacity: 1;
    color: var(--mod-muted);
  }
  button.select,
  .toggle {
    background: transparent;
    border: 0;
    white-space: normal;
  }
  .select {
    flex: 1;
    min-width: 0;
    justify-content: start;
    text-align: left;
    padding: 10px 14px;
    gap: 12px;
  }
  .select > span {
    flex: 1;
    overflow-wrap: anywhere;
  }
  .select[aria-current] {
    color: var(--mod-accent-text);
    background: var(--mod-accent-wash);
    box-shadow: inset 3px 0 var(--mod-accent);
  }
  .value {
    white-space: pre-wrap;
    font: var(--console-font);
  }
  .review {
    color: var(--mod-warning-text);
  }
  .toggle {
    width: 44px;
    border-inline-start: 1px solid var(--mod-border);
  }
  .toggle[aria-pressed='true'] {
    color: var(--mod-accent-text);
    background: var(--mod-accent-wash);
  }
  .toggle[aria-pressed='true'] :global(.icon) {
    fill: currentColor;
  }
  .footer {
    flex: none;
    border-width: 1px 0 0;
    flex-wrap: nowrap;
  }
  h3,
  p,
  .selection-row {
    padding: 10px 14px;
    margin: 0;
    border-bottom: 1px solid var(--mod-border);
  }
  h3 {
    font-size: 0.8rem;
    background: var(--mod-card-2);
    color: var(--mod-muted);
  }
  small,
  p {
    display: block;
    color: var(--mod-muted);
    font-size: 0.75rem;
    font-weight: 400;
  }
  small {
    margin-top: 3px;
  }
</style>
