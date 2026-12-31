<script lang="ts">
  import Icon from '../Icon.svelte';
  import SpawnPolicy from './SpawnPolicy.svelte';
  import SpawnWeight from './SpawnWeight.svelte';
  import {
    installedTree,
    displayName,
    editScope,
    localCount,
    rejectedPolicy,
    resolve,
    scopeAt,
    spawnIssue,
    type Config,
    type Node,
    type PoolsField,
    type Targets,
  } from './spawn-pools';

  let {
    field,
    saved,
    reviewing,
    invalidPath,
    update,
  }: {
    field: PoolsField;
    saved: Config;
    reviewing: boolean;
    invalidPath?: readonly (string | number)[];
    update: (value: Config) => void;
  } = $props();

  const icons = {
    global: 'globe',
    biome: 'mountains',
    groups: 'grid',
    spawners: 'crosshair',
  } as const;
  const levels = { global: 'Global', biome: 'Biome', groups: 'Group', spawners: 'Spawner' };
  const pools = $derived(field.pools);
  const tree = $derived(installedTree(field));
  const issue = $derived(spawnIssue(field));
  const nodes = $derived([...tree.nodes.values()]);
  const routes = $derived(nodes.filter((node) => node.location.kind === 'spawners'));
  const disabled = $derived(!field.can_edit);
  let selected = $state('global');
  let targets = $state<Targets>('entities');
  let matrix = $state(false);
  let routeId = $state('');
  let target = $state('');
  const route = $derived(routes.find((item) => item.id === routeId) ?? routes[0] ?? tree.root);
  const path = $derived([...route.parents, route]);
  // A reload can remove a spawner or move it to another group.
  const node = $derived.by(() => {
    const current = tree.nodes.get(selected) ?? tree.root;
    return matrix && !path.includes(current) ? route : current;
  });
  const noun = $derived(targets === 'entities' ? 'Entity' : 'Family');
  const names = $derived((matrix ? route : node)[targets]);
  const active = $derived(names.includes(target) ? target : names[0]);
  const selectedScope = $derived(scopeAt(field.value, node.location));
  const rejected = $derived(rejectedPolicy(invalidPath));
  const rejectedHere = $derived(rejected?.id === node.id ? rejected : undefined);

  $effect(() => {
    const problem = reviewing ? (issue ?? rejected) : rejected;
    if (problem) {
      selected = problem.id;
      targets = problem.targets ?? 'entities';
      matrix = false;
    }
  });

  function openMatrix() {
    if (!path.includes(node)) {
      const next = routes.find((item) => item === node || item.parents.includes(node));
      if (next) routeId = next.id;
    }
    matrix = true;
  }
  function choose(level: Node, name: string) {
    selected = level.id;
    target = name;
  }
  function routeName(item: Node) {
    return [...item.parents.slice(1), item].map((level) => level.title).join(' / ');
  }
</script>

