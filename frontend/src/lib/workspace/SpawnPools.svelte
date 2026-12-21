<script lang="ts">
  import { untrack } from 'svelte';
  import { initialValue, type Setting, type EditValues } from './settings';
  import {
    indexByPool,
    installedPools,
    poolId,
    poolIssues,
    replaceRule,
    setEnemy,
    validShare,
    type PoolsField,
    type Rule,
  } from './spawn-pools';

  let {
    field,
    invalidPath,
    settings,
    edits,
    update,
  }: {
    field: PoolsField;
    invalidPath?: readonly (string | number)[];
    settings: ReadonlyMap<string, Setting>;
    edits: EditValues;
    update: (rules: Rule[]) => void;
  } = $props();

  const pools = $derived(field.pools);
  const biomes = $derived([...new Set(pools.map((pool) => pool.biome))]);
  const byId = $derived(installedPools(pools));
  const rules = $derived(indexByPool(field.value));
  let selected = $state(untrack(() => field.value.map(poolId).find((id) => byId.has(id))));
  const pool = $derived((selected && byId.get(selected)) || pools[0]);
  const groups = $derived(pools.filter((item) => item.biome === pool?.biome));
  const rule = $derived(pool && rules.get(poolId(pool)));
  const family = $derived(pool?.family ? settings.get(pool.family) : undefined);
  const inherited = $derived.by(() => {
    if (!family) return 100;
    const input = String(edits.get(family.key) ?? initialValue(family)).trim();
    return input ? Number(input) : NaN;
  });
  const disabled = $derived(!field.can_edit || !!field.unavailable);
  const issues = $derived(poolIssues(field));
  const rejected = $derived(
    typeof invalidPath?.[0] === 'number' ? field.value[invalidPath[0]] : undefined,
  );

  $effect(() => {
    if (rejected) selected = poolId(rejected);
  });

  function override(enemy: string, percent?: number) {
    if (pool && !disabled) update(setEnemy(field.value, pool, enemy, percent));
  }

  function enemyLabel(name: string) {
    return name.replace(/^zombie(?=[A-Z])/, '').replace(/([a-z])([A-Z])/g, '$1 $2');
  }
</script>

