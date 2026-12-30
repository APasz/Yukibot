<script lang="ts" module>
  const SCAN_MS = 2600;
  const INTERVAL_MS = 7400;
  const FIRST_SCAN_MS = 150;
  const PITCH = 9.5;
</script>

<script lang="ts">
  import { prefersReducedMotion } from 'svelte/motion';
  import { glyphs, groupSize, hiddenPatterns } from './hidden-glyphs';
  import type { HiddenValueStyle } from './user-settings';
  import type { Reveal } from './workspace/settings';

  let {
    glyphStyle,
    active = true,
    secret = false,
    reveal,
  }: {
    glyphStyle: HiddenValueStyle;
    active?: boolean;
    secret?: boolean;
    reveal?: Reveal['status'];
  } = $props();

  const showing = $derived(reveal !== undefined);
  let pattern = $derived.by(() => {
    if (secret) return;
    const sequence = hiddenPatterns();
    return { sequence, current: sequence.next().value, next: sequence.next().value };
  });
  let scanned = $state(false);
  let scanning = $state(false);
  let visible = $state(!document.hidden);
  let inView = $state(true);
  const moving = $derived(active && visible && !showing && !prefersReducedMotion.current);

  function observeVisibility(art: SVGSVGElement) {
    const observer = new IntersectionObserver((entries) => {
      for (const entry of entries) inView = entry.isIntersecting;
    });
    observer.observe(art);
    return () => observer.disconnect();
  }

  export function scan() {
    if (moving) scanning = true;
  }

  export function preview() {
    if (prefersReducedMotion.current) finishScan();
    else scan();
  }

  $effect(() => {
    if (!moving || !inView) {
      scanning = false;
      return;
    }
    if (scanning) return;
    const delay = scanned ? INTERVAL_MS - SCAN_MS : secret ? INTERVAL_MS / 2 : FIRST_SCAN_MS;
    const timer = window.setTimeout(scan, delay);
    return () => window.clearTimeout(timer);
  });

  function finishScan() {
    if (pattern) {
      const { sequence, next } = pattern;
      pattern = { sequence, current: next, next: sequence.next().value };
    }
    scanned = true;
    scanning = false;
  }
</script>

<svelte:document onvisibilitychange={() => (visible = !document.hidden)} />

