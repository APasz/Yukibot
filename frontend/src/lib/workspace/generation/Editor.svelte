<script lang="ts">
  import { tick, untrack } from 'svelte';
  import Icon from '../../Icon.svelte';
  import { minimumPageSize, type AppSettingsPageSize } from '../../user-settings';
  import SettingsPages from '../SettingsPages.svelte';
  import { groupRows, settingsPage } from '../settings-list';
  import type { Draft } from './draft.svelte';
  import { sections, sectionOf, type Section } from './model';
  import Artwork from './Artwork.svelte';
  import Controls from './Controls.svelte';
  import Options from './Options.svelte';

  let {
    draft,
    repair,
    blocked,
    defaultPageSize,
  }: {
    draft: Draft;
    repair: () => void;
    blocked: boolean;
    defaultPageSize: AppSettingsPageSize;
  } = $props();
  let section = $state<Section>('resources');
  let requested = $state<string | null>(null);
  let content: HTMLDivElement;
  let pageSize = $state(untrack(() => defaultPageSize));
  let page = $state(0);
  const rows = $derived(
    draft.index.controls.filter(([, row]) => sectionOf(row.category) === section),
  );
  const available = $derived(new Set(rows.map(([, row]) => row.planet)));
  const planet = $derived(available.has(requested) ? requested : null);
  const visible = $derived(
    planet === null ? rows : rows.filter(([, row]) => row.planet === planet),
  );
  const { start, limit, rows: shown } = $derived(settingsPage(visible, pageSize, page));
  const categories = $derived(groupRows(shown, ([, row]) => row.category));
  const worlds = $derived([null, ...draft.index.planets]);

  function selectWorld(name: string | null) {
    requested = name;
    page = 0;
  }

  async function showRow(index: number) {
    page = Math.floor(index / limit);
    await tick();
    const row = content.querySelectorAll<HTMLInputElement>('.row input[type="checkbox"]')[
      index - start
    ];
    if (!row) return;
    (index === start ? content : row).scrollIntoView({ block: 'start' });
    row.focus({ preventScroll: true });
  }
</script>