{#each field.value as saved (poolId(saved))}
  {@const id = poolId(saved)}
  {#if issues.has(id) && !field.unavailable}
    {@const installed = byId.get(id)}
    <div class="warning" role="alert">
      {id} · {issues.get(id)}
      {#if installed}
        <button onclick={() => (selected = id)}>Review</button>
        {#if !disabled}
          {#each Object.keys(saved.enemies).filter((enemy) => !installed.enemies.includes(enemy)) as enemy}
            <button onclick={() => update(setEnemy(field.value, installed, enemy))}
              >Remove {enemy}</button
            >
          {/each}
        {/if}
      {/if}
      {#if !disabled}<button onclick={() => update(field.value.filter((item) => item !== saved))}
          >Remove rule</button
        >{/if}
    </div>
  {/if}
{/each}

{#if pool}
  <div class="selectors">
    <label
      >Biome
      <select
        value={pool.biome}
        onchange={(event) => {
          const biome = event.currentTarget.value;
          const first = pools.find((item) => item.biome === biome);
          if (first) selected = poolId(first);
        }}
      >
        {#each biomes as biome}
          <option value={biome}
            >{biome.replaceAll('_', ' ').replace(/^./, (c) => c.toUpperCase())}</option
          >
        {/each}
      </select>
    </label>
    <label
      >Outdoor group
      <select value={poolId(pool)} onchange={(event) => (selected = event.currentTarget.value)}>
        {#each groups as group (poolId(group))}
          {@const saved = rules.get(poolId(group))}
          <option value={poolId(group)}
            >{group.group}{saved ? ' · ' + Object.keys(saved.enemies).length : ''}</option
          >
        {/each}
      </select>
    </label>
    <label
      title={rule
        ? 'Redistribute removed weight across this pool.'
        : 'Override an enemy to choose a replacement.'}
      >Pool replacement
      <select
        disabled={disabled || !rule}
        aria-invalid={!!rejected && rejected === rule && invalidPath?.[1] === 'replacement_group'}
        value={rule ? (rule.replacement_group ?? '') : (pool.replacement ?? '')}
        onchange={(event) => {
          if (rule)
            update(
              replaceRule(field.value, {
                ...rule,
                replacement_group: event.currentTarget.value || null,
              }),
            );
        }}
      >
        <option value="">No spawn</option>
        {#each field.replacements as name}<option>{name}</option>{/each}
      </select>
    </label>
  </div>
  <div class="row heading" aria-hidden="true">
    <span>Enemy</span><span>Original share retained</span><span>Quick edits</span>
  </div>
  {#each pool.enemies as enemy (poolId(pool) + '/' + enemy)}
    {@const label = enemyLabel(enemy)}
    {@const percent = rule && Object.hasOwn(rule.enemies, enemy) ? rule.enemies[enemy] : undefined}
    {@const member = pool.family_enemies.includes(enemy)}
    {@const retained = percent ?? (member ? inherited : 100)}
    <div class="row" class:explicit={percent !== undefined}>
      <div title={enemy}>
        <strong>{label}</strong>
        <small class:zero={retained === 0}>
          {#if percent === undefined}{member ? family?.label : 'Stock'}
          {:else if percent === 0}Suppressed
          {:else if percent === 100}Pinned to stock
          {:else}Override{/if}
        </small>
      </div>
      <div class="share">
        <div class="track" aria-hidden="true">
          <div style:width={(validShare(retained) ? retained : 0) + '%'}></div>
        </div>
        <input
          aria-label={label + ' retained percentage'}
          aria-invalid={!validShare(retained)}
          type="number"
          min="0"
          max="100"
          step="1"
          required
          {disabled}
          value={Number.isFinite(retained) ? retained : ''}
          oninput={(event) => override(enemy, event.currentTarget.valueAsNumber)}
        />%
      </div>
      <div class="quick" role="group" aria-label={label}>
        {#each [undefined, 0, 100] as value}
          <button
            {disabled}
            aria-pressed={percent === value}
            onclick={() => override(enemy, value)}
          >
            {value === undefined ? 'Inherit' : value + '%'}
          </button>
        {/each}
      </div>
    </div>
  {/each}
{:else if field.value.length}
  <pre>{JSON.stringify(field.value, null, 2)}</pre>
{/if}

<style>
  .selectors,
  .row {
    display: grid;
    grid-template-columns: minmax(0, 1fr) minmax(0, 1.2fr) 14rem;
    gap: 14px;
    align-items: center;
    border-top: 1px solid var(--mod-border);
    padding: 7px 14px;
    font-size: 0.85rem;
  }
  label,
  .heading,
  small {
    font-size: 0.76rem;
    color: var(--mod-muted);
  }
  .heading {
    background: var(--mod-card-2);
  }
  label,
  small {
    display: block;
  }
  select {
    width: 100%;
    margin-top: 4px;
  }
  .explicit {
    background: var(--mod-accent-wash);
  }
  .explicit small,
  [aria-pressed='true'] {
    color: var(--mod-accent-text);
  }
  .quick,
  .share {
    display: flex;
    align-items: center;
  }
  .share {
    gap: 6px;
  }
  input {
    width: 5rem;
    text-align: right;
    font-variant-numeric: tabular-nums;
  }
  .quick button {
    flex: 1;
    padding: 5px;
    font-size: 0.8rem;
  }
  [aria-pressed='true'] {
    background: var(--mod-accent-wash);
    border-color: var(--mod-accent-text);
  }
  .track {
    flex: 1;
    height: 5px;
    background: var(--mod-border);
  }
  .track div {
    height: 100%;
    background: var(--mod-muted);
  }
  .explicit .track div {
    background: var(--mod-accent-text);
  }
  small.zero,
  .warning,
  [aria-invalid='true'] {
    color: var(--mod-negative-text);
  }
  .warning,
  pre {
    padding: 8px 14px;
    overflow-wrap: anywhere;
    white-space: pre-wrap;
  }
  @container (max-width: 650px) {
    .selectors {
      grid-template-columns: minmax(0, 1fr);
      gap: 6px;
    }
    .row {
      grid-template-columns: minmax(0, 1fr) minmax(0, 1fr);
      gap: 6px;
    }
    .heading {
      display: none;
    }
    .quick {
      grid-column: 1 / -1;
    }
  }
</style>
