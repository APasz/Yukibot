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
  {#if !stale && (state === 'starting' || state === 'stopping')}
    <span class="flow"></span>
    {#if orientation === 'horizontal'}<span class="flow"></span>{/if}
  {/if}
</span>

<style>
  .app-state-strip {
    position: absolute;
    inset: var(--strip-top, 0px) 0 auto;
    height: var(--strip-size);
    display: flex;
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
  .app-state-strip::before {
    content: '';
    position: absolute;
    inset: 0;
    background: var(--app-color);
  }
  .stale::before {
    opacity: 0.42;
  }
  [data-state='disabled']::before {
    background: repeating-linear-gradient(
      var(--axis),
      var(--app-color) 0 10px,
      transparent 10px 16px
    );
  }
  [data-state='crashed']::before {
    background:
      repeating-linear-gradient(45deg, var(--mod-card) 0 2px, transparent 2px 5px),
      repeating-linear-gradient(-45deg, var(--mod-card) 0 2px, transparent 2px 5px),
      var(--app-color);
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
    [data-state='running']:not(.stale)::before {
      animation: pulse 2.4s ease-in-out infinite;
    }
    .flow::before {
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
      opacity: 0.78;
      filter: saturate(0.92) brightness(0.92);
    }
    50% {
      opacity: 1;
      filter: saturate(1.16) brightness(1.18);
    }
  }
</style>
