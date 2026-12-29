<script lang="ts">
  import EdgeLatch from '../EdgeLatch.svelte';
  import { getAbortSignal } from 'svelte';
  import Icon from '../Icon.svelte';
  import { api, readSignal, validatedData, errorMessage } from '../api';
  import { settingsPath, validationMessages, type InstancePath } from './api';
  import {
    adjacentPreset,
    codePointLength,
    defaultValue,
    displayValue,
    namedPreset,
    withUnit,
    durationLabel,
    initialValue,
    sliderIndex,
    validationError,
    type ScalarField,
    type PresetDirection,
    type Dependency,
  } from './settings';
  import {
    endpointLabels,
    fieldScale,
    initialRange,
    moveEndpoint,
    rangeDraft,
    rangeValues,
    sameEdit,
    upperScale,
    type Endpoints,
    type ScalarEdit,
  } from './ranges';
  import SettingRow from './SettingRow.svelte';
  import FieldError from '../FieldError.svelte';
  import SettingSlider from './SettingSlider.svelte';
  import SettingChoices from './SettingChoices.svelte';

  let {
    item,
    edit,
    dependency,
    error,
    update,
    path,
    revision,
    active,
  }: {
    item: ScalarField;
    edit?: ScalarEdit;
    dependency?: Dependency;
    error?: string;
    update: (value: ScalarEdit | undefined, clear?: boolean) => void;
    path: InstancePath;
    revision: string;
    active: boolean;
  } = $props();
  const id = $props.id();
  const errorId = id + '-error';
  const unitId = $derived(item.input_unit ? id + '-unit' : undefined);
  const initial = $derived(item.extra ? initialRange(item, item.extra) : initialValue(item));
  let original: Endpoints<string> | undefined;
  const value = $derived(edit ?? initial);
  const text = $derived(typeof value === 'object' ? '' : String(value));
  const hidden = $derived(item.value_is_hidden);
  const duration = $derived(!hidden && !item.extra && item.hints.editor === 'duration');
  const disabled = $derived(!item.can_edit || !!dependency);
  const preset = $derived(item.uses_slider && !item.extra);
  // One named stop enables captions for every stop, including ordinary values with units.
  const presetLabelLength = $derived.by(() => {
    if (!preset || !item.choices.some((choice) => namedPreset(choice, item.input_unit))) return 0;
    return item.choices.reduce((max, { label }) => Math.max(max, codePointLength(label)), 0);
  });
  const stop = $derived(preset ? sliderIndex(item, text) : -1);
  const stopLabel = $derived(item.choices[stop]?.label ?? 'Custom');
  const caption = $derived(
    error ? '' : (durationLabel(item, text) ?? (presetLabelLength ? stopLabel : '')),
  );
  const scale = $derived(
    preset ? { min: 0, max: item.choices.length - 1, step: 1 } : fieldScale(item),
  );
  const saved = $derived.by(() => {
    const loaded = initialValue(item, item.loaded_input_value ?? item.current_input_value);
    if (!item.extra) return displayValue(item, loaded);
    const spread = initialValue(
      item.extra,
      item.extra.loaded_input_value ?? item.extra.current_input_value,
    );
    return withUnit(rangeValues(String(loaded), String(spread)).join('–'), item.input_unit);
  });
  const target = $derived.by(() => {
    const base = defaultValue(item);
    if (base === undefined) return;
    if (!item.extra) return { label: displayValue(item, base), draft: base };
    const spread = defaultValue(item.extra);
    if (typeof initial !== 'object' || spread === undefined) return;
    const pair = rangeValues(String(base), String(spread));
    const draft = rangeDraft(initial, pair);
    if (draft?.error) return;
    return { label: withUnit(pair.join('–'), item.input_unit), draft };
  });

  const reset = $derived(
    target && {
      label: target.label,
      disabled: disabled || sameEdit(value, target.draft ?? initial),
      apply: () => update(target?.draft),
    },
  );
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

  function numberPosition(raw: string) {
    return raw.trim() ? Number(raw) : NaN;
  }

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

  function stepCustom(direction: PresetDirection) {
    const next = adjacentPreset(item, text, direction);
    if (next !== undefined) update(next);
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

{#snippet valueCaption()}
  {#if duration || presetLabelLength}
    <small class="value-caption" style:--preset-width="{presetLabelLength}ch">{caption}</small>
  {/if}
{/snippet}

<SettingRow
  {item}
  {saved}
  {reset}
  {error}
  {dependency}
  bind:expanded
  changed={edit !== undefined}
  undo={() => update(item.extra ? undefined : initial)}
>
  {#if typeof value === 'object'}
    {@const pair = value}
    <div class="numeric" role="group" aria-label={item.label}>
      {#each endpointLabels as label, index}
        {@const issue = pair.endpointErrors ? pair.endpointErrors[index] : error}
        {@const endpointId = errorId + '-' + index}
        <input
          class="exact"
          aria-label={label}
          inputmode={numeric}
          spellcheck="false"
          {disabled}
          value={pair.values[index]}
          aria-invalid={!!issue}
          aria-describedby={issue ? endpointId : unitId}
          onfocus={() => (original = pair.values)}
          onblur={() => (original = undefined)}
          oninput={(event) => setEndpoint(index, event.currentTarget.value)}
        />
        {#if issue}<FieldError id={endpointId} message={issue} />{/if}
        {#if index === 0}
          <SettingSlider
            label={item.label}
            {scale}
            {disabled}
            value={numberPosition(pair.values[0])}
            upper={numberPosition(pair.values[1])}
            upperScale={upperScale(pair, scale)}
            update={(next, endpoint) => setEndpoint(endpoint, String(next))}
          />
        {/if}
      {/each}
    </div>
  {:else if typeof value === 'boolean'}
    <EdgeLatch
      label={displayValue(item, value)}
      ariaLabel={item.label}
      invalid={!!error}
      errorId={error ? errorId : undefined}
      {disabled}
      bind:checked={() => value === true, update}
    />
  {:else if item.strict_choice && !preset}
    <SettingChoices
      {id}
      errorId={error ? errorId : undefined}
      {item}
      {text}
      {active}
      {disabled}
      {update}
    />
    {@render valueCaption()}
  {:else if item.paragraph && !hidden}
    <textarea
      {id}
      {disabled}
      rows="2"
      {value}
      aria-label={item.label}
      aria-invalid={!!error}
      aria-describedby={error ? errorId : undefined}
      oninput={(event) => update(event.currentTarget.value)}
    ></textarea>
  {:else if !hidden && !item.is_sensitive && (item.type_name === 'int' || item.type_name === 'float')}
    <div class="numeric">
      {#if !preset && item.choices.length}
        <SettingChoices {item} {text} {active} {disabled} {update} />
      {/if}
      <SettingSlider
        {scale}
        {disabled}
        label={preset ? item.label : item.label + ' slider'}
        value={preset ? (stop < 0 ? NaN : stop) : numberPosition(text)}
        valueText={preset ? (stop < 0 ? 'Custom ' + text : stopLabel) : undefined}
        stepCustom={preset ? stepCustom : undefined}
        update={(next) => (preset ? chooseStop(next) : update(String(next)))}
      />
      {@render valueCaption()}
      <input
        class="exact"
        {id}
        {disabled}
        inputmode={numeric}
        spellcheck="false"
        {value}
        aria-invalid={!!error}
        aria-describedby={error ? errorId : unitId}
        aria-label={preset ? item.label + ' numeric value' : item.label}
        oninput={(event) => update(event.currentTarget.value)}
      />
    </div>
  {:else}
    <div class="control-group">
      <input
        {id}
        {disabled}
        type={hidden ? 'password' : 'text'}
        aria-label={item.label}
        placeholder={hidden ? (edit === '' ? 'Will clear on save' : 'Hidden') : undefined}
        autocomplete={hidden ? 'new-password' : 'off'}
        {value}
        aria-invalid={!!error}
        aria-describedby={error ? errorId : undefined}
        oninput={(event) => update(event.currentTarget.value)}
      />
      {#if item.choices.length && item.allows_text_input}
        <SettingChoices {item} {text} {active} {disabled} {update} />
      {/if}
    </div>
  {/if}
  {#if error && typeof value !== 'object'}<FieldError id={errorId} message={error} />{/if}
  {#if unitId}<span id={unitId} hidden>{item.input_unit}</span>{/if}
  {#if item.max_length !== null && !hidden && !item.is_sensitive}
    <small class="counter">{codePointLength(text)} / {item.max_length}</small>
  {/if}

  {#snippet details()}
    {#if typeof value === 'object'}
      <span class="math">
        {#if value.spread !== undefined}Base {value.values[0]} + extra {value.spread}{/if}
      </span>
    {/if}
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
        onchange={(event) => {
          update(event.currentTarget.value);
          event.currentTarget.selectedIndex = 0;
        }}
      >
        <option value="" disabled selected>Recent inputs</option>
        {#each item.recent_inputs as input}<option value={input}>{input}</option>{/each}
      </select>
    {/if}
  {/snippet}
</SettingRow>

<style>
  textarea {
    resize: vertical;
  }
  .numeric,
  .value-caption {
    --digits: 4.4rem;
    --preset-limit: 35%;
  }
  .numeric {
    display: flex;
  }
  /* Share scarce space with the track when the user enlarges text. */
  .numeric > :global(.track),
  .exact {
    flex-basis: var(--digits);
  }
  .exact,
  .value-caption {
    text-align: center;
    padding-inline: 4px;
    font-variant-numeric: tabular-nums;
  }
  .exact {
    outline-offset: -2px;
  }
  .value-caption {
    align-content: center;
    flex-basis: clamp(var(--digits), var(--preset-width), var(--preset-limit));
    min-width: 0;
    line-height: 1.25;
    background: var(--mod-card-2);
    border-block: var(--row-control-border) solid var(--mod-border-hot);
  }
  .numeric > :global(:is(select, button)) {
    border-inline-end: 0;
    width: auto;
    max-width: var(--preset-limit);
    padding-inline: 5px;
  }
  small {
    font-size: 0.72rem;
    color: var(--mod-muted);
  }
  .counter {
    display: block;
    text-align: right;
    padding-inline: 6px;
    border-inline: 1px solid var(--mod-border-hot);
  }
  .counter,
  .math {
    min-height: 1lh;
  }
  .action-group {
    flex-wrap: wrap;
  }
  .math {
    font-size: 0.76rem;
    color: var(--mod-accent-text);
  }
  [role='alert'] {
    color: var(--mod-negative-text);
  }
  @container settings (max-width:800px) {
    .numeric,
    .value-caption {
      --digits: 4rem;
    }
  }
  @container settings (max-width:640px) {
    .counter {
      order: -1;
      border: 0;
      padding: 0;
    }
  }
</style>
