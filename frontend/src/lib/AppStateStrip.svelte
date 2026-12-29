<script lang="ts">
  import type { components } from '../generated/api';

  let {
    state,
    stale,
    orientation,
  }: {
    state: components['schemas']['AppState'] | null;
    stale: boolean;
    orientation: 'horizontal' | 'vertical';
  } = $props();
</script>

<span
  class="app-state-strip"
  class:vertical={orientation === 'vertical'}
  class:stale={stale || state === null}
  data-state={state}
  aria-hidden="true"
>
  <span class="pattern">
    {#if state === 'starting' || state === 'stopping'}
      <span class="flow"></span>
      {#if orientation === 'horizontal'}<span class="flow"></span>{/if}
    {/if}
  </span>
</span>

<style>
  .app-state-strip {
    position: absolute;
    inset: var(--strip-top, 0px) 0 auto;
    height: var(--strip-size);
    /* The strip has a fixed footprint, so offscreen cards can skip their animations. */
    content-visibility: auto;
    overflow: hidden;
    pointer-events: none;
    background: var(--mod-card);
    --axis: 90deg;
  }
  .vertical {
    inset: 0 auto 0 0;
    height: auto;
    width: var(--strip-size);
    --axis: 180deg;
  }
  .pattern {
    position: absolute;
    inset: 0;
    display: flex;
    background: var(--app-color);
  }
  [data-state='running'] .pattern::after {
    --glow: color-mix(in srgb, var(--app-color) 42%, white);
    content: '';
    position: absolute;
    inset: 0;
    opacity: 0.5;
    background: linear-gradient(
      calc(var(--axis) + 90deg),
      transparent,
      var(--glow) calc(50% - 1px),
      white calc(50% - 1px) calc(50% + 1px),
      var(--glow) calc(50% + 1px),
      transparent
    );
  }
  [data-state='stopped'] .pattern {
    opacity: 0.6;
  }
  .stale .pattern {
    opacity: 0.25;
  }
  [data-state='disabled'] .pattern {
    background: repeating-linear-gradient(
      var(--axis),
      var(--app-color) 0 10px,
      transparent 10px 16px
    );
  }
  [data-state='crashed'] .pattern {
    background: repeating-linear-gradient(
      45deg,
      var(--app-color) 0 8px,
      color-mix(in srgb, var(--app-color) 25%, var(--mod-card)) 8px 13px
    );
  }
  .flow {
    --step: 20px;
    --stripe: transparent 40%, var(--mod-card) 40% 56%, transparent 56%;
    flex: 1;
    position: relative;
    overflow: hidden;
  }
  /* Mirror the entire track so both the tips and their motion change direction. */
  :not(.vertical)[data-state='starting'] .flow:first-child,
  :not(.vertical)[data-state='stopping'] .flow:last-child {
    scale: -1 1;
  }
  .vertical[data-state='stopping'] .flow {
    scale: 1 -1;
  }
  .flow::before {
    content: '';
    position: absolute;
    inset: 0 0 0 calc(-1 * var(--step));
    background:
      linear-gradient(30deg, var(--stripe)) top,
      linear-gradient(150deg, var(--stripe)) bottom;
    background-size: var(--step) 50%;
    background-repeat: repeat-x;
    --flow-transform: translateX(var(--step));
  }
  .vertical .flow::before {
    inset: 0 auto calc(-1 * var(--step)) 50%;
    translate: -50% 0;
    width: 32px;
    background:
      linear-gradient(-45deg, var(--stripe)) left,
      linear-gradient(45deg, var(--stripe)) right;
    background-size: 50% var(--step);
    background-repeat: repeat-y;
    --flow-transform: translateY(calc(-1 * var(--step)));
  }
  @media (prefers-reduced-motion: no-preference) {
    [data-state='running']:not(.stale) .pattern {
      --pulse: 2.4s ease-in-out infinite;
      animation: pulse var(--pulse);
    }
    [data-state='running']:not(.stale) .pattern::after {
      animation: glow var(--pulse);
    }
    .app-state-strip:not(.stale) .flow::before {
      animation: travel 900ms linear infinite;
    }
  }
  @keyframes travel {
    to {
      transform: var(--flow-transform);
    }
  }
  @keyframes pulse {
    0%,
    100% {
      opacity: 0.88;
      filter: saturate(1) brightness(0.98);
    }
    50% {
      opacity: 1;
      filter: saturate(1.12) brightness(1.16);
    }
  }
  @keyframes glow {
    0%,
    100% {
      opacity: 0.23;
    }
    50% {
      opacity: 0.65;
    }
  }
</style>