<div class="categories">
  <div role="group" aria-label="Generation categories">
    {#each sections as item}
      <button
        aria-pressed={item.id === section}
        onclick={() => {
          section = item.id;
          page = 0;
        }}
      >
        <Icon name={item.icon} />{item.label}
      </button>
    {/each}
  </div>
  {#if section !== 'advanced' && draft.dirtyPlanets.size}
    <span class="key"><span class="diamond"></span> Unsaved changes</span>
  {/if}
</div>
<div class="content" bind:this={content}>
  {#if section !== 'advanced'}
    <div class="worlds" role="group" aria-label="Filter by planet" style:--count={worlds.length}>
      {#each worlds as name (name)}
        {@const dirty = name === null ? draft.dirtyPlanets.size > 0 : draft.dirtyPlanets.has(name)}
        {@const label = name ?? 'All planets'}
        <button
          aria-label={label + (dirty ? ', unsaved changes' : '')}
          aria-pressed={name === planet}
          data-tooltip={name && !available.has(name)
            ? 'No ' + section + ' controls on ' + name
            : label}
          disabled={!!name && !available.has(name)}
          onclick={() => selectWorld(name)}
        >
          {#if name}
            <Artwork {name} /><span>{name}</span>
          {:else}
            <span class="cluster">
              {#each ['Vulcanus', 'Aquilo', 'Nauvis'] as body}
                <span><Artwork name={body} /></span>
              {/each}
            </span>
            <span>All<span class="long">&nbsp;planets</span></span>
          {/if}
          <span class="diamond" class:dirty></span>
        </button>
      {/each}
    </div>
    {#each categories as [category, entries] (category)}
      <Controls {draft} {category} rows={entries} all={planet === null} />
    {/each}
    {#if visible.length > minimumPageSize}
      <SettingsPages total={visible.length} {start} {limit} bind:pageSize onpage={showRow} />
    {/if}
  {:else if draft.form.missing_world_settings.length}
    <button class="repair bevel" disabled={blocked} onclick={repair}
      ><Icon name="undo" />Preview repair</button
    >
  {/if}
  <Options {draft} {section} {planet} />
</div>

<style>
  .categories,
  .categories > div,
  .key,
  .worlds button {
    display: flex;
    align-items: center;
  }
  .categories {
    background: #252426;
    justify-content: space-between;
    padding: 8px 11px 0;
    border-bottom: 2px solid var(--lip);
  }
  .categories > div {
    gap: 2px;
  }
  .categories button {
    border: 1px solid var(--cut);
    box-shadow:
      inset 1px 2px #ffffff23,
      inset -1px -2px #0005,
      0 1px 2px #0005;
    min-height: 38px;
    padding-inline: 18px;
    background: linear-gradient(#9a999c, #828184);
    color: #161517;
    text-shadow: 0 1px #ffffff21;
    border-radius: 4px 4px 0 0;
    border-bottom: none;
  }
  .categories button[aria-pressed='true'] {
    box-shadow:
      inset 0 3px var(--amber),
      inset 1px 0 #fff2,
      0 0 3px #0007;
    background: var(--steel);
    color: var(--warm);
    text-shadow: 0 1px #0006;
  }
  .categories button[aria-pressed='false']:hover:enabled {
    background: var(--amber);
  }
  .key {
    gap: 8px;
    padding-right: 5px;
    color: var(--dim);
    font-size: 11.5px;
  }
  .diamond {
    display: block;
    width: 7px;
    height: 7px;
    rotate: 45deg;
    background: var(--amber);
    box-shadow:
      inset 1px 1px #fff4,
      0 0 5px #ffae254a,
      0 0 0 1px #0008;
  }
  .content {
    --mod-card-2: #252426;
    --mod-muted: var(--dim);
    display: grid;
    gap: 10px;
    grid-template-columns: minmax(0, 1fr);
    padding: 10px 11px 12px;
  }
  .content,
  .content :global(.row input) {
    scroll-margin-block: var(--panel-scroll-margin) 100px;
  }
  .worlds {
    --sprite: 40px;
    display: grid;
    grid-template-columns: repeat(var(--count), minmax(0, 1fr));
    padding: 2px;
    gap: 1px;
    background: var(--cut);
    box-shadow:
      0 1px var(--lip),
      inset 0 2px 4px #000a;
  }
  .worlds button {
    position: relative;
    min-width: 0;
    min-height: 56px;
    border: none;
    padding: 6px 18px 6px 9px;
    gap: 10px;
    font-size: 13px;
    color: var(--light);
    text-shadow: 0 1px 1px #000b;
    background: linear-gradient(#525154, #424143);
    box-shadow:
      inset 1px 2px #ffffff1c,
      inset -1px -2px #0004;
  }
  .worlds button:enabled:hover {
    background: linear-gradient(#666369, #524d48);
    color: var(--warm);
  }
  .worlds button[aria-pressed='true']:enabled {
    background:
      linear-gradient(0deg, color-mix(in srgb, var(--amber) 15%, transparent), transparent 90%),
      #252426;
    color: var(--warm);
    box-shadow:
      inset 0 -3px var(--amber),
      inset 1px 3px 5px #0008;
  }
  .worlds button:disabled {
    opacity: 1;
    background: var(--steel);
    box-shadow: none;
  }
  .worlds button:disabled > :global(:not(.diamond)) {
    opacity: 0.5;
    filter: grayscale(0.55);
  }
  .worlds .diamond {
    position: absolute;
    right: 10px;
    visibility: hidden;
  }
  .worlds .dirty {
    visibility: visible;
  }
  .cluster {
    position: relative;
    flex: none;
    width: var(--sprite);
    height: var(--sprite);
  }
  .cluster > span {
    position: absolute;
    --sprite: 100%;
    aspect-ratio: 1;
    width: 62%;
    right: 0;
    top: 6%;
  }
  .cluster > span:nth-child(2) {
    width: 55%;
    top: 43%;
    right: 6%;
  }
  .cluster > span:last-child {
    width: 71%;
    top: 22%;
    left: 0;
  }
  .repair {
    justify-self: end;
  }
  @container generation (max-width:960px) {
    .worlds {
      --sprite: 4.3cqi;
    }
    .worlds button {
      font-size: 12px;
      gap: 6px;
      min-height: 50px;
      padding-inline: 4px 17px;
    }
    .worlds .diamond {
      right: 7px;
    }
    .categories button {
      padding-inline: 12px;
      font-size: 12px;
    }
  }
  @container generation (max-width:840px) {
    .worlds {
      --sprite: min(8.8cqi, 40px);
    }
    .worlds button {
      flex-direction: column;
      gap: 3px;
      font-size: 12px;
      min-height: 60px;
      padding: 5px 0 7px;
    }
    .worlds .diamond {
      right: 9px;
      top: 9px;
    }
  }
  @container generation (max-width:669px) {
    .categories {
      padding: 6px 5px 0;
    }
    .categories > div {
      width: 100%;
    }
    .categories button {
      flex: auto;
      padding-inline: 3px;
      font-size: 11px;
      gap: 4px;
    }
    .key {
      display: none;
    }
    .worlds button {
      font-size: 11px;
    }
    .worlds .diamond {
      right: 6px;
      top: 7px;
      width: 6px;
      height: 6px;
    }
    .content {
      padding: 6px 5px 8px;
      gap: 6px;
    }
  }
  @container generation (max-width:510px) {
    .categories :global(svg) {
      display: none;
    }
  }
  @container generation (max-width:420px) {
    .worlds button {
      font-size: clamp(9px, 3.05cqi, 11px);
      letter-spacing: -0.15px;
    }
    .worlds .diamond {
      right: 4px;
      top: 5px;
    }
    .long {
      display: none;
    }
  }
  @media (pointer: coarse) {
    .categories button {
      min-height: 44px;
    }
  }
</style>
