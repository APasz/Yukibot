<script lang="ts" module>
  import type { IconName } from './Icon.svelte';
  import type { Action } from './workspace/model';

  const actionIcons: Record<Action, IconName> = { start: 'power', stop: 'stop', kill: 'disabled' };
  const confirmMs = 5_000;
  const doubleClickMs = 350;
</script>

<script lang="ts">
  import Icon from './Icon.svelte';
  import { connectedPlayerCount, type PlayerStatus } from './workspace/model';

  type Surface =
    { surface: 'home' | 'workspace'; title: string } | { surface: 'update'; title?: never };

  let {
    action,
    label,
    runtime,
    surface,
    title,
    disabled,
    busy = false,
    tooltip,
    onclick,
  }: Surface & {
    action: Action | null;
    label: string;
    runtime: PlayerStatus;
    disabled: boolean;
    busy?: boolean;
    tooltip?: string;
    onclick: () => void;
  } = $props();

  const warningId = $props.id();
  const home = $derived(surface === 'home');
  const count = $derived(connectedPlayerCount(runtime));
  let armedAt = $state<number>();
  const confirming = $derived(armedAt !== undefined && !disabled && action === 'stop');
  const warning = $derived.by(() => {
    if (!confirming) return;
    if (count === null) return 'Player count unavailable';
    return count === 1 ? '1 player connected' : `${count} players connected`;
  });
  const caption = $derived(confirming ? 'Confirm stop' : label);

  function reset() {
    armedAt = undefined;
  }

  /** Only the button awaiting a second click needs document listeners or a timer. */
  function watchConfirmation(button: HTMLButtonElement) {
    const controller = new AbortController();
    const options = { signal: controller.signal, capture: true };
    const outside = (event: Event) => {
      if (event.target instanceof Node && !button.contains(event.target)) reset();
    };
    document.addEventListener('pointerdown', outside, options);
    document.addEventListener('focusin', outside, options);
    document.addEventListener(
      'keydown',
      (event) => {
        if (event.key !== 'Escape') return;
        event.preventDefault();
        event.stopPropagation();
        reset();
      },
      options,
    );
    const timer = setTimeout(reset, confirmMs);
    return () => {
      clearTimeout(timer);
      controller.abort();
      reset();
    };
  }

  function activate(event: MouseEvent) {
    // The second click can land on a different action after a fast live update.
    if (disabled || event.detail > 1) return;
    if (action === 'stop') {
      const now = performance.now();
      if (armedAt !== undefined) {
        const elapsed = now - armedAt;
        if (elapsed < doubleClickMs) return;
        reset();
        // A throttled tab can deliver the click before its overdue timer.
        if (elapsed >= confirmMs) return;
      } else if (home || count !== 0) {
        armedAt = now;
        return;
      }
    }
    onclick();
  }
</script>

<button
  type="button"
  class:power={action !== 'kill' && surface !== 'update'}
  class:kill={action === 'kill'}
  class:confirming
  data-action={action}
  aria-label={home ? `${caption} ${title}` : confirming ? caption : undefined}
  aria-describedby={warning ? warningId : undefined}
  aria-busy={busy}
  aria-haspopup={action === 'kill' ? 'dialog' : undefined}
  {disabled}
  data-tooltip={confirming
    ? runtime.players.join(', ') || undefined
    : (tooltip ?? (home ? label : undefined))}
  {@attach confirming ? watchConfirmation : undefined}
  onkeydown={(event) => {
    if (event.repeat && event.key === 'Enter') event.preventDefault();
  }}
  onclick={activate}
>
  {#if surface !== 'update'}
    <Icon name={confirming ? 'check' : actionIcons[action ?? 'start']} />
  {/if}
  {#if !home}
    {caption}
    {#if warning && surface === 'workspace'}<span id={warningId} role="status">{warning}</span>{/if}
  {/if}
</button>
{#if warning && surface !== 'workspace'}
  <span class="stop-warning" role="status">
    {home ? `${caption} · ` : ''}<span id={warningId}>{warning}</span>
  </span>
{/if}

<style>
  .power {
    flex: 1;
    position: relative;
    isolation: isolate;
    overflow: hidden;
  }
  .power.confirming {
    flex-wrap: wrap;
    gap: 2px 8px;
  }
  .power [role='status'] {
    font-weight: 400;
    font-size: 0.8rem;
  }
  [data-action='start'] {
    --signal: var(--mod-positive);
    --surface: var(--mod-positive-surface);
    --hover: var(--mod-positive-dark);
    --border: var(--mod-positive-border);
    --label: var(--mod-positive-text);
  }
  [data-action='stop'] {
    --signal: var(--mod-warning);
    --surface: var(--mod-warning-surface);
    --hover: var(--mod-warning-dark);
    --border: var(--mod-warning-border);
    --label: var(--mod-warning-text);
    --sweep-direction: reverse;
  }
  [data-action='kill'] {
    --signal: var(--mod-negative);
    --surface: var(--mod-negative-surface);
    --hover: var(--mod-negative-dark);
    --border: var(--mod-negative-border);
    --label: var(--mod-negative-text);
  }
  button[data-action]:is(:enabled, [aria-busy='true']) {
    background-color: var(--surface);
    border-color: var(--border);
    color: var(--label);
    opacity: 1;
  }
  button[data-action]:is(:enabled, [aria-busy='true']) :global(.icon) {
    color: var(--signal);
  }
  button[data-action]:enabled:is(:hover, :focus-visible) {
    background-color: var(--hover);
    border-color: var(--signal);
  }
  button[data-action]:enabled:active,
  button.confirming {
    box-shadow: inset 0 0 0 1px var(--signal);
  }
  button[aria-busy='false']:disabled {
    color: var(--mod-muted);
    border-color: var(--mod-border);
    opacity: 1;
  }
  @media (prefers-reduced-motion: no-preference) {
    button[aria-busy] {
      transition-property: background-color, color, border-color, box-shadow;
      transition-duration: var(--mod-motion-fast);
      transition-timing-function: var(--mod-motion-ease);
    }
    .power[aria-busy='true']::before,
    .power[aria-busy='true']::after {
      content: '';
      position: absolute;
      inset: 0 25%;
      z-index: -1;
      background: linear-gradient(90deg, transparent, var(--signal), transparent);
      animation: power-sweep var(--power-sweep-duration, 2.4s) ease-in-out infinite
        var(--sweep-direction, normal);
    }
    .power::before {
      scale: -1 1;
    }
  }
  @keyframes power-sweep {
    0% {
      opacity: 0;
      transform: translateX(0);
    }
    25%,
    65% {
      opacity: var(--power-sweep-opacity, 0.12);
    }
    100% {
      opacity: 0;
      transform: translateX(150%);
    }
  }
</style>