{#snippet glyph(index: number, phase: number, changing = false)}
  {@const { stroke, splice, base, extra } = glyphs[index]!}
  {@const offset = index < groupSize ? index - groupSize : index - groupSize + 1}
  <g style:--offset={offset * PITCH + 'px'} class:changing>
    {#if glyphStyle === 'segments'}
      <path d={phase % 2 ? base + extra : base} />
    {:else if glyphStyle === 'spliced_type'}
      <text class="top" y=".5">{splice[phase % splice.length]}</text>
      <text class="bottom" y=".5">{splice[(phase + splice.length / 2) % splice.length]}</text>
    {:else}
      <text y=".5">{stroke[phase % stroke.length]}</text>
    {/if}
  </g>
{/snippet}

<svg
  {@attach observeVisibility}
  class="art"
  viewBox={showing ? '0 6 156 24' : '0 0 156 36'}
  preserveAspectRatio={showing ? 'none' : 'xMidYMid'}
  aria-hidden="true"
  class:secret
  class:showing
  style:--scan-time={showing ? undefined : SCAN_MS + 'ms'}
>
  <g class="frame">
    <rect x="1.5" y="6.5" width="153" height="23" fill-opacity=".04" />
    <path d="M1.5 11V6.5H6 M150 6.5H154.5V11 M1.5 25V29.5H6 M150 29.5H154.5V25" />
    <path d="M30 6.7H150M30 29.3H150" stroke-dasharray="1 11" opacity=".35" />
    {#if secret && !showing}<path
        d="M28 23l5-10m-1 10l5-10M134 23l5-10m-1 10l5-10"
        opacity=".35"
      />{/if}
  </g>
  {#if !showing}
    <g class="target">
      <path class="corners" d="M4.5 13v-3h3m11 0h3v3m0 10v3h-3m-11 0h-3v-3" />
      {#if secret}
        <path class="shackle" d="M10 17v-1a3 3 0 0 1 6 0v1" stroke-width="1.5" />
        <path fill-rule="evenodd" d="M8.5 17h9v6.5h-9zM12.3 19h1.4v2.8h-1.4z" />
      {:else}
        <circle cx="13" cy="15.4" r="3.35" />
        <path d="M7 24a6 4.2 0 0 1 12 0z" />
      {/if}
    </g>
    {#if pattern}
      <g class="current digits">
        {#each pattern.current as phase, i}
          {@render glyph(i, phase, scanning && phase !== pattern.next[i])}
        {/each}
      </g>
      {#if scanning}
        <g class="next digits">
          {#each pattern.next as phase, i}
            {#if phase !== pattern.current[i]}{@render glyph(i, phase)}{/if}
          {/each}
        </g>
      {/if}
    {:else}
      <text class="current" x="88" y="18.5">REDACTED</text>
    {/if}
  {/if}
  {#if scanning || (reveal === 'revealed' && !prefersReducedMotion.current)}
    <g class="beam" onanimationend={scanning ? finishScan : undefined}>
      <rect x="-.4" y="7" width=".8" height="22" opacity=".5" />
      <path d="M-2.4 6H2.4L0 9ZM-2.4 30H2.4L0 27Z" />
    </g>
  {/if}
</svg>

<style>
  .art {
    --ink: #c5ab79;
    pointer-events: none;
    width: 100%;
    height: 100%;
    fill: var(--ink);
    color: color-mix(in srgb, var(--mod-muted) 65%, var(--mod-text));
  }
  .art.secret {
    --ink: #c68b84;
  }
  text {
    fill: currentColor;
    text-anchor: middle;
    dominant-baseline: central;
    font:
      500 13.4px ui-monospace,
      'Liberation Mono',
      monospace;
  }
  /* Clip in the beam's coordinate system, including when the glyphs scale on narrow rows. */
  .digits :is(path, text) {
    transform: translate(calc(88px + var(--offset) * var(--scale, 1)), 18px) scale(var(--scale, 1));
  }
  .digits path {
    fill: none;
    stroke: currentColor;
    stroke-linecap: square;
    stroke-width: 1.1;
  }
  .top {
    clip-path: inset(0 0 52% 0) fill-box;
  }
  .bottom {
    clip-path: inset(52% 0 0 0) fill-box;
  }
  .secret text {
    font-weight: 600;
    letter-spacing: 2.55px;
  }
  .frame path,
  .corners,
  .shackle {
    stroke: var(--ink);
    fill: none;
  }
  .frame {
    opacity: 0;
  }
  .corners {
    stroke: var(--mod-muted);
    opacity: 0.72;
  }
  :global(button:enabled:is(:hover, :focus-visible)) > .art .frame,
  .art.showing .frame {
    opacity: 0.8;
  }
  :global(button:enabled:is(:hover, :focus-visible)) > .art .corners {
    stroke: var(--ink);
    opacity: 0.5;
  }

  @container privacy (width < 160px) {
    .secret text {
      font-size: 17.5px;
      letter-spacing: 1.9px;
    }
    .digits {
      --scale: 1.25;
    }
    .target {
      transform: scale(1.15);
      transform-origin: 13px 18px;
    }
  }
  @media (prefers-reduced-motion: no-preference) {
    .frame {
      transition: opacity var(--mod-motion-fast);
    }
    .changing {
      animation: erase var(--scan-time) ease-in-out both;
    }
    .next {
      animation: uncover var(--scan-time) ease-in-out both;
    }
    .beam {
      animation: sweep var(--scan-time) ease-in-out both;
    }
  }
  @keyframes sweep {
    from {
      transform: translateX(0);
      opacity: 0;
    }
    50% {
      opacity: 0.86;
    }
    to {
      transform: translateX(100%);
      opacity: 0;
    }
  }
  @keyframes erase {
    from {
      clip-path: inset(0 0 0 0);
    }
    to {
      clip-path: inset(0 0 0 100%);
    }
  }
  @keyframes uncover {
    from {
      clip-path: inset(0 100% 0 0);
    }
    to {
      clip-path: inset(0 0 0 0);
    }
  }
</style>
