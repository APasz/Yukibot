<script lang="ts">
  import Detail from './Detail.svelte';
  import Icon from '../Icon.svelte';
  import { visibleReadings, workspaceIcon, type Runtime } from './model';
  let { runtime }: { runtime: Runtime } = $props();
  let readings = $derived(
    runtime.activity.map((item) => ({
      ...item,
      detail:
        item.id === 'players' && runtime.players.length ? runtime.players.join('\n') : item.detail,
      text:
        typeof item.value === 'string'
          ? item.value
          : `Day ${item.value.day} · ${String(item.value.hour).padStart(2, '0')}:00`,
    })),
  );
  let available = $state(0);
  let moreWidth = $state(0);
  let widths = $state<Record<string, number>>({});
  const visible = $derived(
    visibleReadings(
      readings.map(({ id, urgent }) => ({ width: widths[id] ?? 0, urgent })),
      available,
      moreWidth,
    ),
  );
  const hidden = $derived(visible.filter((show) => !show).length);
</script>

<div class="activity-line" bind:clientWidth={available}>
  <Detail title="Live activity" activity>
    {#snippet trigger()}
      <span class="readings">
        {#each readings as item, i (item.id)}
          <span
            class="reading"
            bind:offsetWidth={widths[item.id]}
            class:urgent={item.urgent}
            class:omitted={!visible[i]}
            aria-hidden={!visible[i]}
          >
            {#if item.urgent}<span class="sr-only">Warning</span>{/if}
            <Icon name={item.urgent ? 'alert' : workspaceIcon(item.id, 'activity')} />{item.text}
          </span>
        {/each}
        <span
          class="more"
          bind:offsetWidth={moreWidth}
          class:omitted={!hidden}
          aria-hidden={!hidden}>+{hidden}</span
        >
      </span>
    {/snippet}
    <dl>
      {#each readings as item (item.id)}
        <dt class:urgent={item.urgent}>{item.label}</dt>
        <dd>
          {item.text}{#if item.detail}<small>{item.detail}</small>{/if}
        </dd>
      {/each}
    </dl>
  </Detail>
</div>

<style>
  .activity-line {
    overflow: hidden;
    min-width: 0;
  }
  .readings {
    display: flex;
    align-items: center;
    position: relative;
  }
  .reading,
  .more {
    display: inline-flex;
    align-items: center;
    gap: 7px;
    flex: none;
    width: max-content;
    padding-right: 14px;
    white-space: nowrap;
  }
  .reading + .reading,
  .more {
    border-left: 1px solid #ffffff45;
    padding-left: 14px;
  }
  .reading :global(.icon) {
    width: 15px;
    height: 15px;
  }
  .more {
    color: var(--mod-accent-text);
    min-width: 6ch;
    padding-right: 0;
  }
  .urgent {
    color: var(--mod-warning);
  }
  .omitted {
    position: absolute;
    visibility: hidden;
    pointer-events: none;
  }
  small {
    display: block;
    font-size: 12px;
    color: var(--mod-muted);
    margin-top: 3px;
  }
  @media (max-width: 700px) {
    .reading,
    .more {
      padding-right: 8px;
      gap: 5px;
      font-size: 12px;
    }
    .reading + .reading,
    .more {
      padding-left: 8px;
    }
  }
</style>
