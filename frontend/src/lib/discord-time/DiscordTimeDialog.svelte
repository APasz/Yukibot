<script lang="ts">
  import { getAbortSignal, tick, untrack } from 'svelte';
  import CalculatorDialog, { calculatorDebounceMs, restoreFocus } from '../CalculatorDialog.svelte';
  import FieldError from '../FieldError.svelte';
  import Icon from '../Icon.svelte';
  import Tabs from '../Tabs.svelte';
  import TimezoneInput from '../TimezoneInput.svelte';
  import { api, ApiError, readSignal, requireData, validatedData } from '../api';
  import { pause } from '../async';
  import { saveSettings } from '../user-settings-api';
  import type { SettingsSaved } from '../user-settings';
  import DatePicker from './DatePicker.svelte';
  import Formats from './Formats.svelte';
  import {
    dateText,
    durations,
    exactRequest,
    moveDay,
    wallTime,
    type Calculation,
    type Configuration,
    type ExactInput,
    type Preferences,
    type Result,
    type WallTime,
  } from './model';

  let { onclose, onSettingsSaved }: { onclose: () => void; onSettingsSaved?: SettingsSaved } =
    $props();

  const id = $props.id();
  const tabs = [
    { id: 'exact', label: 'Exact time', icon: 'calendar' },
    { id: 'relative', label: 'Duration', icon: 'timer' },
  ] as const;
  const initialDuration = '1h';
  const dayLabel = new Intl.DateTimeFormat(undefined, {
    timeZone: 'UTC',
    weekday: 'short',
    day: 'numeric',
    month: 'long',
    year: 'numeric',
  });

  let config = $state.raw<Configuration>();
  let profile = $derived(config?.profile);
  let mode = $state<Calculation['mode']>('exact');
  let zone = $state('');
  let rounding = $state<Preferences['rounding_unit']>();
  let exact = $state.raw<ExactInput>(0);
  let zoneAtEdit = '';
  let committed = $state(true);
  let finishingEdit = $state(false);
  let duration = $state<string>(initialDuration);
  let reference = $state('');
  let picker = $state<WallTime>();
  let editor = $state<HTMLInputElement>();
  let retries = $state(0);
  let busy = $state(false);
  let failure = $state.raw<unknown>();
  let saveFailure = $state.raw<unknown>();
  let latest = $state.raw<{ input: Calculation; data: Result }>();

  const requestMode = $derived(finishingEdit ? 'exact' : mode);
  let request = $derived.by((): Calculation | undefined => {
    if (!config) return;
    return requestMode === 'exact'
      ? exactRequest(exact, zone)
      : {
          mode: 'relative',
          timezone_name: zone,
          value: duration,
          rounding_unit: rounding,
          reference,
        };
  });
  const result = $derived(latest?.input === request && !finishingEdit ? latest?.data : undefined);
  const pinned = $derived(
    typeof exact === 'object'
      ? exact.keep === 'epoch'
      : typeof exact === 'number' || result?.input_kind === 'epoch',
  );
  const wall = $derived(result && wallTime(result.local_time));
  const invalid = $derived(
    failure instanceof ApiError && failure.status === 422 ? failure : undefined,
  );
  const zoneIssue = $derived(
    invalid?.issues.find((issue) => issue.path.at(-1) === 'timezone_name')?.message,
  );
  const timeIssue = $derived(zoneIssue ? undefined : invalid?.message);
  const pickerStart = $derived(
    wall ??
      (timeIssue && latest?.input.mode === 'exact' ? wallTime(latest.data.local_time) : undefined),
  );
  const inputText = $derived.by(() => {
    if (picker) return picker.clock;
    if (mode === 'relative') return duration;
    if (typeof exact === 'string') return exact;
    if (typeof exact === 'object' && exact.text) return exact.text;
    return latest?.input.mode === 'exact' ? dateText(wallTime(latest.data.local_time)) : '';
  });
  const isDefault = $derived(zone === profile?.values.timestamp.timezone_name);

  function reset() {
    if (!profile) return;
    const defaults = profile.values.timestamp;
    zone = defaults.timezone_name;
    rounding = defaults.rounding_unit;
    mode = 'exact';
    finishingEdit = false;
    picker = undefined;
    now();
    setDuration(initialDuration);
  }

  function now() {
    exact = Math.floor(Date.now() / 1000);
  }

  function setDuration(value: string) {
    duration = value;
    reference = new Date().toISOString();
  }

  function selectMode(next: Calculation['mode']) {
    if (mode === next) return;
    // Finish parsing a just-pasted zone before calculating the first duration.
    finishingEdit = next === 'relative' && typeof exact === 'string' && !result && !failure;
    picker = undefined;
    mode = next;
    if (mode === 'relative') setDuration(duration);
  }

  function edit(value: string, pasted: boolean) {
    if (mode === 'relative') {
      setDuration(value);
      return;
    }
    zoneAtEdit = zone;
    committed = pasted;
    if (picker) changeWall({ day: picker.day, clock: value });
    else exact = value;
  }

  function commit() {
    if (mode !== 'exact' || committed) return;
    committed = true;
    if (result?.input_kind === 'zoned') accept(result);
  }

  function accept(data: Result) {
    if (data.input_kind === 'zoned' && committed) {
      changeWall(wallTime(data.local_time));
      // A manual timezone change made while the lookup was pending takes precedence.
      if (zone !== zoneAtEdit) return;
      zone = data.timezone_name;
    } else if (request?.mode === 'exact') {
      if (picker && (typeof exact !== 'string' || latest?.input.timezone_name !== zone))
        picker = wallTime(data.local_time);
      if (typeof exact === 'object') {
        const resolvedZone = request.timezone_name;
        if (exact.keep === 'epoch') exact = data.epoch;
        else if (exact.zone !== zone) exact = dateText(wallTime(data.local_time));
        // Retain the instant in the original zone, even within a repeated hour.
        else if (!exact.text) exact = { ...exact, text: dateText(wallTime(data.local_time)) };
        if (resolvedZone !== zone) return;
      }
    }
    // Moving a parsed zone into its own control doesn't change the instant.
    if (request) latest = { input: request, data };
  }

  function changeWall(next: WallTime) {
    if (picker) picker = next;
    exact = next.clock.trim() ? dateText(next) : '';
  }

  function advance(minutes: number) {
    if (!result) return;
    const epoch = result.epoch + minutes * 60;
    exact = pinned ? epoch : { keep: 'wall', zone, epoch };
  }

  function advanceDay(day: string) {
    if (!wall || !day) return;
    const next = { ...wall, day };
    if (pinned) exact = { keep: 'epoch', zone, text: dateText(next) };
    else changeWall(next);
  }

  async function togglePicker() {
    if (!picker) {
      picker = pickerStart;
      if (picker && !result) changeWall(picker);
      return;
    }
    picker = undefined;
    await tick();
    editor?.focus();
    editor?.select();
  }

  async function configuration(signal?: AbortSignal) {
    return requireData(await api.GET('/api/discord-time/config', { signal: readSignal(signal) }));
  }

  $effect(() => {
    retries;
    const signal = getAbortSignal();
    const body = request;
    const previous = untrack(() => latest?.input);
    failure = undefined;
    if (body && body === previous) return;
    async function calculate() {
      try {
        if (!body) {
          const data = await configuration(signal);
          if (signal.aborted) return;
          config = data;
          reset();
          return;
        }
        if (
          body.mode === 'relative' ||
          (typeof exact === 'string' && !untrack(() => committed)) ||
          (previous && previous.timezone_name !== body.timezone_name)
        ) {
          await pause(calculatorDebounceMs, signal);
          if (signal.aborted) return;
        }
        const data = validatedData(
          await api.POST('/api/discord-time/calculate', { body, signal: readSignal(signal) }),
        );
        if (!signal.aborted && request === body) accept(data);
      } catch (error) {
        if (!signal.aborted && !finishingEdit) failure = error;
      } finally {
        if (!signal.aborted) finishingEdit = false;
      }
    }
    void calculate();
  });

  $effect(() => {
    if (!result?.next_midnight || mode !== 'exact') return;
    const delay = result.next_midnight * 1000 - Date.parse(result.reference);
    const timer = window.setTimeout(() => {
      // Refresh Today and Tomorrow without moving the selected instant.
      if (request) request = { ...request };
    }, delay);
    return () => clearTimeout(timer);
  });

  async function save(patch: Partial<Preferences>) {
    if (!profile || busy || saveFailure) return;
    const { values, revision } = profile;
    const focus = patch.timezone_name
      ? document.getElementById(id + '-zone')
      : document.activeElement;
    busy = true;
    try {
      const saved = await saveSettings(
        {
          revision,
          values: { ...values, timestamp: { ...values.timestamp, ...patch } },
        },
        onSettingsSaved,
      );
      profile = saved.profile;
      if (patch.timezone_name === zone) zone = saved.profile.values.timestamp.timezone_name;
    } catch (error) {
      saveFailure = error;
    } finally {
      busy = false;
    }
    if (!saveFailure) await restoreFocus(focus);
  }

  async function retry() {
    if (!saveFailure) {
      retries++;
      return;
    }
    busy = true;
    try {
      const fresh = await configuration();
      if (isDefault) zone = fresh.profile.values.timestamp.timezone_name;
      config = fresh;
      rounding = fresh.profile.values.timestamp.rounding_unit;
      saveFailure = undefined;
    } catch (error) {
      saveFailure = error;
    } finally {
      busy = false;
    }
  }
