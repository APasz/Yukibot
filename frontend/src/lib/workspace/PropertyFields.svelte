<script lang="ts">
  import Icon, { type IconName } from '../Icon.svelte';
  import SelectionLabel from '../SelectionLabel.svelte';
  import { activityIcon } from './model';
  import { readNumber, showNumber } from './number-input';
  import {
    type controls,
    resources,
    setProvider,
    type Properties,
    type Values,
  } from './properties';

  let {
    config,
    groups,
    draft = $bindable(),
  }: { config: Properties; groups: ReturnType<typeof controls>; draft: Values } = $props();
  const uid = $props.id();
  const selected = $derived(groups.notices.filter(({ key }) => draft[key]).length);
  const all = $derived(selected === groups.notices.length);
  type Resource = (typeof resources)[number];
  let previous: Partial<Record<Resource['startup'], number>> = {};
  let previousDraft: Values | undefined;

  function showPoints(value: number) {
    return (input: HTMLInputElement) => {
      showNumber(value)(input);
      // NaN would travel as null and silently link a startup override to its running value.
      input.setCustomValidity(
        Number.isSafeInteger(value)
          ? ''
          : 'Enter a whole number of points within the supported range.',
      );
    };
  }

  function toggleLink({ startup, running }: Resource) {
    if (draft !== previousDraft) {
      previousDraft = draft;
      previous = {};
    }
    const override = draft[startup];
    if (override == null) {
      draft[startup] = previous[startup] ?? draft[running];
    } else {
      if (Number.isSafeInteger(override) && override >= 0) previous[startup] = override;
      draft[startup] = null;
    }
  }
</script>

