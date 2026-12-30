<script lang="ts" module>
  const REVEAL_MS = 5000;
  const REVEAL_SWEEP_MS = 440;
</script>

<script lang="ts">
  import { getAbortSignal } from 'svelte';
  import MaskArt from '../MaskArt.svelte';
  import type { HiddenValueStyle } from '../user-settings';
  import Icon from '../Icon.svelte';
  import type { Privacy, Reveal, RevealSetting, Setting } from './settings';

  let {
    item,
    privacy,
    reveal,
    active,
    hiddenValueStyle,
  }: {
    item: Setting;
    privacy: Privacy;
    reveal?: RevealSetting;
    active: boolean;
    hiddenValueStyle: HiddenValueStyle;
  } = $props();

  const secret = $derived(privacy === 'Secret');
  const permitted = $derived(item.value_is_hidden && item.can_reveal_hidden_text);
  let result = $state.raw<Reveal>();
  const showing = $derived(result !== undefined);
  let art: ReturnType<typeof MaskArt>;

  function hide() {
    result = undefined;
  }

  function toggle(event: MouseEvent & { currentTarget: HTMLButtonElement }) {
    if (showing) {
      const selection = window.getSelection();
      if (
        event.detail &&
        selection &&
        !selection.isCollapsed &&
        event.currentTarget.contains(selection.anchorNode)
      )
        return;
      return hide();
    }
    // Focus also closes any other open mask, including on touch browsers.
    event.currentTarget.focus({ preventScroll: true });
    result = { status: 'loading' };
  }

  $effect(() => {
    if (!showing) return;
    if (!active || !permitted || !reveal) return hide();
    const signal = getAbortSignal();
    window.addEventListener('blur', hide, { signal });
    document.addEventListener('visibilitychange', hide, { signal });
    void reveal(item.key, signal).then((response) => {
      if (!signal.aborted) result = response;
    });
  });

  $effect(() => {
    if (!result || result.status === 'loading') return;
    const timer = window.setTimeout(hide, REVEAL_MS);
    return () => window.clearTimeout(timer);
  });
</script>

<button
  type="button"
  class="mask"
  disabled={!active || !permitted || !reveal}
  aria-label={permitted
    ? (showing ? 'Hide saved value for ' : 'Reveal saved value for ') + item.label
    : item.label + ' · ' + privacy + ' · Reveal unavailable'}
  aria-pressed={showing}
  style:--scan-time={REVEAL_SWEEP_MS + 'ms'}
  style:--reveal-time={REVEAL_MS + 'ms'}
  onclick={toggle}
  onblur={hide}
  onkeydown={(event) => {
    if (event.key === 'Escape') hide();
  }}
  onpointerenter={() => art.scan()}
  onfocus={() => art.scan()}
>
  {#if result}
    <span class="result" role="status" class:failed={result.status === 'failed'}>
      {#if result.status === 'failed'}{result.message}
      {:else if result.status === 'loading'}Loading…
      {:else}<code>{result.value || 'Blank'}</code>{/if}
    </span>
  {/if}
  <MaskArt
    bind:this={art}
    glyphStyle={hiddenValueStyle}
    {secret}
    {active}
    reveal={result?.status}
  />
  <span class="action" aria-hidden="true">
    <Icon name={!permitted ? 'lock' : showing ? 'eye-off' : 'eye'} />
    {#if result?.status === 'revealed'}
      <svg class="timer" viewBox="0 0 26 26">
        <circle cx="13" cy="13" r="11.5" pathLength="1" />
      </svg>
    {/if}
  </span>
</button>

<style>
  button.mask {
    --focus-outline-offset: -2px;
    display: flex;
    position: relative;
    width: 100%;
    padding: 0;
    gap: 2px;
    justify-content: flex-end;
    background: transparent;
    color: var(--mod-muted);
    font-weight: 500;
    white-space: normal;
    border: 0;
  }
  .mask:disabled {
    opacity: 1;
  }
  .mask:enabled:is(:hover, :focus-visible) {
    color: var(--mod-text);
  }
  .mask > :global(.art) {
    position: absolute;
    left: 0;
    width: min(156px, 100% - 26px);
  }
  .action {
    display: grid;
    place-items: center;
    width: 24px;
    flex: none;
    position: relative;
  }
  .timer {
    position: absolute;
    width: 25px;
    height: 25px;
    fill: none;
    stroke: currentColor;
    transform: rotate(-90deg);
    stroke-dasharray: 1;
  }
  .result {
    color: var(--mod-text);
    text-align: center;
    flex: 1;
    min-width: 0;
    overflow-wrap: anywhere;
    padding: 3px;
    position: relative;
    z-index: 1;
  }
  .mask[aria-pressed='true'] > :global(.art) {
    width: calc(100% - 26px);
    height: calc(100% - 10px);
  }
  code {
    display: block;
    user-select: text;
    white-space: pre-wrap;
  }
  .failed {
    color: var(--mod-negative-text);
  }
  @media (prefers-reduced-motion: no-preference) {
    .timer {
      animation: countdown var(--reveal-time) linear forwards;
    }
    .result code {
      clip-path: inset(0 0 0 0);
      transition: clip-path var(--scan-time) ease-in-out;
      @starting-style {
        clip-path: inset(0 100% 0 0);
      }
    }
  }
  @keyframes countdown {
    to {
      stroke-dashoffset: 1;
    }
  }
</style>