</script>

<CalculatorDialog
  title="Discord Time"
  icon="schedule"
  {onclose}
  {busy}
  reset={config && reset}
  failure={saveFailure ?? (invalid ? undefined : failure)}
  {retry}
  retryLabel={saveFailure ? 'Reload defaults' : 'Retry'}
>
  {#snippet status()}
    {#if result}
      {@const offset = 'UTC' + result.local_time.slice(19)}
      <span class="stamp" data-tooltip={result.timezone_name}>
        {result.timezone_code}{result.timezone_code !== offset && result.timezone_code !== 'UTC'
          ? ' · ' + offset
          : ''}
      </span>
    {/if}
  {/snippet}
  {#if config && profile && rounding}
    {@const selectedUnit = rounding}
    {@const locked = busy || !!saveFailure}
    {@const limit = config.max_input_length}
    {#snippet timeField()}
      <div class="field-cell">
        <label class="field-label" for={id + '-value'}>
          {picker ? 'Time' : mode === 'exact' ? 'Date & time' : 'From now'}
        </label>
        <div class="control-group">
          <input
            id={id + '-value'}
            bind:this={editor}
            value={inputText}
            autocomplete="off"
            spellcheck="false"
            placeholder={picker
              ? 'HH:MM'
              : mode === 'exact'
                ? 'DD/MM/YYYY HH:MM or epoch'
                : '1h 30m'}
            maxlength={picker ? limit - picker.day.length - 1 : limit}
            aria-invalid={!!timeIssue}
            aria-describedby={timeIssue ? id + '-error' : undefined}
            oninput={(event) =>
              edit(
                event.currentTarget.value,
                event instanceof InputEvent && event.inputType === 'insertFromPaste',
              )}
            onblur={commit}
            onkeydown={(event) => {
              if (event.key !== 'Enter' || event.isComposing) return;
              commit();
              if (picker && result) void togglePicker();
            }}
          />
          {#if timeIssue}<FieldError id={id + '-error'} message={timeIssue} />{/if}
          {#if !picker && mode === 'exact'}
            <button
              class="pick"
              aria-label="Choose a date"
              data-tooltip={timeIssue ? 'Choose a date from the last valid time' : 'Choose a date'}
              disabled={!pickerStart}
              onclick={togglePicker}><Icon name="calendar" /></button
            >
          {/if}
        </div>
      </div>
    {/snippet}
    {#snippet timezone()}
      <div class="field-cell timezone">
        <div class="field-heading">
          <label class="field-label" id={id + '-zone-label'} for={id + '-zone'}>Timezone</label>
          <button
            class="save"
            aria-label="Save timezone as default"
            data-tooltip={isDefault
              ? 'Saved timezone'
              : 'Save this timezone as your account default'}
            disabled={locked ||
              isDefault ||
              !result ||
              (result.input_kind === 'zoned' && !committed)}
            onclick={() => save({ timezone_name: zone })}
            >{#if isDefault}<Icon name="check" />Default{:else}<Icon name="save" />Save as default{/if}</button
          >
        </div>
        <TimezoneInput
          id={id + '-zone'}
          labelledby={id + '-zone-label'}
          bind:value={zone}
          error={zoneIssue}
        />
      </div>
    {/snippet}
    <div class="calculator validated-fields">
      <Tabs {id} {tabs} active={mode} onselect={selectMode} label="Time input" />
      <div role="tabpanel" id={`${id}-${mode}-panel`} aria-labelledby={`${id}-${mode}-tab`}>
        {#if picker && latest}
          <div class="field-grid picker">
            <DatePicker
              selected={picker.day}
              today={latest.data.reference_date}
              onselect={(day) => picker && changeWall({ day, clock: picker.clock })}
            />
            <div class="picker-controls">
              <strong>{dayLabel.format(Date.parse(picker.day))}</strong>
              {@render timeField()}
              <div class="action-group">
                {#each [-60, -15, 15, 60] as minutes}
                  <button disabled={!result} onclick={() => advance(minutes)}
                    >{minutes > 0 ? '+' : '−'}{Math.abs(minutes) === 60 ? '1 h' : '15 m'}</button
                  >
                {/each}
              </div>
              {@render timezone()}
              <button class="primary done" disabled={!result} onclick={togglePicker}
                ><Icon name="check" />Done</button
              >
            </div>
          </div>
        {:else}
          <div class="field-grid entry" class:relative={mode === 'relative'}>
            {@render timeField()}
            {#if mode === 'relative'}
              <label class="field-cell">
                <span class="field-label">Round to nearest</span>
                <select
                  disabled={locked}
                  bind:value={
                    () => selectedUnit,
                    (unit: Preferences['rounding_unit']) => {
                      rounding = unit;
                      void save({ rounding_unit: unit });
                    }
                  }
                >
                  {#each Object.entries(config.rounding_units) as [key, name]}
                    <option value={key}>{name}</option>
                  {/each}
                </select>
              </label>
            {/if}
            {@render timezone()}
          </div>
          <div class="action-group" class:durations={mode === 'relative'}>
            {#if mode === 'exact'}
              <button onclick={now}>Now</button>
              <button disabled={!result} onclick={() => advance(60)}>+1 hour</button>
              {@const tomorrow = wall && moveDay(wall.day, 1)}
              <button disabled={!tomorrow} onclick={() => tomorrow && advanceDay(tomorrow)}
                >+1 day</button
              >
              <button
                disabled={!result}
                onclick={() =>
                  result && changeWall({ day: moveDay(result.reference_date, 1), clock: '09:00' })}
                >Tomorrow 09:00</button
              >
            {:else}
              {#each durations as preset}
                <button
                  aria-pressed={duration === preset.value}
                  onclick={() => setDuration(preset.value)}>{preset.label}</button
                >
              {/each}
            {/if}
          </div>
        {/if}
      </div>
      <Formats
        formats={config.formats}
        latest={latest?.data}
        current={!!result}
        preferences={profile.values.timestamp}
        use24Hour={profile.values.web_chat.use_24_hour_time}
        busy={locked}
        onstar={(starred) => save({ starred })}
      />
    </div>
  {:else if !failure}
    <div class="notice" role="status"><Icon name="spinner" spin /> Loading formats…</div>
  {/if}
</CalculatorDialog>

<style>
  .stamp {
    display: flex;
    align-items: center;
    gap: 7px;
    padding-inline: var(--panel-padding);
    font-size: 0.75rem;
    color: var(--mod-muted);
  }
  .stamp::before {
    content: '';
    width: 6px;
    height: 6px;
    background: var(--mod-positive);
  }
  .calculator {
    container-type: inline-size;
    font-variant-numeric: tabular-nums;
  }
  .calculator :global(.tabs) {
    border-width: 0 0 1px;
    border-color: var(--mod-border);
  }
  .entry {
    grid-template-columns: repeat(2, minmax(0, 1fr));
  }
  .relative {
    grid-template-columns: 1fr 1fr 1.45fr;
  }
  .field-cell {
    grid-template-rows: auto 1fr;
    align-content: stretch;
  }
  .field-cell > :is(input, select),
  .field-cell .control-group > input {
    font-size: 1.05rem;
    font-weight: 500;
    min-height: 43px;
  }
  .field-cell select {
    font-size: 0.875rem;
  }
  .pick,
  .save {
    border: 0;
    background: transparent;
    color: var(--mod-muted);
    outline-offset: -2px;
  }
  .pick {
    width: 44px;
  }
  .timezone .field-heading {
    padding-block: 0;
    padding-right: 0;
    align-items: center;
    justify-content: space-between;
  }
  .save {
    min-height: 28px;
    padding: 4px 12px;
    gap: 4px;
    color: var(--mod-accent-text);
    font-size: 0.72rem;
    font-weight: 600;
  }
  .save:disabled {
    color: var(--mod-muted);
    opacity: 0.85;
  }
  .save :global(.icon) {
    width: 13px;
    height: 13px;
  }
  .action-group {
    border-width: 1px 0 0;
    border-color: var(--mod-border);
  }
  .action-group button {
    flex: 1;
    padding: 6px;
    color: var(--mod-accent-text);
  }
  .action-group button[aria-pressed='true'] {
    background: var(--mod-accent-wash);
    box-shadow: inset 0 2px var(--mod-accent);
  }
  .picker {
    grid-template-columns: 1.15fr 1fr;
  }
  .picker-controls {
    display: grid;
    grid-template-rows: 45px 1fr auto 1fr auto;
    background: var(--mod-card);
  }
  .picker-controls strong {
    display: flex;
    align-items: center;
    background: var(--mod-card-2);
    padding-inline: var(--panel-padding);
    color: var(--mod-accent-text);
    border-bottom: 1px solid var(--mod-border);
    font-size: 0.8rem;
  }
  .picker-controls .field-cell {
    align-content: center;
    grid-template-rows: auto auto;
  }
  .picker-controls .field-cell .control-group > input {
    font-size: 1.4rem;
  }
  .picker-controls .timezone {
    border-top: 1px solid var(--mod-border);
  }
  .done {
    border-width: 1px 0 0;
    color: var(--mod-accent-text);
  }
  @container (max-width: 550px) {
    .durations {
      display: grid;
      grid-template-columns: repeat(3, minmax(0, 1fr));
    }
    .durations button:nth-child(3n + 1) {
      border-inline-start: 0;
    }
    .durations button:nth-child(n + 4) {
      border-top: 1px solid var(--mod-border);
    }
    .entry,
    .picker {
      grid-template-columns: 1fr;
    }
    .relative {
      grid-template-columns: 1fr 1fr;
    }
    .relative .timezone {
      grid-column: 1/-1;
    }
    .action-group button {
      padding-inline: 3px;
      font-size: 0.71rem;
    }
    .field-cell > .field-label {
      padding-inline: 10px;
    }
  }
  @container (max-width: 475px) {
    .stamp {
      display: none;
    }
  }
</style>
