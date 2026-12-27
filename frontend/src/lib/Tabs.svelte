<script lang="ts" generics="Tab extends string">
  import { tick } from 'svelte';
  import Icon, { type IconName } from './Icon.svelte';

  let {
    tabs,
    active,
    onselect,
    id,
    label,
  }: {
    tabs: readonly { id: Tab; label: string; icon: IconName; tooltip?: string; count?: number }[];
    active: Tab;
    onselect: (tab: Tab) => void;
    id: string;
    label: string;
  } = $props();

  let tablist: HTMLDivElement;

  function tabId(tab: Tab) {
    return `${id}-${tab}-tab`;
  }

  // History and access changes can select another tab or remove the focused button.
  $effect.pre(() => {
    const selected = tabId(active);
    const focused = document.activeElement;
    if (!tablist?.contains(focused) || focused?.id === selected) return;
    void tick().then(() => document.getElementById(selected)?.focus());
  });

  function navigate(event: KeyboardEvent): void {
    const index = tabs.findIndex((tab) => tab.id === active);
    let nextIndex: number;
    switch (event.key) {
      case 'ArrowRight':
        nextIndex = (index + 1) % tabs.length;
        break;
      case 'ArrowLeft':
        nextIndex = index - 1;
        break;
      case 'Home':
        nextIndex = 0;
        break;
      case 'End':
        nextIndex = -1;
        break;
      default:
        return;
    }
    const next = tabs.at(nextIndex);
    if (!next) return;
    event.preventDefault();
    onselect(next.id);
  }
</script>

<div bind:this={tablist} class="tabs" role="tablist" aria-label={label}>
  {#each tabs as tab (tab.id)}
    <button
      role="tab"
      data-tooltip={tab.tooltip}
      id={tabId(tab.id)}
      aria-controls={`${id}-${tab.id}-panel`}
      aria-selected={active === tab.id}
      tabindex={active === tab.id ? 0 : -1}
      class:active={active === tab.id}
      onclick={() => onselect(tab.id)}
      onkeydown={navigate}
    >
      <Icon name={tab.icon} />{tab.label}
      {#if tab.count !== undefined}<span class="tab-count">{tab.count}</span>{/if}
    </button>
  {/each}
</div>
