<script lang="ts" generics="Key extends PinKey">
  import type { Snippet } from 'svelte';
  import type { ComparisonPins, PinKey, PinCode } from './comparison-pins.svelte';
  import Icon from './Icon.svelte';

  let {
    pins,
    code,
    index,
    pinnable = true,
    selected = false,
    children,
  }: {
    pins: ComparisonPins<Key>;
    code: PinCode<Key>;
    index: number;
    pinnable?: boolean;
    selected?: boolean;
    children: Snippet<[boolean]>;
  } = $props();

  const pinned = $derived(pins.visible[index] === code);
  const movable = $derived(pinned && pins.visible.length > 1);
  const draggable = $derived(movable && !pins.disabled);
  const label = $derived((pinned ? 'Unpin ' : 'Pin ') + code);
  const drag = $derived(movable ? pins.drag : undefined);

  function moveWithKeys(event: KeyboardEvent) {
    if (!event.altKey || event.ctrlKey || event.metaKey || event.shiftKey) return;
    if (event.key !== 'ArrowUp' && event.key !== 'ArrowDown') return;
    event.preventDefault();
    pins.reorder(index, index + (event.key === 'ArrowUp' ? -1 : 1));
  }
</script>

<tr
  class:pinned
  class:draggable
  class:selected
  class:dragging={drag?.from === index && drag.over !== undefined}
  class:drop-before={drag?.over === index && index < drag.from}
  class:drop-after={drag?.over === index && index > drag.from}
  onpointerdown={draggable ? (event) => pins.startDrag(event, index) : undefined}
>
  {@render children(movable)}
  <td class="pin">
    {#if pinnable}
      <button
        aria-label={label}
        aria-pressed={pinned}
        aria-keyshortcuts={movable ? 'Alt+ArrowUp Alt+ArrowDown' : undefined}
        data-tooltip={movable ? label + ' · Alt + ↑/↓ to reorder' : label}
        disabled={pins.disabled}
        onkeydown={movable ? moveWithKeys : undefined}
        onclick={() => pins.toggle(code)}
      >
        <Icon name={pins.saving === code ? 'spinner' : 'pin'} spin={pins.saving === code} />
      </button>
    {/if}
  </td>
</tr>

<style>
  td.pin:last-child {
    padding: 0;
  }
  .pin button {
    width: 100%;
    min-height: var(--row-height, 44px);
    padding: 0;
    border: 0;
    background: transparent;
    color: var(--mod-muted);
    vertical-align: middle;
    --focus-outline-offset: -2px;
  }
  .pin button:enabled:hover {
    color: var(--mod-accent-text);
    box-shadow: inset 0 2px var(--mod-accent);
  }
  .pin :global(svg) {
    width: 15px;
    height: 15px;
  }
  .pinned .pin button {
    color: var(--mod-accent-text);
  }
  .pinned .pin button:enabled :global(svg) {
    fill: var(--mod-accent);
  }
  .draggable {
    cursor: grab;
  }
  .draggable :global(td span) {
    cursor: text;
  }
  .draggable:active {
    cursor: grabbing;
  }
  .dragging {
    opacity: 0.5;
  }
  .drop-before {
    --drop: inset 0 2px var(--mod-accent);
  }
  .drop-after {
    --drop: inset 0 -2px var(--mod-accent);
  }
  :is(.drop-before, .drop-after) > :global(*) {
    box-shadow: var(--drop);
  }
</style>
