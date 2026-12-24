<script lang="ts">
  import { onMount, tick } from 'svelte';
  import Icon from '../Icon.svelte';
  import { monthDays, moveDay, moveMonth } from './model';

  let {
    selected,
    today,
    onselect,
  }: {
    selected: string;
    today: string;
    onselect: (day: string) => void;
  } = $props();

  const month = new Intl.DateTimeFormat(undefined, {
    month: 'long',
    year: 'numeric',
    timeZone: 'UTC',
  });
  const fullDate = new Intl.DateTimeFormat(undefined, { dateStyle: 'full', timeZone: 'UTC' });
  const id = $props.id();
  let cursor = $derived(selected);
  const visibleMonth = $derived(cursor.slice(0, 7));
  const days = $derived(monthDays(visibleMonth));
  const previous = $derived(moveMonth(cursor, -1));
  const next = $derived(moveMonth(cursor, 1));

  function focusDay() {
    document.getElementById(`${id}-${cursor}`)?.focus();
  }

  onMount(focusDay);

  function choose(day: string) {
    cursor = day;
    onselect(day);
  }

  async function navigate(event: KeyboardEvent) {
    let day: string;
    switch (event.key) {
      case 'ArrowLeft':
        day = moveDay(cursor, -1);
        break;
      case 'ArrowRight':
        day = moveDay(cursor, 1);
        break;
      case 'ArrowUp':
        day = moveDay(cursor, -7);
        break;
      case 'ArrowDown':
        day = moveDay(cursor, 7);
        break;
      case 'PageUp':
        day = previous;
        break;
      case 'PageDown':
        day = next;
        break;
      default:
        return;
    }
    event.preventDefault();
    if (!day) return;
    cursor = day;
    await tick();
    focusDay();
  }
</script>

<div class="calendar" role="group" aria-label="Calendar">
  <div class="month">
    <button aria-label="Previous month" disabled={!previous} onclick={() => (cursor = previous)}
      ><Icon name="right" /></button
    >
    <strong aria-live="polite">{month.format(Date.parse(visibleMonth))}</strong>
    <button aria-label="Next month" disabled={!next} onclick={() => (cursor = next)}
      ><Icon name="right" /></button
    >
  </div>
  <div class="days">
    {#each ['Mo', 'Tu', 'We', 'Th', 'Fr', 'Sa', 'Su'] as weekday}
      <span aria-hidden="true">{weekday}</span>
    {/each}
    {#each days as day, index (day || index)}
      {#if day}
        <button
          id={`${id}-${day}`}
          aria-label={fullDate.format(Date.parse(day))}
          aria-current={day === today ? 'date' : undefined}
          aria-pressed={day === selected}
          class:outside={!day.startsWith(visibleMonth)}
          tabindex={day === cursor ? 0 : -1}
          onkeydown={navigate}
          onclick={() => choose(day)}>{Number(day.slice(-2))}</button
        >
      {:else}
        <span></span>
      {/if}
    {/each}
  </div>
  <div class="action-group">
    <button onclick={() => choose(today)}>Today</button>
    <button onclick={() => choose(moveDay(today, 1))}>Tomorrow</button>
  </div>
</div>

<style>
  .calendar {
    display: grid;
    grid-template-rows: auto 1fr auto;
    background: var(--mod-card);
    text-align: center;
    font-size: 0.8rem;
  }
  .month {
    display: grid;
    grid-template-columns: 44px 1fr 44px;
    align-items: center;
    background: var(--mod-card-2);
    border-bottom: 1px solid var(--mod-border);
  }
  .month button:first-child :global(.icon) {
    transform: rotate(180deg);
  }
  button {
    border: 0;
    padding: 0;
    background: transparent;
    outline-offset: -2px;
  }
  .month button {
    min-height: 44px;
  }
  .days {
    display: grid;
    grid-template-columns: repeat(7, 1fr);
    padding: 8px;
  }
  .days span {
    align-self: center;
    font-size: 0.72rem;
    font-weight: 600;
    color: var(--mod-muted);
  }
  .days button {
    position: relative;
    min-height: 35px;
    font-weight: 500;
  }
  .outside {
    color: var(--mod-muted);
  }
  .days [aria-current]::after {
    content: '';
    position: absolute;
    bottom: 2px;
    width: 5px;
    height: 3px;
    background: var(--mod-accent);
  }
  .days [aria-pressed='true'] {
    background: var(--mod-accent-surface);
    box-shadow: inset 0 0 0 1px var(--mod-accent);
    color: var(--mod-accent-text);
    font-weight: 700;
  }
  .action-group {
    border-width: 1px 0 0;
    border-color: var(--mod-border);
  }
  .action-group button {
    flex: 1;
    color: var(--mod-accent-text);
  }
</style>
