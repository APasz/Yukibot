<script lang="ts">
  import ErrorToast from '../notifications/ErrorToast.svelte';
  import { untrack } from 'svelte';
  import { api } from '../api';
  import { path, result, type Clock, type Schema } from './model';
  import EditStatus from './EditStatus.svelte';
  import Field from './Field.svelte';
  import { fieldErrors } from './validation.svelte';
  import Icon from '../Icon.svelte';
  type Entry = Schema['NodeRestartScheduleEntry'];
  type Change = Schema['ScheduleChange'];
  let {
    name,
    clock,
    entry,
    options,
    online,
  }: {
    name: string;
    clock: Clock;
    entry: Entry;
    options: Schema['MonitorRestarts'];
    online: boolean;
  } = $props();
  const errors = fieldErrors();
  let form: HTMLFormElement;
  const weekdays = ['Monday', 'Tuesday', 'Wednesday', 'Thursday', 'Friday', 'Saturday', 'Sunday'];
  const labels = { bot: 'Bot', voice: 'Voice', system: 'System' };
  const local = Intl.DateTimeFormat().resolvedOptions().timeZone;
  const zones = $derived({ ...options.timezones, [local]: 'Local · ' + local });
  let current = $state.raw<Entry | null>(null);
  let days = $state(0),
    hours = $state(0),
    minutes = $state(0),
    weekday = $state(0);
  let anchorHour = $state(0);
  let anchorMinute = $state(0);
  let timezone = $state(local);
  const period = $derived(!clock.use24Hour && anchorHour >= 12 ? 12 : 0);
  const twoDigits = (value: number) => String(value).padStart(2, '0');
  let saving = $state(false);
  const draft = $derived({
    interval_minutes: days * 1440 + hours * 60 + minutes,
    weekday,
    time: twoDigits(anchorHour) + ':' + twoDigits(anchorMinute),
    timezone,
  });
  let saved = $state.raw<typeof draft | null>(null);
  const dirty = $derived(
    saved !== null &&
      (draft.interval_minutes !== saved.interval_minutes ||
        draft.weekday !== saved.weekday ||
        draft.time !== saved.time ||
        draft.timezone !== saved.timezone),
  );
  let error = $state('');
  let status = $state<'' | 'Saved' | 'Enabled' | 'Skipped'>('');
  function apply(value: Entry) {
    errors.clear();
    current = value;
    days = Math.floor(value.interval_minutes / 1440);
    hours = Math.floor((value.interval_minutes % 1440) / 60);
    minutes = value.interval_minutes % 60;
    const anchor = value.anchor_timestamp ?? value.next_restart_timestamp;
    const date = anchor ? new Date(anchor * 1000) : new Date();
    weekday = (date.getDay() + 6) % 7;
    anchorHour = date.getHours();
    anchorMinute = date.getMinutes();
    timezone = local;
    saved = untrack(() => draft);
  }
  $effect(() => {
    if (untrack(() => dirty)) current = entry;
    else apply(entry);
    error = status = '';
  });
  async function change(action: Change['action']) {
    if (!online || saving) return;
    error = status = '';
    if (action === 'save' && !errors.validate(form)) return;
    const { interval_minutes } = draft;
    if (
      action === 'save' &&
      (interval_minutes < options.min_minutes || interval_minutes > options.max_minutes)
    ) {
      errors.set(
        'days',
        'Choose an interval between ' +
          options.min_minutes / 60 +
          ' and ' +
          options.max_minutes / 60 +
          ' hours.',
      );
      void errors.focus(form);
      return;
    }
    const enabling = action === 'save' && !current?.enabled;
    saving = true;
    try {
      const updated = result(
        await api.POST('/api/monitor/{node_name}/schedules', {
          params: path(name),
          body: {
            target: entry.target,
            action,
            plan: action === 'save' ? draft : null,
          },
        }),
      );
      const schedule = updated.schedules.find((s) => s.target === entry.target);
      if (!schedule) throw new Error('Missing updated restart schedule.');
      if (action === 'skip' && dirty) current = schedule;
      else apply(schedule);
      if (action === 'skip') status = 'Skipped';
      if (action === 'save') status = enabling ? 'Enabled' : 'Saved';
    } catch (cause) {
      error = errors.report(form, cause);
    } finally {
      saving = false;
    }
  }
</script>

<svelte:window
  onbeforeunload={(event) => {
    if (dirty) event.preventDefault();
  }}
/>
<form
  bind:this={form}
  novalidate
  class="panel editor"
  onsubmit={(event) => {
    event.preventDefault();
    if (current?.enabled && dirty) void change('save');
  }}
