<script lang="ts">
  import CalculatorClipboard from '../CalculatorClipboard.svelte';
  import { pinnedFirst, togglePin } from '../comparisons';
  import Icon from '../Icon.svelte';
  import { discordClock } from '../time';
  import {
    discordCode,
    wallMilliseconds,
    type Configuration,
    type Preferences,
    type Result,
    type Style,
  } from './model';

  let {
    formats,
    latest,
    current,
    preferences,
    use24Hour,
    busy,
    onstar,
  }: {
    formats: Configuration['formats'];
    latest?: Result;
    current: boolean;
    preferences: Preferences;
    use24Hour: boolean;
    busy: boolean;
    onstar: (starred: Style[]) => void;
  } = $props();

  const id = $props.id();
  const starred = $derived(preferences.starred);
  const ordered = $derived(pinnedFirst(formats, starred, (format) => format.style));
  const result = $derived(current ? latest : undefined);
  const clock = $derived(discordClock(use24Hour, undefined, 'UTC'));
  let visible = $state(!document.hidden);
  let now = $state(Date.now());
  const relative = $derived(latest ? clock.timestamp(latest.epoch * 1000, 'R', now) : '');
  const local = $derived(latest && wallMilliseconds(latest.local_time));
  let clipboard = $state<CalculatorClipboard>();

  $effect(() => {
    if (!visible || !result) return;
    now = Date.now();
    const timer = window.setInterval(() => (now = Date.now()), 1000);
    return () => clearInterval(timer);
  });
</script>

<svelte:document onvisibilitychange={() => (visible = !document.hidden)} />

<div class="formats" role="group" aria-label="Timestamp formats">
  <div class="heading">
    <span>Format</span>
    <span>Preview</span>
    <span class="code-label">Discord code</span>
  </div>
  <CalculatorClipboard bind:this={clipboard} {result} label="Discord code" />
  {#each ordered as { style, label } (style)}
    {@const active = starred.includes(style)}
    {@const primary = style === (starred[0] ?? preferences.style)}
    {@const preview =
      local === undefined ? '' : style === 'R' ? relative : clock.timestamp(local, style)}
    {@const code = latest && discordCode(latest.tokens, style)}
    {@const copied = clipboard?.copied(style)}
    {@const action = active ? 'Remove star' : 'Star format'}
    <div class="row" class:active class:primary>
      <button
        class="preference"
        aria-label={'Star ' + label}
        data-tooltip={primary
          ? action + ' · Current /misc time default'
          : !starred.length
            ? 'Star to set the /misc time default'
            : action}
        aria-pressed={active}
        disabled={busy}
        onclick={() => onstar(togglePin(starred, style, 'last'))}
      >
        <strong>{style}</strong>
        <span>{label}</span>
        <Icon name="star" />
      </button>
      <button
        class="copy"
        class:copied
        aria-label={`Copy ${label}`}
        aria-describedby={`${id}-${style}`}
        data-tooltip={current ? code : undefined}
        disabled={!current || !code}
        onclick={() => code && clipboard?.copy(style, code)}
      >
        <span id={`${id}-${style}`} data-reserve={current ? undefined : preview}
          >{current ? preview : ''}</span
        >
        <code data-reserve={current ? undefined : code}>{current ? code : ''}</code>
        <Icon name={copied ? 'check' : 'copy'} />
      </button>
    </div>
  {/each}
</div>

<style>
  .formats {
    --format: 32%;
    --code: 11.75rem;
    --inset: var(--panel-padding);
    --icon: 42px;
    --letter: 44px;
    --gap: 10px;
    font-size: 0.8rem;
  }
  .heading,
  .row {
    display: grid;
    grid-template-columns: var(--format) minmax(0, 1fr);
    align-items: stretch;
    border-top: 1px solid var(--mod-border);
  }
  .heading {
    grid-template-columns: var(--format) 1fr var(--code);
    min-height: 35px;
    align-items: center;
    font-size: 0.75rem;
    font-weight: 600;
    color: var(--mod-muted);
    background: var(--mod-card-2);
  }
  .heading > span:first-child {
    padding-left: var(--inset);
  }
  .row button {
    display: grid;
    text-align: left;
    justify-content: stretch;
    align-items: center;
    min-width: 0;
    min-height: 43px;
    padding: 0;
    gap: 0;
    border: 0;
    background: transparent;
    font-size: inherit;
    white-space: normal;
    outline-offset: -2px;
  }
  .row button:enabled:hover {
    background: var(--mod-accent-wash);
  }
  .row span {
    padding: 6px 5px 6px 0;
    overflow-wrap: anywhere;
  }
  /* Preserve line breaks without exposing a stale code while editing. */
  [data-reserve] {
    position: relative;
  }
  [data-reserve]::before {
    content: attr(data-reserve);
    visibility: hidden;
  }
  [data-reserve]::after {
    content: '—';
    position: absolute;
    left: 0;
    top: 50%;
    transform: translateY(-50%);
  }
  .preference {
    grid-template-columns: var(--letter) 1fr 34px;
  }
  .preference span {
    padding-left: var(--gap);
  }
  strong {
    align-self: stretch;
    display: grid;
    place-items: center;
    background: var(--mod-card-2);
    font: 700 0.9rem monospace;
  }
  .row :global(svg),
  strong,
  code {
    color: var(--mod-muted);
  }
  .row :global(svg) {
    justify-self: center;
  }
  .preference :global(svg) {
    width: 14px;
    height: 14px;
  }
  .copy {
    grid-template-columns: minmax(0, 1fr) calc(var(--code) - var(--icon)) var(--icon);
    font-weight: 500;
  }
  code {
    font-size: 0.75rem;
    overflow-wrap: anywhere;
  }
  .active {
    background: var(--mod-accent-wash);
  }
  .active strong {
    background: var(--mod-accent-surface);
  }
  .primary strong {
    box-shadow: inset 3px 0 var(--mod-accent);
  }
  .active button,
  .active strong,
  .row button:hover:enabled :global(svg),
  .active .preference :global(svg) {
    color: var(--mod-accent-text);
  }
  .active .preference :global(svg) {
    fill: currentColor;
  }
  .row .copied :global(svg) {
    color: var(--mod-positive);
  }
  @container (max-width: 580px) {
    .formats {
      --format: 40%;
      --letter: 30px;
      --gap: 6px;
      --icon: 34px;
      font-size: 0.75rem;
    }
    .heading {
      grid-template-columns: var(--format) 1fr;
    }
    .code-label,
    code {
      display: none;
    }
    .copy {
      grid-template-columns: 1fr var(--icon);
    }
    .preference {
      grid-template-columns: var(--letter) 1fr 24px;
    }
  }
  @container (max-width: 400px) {
    .formats {
      --inset: 10px;
      --gap: 5px;
      --letter: 26px;
    }
    .preference {
      grid-template-columns: var(--letter) 1fr;
    }
    .row span {
      padding-block: 8px;
    }
    .preference :global(svg) {
      grid-column: 1;
      grid-row: 1;
      align-self: end;
      margin: 0 0 3px 3px;
      width: 10px;
      height: 10px;
      z-index: 1;
    }
    .preference strong {
      grid-column: 1;
      grid-row: 1;
    }
  }
</style>