{#if issue?.repair && !disabled}
  {@const repair = issue.repair}
  <button onclick={() => update(repair.apply())}>{repair.label}</button>
{/if}
{#if pools.length}
  <div class="layout" class:matrix>
    {#if !matrix}
      <div class="scopes" role="group" aria-label="Scope">
        <div class="title">Scope <small>Rules</small></div>
        {#each nodes as level (level.id)}
          {@const count = localCount(scopeAt(field.value, level.location))}
          <button
            aria-pressed={node === level}
            style:--depth={level.parents.length}
            data-tooltip={routeName(level)}
            onclick={() => (selected = level.id)}
          >
            <Icon name={icons[level.location.kind]} /><span>{level.title}</span>
            {#if count}<small>{count}</small>{/if}
          </button>
        {/each}
      </div>
      <select
        class="scope-select"
        aria-label="Scope"
        value={node.id}
        onchange={(event) => (selected = event.currentTarget.value)}
      >
        {#each nodes as level (level.id)}<option value={level.id}>{routeName(level)}</option>{/each}
      </select>
    {/if}
    <div class="rules">
      <div class="toolbar">
        <button aria-pressed={targets === 'entities'} onclick={() => (targets = 'entities')}
          >Entities</button
        >
        <button aria-pressed={targets === 'families'} onclick={() => (targets = 'families')}
          >Families</button
        >
        {#if matrix}
          <span class="legend">↳ Inherited <strong>• Override</strong></span>
          <select
            class="middle"
            aria-label="Spawner"
            value={route.id}
            onchange={(event) => (selected = routeId = event.currentTarget.value)}
          >
            {#each routes as item (item.id)}<option value={item.id}>{routeName(item)}</option
              >{/each}
          </select>
        {:else}
          <div
            class="middle"
            data-tooltip="Use this policy when a rule reduces a weight. A more specific rule can override it."
          >
            Default replacement
            <SpawnPolicy
              label="Default replacement"
              value={selectedScope.replacement}
              groups={field.replacements}
              {disabled}
              invalid={!!rejectedHere && !rejectedHere.targets}
              update={(replacement) =>
                update(editScope(field.value, node.location, { replacement }, saved))}
            />
          </div>
        {/if}
        <button aria-pressed={!matrix} onclick={() => (matrix = false)}
          ><Icon name="menu" />List</button
        >
        <button aria-pressed={matrix} onclick={openMatrix}><Icon name="grid" />Rule matrix</button>
      </div>
      {#if matrix}
        <div class="grid">
          <div class="cells heading">
            <span>{noun}</span>
            {#each path as level (level.id)}
              <span data-tooltip={routeName(level)}
                >{levels[level.location.kind]}<strong>{level.title}</strong></span
              >
            {/each}
          </div>
          {#each names as name (name)}
            <div class="cells" class:current={name === active}>
              <span>{displayName(name)}</span>
              {#each path as level (level.id)}
                {@const value = resolve(field.value, level, targets, name, tree.memberships)}
                {@const explicit = value.rule.percent != null}
                <button
                  aria-pressed={name === active && node === level}
                  class:explicit
                  aria-label={displayName(name) +
                    ' · ' +
                    level.title +
                    ' · ' +
                    (Number.isFinite(value.weight) ? value.weight + '%' : 'Invalid weight')}
                  data-tooltip={explicit ? 'Override' : 'From ' + value.source}
                  onclick={() => choose(level, name)}
                >
                  {explicit ? '•' : '↳'}
                  {Number.isFinite(value.weight) ? value.weight + '%' : '—'}
                </button>
              {/each}
            </div>
          {/each}
        </div>
        {#if active}
          <div class="inspector">
            <SpawnWeight
              {saved}
              {node}
              name={active}
              {targets}
              {field}
              memberships={tree.memberships}
              {disabled}
              {update}
              inspector
            />
          </div>
        {/if}
      {:else}
        <div class="list">
          <div class="heading columns">
            <span>{noun}</span><span class="inherited">Inherited value</span><span
              >Weight (% of stock)</span
            ><span>Weight source</span>
          </div>
          {#each names as name (node.id + '/' + targets + '/' + name)}
            <SpawnWeight
              {saved}
              {node}
              {name}
              invalidPolicy={rejectedHere?.targets === targets && rejectedHere.name === name
                ? reviewing
                  ? 'review'
                  : 'invalid'
                : undefined}
              {targets}
              {field}
              memberships={tree.memberships}
              {disabled}
              {update}
            />
          {/each}
        </div>
      {/if}
      {#if !names.length}<p>No {targets} in this scope.</p>{/if}
    </div>
  </div>
{:else}<p>No outdoor groups found.</p>{/if}

<style>
  .layout {
    display: grid;
    grid-template-columns: var(--sidebar-width) minmax(0, 1fr);
    flex: 1;
    min-height: 0;
    grid-template-rows: minmax(0, 1fr);
    font-size: 0.8rem;
  }
  .matrix {
    grid-template-columns: minmax(0, 1fr);
  }
  .grid {
    flex: 1;
  }
  .scopes,
  .list,
  .grid {
    overflow: auto;
    min-height: 0;
    scroll-padding-top: 44px;
  }
  .scopes {
    min-height: 0;
    border-right: 1px solid var(--mod-border-hot);
    background: var(--mod-card-2);
  }
  .scopes button,
  .title {
    display: flex;
    align-items: center;
    justify-content: start;
    gap: 6px;
    width: 100%;
    border: 0;
    border-bottom: 1px solid var(--mod-border);
    padding: 4px 10px;
    min-height: 42px;
    font-size: 0.8rem;
  }
  .scopes button {
    padding-left: calc(10px + var(--depth) * 10px);
    text-align: start;
    white-space: normal;
    overflow-wrap: anywhere;
  }
  .scopes :global(svg) {
    width: 15px;
    flex: none;
    color: var(--mod-muted);
  }
  .title,
  .heading {
    position: sticky;
    top: 0;
    z-index: 2;
    background: var(--mod-card-2);
  }
  .title {
    font-weight: 600;
  }
  small {
    margin-left: auto;
    color: var(--mod-accent-text);
    font-size: 0.75rem;
  }
  button[aria-pressed='true'] {
    color: var(--mod-accent-text);
    background: var(--mod-accent-surface);
    box-shadow: inset 3px 0 var(--mod-accent);
  }
  .scope-select {
    display: none;
  }
  .rules {
    container: rules / inline-size;
    display: flex;
    flex-direction: column;
    min-height: 0;
    min-width: 0;
  }
  .legend {
    display: flex;
    align-items: center;
    gap: 10px;
    padding-inline: 12px;
    color: var(--mod-muted);
    font-size: 0.75rem;
  }
  .legend strong {
    color: var(--mod-accent-text);
  }
  @container rules (width<900px) {
    .legend {
      display: none;
    }
  }
  .toolbar {
    display: flex;
    flex-wrap: wrap;
    min-width: 0;
    border-bottom: 1px solid var(--mod-border-hot);
    flex: none;
  }
  .toolbar button,
  .middle {
    font-size: 0.8rem;
    min-height: 42px;
    border: 0;
    border-inline-end: 1px solid var(--mod-border);
    padding-inline: 10px;
  }
  .middle {
    flex: 1;
    min-width: 0;
  }
  div.middle {
    display: flex;
    align-items: center;
    justify-content: end;
    gap: 10px;
    padding-right: 0;
    color: var(--mod-muted);
    white-space: nowrap;
    font-size: 0.75rem;
  }
  .middle :global(select) {
    flex: 0 1 45%;
  }
  .toolbar button[aria-pressed='true'] {
    box-shadow: inset 0 -2px var(--mod-accent);
  }
  .heading {
    font-size: 0.73rem;
    color: var(--mod-muted);
    border-bottom: 1px solid var(--mod-border);
  }
  .list,
  .inspector {
    --weights: minmax(125px, 1fr) minmax(145px, 1fr) minmax(260px, 2.4fr) 144px;
  }
  .columns {
    display: grid;
    grid-template-columns: var(--weights);
    padding-block: 6px;
  }
  .columns span:first-child,
  .columns span:nth-child(3) {
    padding-left: 12px;
  }
  .columns span:last-child {
    text-align: center;
  }
  .cells {
    font-variant-numeric: tabular-nums;
    display: grid;
    grid-template-columns: minmax(0, 1.4fr) repeat(4, minmax(0, 1fr));
    border-bottom: 1px solid var(--mod-border);
    align-items: stretch;
  }
  .cells span {
    display: grid;
    align-content: center;
    padding: 6px;
    text-align: center;
    overflow-wrap: anywhere;
    min-width: 0;
  }
  .cells span:first-child {
    text-align: left;
    padding-left: 12px;
    font-weight: 600;
  }
  .cells strong {
    color: var(--mod-text);
  }
  .cells button {
    min-width: 0;
    border: 0;
    border-left: 1px solid var(--mod-border);
    font-weight: 400;
    color: var(--mod-muted);
    padding: 0;
    font-size: inherit;
    overflow-wrap: anywhere;
    white-space: normal;
  }
  .current span,
  .cells .explicit {
    background: var(--mod-accent-surface);
    color: var(--mod-accent-text);
    font-weight: 700;
  }
  .cells button[aria-pressed='true'] {
    box-shadow: inset 0 0 0 2px var(--mod-accent);
  }
  .inspector {
    max-height: 60%;
    overflow: auto;
    border-top: 2px solid var(--mod-accent);
  }
  p {
    padding: 12px;
  }
  @container subview (width<730px) {
    .layout {
      grid-template-columns: minmax(0, 1fr);
    }
    .layout:not(.matrix) {
      grid-template-rows: auto minmax(0, 1fr);
    }
    .scopes {
      display: none;
    }
    .scope-select {
      display: block;
      width: 100%;
      min-width: 0;
    }
  }
  @container rules (width<730px) {
    .list,
    .inspector {
      --weights: minmax(110px, 1fr) minmax(215px, 2fr) 138px;
    }
    .inherited {
      display: none;
    }
    .middle {
      order: 1;
      flex-basis: 100%;
      border-top: 1px solid var(--mod-border);
    }
    .toolbar button {
      flex: auto;
      padding-inline: 4px;
    }
  }
  @container rules (width<510px) {
    .list,
    .inspector {
      --weights: minmax(0, 1fr) 138px;
    }
    .columns,
    .toolbar :global(svg) {
      display: none;
    }
    .toolbar button,
    .cells {
      font-variant-numeric: tabular-nums;
      font-size: 0.72rem;
    }
    .cells span,
    .cells span:first-child {
      padding: 4px;
    }
    .cells strong {
      display: none;
    }
  }
</style>