>
  <div class="panel-heading">
    <h2>{labels[entry.target]} schedule</h2>
    <EditStatus {dirty} message={status === 'Skipped' ? '' : status} />
    <div class="panel-actions action-group">
      <button
        type="button"
        disabled={!dirty || saving}
        onclick={() => {
          if (current) apply(current);
          error = status = '';
        }}>Discard</button
      >
      {#if current?.enabled}
        <button type="button" disabled={!online || saving} onclick={() => change('skip')}
          >Skip next</button
        >
        <button
          type="button"
          class="danger"
          disabled={!online || saving}
          onclick={() => change('disable')}>Disable</button
        >
        <button class="primary" disabled={!online || saving || !dirty}
          ><Icon name="save" />Save</button
        >
      {:else if current}
        <button
          type="button"
          class="primary"
          disabled={!online || saving}
          onclick={() => change('save')}><Icon name="power" />Enable schedule</button
        >
      {/if}
    </div>
  </div>
  {#if current}
    <div class="row schedule-status" role="status">
      <b
        >{current.enabled
          ? 'Next restart · ' + clock.timestamp(current.next_restart_timestamp)
          : 'Disabled'}</b
      >
      {#if current.last_triggered_timestamp}<span
          >Last triggered · {clock.timestamp(current.last_triggered_timestamp)}</span
        >{/if}
      {#if current.skipped_through_timestamp}<span
          >Skipped through · {clock.timestamp(current.skipped_through_timestamp)}</span
        >{/if}
      {#if status === 'Skipped'}<span class="result">Next restart skipped</span>{/if}
    </div>
    {#if current.next_restart_timestamp}
      {@const next = current.next_restart_timestamp}
      <div class="zones">
        {#each Object.entries(options.timezones) as [zone, label]}
          <div>
            <span>{label}</span><time>{clock.inZone(next, zone)}</time>
          </div>
        {/each}
      </div>
    {/if}
  {/if}
  <fieldset disabled={!online || saving}>
    <legend class="sr-only">Interval and anchor</legend>
    <div class="field-grid" class:twelve-hour={!clock.use24Hour}>
      <Field label="Days" {...errors.field('days')}>
        {#snippet children(control)}
          <input {...control} type="number" min="0" required bind:value={days} />
        {/snippet}
      </Field>
      <Field label="Hours" {...errors.field('hours', 'days')}>
        {#snippet children(control)}
          <input {...control} type="number" min="0" max="23" required bind:value={hours} />
        {/snippet}
      </Field>
      <Field label="Minutes" {...errors.field('minutes', 'days')}>
        {#snippet children(control)}
          <input {...control} type="number" min="0" max="59" required bind:value={minutes} />
        {/snippet}
      </Field>
      <label class="field-cell"
        ><span class="field-label">Anchor day</span><select
          oninput={() => errors.clearField('time')}
          bind:value={weekday}
          >{#each weekdays as day, i}<option value={i}>{day}</option>{/each}</select
        ></label
      >
      <Field label="Anchor time" {...errors.field('time')}>
        {#snippet children(control)}
          <div class="control-group anchor-time">
            <select {...control} aria-label="Anchor hour" bind:value={anchorHour}>
              {#each Array(clock.use24Hour ? 24 : 12) as _, hour}
                <option value={hour + period}
                  >{clock.use24Hour ? twoDigits(hour) : hour || 12}</option
                >
              {/each}
            </select>
            <span aria-hidden="true">:</span>
            <select aria-label="Anchor minute" oninput={control.oninput} bind:value={anchorMinute}>
              {#each Array(60) as _, minute}
                <option value={minute}>{twoDigits(minute)}</option>
              {/each}
            </select>
            {#if !clock.use24Hour}
              <select
                aria-label="Anchor AM or PM"
                value={period}
                oninput={control.oninput}
                onchange={(event) =>
                  (anchorHour = (anchorHour % 12) + Number(event.currentTarget.value))}
              >
                <option value={0}>AM</option>
                <option value={12}>PM</option>
              </select>
            {/if}
          </div>
        {/snippet}
      </Field>
      <Field label="Time zone" {...errors.field('timezone', 'time')}>
        {#snippet children(control)}
          <select {...control} bind:value={timezone}
            >{#each Object.entries(zones) as [key, label]}<option value={key}>{label}</option
              >{/each}</select
          >
        {/snippet}
      </Field>
    </div>
  </fieldset>
  {#if error}<ErrorToast title="Schedule" message={error} />{/if}
</form>

<style>
  .anchor-time {
    align-items: center;
    gap: 4px;
    padding-inline: 4px;
  }
  .anchor-time select {
    flex: 0 1 3.5rem;
    background: transparent;
    padding-inline: 6px 0;
    font-weight: inherit;
  }
  .anchor-time select:hover:enabled {
    background: var(--mod-accent-wash);
  }
  .anchor-time select:focus-visible {
    outline: 2px solid var(--mod-accent);
  }
  .schedule-status {
    border-top: 0;
    border-bottom: 1px solid var(--mod-border);
    row-gap: 3px;
  }
  .schedule-status .result {
    margin-inline-start: auto;
  }
  .zones {
    display: grid;
    grid-template-columns: repeat(2, minmax(0, 1fr));
    gap: 1px;
    background: color-mix(in srgb, var(--mod-border) 50%, var(--mod-card));
    border-bottom: 1px solid var(--mod-border);
  }
  .zones > div {
    display: grid;
    padding: 8px 14px;
    background: var(--mod-card);
    font-size: 0.8rem;
  }
  .zones span {
    color: var(--mod-muted);
    font-size: 0.75rem;
  }
  @media (max-width: 380px) {
    .panel-actions button {
      padding-inline: 8px;
    }
    .panel-actions .primary :global(.icon) {
      display: none;
    }
  }
  @media (min-width: 320px) and (max-width: 759px) {
    .field-grid {
      grid-template-columns: repeat(6, minmax(0, 1fr));
    }
    .field-grid > :global(.field-cell) {
      grid-column: span 2;
    }
    .field-grid > :global(.field-cell:nth-child(n + 4)) {
      grid-column: span 3;
    }
    .field-grid > :global(.field-cell:last-child) {
      grid-column: 1 / -1;
    }
  }
  @media (min-width: 320px) and (max-width: 440px) {
    .field-grid.twelve-hour > :global(.field-cell:nth-child(n + 4)) {
      grid-column: 1 / -1;
    }
  }
  @media (min-width: 760px) {
    .zones {
      grid-template-columns: repeat(4, minmax(0, 1fr));
    }
    .field-grid {
      grid-template-columns: repeat(3, minmax(0, 1fr));
    }
  }
</style>
