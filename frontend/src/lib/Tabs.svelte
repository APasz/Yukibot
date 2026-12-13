<script lang="ts" generics="Tab extends string">
  import Icon, { type IconName } from './Icon.svelte';

  let {
    tabs,
    active,
    onselect,
    id,
    label,
  }: {
    tabs: readonly { id: Tab; label: string; icon: IconName; count?: number }[];
    active: Tab;
    onselect: (tab: Tab) => void;
    id: string;
    label: string;
  } = $props();

  function navigate(event: KeyboardEvent): void {
    const index = tabs.findIndex((tab) => tab.id === active);
    const nextIndex =
      event.key === 'ArrowRight'
        ? (index + 1) % tabs.length
        : event.key === 'ArrowLeft'
          ? (index - 1 + tabs.length) % tabs.length
          : event.key === 'Home'
            ? 0
            : event.key === 'End'
              ? tabs.length - 1
              : null;
    if (nextIndex === null) return;
    const next = tabs[nextIndex];
    if (!next) return;
    event.preventDefault();
    onselect(next.id);
    document.getElementById(`${id}-${next.id}-tab`)?.focus();
  }
</script>

<div class="tabs" role="tablist" aria-label={label}>
  {#each tabs as tab}
    <button
      role="tab"
      id={`${id}-${tab.id}-tab`}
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
