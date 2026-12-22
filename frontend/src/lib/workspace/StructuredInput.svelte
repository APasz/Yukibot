<script lang="ts">
  import { tick } from 'svelte';
  import StructuredInput from './StructuredInput.svelte';
  import Icon from '../Icon.svelte';
  import { nullSliderStop } from './settings';
  import { moveEndpoint, type Endpoints } from './ranges';
  import SettingSlider from './SettingSlider.svelte';
  import SettingError from './SettingError.svelte';
  import {
    choiceText,
    fieldActive,
    numericPair,
    objectValue,
    positionLabel,
    selectVariant,
    shapeScale,
    startingValue,
    tupleColour,
    valueError,
    variantBranch,
    withEntry,
    type Data,
    type Shape,
  } from './structured';

  let {
    label,
    shape,
    value,
    update,
    invalidPath,
    parentLabel,
    inline = false,
    endpoint = false,
  }: {
    label: string;
    shape: Shape;
    value: Data | undefined;
    update: (value: Data | undefined) => void;
    inline?: boolean;
    endpoint?: boolean;
    invalidPath?: readonly (string | number)[];
    parentLabel?: string;
  } = $props();

  // The empty input can represent null only if it cannot also be a string value.
  function inlineNull(field: Shape) {
    return (
      field.nullable &&
      !!field.null_label &&
      (field.kind === 'int' ||
        field.kind === 'float' ||
        field.kind === 'bool' ||
        (field.kind === 'str' && field.choices.length > 0 && !field.choices.includes('')))
    );
  }

  function scalar(field: Shape) {
    return ['int', 'str', 'bool', 'float'].includes(field.kind);
  }

  let key = $state('');
  const entries = $derived(objectValue(value) ? value : {});
  const branch = $derived(shape.kind === 'variant' ? variantBranch(shape, value) : undefined);
  const list = $derived(Array.isArray(value) ? value : []);
  const length = $derived(Array.isArray(value) ? value.length : Object.keys(entries).length);
  const full = $derived(shape.max_length != null && length >= shape.max_length);
  const inlineTuple = $derived(shape.positions?.every((position) => scalar(position.shape)));
  const preview = $derived(shape.positions ? tupleColour(shape, list) : undefined);
  const columns = $derived(Object.entries(shape.items?.fields ?? {}));
  const compact = $derived(
    shape.item_label &&
      !shape.items?.conditions &&
      columns.length > 0 &&
      columns.every(
        ([, child]) => scalar(child) && ((!child.optional && !child.nullable) || inlineNull(child)),
      ),
  );
  const itemName = $derived(shape.item_label ?? 'Item');
  const inlineNumber = $derived(
    inline && !shape.choices.length && (shape.kind === 'int' || shape.kind === 'float'),
  );
  const namedNull = $derived(inlineNull(shape) && (inlineNumber || value !== undefined));
  const rows: HTMLDivElement[] = [];
  const firstControl = ':is(input:not([type=range]), select, textarea):enabled';
  const rejected = $derived(invalidPath?.length === 0);
  const errorId = $props.id();
  const inputError = $derived(
    (value != null || namedNull) && scalar(shape) && !shape.choices.length && shape.kind !== 'bool'
      ? valueError(shape, value, label)
      : undefined,
  );
  const scale = $derived(shapeScale(shape));
  const nullStop = $derived(namedNull ? nullSliderStop(scale) : undefined);
  const sliderScale = $derived(nullStop == null ? scale : { ...scale, min: nullStop });
  const specials = $derived(Object.entries(shape.special_values ?? {}));
  const special = $derived(specials.some(([raw]) => Number(raw) === value));

  function childError(name: string | number) {
    return invalidPath?.[0] === name ? invalidPath.slice(1) : undefined;
  }

  function setEntry(name: string, next: Data | undefined) {
    update(withEntry(entries, name, next, branch ?? shape));
  }

  async function move(index: number, delta: -1 | 1) {
    const copy = [...list];
    copy.splice(index + delta, 0, ...copy.splice(index, 1));
    update(copy);
    await tick();
    const row = rows[index + delta];
    const button = row?.querySelector<HTMLButtonElement>(
      ':scope > .action-group > [data-move="' + delta + '"]:enabled',
    );
    (button ?? row?.querySelector<HTMLElement>(firstControl))?.focus();
  }

  async function add(item: Shape) {
    const index = list.length;
    update([...list, startingValue(item)]);
    await tick();
    rows[index]?.querySelector<HTMLElement>(firstControl)?.focus();
  }

  let original: Endpoints<number> | undefined;

  function beginRangeInput(event: Event) {
    // Arrow keys and spinner clicks are independent edits even while the field retains focus.
    if (!(event instanceof InputEvent)) original = undefined;
    else if (!original && numericPair(list)) original = list;
  }

  function canMatch(value: number) {
    return !!shape.positions?.every(({ shape }) => !valueError(shape, value, ''));
  }

  function replace(index: number, next: Data | undefined) {
    if (next === undefined) throw new Error('Array positions cannot be unset.');
    if (shape.is_range && typeof next === 'number' && numericPair(list)) {
      update(moveEndpoint(original ?? list, index, next, canMatch));
      return;
    }
    const copy = [...list];
    copy[index] = next;
    update(copy);
  }
