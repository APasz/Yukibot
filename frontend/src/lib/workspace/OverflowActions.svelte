<script module lang="ts">
  import type { IconName } from '../Icon.svelte';

  export type ToolbarAction = {
    label: string;
    icon?: IconName;
    disabled: boolean;
    tone?: 'primary' | 'danger';
    placement?: 'priority' | 'overflow';
    run: () => void;
  };
</script>

<script lang="ts">
  import Icon from '../Icon.svelte';
  import { observePopoverPosition, positionPanel } from '../popover';
  import { fitItems } from './model';

  let {
    actions,
    label,
    active,
  }: { active: boolean; actions: readonly ToolbarAction[]; label: string } = $props();
  const id = $props.id();
  let available = $state(0);
  let moreWidth = $state(0);
  let widths = $state<Record<string, number>>({});
  let more: HTMLButtonElement;
  let panel: HTMLDivElement;
  let open = $state(false);
  const visible = $derived(
    fitItems(
      actions.map(({ label, placement }) => ({
        width: widths[label] ?? 0,
        priority: placement === 'priority',
        overflowOnly: placement === 'overflow',
      })),
      available,
      moreWidth,
    ),
  );
  const overflow = $derived(actions.filter((_, index) => !visible[index]));

  $effect(() => {
    if (!open) return;
    if (!active || !overflow.length) {
      panel.hidePopover();
      return;
    }
    return observePopoverPosition(panel, more, () => positionPanel(panel, more, 'end'));
  });

  function choose(action: ToolbarAction) {
    panel.hidePopover();
    more.focus({ preventScroll: true });
    action.run();
  }
</script>

{#snippet title(action: ToolbarAction)}
  {#if action.icon}<Icon name={action.icon} />{/if}{action.label}
{/snippet}

<div class="strip" bind:clientWidth={available}>
  {#each actions as action, i (action.label)}
    {#if action.placement !== 'overflow'}
      <button
        class:primary={action.tone === 'primary'}
        class:danger={action.tone === 'danger'}
        class:omitted={!visible[i]}
        disabled={action.disabled}
        onclick={action.run}
        ><span bind:offsetWidth={widths[action.label]}>{@render title(action)}</span></button
      >
    {/if}
  {/each}
  <button
    class="more"
    class:omitted={!overflow.length}
    bind:this={more}
    bind:offsetWidth={moreWidth}
    popovertarget={id}
    aria-label={label}
    title={label}
    aria-expanded={open}><Icon name="more" /></button
  >
</div>

<div
  bind:this={panel}
  {id}
  popover="auto"
  role="group"
  aria-label={label}
  ontoggle={() => (open = panel.matches(':popover-open'))}
>
  {#each overflow as action (action.label)}
    <button
      class:danger={action.tone === 'danger'}
      disabled={action.disabled}
      onclick={() => choose(action)}>{@render title(action)}</button
    >
  {/each}
</div>

<style>
  .strip {
    flex: 1;
    display: flex;
    justify-content: end;
    position: relative;
    min-width: 0;
    overflow: clip;
  }
  button {
    min-height: 44px;
    font-size: 0.8rem;
    border: 0;
    outline-offset: -2px;
  }
  .strip button {
    padding: 0;
    flex: none;
    align-items: stretch;
  }
  .strip button:not(.primary):not(.danger):not(:hover:enabled, [aria-expanded='true']) {
    background: transparent;
  }
  .strip span,
  .more {
    border-left: 1px solid var(--mod-border);
  }
  .strip span {
    display: inline-flex;
    align-items: center;
    justify-content: center;
    gap: 6px;
    width: max-content;
    padding: 0 12px;
    white-space: nowrap;
  }
  .strip .more {
    width: 44px;
    align-items: center;
  }
  .more[aria-expanded='true'] {
    background: var(--mod-accent-surface);
    color: var(--mod-accent-text);
  }
  .omitted {
    position: absolute;
    visibility: hidden;
    pointer-events: none;
  }
  [popover] {
    position: fixed;
    inset: auto;
    margin: 0;
    padding: 0;
    width: min(220px, 100vw - 16px);
    max-height: calc(100dvh - 16px);
    overscroll-behavior: contain;
    color: var(--mod-text);
    border: 1px solid var(--mod-border-hot);
    background: var(--mod-card-2);
    box-shadow: 0 8px 24px #0008;
  }
  [popover] button {
    width: 100%;
    justify-content: start;
    padding-inline: 12px;
  }
  [popover] button + button {
    border-top: 1px solid var(--mod-border);
  }
  @container mods (width < 560px) {
    .strip {
      flex-basis: 100%;
      border-top: 1px solid var(--mod-border);
    }
    .strip button:not(.more) {
      flex-grow: 1;
      box-shadow: inset -1px 0 var(--mod-border);
    }
    .strip button {
      font-size: 0.76rem;
    }
    .strip span {
      padding: 0 8px;
      border: 0;
    }
    .strip .more {
      border: 0;
    }
  }
</style>
