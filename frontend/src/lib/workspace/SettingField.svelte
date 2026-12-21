<script lang="ts">
  import { getAbortSignal } from 'svelte';
  import Icon from '../Icon.svelte';
  import SelectionLabel from '../SelectionLabel.svelte';
  import { api, readSignal, validatedData, errorMessage } from '../api';
  import { settingsPath, validationMessages, type InstancePath } from './api';
  import {
    booleanChoice,
    durationLabel,
    hintLabels,
    initialValue,
    sliderIndex,
    validationError,
    type ScalarField,
  } from './settings';
  import {
    endpointLabels,
    initialRange,
    moveEndpoint,
    rangeDraft,
    type Endpoints,
    type ScalarEdit,
  } from './ranges';
  import SettingChoices from './SettingChoices.svelte';

  let {
    item,
    edit,
    reason,
    error,
    update,
    path,
    revision,
    active,
  }: {
    item: ScalarField;
    edit?: ScalarEdit;
    reason?: string;
    error?: string;
    update: (value: ScalarEdit | undefined, clear?: boolean) => void;
    path: InstancePath;
    revision: string;
    active: boolean;
  } = $props();
  const id = $props.id();
  const initial = $derived(item.extra ? initialRange(item, item.extra) : initialValue(item));
  let original: Endpoints<string> | undefined;
  const value = $derived(edit ?? initial);
  const text = $derived(typeof value === 'object' ? '' : String(value));
  const hidden = $derived(item.value_is_hidden);
  const duration = $derived(!hidden && !error && durationLabel(item, text));
  const disabled = $derived(!item.can_edit || !!reason);
  const stop = $derived(!item.extra && item.uses_slider ? sliderIndex(item, text) : -1);
  const stopLabel = $derived(item.choices[stop]?.label ?? 'Custom');
  const numeric = $derived(
    item.type_name === 'int' && item.min_value !== null && !item.min_value.startsWith('-')
      ? 'numeric'
      : item.type_name === 'float'
        ? 'decimal'
        : 'text',
  );
  let expanded = $state(false);
  let showing = $state(false);
  let revealed = $state<string>();
  let failure = $state('');

  function setEndpoint(index: number, next: string) {
    if (typeof initial !== 'object' || typeof value !== 'object')
      throw new Error('Missing range setting.');
    const values = moveEndpoint(
      original ?? value.values,
      index,
      next,
      (candidate) => !validationError(item, candidate),
    );
    update(rangeDraft(initial, values));
  }

  function chooseStop(index: number) {
    const choice = item.choices[index];
    if (!choice) throw new Error(`Invalid preset for ${item.label}.`);
    update(choice.raw_value);
  }

  $effect(() => {
    revealed = undefined;
    failure = '';
    if (!active || !expanded || !showing || !item.can_reveal_hidden_text) {
      showing = false;
      return;
    }
    const signal = getAbortSignal();
    void reveal(signal, revision, item.key);
  });

  async function reveal(signal: AbortSignal, revision: string, key: string) {
    try {
      const result = validatedData(
        await api.POST(`${settingsPath}/reveal`, {
          params: { path },
          body: { revision, key },
          signal: readSignal(signal),
        }),
        validationMessages,
      );
      if (!signal.aborted) revealed = result;
    } catch (reason) {
      if (!signal.aborted) failure = errorMessage(reason);
    }
  }
</script>

<div
  class="setting"
  data-editor={item.hints.editor}
  data-invalid={error ? '' : undefined}
  class:changed={edit !== undefined}
  class:field-cell-wide={item.paragraph}
