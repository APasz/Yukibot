<script lang="ts">
  import { untrack } from 'svelte';
  import { SvelteMap, SvelteSet } from 'svelte/reactivity';
  import { api } from '../../api';
  import Icon from '../../Icon.svelte';
  import SelectionLabel from '../../SelectionLabel.svelte';
  import { modsPath, type InstancePath } from '../api';
  import { result } from '../requests';
  import Substitutes from './Substitutes.svelte';
  import { issueLabel, type Catalogue, type Schema } from './catalogue';
  import type { Run } from './requests';

  let { path, catalogue, run }: { path: InstancePath; catalogue: Catalogue; run: Run } = $props();
  const reviewed = untrack(() => catalogue);
  const issues = reviewed.compatibility ?? [];
  const overrides = new SvelteSet(
    issues.filter((issue) => issue.status === 'overridden').map((issue) => issue.id),
  );
  const changes = new SvelteMap<Schema['ModSubstituteOption'], string | null>();
  const dirty = $derived(
    changes.size > 0 ||
      issues.some((issue) => overrides.has(issue.id) !== (issue.status === 'overridden')),
  );
  const editable = reviewed.can_publish_pack && issues.some((issue) => issue.status !== 'warning');

  function save() {
    void run(
      async () =>
        result(
          await api.PUT(`${modsPath}/compatibility`, {
            params: { path },
            body: {
              revision: reviewed.revision,
              overrides: [...overrides],
              substitutes: Array.from(changes, ([{ requirement }, provider]) => ({
                requirement,
                provider,
              })),
            },
          }),
        ).message,
    );
  }
</script>

<div data-dialog-draft={dirty}>
  <p>
    Server problems block startup. Client problems block publication if any allowed selection fails.
    Warnings do not block either action.
  </p>
  {#if editable}
    <p>
      Override a problem only after you check the affected mods. The override applies to this
      instance and expires when an affected file or the runtime changes.
    </p>
  {/if}
  {#if reviewed.can_publish_pack}
    <Substitutes {path} catalogue={reviewed} {changes} />
    {#if changes.size && overrides.size}
      <p>Saving a substitute removes overrides for the problems it resolves.</p>
    {/if}
  {/if}
  {#each issues as issue (issue.id)}
    <section>
      <strong class:blocked={issue.status === 'blocked'}>{issueLabel(issue)}</strong>
      <p>{issue.message}</p>
      <code>{issue.mods.join(' + ')}</code>
      {#if issue.without.length}<code>Without {issue.without.join(', ')}</code>{/if}
      {#if editable && issue.status !== 'warning'}
        <label class="selection-row">
          <input
            type="checkbox"
            checked={overrides.has(issue.id)}
            onchange={(event) =>
              event.currentTarget.checked ? overrides.add(issue.id) : overrides.delete(issue.id)}
          />
          <SelectionLabel text="Override this problem" />
        </label>
      {/if}
    </section>
  {/each}
  {#if reviewed.can_publish_pack}
    <button class="primary" disabled={!dirty} onclick={save}
      ><Icon name="save" />Save overrides</button
    >
  {/if}
</div>

<style>
  div {
    font-size: 0.85rem;
    overflow-wrap: anywhere;
  }
  section,
  div > p {
    padding: 12px;
    border-bottom: 1px solid var(--mod-border);
  }
  section {
    display: grid;
    gap: 6px;
  }
  p {
    margin: 0;
    line-height: 1.45;
  }
  code {
    color: var(--mod-muted);
  }
  .blocked {
    color: var(--mod-warning);
  }
  button {
    position: sticky;
    bottom: 0;
    width: 100%;
  }
</style>