{#snippet toggle(label: string, icon: IconName, checked: boolean, change: (value: boolean) => void)}
  <label class="selection-row">
    <input type="checkbox" {checked} onchange={(e) => change(e.currentTarget.checked)} />
    <Icon name={icon} /><SelectionLabel text={label} />
  </label>
{/snippet}

<div class="field-grid identity">
  <label class="field-cell">
    <span class="field-label">Friendly name</span>
    <input required maxlength={config.name_limit} bind:value={draft.friendly_name} />
  </label>
  <label class="field-cell">
    <span class="field-label">Title font</span>
    <select bind:value={draft.title_font_preset}>
      {#each Object.entries(config.fonts) as [id, name] (id)}
        <option value={id}>{name}</option>
      {/each}
    </select>
  </label>
</div>
<label class="field-cell notes">
  <span class="field-label">Shared notes</span>
  <textarea
    placeholder="No notes"
    value={draft.notes ?? ''}
    oninput={(e) => (draft.notes = e.currentTarget.value || null)}
  ></textarea>
</label>

<div class="split">
  <div class="column">
    <section>
      <h3>Resource points</h3>
      <div class="field-grid points">
        {#each resources as { label, running } (running)}
          <label class="field-cell">
            <span class="field-label">Running {label}</span>
            <input
              type="number"
              inputmode="numeric"
              min="0"
              required
              {@attach showPoints(draft[running])}
              oninput={(e) => (draft[running] = readNumber(e.currentTarget) ?? NaN)}
            />
          </label>
        {/each}
        {#each resources as resource (resource.startup)}
          {@const { label, running, startup } = resource}
          {@const linked = draft[startup] == null}
          <div class="field-cell" class:linked>
            <div class="field-heading">
              <label class="field-label" for="{uid}-{startup}">Startup {label}</label>
              <button
                type="button"
                aria-pressed={linked}
                aria-label="Link startup {label} to running {label}"
                data-tooltip={linked ? 'Unlink startup ' + label : 'Use running ' + label}
                onmousedown={(event) => {
                  // A blank field links on blur. Let the click perform that transition once.
                  if (Number.isNaN(draft[startup])) event.preventDefault();
                }}
                onclick={() => toggleLink(resource)}
              >
                <Icon name={linked ? 'link' : 'unlink'} />
              </button>
            </div>
            <input
              type="number"
              id="{uid}-{startup}"
              inputmode="numeric"
              min="0"
              readonly={linked}
              {@attach showPoints(draft[startup] ?? draft[running])}
              oninput={(e) => (draft[startup] = readNumber(e.currentTarget) ?? NaN)}
              onblur={(e) => {
                const input = e.currentTarget;
                if (!input.validity.badInput && input.value === '') draft[startup] = null;
              }}
            />
          </div>
        {/each}
      </div>
    </section>
    {#if groups.providers.length}
      <section>
        <h3>Activity providers</h3>
        {#each groups.providers as { id, label, enabled } (id)}
          {@render toggle(label, activityIcon(id), enabled, (checked) =>
            setProvider(draft, id, checked),
          )}
        {/each}
      </section>
    {/if}
  </div>
  <div class="column">
    <section class="notices">
      <div class="toolbar">
        <h3>Relay notices</h3>
        <span>{selected} of {groups.notices.length}</span>
        <button
          type="button"
          onclick={() => {
            const value = !all;
            for (const { key } of groups.notices) draft[key] = value;
          }}>{all ? 'Clear all' : 'Select all'}</button
        >
      </div>
      {#each groups.notices as { key, label, icon } (key)}
        {@render toggle(label, icon, !!draft[key], (checked) => (draft[key] = checked))}
      {/each}
    </section>
    {#if groups.relay.length}
      <section>
        <h3>Relay controls</h3>
        {#each groups.relay as { key, label, icon } (key)}
          {@render toggle(label, icon, !!draft[key], (checked) => (draft[key] = checked))}
        {/each}
      </section>
    {/if}
  </div>
</div>

<style>
  .identity,
  .notes,
  .split {
    border-bottom: 1px solid var(--mod-border);
  }
  .notes {
    flex: 1;
    grid-template-rows: auto minmax(3rem, 1fr);
    align-content: stretch;
  }
  .notes textarea {
    padding: 6px 12px;
    border: 0;
    background: transparent;
    resize: vertical;
    min-height: 3rem;
    height: 100%;
    font: inherit;
    font-size: 0.875rem;
    font-weight: 400;
  }
  .identity,
  .points,
  .split {
    display: grid;
    grid-template-columns: repeat(2, minmax(0, 1fr));
  }
  .split,
  .column,
  section {
    gap: 1px;
    background: var(--mod-border);
  }
  .column,
  section {
    display: flex;
    flex-direction: column;
    min-width: 0;
  }
  section:last-child,
  .selection-row {
    flex: 1;
  }
  .selection-row {
    min-height: 40px;
    padding: 8px 12px;
  }
  .toolbar,
  h3 {
    display: flex;
    align-items: center;
    background: var(--mod-card-2);
  }
  h3 {
    margin: 0;
    min-height: 44px;
    padding: 6px 12px;
    font-size: 1rem;
    line-height: 1.25;
  }
  .toolbar {
    flex-wrap: wrap;
    gap: 0 10px;
    font-size: 0.75rem;
  }
  .toolbar span {
    margin-left: auto;
    color: var(--mod-muted);
  }
  .toolbar button {
    align-self: stretch;
    min-width: 5.25rem;
    font-size: inherit;
    border-width: 0 0 0 1px;
    background: transparent;
  }
  .points .field-label,
  .points .field-heading {
    display: flex;
    align-items: center;
    min-height: 30px;
    padding-block: 0;
  }
  .points .field-heading {
    padding-right: 0;
    gap: 0;
  }
  .field-heading button {
    width: 38px;
    min-height: 30px;
    margin-left: auto;
    padding: 0;
    color: var(--mod-muted);
    background: transparent;
    border: 0;
  }
  .linked :is(input, button) {
    color: var(--mod-accent-text);
  }
  .linked button {
    box-shadow: inset 0 2px var(--mod-accent);
  }
  .field-cell input,
  .field-cell select {
    font-size: 0.875rem;
    font-weight: 600;
  }
  @container (max-width:590px) {
    .split {
      grid-template-columns: 1fr;
    }
  }
  @container (max-width:440px) {
    .identity {
      grid-template-columns: 1fr;
    }
  }
</style>
