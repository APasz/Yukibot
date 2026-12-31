<script lang="ts">
  import Slider from '../Slider.svelte';
  import FieldError from '../FieldError.svelte';
  import { untrack } from 'svelte';
  import { readNumber, showNumber } from './number-input';
  import { initialValue, type Setting, type EditValues } from './settings';
  import {
    catalogueNames,
    enemyOverride,
    rulesByPool,
    installedPools,
    poolId,
    poolIssues,
    replaceRule,
    setEnemy,
    weightError,
    weightScale,
    type PoolsField,
    type Rule,
  } from './spawn-pools';

  let {
    field,
    reviewing,
    invalidPath,
    settings,
    edits,
    update,
  }: {
    field: PoolsField;
    reviewing: boolean;
    invalidPath?: readonly (string | number)[];
    settings: ReadonlyMap<string, Setting>;
    edits: EditValues;
    update: (rules: Rule[]) => void;
  } = $props();

  const errorPrefix = $props.id();
  const pools = $derived(field.pools);
  const biomes = $derived([...new Set(pools.map((pool) => pool.biome))]);
  const byId = $derived(installedPools(pools));
  const rules = $derived(rulesByPool(field.value));
  let selected = $state(untrack(() => field.value.map(poolId).find((id) => byId.has(id))));
  const pool = $derived((selected && byId.get(selected)) || pools[0]);
  const groups = $derived(pools.filter((item) => item.biome === pool?.biome));
  const rule = $derived(pool && rules.get(poolId(pool)));
  const family = $derived(pool?.family ? settings.get(pool.family) : undefined);
  const familyEnemies = $derived(pool && catalogueNames(pool.family_enemies));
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
  const rejectedPath = $derived(rejected && rejected === rule ? invalidPath : undefined);

  $effect(() => {
    const invalidPool = reviewing && issues.keys().next().value;
    if (rejected) selected = poolId(rejected);
    else if (invalidPool) selected = invalidPool;
  });

  function override(enemy: string, percent?: number) {
    if (!pool || disabled) return;
    const next = setEnemy(field.value, pool, enemy, percent);
    if (next !== field.value) update(next);
  }

  function enemyLabel(name: string) {
    return name.replace(/^zombie(?=[A-Z])/, '').replace(/([a-z])([A-Z])/g, '$1 $2');
  }
</script>

{#each field.value as saved (poolId(saved))}
  {@const id = poolId(saved)}
  {@const issue = issues.get(id)}
  {#if issue && !field.unavailable && (issue.kind === 'catalogue' || rule !== saved)}
    {@const installed = byId.get(id)}
    <div class="warning" role="alert">
      {id} · {issue.message}
      {#if installed}
        <button onclick={() => (selected = id)}>Review</button>
        {#if !disabled}
          {@const enemies = catalogueNames(installed.enemies)}
          {#each Object.keys(saved.enemies).filter((enemy) => !enemies.has(enemy)) as enemy}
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
      data-tooltip={rule
        ? 'Automatic uses the standard zombie mix for Chuck and Rancher. Other reductions stay in this pool.'
        : 'Override an enemy to choose a replacement.'}
      >Pool replacement
      <select
        disabled={disabled || !rule}
        aria-invalid={rejectedPath?.[1] === 'replacement_group'}
        value={rule?.replacement_group ?? ''}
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
        <option value="">Automatic</option>
        <option value="none">No spawn</option>
        {#each field.replacements as name}<option>{name}</option>{/each}
      </select>
    </label>
  </div>
  <div class="row heading" aria-hidden="true">
    <span>Enemy</span><span>Weight (% of original)</span><span>Quick edits</span>
  </div>
  {#each pool.enemies as enemy, index (poolId(pool) + '/' + enemy)}
    {@const label = enemyLabel(enemy)}
    {@const percent = enemyOverride(rule, enemy)}
    {@const member = familyEnemies?.has(enemy)}
    {@const weight = percent ?? (member ? inherited : 100)}
    {@const inputError = weightError(label, weight)}
    {@const errorId = inputError ? errorPrefix + '-' + index : undefined}
    <div class="row" class:explicit={percent !== undefined}>
      <div data-tooltip={enemy}>
        <strong>{label}</strong>
        <small class:zero={weight === 0}>
          {#if percent === undefined}{member ? family?.label : 'Stock'}
          {:else if percent === 0}Suppressed
          {:else if percent === 100}Pinned to stock
          {:else}Override{/if}
        </small>
      </div>
      <div class="weight">
        <Slider
          label={label + ' weight slider'}
          scale={weightScale}
          value={weight}
          valueText={inputError ? undefined : weight + '% of original weight'}
          stepCustom={(direction) => {
            if (inputError) return;
            const next = weight + (direction === 'higher' ? 1 : -1);
            if (Number.isSafeInteger(next)) override(enemy, next);
          }}
          {disabled}
          update={(next) => override(enemy, next)}
        />
        <input
          aria-label={label + ' weight percentage'}
          aria-describedby={errorId}
          aria-invalid={!!inputError ||
            (rejectedPath?.[1] === 'enemies' && rejectedPath[2] === enemy)}
          type="number"
          min={weightScale.min}
          step={weightScale.step}
          required
          {disabled}
          {@attach showNumber(weight)}
          oninput={(event) => override(enemy, readNumber(event.currentTarget) ?? NaN)}
        />%
        {#if inputError && errorId}
          <FieldError id={errorId} message={inputError} />
        {/if}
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
  .weight {
    display: flex;
    align-items: center;
  }
  .weight {
    min-width: 0;
    --focus-outline-offset: -2px;
  }
  input {
    width: 4.2rem;
    margin-inline-end: 6px;
    padding-inline: 4px;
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
    .row > div:first-child {
      grid-column: 1/-1;
    }
    .heading {
      display: none;
    }
    .weight,
    .quick {
      grid-column: 1 / -1;
    }
  }
</style>
