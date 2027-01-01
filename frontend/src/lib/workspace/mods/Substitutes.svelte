<script lang="ts">
  import { tick, untrack } from 'svelte';
  import type { SvelteMap } from 'svelte/reactivity';
  import { api } from '../../api';
  import { resource } from '../../resource.svelte';
  import { modsPath, type InstancePath } from '../api';
  import { result } from '../requests';
  import type { Catalogue, Schema } from './catalogue';

  type Option = Schema['ModSubstituteOption'];
  type Target = Option['requirement']['target'];
  let {
    path,
    catalogue,
    changes,
  }: {
    path: InstancePath;
    catalogue: Catalogue;
    changes: SvelteMap<Option, string | null>;
  } = $props();

  const statuses = {
    active: 'Active',
    standby: 'Standby',
    expired: 'Expired',
    unavailable: 'Expired · Dependency unavailable',
  } satisfies Record<NonNullable<Option['status']>, string>;
  const reviewed = untrack(() => catalogue);
  const groups = new Map(reviewed.mods.map((row) => [row.name, row.client_pack.choice_group]));
  let requested = $state(!!reviewed.expired_substitutes);
  const options = resource(
    'dependency substitutes',
    () => requested,
    async (signal) =>
      result(
        await api.POST(`${modsPath}/compatibility/substitutes`, {
          params: { path },
          body: { revision: reviewed.revision },
          signal,
        }),
      ),
  );
  const requirements = $derived(options.data?.requirements ?? []);
  const saved = $derived(requirements.filter((item) => item.provider || changes.has(item)));
  let target = $state<Target>('client');
  let owner = $state('');
  let selected = $state.raw<Option>();
  const available = $derived(
    requirements.filter(
      ({ requirement, status }) => requirement.target === target && status !== 'unavailable',
    ),
  );
  const owners = $derived(
    [...new Set(available.map(({ requirement }) => requirement.owner))].sort(),
  );
  const dependencies = $derived(available.filter(({ requirement }) => requirement.owner === owner));
  const providers = $derived(
    (options.data?.providers[target] ?? []).filter(
      (name) =>
        name !== owner &&
        (target === 'server' || !groups.get(owner) || groups.get(name) !== groups.get(owner)),
    ),
  );

  function label({ requirement }: Option) {
    const { source, dependency, ranges } = requirement;
    return source + ' requires ' + dependency + (ranges.length ? ' ' + ranges.join(' or ') : '');
  }

  let providerSelect: HTMLSelectElement | undefined = $state();

  async function review(item: Option) {
    target = item.requirement.target;
    owner = item.requirement.owner;
    selected = item;
    await tick();
    providerSelect?.focus();
  }

  function choice(item: Option) {
    if (changes.has(item)) return changes.get(item) ?? '';
    return item.status === 'expired' ? '' : (item.provider ?? '');
  }

  function change(item: Option, provider: string | null) {
    if (provider === item.provider && item.status !== 'expired') changes.delete(item);
    else changes.set(item, provider);
  }
</script>

<details
  open={!!reviewed.expired_substitutes}
  ontoggle={({ currentTarget }) => {
    if (currentTarget.open) requested = true;
  }}
>
  <summary>Dependency substitutes</summary>
  <p>
    Yukibot uses a substitute only if it cannot confirm a compatible provider. Test the substitute
    first. The loader still checks its own requirements.
  </p>
  {#if options.failed}
    <p role="alert">Could not load dependencies. Refresh the mod list.</p>
  {:else if options.data}
    {#each saved as item (item)}
      {@const pending = changes.has(item)}
      {@const provider = pending ? changes.get(item) : item.provider}
      <section>
        <strong
          >{item.requirement.target === 'client' ? 'Client' : 'Server'} · {item.requirement
            .owner}</strong
        >
        <span>{label(item)}</span>
        <code>{provider ?? item.provider}</code>
        <span
          >{pending
            ? provider
              ? 'Pending'
              : 'Remove on save'
            : item.status && statuses[item.status]}</span
        >
        <div>
          {#if pending}
            <button onclick={() => changes.delete(item)}>Undo</button>
          {:else}
            {#if item.status !== 'unavailable'}
              <button onclick={() => void review(item)}>Review</button>
            {/if}
            <button onclick={() => change(item, null)}>Remove</button>
          {/if}
        </div>
      </section>
    {/each}
    <label
      >Side
      <select
        bind:value={target}
        onchange={() => {
          owner = '';
          selected = undefined;
        }}
      >
        <option value="client">Client</option>
        <option value="server">Server</option>
      </select>
    </label>
    {#if owners.length}
      <label
        >Requesting JAR
        <select bind:value={owner} onchange={() => (selected = undefined)}>
          <option value="">Select a JAR</option>
          {#each owners as name}<option value={name}>{name}</option>{/each}
        </select>
      </label>
      {#if owner}
        <label
          >Required dependency
          <select bind:value={selected}>
            <option value={undefined}>Select a dependency</option>
            {#each dependencies as item}<option value={item}>{label(item)}</option>{/each}
          </select>
        </label>
      {/if}
      {#if selected}
        {@const item = selected}
        <label
          >Substitute JAR
          <select
            bind:this={providerSelect}
            bind:value={() => choice(item), (name) => change(item, name || null)}
          >
            <option value="">
              {item.status === 'expired' && !changes.has(item)
                ? 'Select a substitute'
                : 'No substitute'}
            </option>
            {#each providers as name}<option value={name}>{name}</option>{/each}
          </select>
        </label>
        {#if !providers.length}<p>No other JAR is available for this dependency.</p>{/if}
      {/if}
    {:else}
      <p>No required mod dependencies on this side.</p>
    {/if}
    <p>
      A standby rule activates when no confirmed provider remains. If either JAR or the runtime
      changes, review the rule and select the substitute again.
    </p>
  {:else}
    <p role="status">Loading dependencies…</p>
  {/if}
</details>

<style>
  details {
    padding: 12px;
    border-bottom: 1px solid var(--mod-border);
  }
  summary {
    cursor: pointer;
    font-weight: 600;
  }
  label,
  section {
    display: grid;
    gap: 5px;
    margin-top: 10px;
  }
  section {
    padding: 9px 0;
    border-block-start: 1px solid var(--mod-border);
  }
  p {
    margin: 8px 0 0;
    line-height: 1.45;
  }
  select {
    min-width: 0;
    width: 100%;
  }
  code,
  p {
    color: var(--mod-muted);
  }
  div {
    display: flex;
    gap: 6px;
  }
</style>
