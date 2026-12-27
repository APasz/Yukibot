<script lang="ts">
  import { untrack } from 'svelte';
  import type { components } from '../../generated/api';
  import rules from '../../generated/artwork-import.json';
  import Icon from '../Icon.svelte';

  type State = components['schemas']['ArtworkState'];
  type Bindings = State['bindings'];
  let {
    installed,
    dirty = $bindable(),
    blocked,
    onsave,
  }: {
    installed: State;
    dirty: boolean;
    blocked: boolean;
    onsave: (bindings: Bindings) => void;
  } = $props();

  const copy = () => installed.bindings.map((binding) => ({ ...binding }));
  let bindings = $state(untrack(copy));
  const remaining = $derived.by(() => {
    const bound = new Set(bindings.map((row) => row.channel));
    return installed.channels.filter((name) => !bound.has(name));
  });
  let next = $derived(remaining[0]);
  const changed = $derived(
    bindings.length !== installed.bindings.length ||
      bindings.some((row, index) => {
        const original = installed.bindings[index];
        return (
          !original ||
          original.channel !== row.channel ||
          original.signal !== row.signal ||
          original.off !== row.off ||
          original.on !== row.on
        );
      }),
  );
  $effect(() => {
    dirty = changed;
  });
  function add() {
    if (!next || blocked || !remaining.includes(next) || bindings.length >= rules.maxBindings)
      return;
    bindings.push({ channel: next, signal: 'running', off: 0, on: 1 });
  }
</script>

<svelte:window
  onbeforeunload={(event) => {
    if (changed) event.preventDefault();
  }}
/>
<form
  onsubmit={(event) => {
    event.preventDefault();
    if (!blocked && (changed || installed.problem)) onsave($state.snapshot(bindings));
  }}
>
  <h4>Live channels</h4>
  <p>
    Set opacity from 0 (hidden) to 1 (opaque). Unbound channels keep the original artwork. Occupied
    means at least one player is online.
  </p>
  {#each bindings as row, index (row.channel)}
    <fieldset disabled={blocked}>
      <legend>{row.channel}</legend>
      <label
        >Signal
        <select bind:value={row.signal}>
          <option value="running">Running</option>
          <option value="occupied">Occupied</option>
        </select>
      </label>
      <label
        >Off<input required type="number" min="0" max="1" step="any" bind:value={row.off} /></label
      >
      <label
        >On<input required type="number" min="0" max="1" step="any" bind:value={row.on} /></label
      >
      <button
        type="button"
        aria-label={`Unbind ${row.channel}`}
        data-tooltip="Unbind channel"
        onclick={() => bindings.splice(index, 1)}><Icon name="unlink" /></button
      >
    </fieldset>
  {/each}
  {#if remaining.length && bindings.length < rules.maxBindings}
    <div class="add">
      <select aria-label="Unbound channel" bind:value={next} disabled={blocked}>
        {#each remaining as channel}
          <option value={channel}>{channel}</option>
        {/each}
      </select>
      <button type="button" disabled={blocked || !next} onclick={add}
        ><Icon name="plus" />Bind</button
      >
    </div>
  {/if}
  {#if changed || installed.problem}
    <div class="actions">
      {#if changed}<button type="button" disabled={blocked} onclick={() => (bindings = copy())}
          >Discard</button
        >{/if}
      <button class="primary" disabled={blocked}
        ><Icon name="save" />{bindings.length ? 'Save channels' : 'Clear bindings'}</button
      >
    </div>
  {/if}
</form>

<style>
  form {
    display: grid;
    grid-template-columns: minmax(0, 1fr);
    padding: var(--panel-padding);
    gap: 12px;
    border-top: 1px solid var(--mod-border);
  }
  h4,
  p {
    margin: 0;
  }
  h4 {
    font-size: 1rem;
  }
  p {
    color: var(--mod-muted);
    line-height: 1.5;
  }
  .actions,
  .add {
    display: flex;
    gap: 8px;
    justify-content: end;
  }
  .actions {
    flex-wrap: wrap;
  }
  fieldset {
    margin: 0;
    padding: 6px 0;
    border: none;
    min-width: 0;
    display: grid;
    gap: 8px;
    grid-template-columns: minmax(0, 2fr) repeat(2, minmax(0, 1fr)) auto;
    align-items: end;
  }
  legend {
    padding: 0;
    color: var(--mod-accent-text);
    font-family: monospace;
    overflow-wrap: anywhere;
  }
  label {
    display: grid;
    gap: 5px;
    color: var(--mod-muted);
    min-width: 0;
  }
  @media (max-width: 510px) {
    fieldset {
      grid-template-columns: repeat(2, minmax(0, 1fr)) auto;
    }
    fieldset label:first-of-type {
      grid-column: 1/-1;
    }
  }
</style>
