<script lang="ts">
  import EdgeLatch from '../EdgeLatch.svelte';
  import type { HiddenValueStyle } from '../user-settings';
  import { endpointLabels, type PresetDirection } from '../slider';
  import {
    adjacentPreset,
    codePointLength,
    defaultValue,
    displayValue,
    namedPreset,
    withUnit,
    durationLabel,
    initialValue,
    settingPrivacy,
    sliderIndex,
    validationError,
    type ScalarField,
    type RevealSetting,
    type Dependency,
  } from './settings';
  import {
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
  import SettingMask from './SettingMask.svelte';
  import SettingRow from './SettingRow.svelte';
  import FieldError from '../FieldError.svelte';
  import Slider from '../Slider.svelte';
  import SettingChoices from './SettingChoices.svelte';

  let {
    item,
    edit,
    dependency,
    error,
    update,
    reveal,
    revision,
    active,
    hiddenValueStyle,
  }: {
    item: ScalarField;
    edit?: ScalarEdit;
    dependency?: Dependency;
    error?: string;
    update: (value: ScalarEdit | undefined, clear?: boolean) => void;
    reveal?: RevealSetting;
    revision: string;
    active: boolean;
    hiddenValueStyle: HiddenValueStyle;
  } = $props();
  const id = $props.id();
  const errorId = id + '-error';
  const unitId = $derived(item.input_unit ? id + '-unit' : undefined);
  const initial = $derived(item.extra ? initialRange(item, item.extra) : initialValue(item));
  let original: Endpoints<string> | undefined;
  const value = $derived(edit ?? initial);
  const text = $derived(typeof value === 'object' ? '' : String(value));
  const privacy = $derived(settingPrivacy(item));
  const duration = $derived(!privacy && item.hints.editor === 'duration');
  const disabled = $derived(!item.can_edit || !!dependency);
  const preset = $derived(item.uses_slider && !item.extra);
  // One named stop enables captions for every stop, including ordinary values with units.
  const namedStops = $derived(
    preset && item.choices.some((choice) => namedPreset(choice, item.input_unit)),
  );
  const stop = $derived(preset ? sliderIndex(item, text) : -1);
  const stopLabel = $derived(item.choices[stop]?.label ?? 'Custom');
  const caption = $derived.by(() => {
    if (!duration && !namedStops) return;
    if (error) return '';
    if (typeof value === 'object') {
      return value.values
        .map((raw) => durationLabel(item, raw) ?? withUnit(raw, item.input_unit))
        .join(' – ');
    }
    return durationLabel(item, text) ?? (namedStops ? stopLabel : '');
  });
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
</script>

{#snippet mask()}
  {#if privacy}
    {#key revision}
      <SettingMask {item} {privacy} {reveal} {active} {hiddenValueStyle} />
    {/key}
  {/if}
{/snippet}

<SettingRow
  {item}
  saved={privacy ? mask : saved}
  {reset}
  {error}
  {dependency}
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
          <Slider
            label={item.label}
            {caption}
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
    {#if duration}<small class="value-caption">{caption}</small>{/if}
  {:else if item.paragraph && !privacy}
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
  {:else if !privacy && (item.type_name === 'int' || item.type_name === 'float')}
    <div class="numeric">
      {#if !preset && item.choices.length}
        <SettingChoices {item} {text} {active} {disabled} {update} />
      {/if}
      <Slider
        {scale}
        {disabled}
        {caption}
        label={preset ? item.label : item.label + ' slider'}
        value={preset ? (stop < 0 ? NaN : stop) : numberPosition(text)}
        valueText={preset ? (stop < 0 ? 'Custom ' + text : stopLabel) : undefined}
        stepCustom={preset ? stepCustom : undefined}
        update={(next) => (preset ? chooseStop(next) : update(String(next)))}
      />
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
        type={privacy ? 'password' : 'text'}
        aria-label={item.label}
        placeholder={privacy ? (edit === '' ? 'Will clear on save' : privacy) : undefined}
        autocomplete={privacy ? 'new-password' : 'off'}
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
  {#if item.max_length !== null && !privacy}
    <small class="counter">{codePointLength(text)} / {item.max_length}</small>
  {/if}

  {#snippet details()}
    {#if typeof value === 'object'}
      <span class="math">
        {#if value.spread !== undefined}Base {value.values[0]} + extra {value.spread}{/if}
      </span>
    {/if}
    {#if privacy}
      {#if item.allows_blank_input && !disabled}
        <div class="action-group">
          <button type="button" onclick={() => update('', true)}>Clear on save</button>
        </div>
      {/if}
    {:else if !item.extra && item.can_edit && item.recent_inputs.length}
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
    flex-basis: var(--digits);
    min-width: 0;
    line-height: 1.25;
    background: var(--mod-card-2);
    border-block: var(--row-control-border) solid var(--mod-border-hot);
  }
  .numeric > :global(:is(select, button)) {
    border-inline-end: 0;
    width: auto;
    max-width: 35%;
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
