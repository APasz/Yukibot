<script lang="ts">
  import Detail from './Detail.svelte';
  import Icon from '../Icon.svelte';
  import { activityIcon, fitItems, type Runtime } from './model';
  let { runtime }: { runtime: Runtime } = $props();
  const readings = $derived(runtime.activity);
  let available = $state(0);
  let moreWidth = $state(0);
  let widths = $state<Record<string, number>>({});
  const visible = $derived(
    fitItems(
      readings.map(({ id, urgent }) => ({ width: widths[id] ?? 0, priority: urgent })),
      available,
      moreWidth,
    ),
  );
  const hidden = $derived(visible.filter((show) => !show).length);
</script>

{#snippet reading(value: Runtime['activity'][number]['value'])}
  {typeof value === 'string'
    ? value
    : `Day ${value.day} · ${String(value.hour).padStart(2, '0')}:00`}
{/snippet}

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
            <Icon name={item.urgent ? 'alert' : activityIcon(item.id)} />{@render reading(
              item.value,
            )}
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
        {@const detail =
          item.id === 'players' && runtime.players.length
            ? runtime.players.join('\n')
            : item.detail}
        <dt class:urgent={item.urgent}>{item.label}</dt>
        <dd>
          {@render reading(item.value)}{#if detail}<small>{detail}</small>{/if}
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