</script>

<div class="part" data-editor={shape.editor} class:inline class:compact={!!compact}>
  {#if !compact || value == null || shape.optional || shape.nullable}
    <div class="line">
      <strong>{label}</strong>
      {#if shape.input_unit}<span class="muted">{shape.input_unit}</span>{/if}
      {#if preview}
        <span
          class="swatch"
          role="img"
          aria-label={label + ' preview'}
          style:--preview-color={preview}
        ></span>
      {/if}
      {#if value == null && !namedNull}
        <span class="muted">{value === undefined ? 'Unset' : (shape.null_label ?? 'Null')}</span>
        <button aria-label={'Set value for ' + label} onclick={() => update(startingValue(shape))}
          >Set value</button
        >
      {:else if shape.kind === 'variant' && shape.discriminator && branch}
        {@const tag = shape.discriminator}
        <select
          aria-label={label + ' ' + tag}
          aria-invalid={rejected || invalidPath?.[0] === tag}
          value={entries[tag]}
          onchange={(event) => update(selectVariant(shape, entries, event.currentTarget.value))}
        >
          {#each shape.variants as option}
            {@const choice = option.fields?.[tag]?.choices[0]}
            <option value={choice}>{choice}</option>
          {/each}
        </select>
      {:else if shape.kind === 'variant'}
        <pre>{JSON.stringify(value, null, 2)}</pre>
      {:else if shape.kind === 'bool' && !shape.choices.length && !namedNull}
        <input
          type="checkbox"
          aria-label={label}
          aria-invalid={rejected}
          checked={value === true}
          onchange={(e) => update(e.currentTarget.checked)}
        />
      {:else if shape.choices.length || shape.kind === 'bool'}
        <select
          aria-label={label}
          aria-invalid={rejected}
          value={value == null ? '' : choiceText(shape, value)}
          onchange={(e) => {
            const raw = e.currentTarget.value;
            update(
              namedNull && !raw
                ? null
                : shape.kind === 'str'
                  ? raw
                  : shape.kind === 'bool'
                    ? raw === 'true'
                    : Number(raw),
            );
          }}
        >
          {#if namedNull}<option value="">{shape.null_label}</option>{/if}
          {#each shape.choices.length ? shape.choices : ['true', 'false'] as choice}
            <option value={choice}>{choice || 'Empty string'}</option>
          {/each}
        </select>
      {:else if shape.kind === 'str'}
        <input
          aria-label={label}
          value={String(value ?? '')}
          aria-invalid={rejected || !!inputError}
          aria-describedby={inputError ? errorId : undefined}
          oninput={(e) => update(e.currentTarget.value)}
        />
      {:else if shape.kind === 'int' || shape.kind === 'float'}
        <div class="number" class:endpoint>
          {#if !endpoint}
            <SettingSlider
              label={label + ' slider'}
              scale={sliderScale}
              value={typeof value === 'number' && !special && value !== nullStop
                ? value
                : value === null
                  ? (nullStop ?? NaN)
                  : NaN}
              valueText={value === null ? (shape.null_label ?? undefined) : undefined}
              update={(next) => update(next === nullStop ? null : next)}
            />
          {/if}
          <input
            type="number"
            aria-label={label}
            value={typeof value === 'number' && Number.isFinite(value) ? value : ''}
            placeholder={value === undefined ? 'Unset' : (shape.null_label ?? undefined)}
            aria-invalid={rejected || !!inputError}
            aria-describedby={inputError ? errorId : undefined}
            min={special ? undefined : scale.min}
            max={special ? undefined : scale.max}
            step={special ? 'any' : scale.step}
            oninput={(e) => {
              const input = e.currentTarget;
              update(
                namedNull && !input.value && !input.validity.badInput ? null : input.valueAsNumber,
              );
            }}
          />
        </div>
        {#each specials as [raw, title]}
          <button aria-pressed={value === Number(raw)} onclick={() => update(Number(raw))}
            >{title}</button
          >
        {/each}
      {/if}
      {#if inputError}
        <SettingError
          id={errorId}
          message={parentLabel ? parentLabel + ' · ' + inputError : inputError}
        />
      {/if}
      {#if shape.nullable && (!namedNull || value === undefined) && value !== null}<button
          onclick={() => update(null)}>Set {shape.null_label ?? 'null'}</button
        >{/if}
      {#if shape.optional && !shape.keep_on_omit && value !== undefined}<button
          onclick={() => update(undefined)}>Unset</button
        >{/if}
    </div>
  {/if}

  {#if objectValue(value) && (shape.kind === 'object' || branch)}
    {#each Object.entries((branch ?? shape).fields ?? {}) as [name, child] (name)}
      {#if name !== shape.discriminator && fieldActive(branch ?? shape, name, entries)}
        <StructuredInput
          label={name}
          shape={child}
          invalidPath={childError(name)}
          value={Object.hasOwn(entries, name) ? entries[name] : undefined}
          update={(next) => setEntry(name, next)}
        />
      {/if}
    {/each}
  {:else if objectValue(value) && shape.keys && shape.items}
    {@const item = shape.items}
    {#each Object.entries(entries) as [name, data] (name)}
      <StructuredInput
        label={name}
        invalidPath={childError(name)}
        shape={item}
        value={data}
        update={(next) => setEntry(name, next)}
      />
      <button onclick={() => setEntry(name, undefined)}>Remove {name}</button>
    {/each}
    <div class="line">
      {#if shape.keys.choices.length}
        <select aria-label={label + ' key'} bind:value={key}
          ><option value="">Choose key</option>
          {#each shape.keys.choices as choice}<option
              value={choice}
              disabled={Object.hasOwn(entries, choice)}>{choice}</option
            >{/each}
        </select>
      {:else}
        <input aria-label={label + ' key'} placeholder="New key" bind:value={key} />
      {/if}
      <button
        disabled={full ||
          !key ||
          Object.hasOwn(entries, key) ||
          !!valueError(shape.keys, key, label)}
        onclick={() => {
          setEntry(key, startingValue(item));
          key = '';
        }}>Add entry</button
      >
    </div>
  {:else if shape.positions && value != null}
    {#if !Array.isArray(value) || value.length !== shape.positions.length}
      <pre>{JSON.stringify(value, null, 2)}</pre>
    {:else}
      <div
        oninputcapture={shape.is_range ? beginRangeInput : undefined}
        onfocusout={() => (original = undefined)}
        class:tuple={inlineTuple}
        class:range={shape.is_range}
        class:triple={shape.positions.length === 3}
        style:--positions={shape.positions.length}
        role="group"
        aria-label={label}
      >
        {#each shape.positions as position, index}
          {#if shape.is_range && index === 1 && numericPair(list)}
            <SettingSlider
              {label}
              scale={shapeScale(shape.positions[0]!.shape)}
              upperScale={shapeScale(position.shape)}
              value={list[0]}
              upper={list[1]}
              update={(next, handle) => replace(handle, next)}
            />
          {/if}
          <StructuredInput
            inline={inlineTuple}
            endpoint={shape.is_range}
            parentLabel={label}
            label={positionLabel(shape, index)}
            shape={position.shape}
            invalidPath={childError(index)}
            value={list[index]}
            update={(next) => replace(index, next)}
          />
        {/each}
      </div>
    {/if}
  {:else if Array.isArray(value) && shape.items}
    {@const item = shape.items}
    {#each list as data, i}
      {@const rowLabel = itemName + ' ' + (i + 1)}
      <div bind:this={rows[i]} class:entry={!!compact} role="group" aria-label={rowLabel}>
        {#if compact && objectValue(data)}
          <strong>{rowLabel}</strong>
          {#each columns as [name, child] (name)}
            <StructuredInput
              inline
              parentLabel={rowLabel}
              invalidPath={invalidPath?.[0] === i && invalidPath[1] === name
                ? invalidPath.slice(2)
                : undefined}
              label={name}
              shape={child}
              value={Object.hasOwn(data, name) ? data[name] : undefined}
              update={(next) => replace(i, withEntry(data, name, next))}
            />
          {/each}
        {:else}
          <StructuredInput
            label={rowLabel}
            invalidPath={childError(i)}
            shape={item}
            value={data}
            update={(next) => replace(i, next)}
          />
        {/if}
        <div class="action-group">
          {#if shape.ordered}
            <button
              aria-label="Move up"
              data-move="-1"
              title="Move up"
              disabled={i === 0}
              onclick={() => move(i, -1)}><Icon name="chevrons-up" /></button
            >
            <button
              aria-label="Move down"
              data-move="1"
              title="Move down"
              disabled={i === list.length - 1}
              onclick={() => move(i, 1)}><Icon name="chevrons-down" /></button
            >
          {/if}
          <button
            aria-label={'Remove ' + rowLabel.toLowerCase()}
            title="Remove"
            onclick={() => update(list.filter((_, j) => i !== j))}><Icon name="close" /></button
          >
        </div>
      </div>
    {/each}
    <button disabled={full} onclick={() => add(item)}
      ><Icon name="plus" />Add {itemName.toLowerCase()}</button
    >
  {/if}
</div>

<style>
  .part {
    padding: 8px 12px;
    border-left: 1px solid var(--mod-border);
    font-size: 0.85rem;
  }
  .line {
    display: flex;
    gap: 6px;
    align-items: center;
    flex-wrap: wrap;
    margin-block: 4px;
  }
  input,
  select {
    max-width: 100%;
  }
  .compact {
    border: 0;
    padding: 0 14px 12px;
  }
  .tuple {
    display: grid;
    grid-template-columns: repeat(auto-fit, minmax(min(100%, var(--column-min, 6.5rem)), 1fr));
    max-width: calc(var(--positions) * 16rem);
    gap: 8px;
  }
  .tuple.triple {
    grid-template-columns: repeat(3, minmax(0, 1fr));
  }
  .tuple.range {
    grid-template-columns: minmax(0, 5rem) minmax(3rem, 1fr) minmax(0, 5rem);
    gap: 0;
    align-items: end;
    max-width: none;
  }
  .number {
    display: flex;
    --focus-outline-offset: -2px;
    flex: 1 1 13rem;
    min-width: 0;
  }
  .number input {
    width: var(--number-width, 5rem);
    padding-inline: 4px;
  }
  .entry :global(.inline:has(.number)) {
    flex-basis: 12rem;
  }
  @container (max-width:730px) {
    .tuple :global(.number) {
      --number-width: 100%;
      --slider-borders: 1px 1px 0;
      display: grid;
    }
  }
  .swatch {
    width: 3rem;
    height: 1.25rem;
    border: 1px solid var(--mod-border-hot);
    background:
      linear-gradient(var(--preview-color), var(--preview-color)), var(--transparency-grid);
  }
  .entry {
    display: flex;
    gap: 10px;
    align-items: end;
    flex-wrap: wrap;
    padding: 9px 0;
    border-top: 1px solid var(--mod-border);
  }
  .entry > strong {
    align-self: center;
    min-width: 4rem;
  }
  .inline {
    padding: 0;
    border: 0;
    flex: 1 1 7rem;
    min-width: 0;
  }
  .inline:first-of-type {
    flex: 3 1 13rem;
  }
  .inline .line {
    display: grid;
    gap: 4px;
    margin: 0;
    grid-template-columns: minmax(0, 1fr);
  }
  .inline strong {
    color: var(--mod-muted);
    font-size: 0.75rem;
    text-transform: capitalize;
  }
  .inline .line > :is(input, select) {
    width: 100%;
  }
  [aria-invalid='true'] {
    border-color: var(--mod-negative-text);
  }
  .action-group button {
    padding-inline: 10px;
  }
  @container (max-width: 650px) {
    .entry > strong {
      flex: 1;
      order: -2;
    }
    .entry > .action-group {
      order: -1;
    }
    .inline:first-of-type {
      flex: 1 1 100%;
    }
  }
</style>
