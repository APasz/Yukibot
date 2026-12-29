<script lang="ts" module>
  import type { Action } from './workspace/model';

  const confirmMs = 5_000;
  const doubleClickMs = 350;
</script>

<script lang="ts">
  import Icon from './Icon.svelte';
  import { powerIcon, powerTone, usePowerButtons } from './power-buttons';
  import './power-button.css';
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
  const preferences = usePowerButtons();
  const target = $derived(
    home ? 'home_start_stop' : action === 'kill' ? 'app_kill' : 'app_start_stop',
  );
  const design = $derived(surface === 'update' ? 'classic' : preferences()[target]);
  const tone = $derived(action && powerTone(action, target, preferences()));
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
  data-power-style={action && (!disabled || busy) ? design : undefined}
  data-power-tone={tone}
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
    <Icon name={confirming ? 'check' : powerIcon(action, design)} />
  {/if}
  {#if !home}
    {caption}
    {#if warning && surface === 'workspace'}<span id={warningId} role="status">{warning}</span>{/if}
  {/if}
</button>
{#if warning && surface !== 'workspace'}
  <span class="stop-warning" data-power-tone={tone} role="status">
    {home ? `${caption} · ` : ''}<span id={warningId}>{warning}</span>
  </span>
{/if}

<style>
  .power {
    flex: 1;
  }
  .power.confirming {
    flex-wrap: wrap;
    gap: 2px 8px;
  }
  .power [role='status'] {
    font-weight: 400;
    font-size: 0.8rem;
  }
  button.confirming {
    box-shadow: inset 0 0 0 1px var(--power-icon);
  }
  button[aria-busy='false']:disabled {
    color: var(--mod-muted);
    border-color: var(--mod-border);
    opacity: 1;
  }
  @media (prefers-reduced-motion: no-preference) {
    button[aria-busy] {
      transition-property: var(
        --power-transition,
        background-color,
        color,
        border-color,
        box-shadow
      );
      transition-duration: var(--mod-motion-fast);
      transition-timing-function: var(--mod-motion-ease);
    }
  }
</style>