>
  <div class="field-cell">
    {#if typeof value === 'object'}
      <div class="field-heading">
        <span class="field-label">{item.label}</span>
        {#if item.input_unit}<span class="field-note">{item.input_unit}</span>{/if}
      </div>
      <div class="range" role="group" aria-label={item.label}>
        {#each endpointLabels as label, index}
          {@const invalid =
            value.error && value.invalidEndpoint != null
              ? index === value.invalidEndpoint
              : !!error}
          <label
            >{label}
            <input
              inputmode={numeric}
              {disabled}
              value={value.values[index]}
              aria-invalid={invalid}
              aria-describedby={invalid ? id + '-error' : undefined}
              onfocus={() => {
                if (typeof value === 'object') original = value.values;
              }}
              onblur={() => (original = undefined)}
              oninput={(event) => setEndpoint(index, event.currentTarget.value)}
            />
          </label>
        {/each}
      </div>
      {#if value.spread !== undefined}
        <span class="field-note">Base {value.values[0]} + extra {value.spread}</span>
      {/if}
    {:else if typeof value === 'boolean'}
      <label class="selection-row">
        <input
          type="checkbox"
          aria-invalid={!!error}
          aria-label={item.label}
          {disabled}
          checked={value}
          onchange={(e) => update(e.currentTarget.checked)}
        />
        <SelectionLabel text={item.label}>
          <span class="field-note">{booleanChoice(item, value)?.label ?? String(value)}</span>
        </SelectionLabel>
      </label>
    {:else}
      <div class="field-heading">
        <label for={id} class="field-label">{item.label}</label>
        {#if item.input_unit}<span class="field-note">{item.input_unit}</span>{/if}
        {#if duration}<span class="field-note">{duration}</span>{/if}
        {#if item.max_length !== null && !hidden && !item.is_sensitive}
          <span class="field-note">{Array.from(text).length} / {item.max_length}</span>
        {/if}
      </div>
      {#if item.uses_slider}
        <div class="slider" class:custom={stop < 0}>
          <input
            {id}
            type="range"
            aria-invalid={!item.allows_text_input && !!error}
            min="0"
            max={item.choices.length - 1}
            step="1"
            value={Math.max(0, stop)}
            {disabled}
            aria-valuetext={stop < 0 ? 'Custom ' + text : stopLabel}
            oninput={(e) => chooseStop(e.currentTarget.valueAsNumber)}
            onclick={(e) => {
              // A custom value hides the thumb at zero. Clicking that stop emits no input event.
              if (stop < 0) chooseStop(e.currentTarget.valueAsNumber);
            }}
            onkeydown={(e) => {
              if (stop < 0 && e.key === 'Home') chooseStop(0);
            }}
          />
          {#if item.allows_text_input}
            <input
              aria-label={item.label + ' numeric value'}
              inputmode={numeric}
              {disabled}
              {value}
              aria-invalid={!!error}
              oninput={(e) => update(e.currentTarget.value)}
            />
          {/if}
          <span>{stopLabel}</span>
        </div>
      {:else if item.strict_choice}
        <SettingChoices {id} invalid={!!error} {item} {text} {active} {disabled} {update} />
      {:else if item.paragraph && !hidden}
        <textarea
          {id}
          {disabled}
          rows="2"
          {value}
          aria-invalid={!!error}
          oninput={(e) => update(e.currentTarget.value)}
        ></textarea>
      {:else}
        <div class="control-group">
          <input
            {id}
            {disabled}
            type={hidden ? 'password' : 'text'}
            placeholder={hidden ? (edit === '' ? 'Will clear on save' : 'Hidden') : undefined}
            autocomplete={hidden ? 'new-password' : 'off'}
            inputmode={numeric}
            {value}
            aria-invalid={!!error}
            oninput={(e) => update(e.currentTarget.value)}
          />
          {#if item.choices.length && item.allows_text_input}
            <SettingChoices {item} {text} {active} {disabled} {update} />
          {/if}
        </div>
      {/if}
    {/if}
  </div>
  <div class="tools">
    {#if disabled}<span title="Read only" aria-label="Read only"><Icon name="disabled" /></span
      >{/if}
    {#if item.has_pending_value}<span class="pending">Pending</span>{/if}
    {#if edit !== undefined}
      <button
        type="button"
        aria-label={'Undo ' + item.label}
        title="Undo edit"
        onclick={() => update(item.extra ? undefined : initial)}><Icon name="undo" /></button
      >
    {/if}
    <button
      type="button"
      class:open={expanded}
      aria-expanded={expanded}
      aria-controls={id + '-details'}
      aria-label={item.label + ' details'}
      title="Setting details"
      onclick={() => (expanded = !expanded)}
    >
      <Icon name="info" />
    </button>
  </div>
  {#if reason}<div class="muted reason">{reason}</div>{/if}
  {#if error}<div id={id + '-error'} class="invalid" role="alert">{error}</div>{/if}
  <div class="details" id={id + '-details'} hidden={!expanded}>
    {#if expanded}
      {#each item.extra ? [item, item.extra] : [item] as field}
        {#if field.description}<p>{field.description}</p>{/if}
        <div class="metadata">
          <code>{field.key}</code>
          {#if !hidden}<span>Default · {field.default_text || 'Blank'}</span>{/if}
          {#if field.min_value !== null}<span>Min · {field.min_value}</span>{/if}
          {#if field.max_value !== null}<span>Max · {field.max_value}</span>{/if}
          {#if field.max_length !== null}<span>Limit · {field.max_length} characters</span>{/if}
          {#each hintLabels(field.hints) as hint}<span>{hint}</span>{/each}
          <span>{field.permission_level} to edit</span>
        </div>
      {/each}
      {#if hidden}
        <div class="action-group">
          {#if item.can_reveal_hidden_text}
            <button
              type="button"
              disabled={!active}
              aria-pressed={showing}
              onclick={() => (showing = !showing)}
            >
              <Icon name={showing ? 'eye-off' : 'eye'} />{showing ? 'Hide' : 'Reveal current value'}
            </button>
          {/if}
          {#if item.allows_blank_input && !disabled}
            <button type="button" onclick={() => update('', true)}>Clear on save</button>
          {/if}
        </div>
        {#if showing}
          {#if failure}<p role="alert">{failure}</p>
          {:else}<code>{revealed === undefined ? 'Loading…' : revealed || 'Blank'}</code>{/if}
        {/if}
      {:else if !item.extra && !item.is_sensitive && item.can_edit && item.recent_inputs.length}
        <select
          aria-label={item.label + ' recent inputs'}
          {disabled}
          onchange={(e) => {
            update(e.currentTarget.value);
            e.currentTarget.selectedIndex = 0;
          }}
        >
          <option value="" disabled selected>Recent inputs</option>
          {#each item.recent_inputs as input}<option value={input}>{input}</option>{/each}
        </select>
      {/if}
    {/if}
  </div>
</div>

<style>
  .setting {
    min-width: 0;
    display: grid;
    grid-template-columns: minmax(0, 1fr) auto;
    grid-template-rows: minmax(56px, auto);
    align-content: start;
    background: var(--mod-card);
    overflow-wrap: anywhere;
  }
  .changed {
    border-inline-start: 3px solid var(--mod-accent);
  }
  .field-cell {
    align-content: center;
  }
  .range {
    display: grid;
    grid-template-columns: repeat(auto-fit, minmax(min(100%, 6rem), 1fr));
    gap: 8px;
    padding: 6px 12px;
  }
  .range input {
    width: 100%;
    margin-top: 4px;
  }
  .selection-row {
    height: 100%;
    padding-inline: 12px;
  }
  .field-cell:has(.selection-row) {
    align-content: stretch;
  }
  textarea {
    border: 0;
    background: transparent;
    resize: vertical;
  }
  .tools,
  .metadata,
  .slider {
    display: flex;
    align-items: center;
  }
  .tools {
    color: var(--mod-muted);
    font-size: 0.7rem;
  }
  .tools button {
    width: var(--control-height);
    padding: 0;
    border: 0;
    align-self: stretch;
    background: transparent;
    color: var(--mod-muted);
  }
  .tools button:hover,
  .tools .open {
    background: var(--mod-card-2);
    color: var(--mod-text);
  }
  .changed button:first-of-type,
  .pending {
    color: var(--mod-accent-text);
  }
  .reason,
  .details,
  .invalid {
    grid-column: 1 / -1;
    padding: 8px 12px;
    font-size: 0.78rem;
  }
  .details:not([hidden]) {
    display: grid;
    gap: 8px;
    background: var(--mod-card-2);
  }
  .details p {
    margin: 0;
    white-space: pre-line;
  }
  .metadata {
    flex-wrap: wrap;
    gap: 4px 14px;
    color: var(--mod-muted);
  }
  .invalid {
    color: var(--mod-negative-text);
  }
  .slider {
    padding: 0 12px 4px;
    gap: 8px;
    color: var(--mod-text);
  }
  .slider input[type='range'] {
    flex: 1;
    min-width: 45px;
  }
  .slider input:not([type='range']) {
    max-width: 5em;
    padding-inline: 6px;
  }
  .slider span {
    max-width: 42%;
  }
  .custom input[type='range']::-webkit-slider-thumb {
    opacity: 0;
  }
  .custom input[type='range']::-moz-range-thumb {
    opacity: 0;
  }
</style>
