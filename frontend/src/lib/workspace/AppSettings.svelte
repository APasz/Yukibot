<script lang="ts">
  import { getAbortSignal, tick, untrack } from 'svelte';
  import { SvelteMap } from 'svelte/reactivity';
  import Icon from '../Icon.svelte';
  import Dialog from '../Dialog.svelte';
  import { api, ApiError, errorMessage, readSignal, sessionExpired, validatedData } from '../api';
  import { signInHref } from '../signin';
  import { settingsPath, validationMessages, type InstancePath } from './api';
  import { indexRangeBases, nativeEdits, pairRanges, type ScalarEdit } from './ranges';
  import SettingField from './SettingField.svelte';
  import StructuredField from './StructuredField.svelte';
  import { fieldProblems, structuredEdits, structuredError, unchanged } from './structured';
  import {
    adjustedLabels,
    change,
    dependencyNotices,
    discardEdits,
    inactiveConditions,
    restoredFields,
    submittedValues,
    validationError,
    visibleGroups,
    type Condition,
    type Filter,
    type Setting,
    type Settings,
    type StructuredSetting,
  } from './settings';

  let { path, active, unavailable }: { path: InstancePath; active: boolean; unavailable: boolean } =
    $props();
  let config = $state.raw<Settings>();
  const drafts = new SvelteMap<string, ScalarEdit>();
  const nestedEdits = new SvelteMap<string, StructuredSetting>();
  const editCount = $derived(drafts.size + nestedEdits.size);
  let pending = $state<'load' | 'save' | 'reload'>();
  let stale = $state(false);
  let expired = $state(false);
  let error = $state('');
  let rejected = $state.raw<ReturnType<typeof fieldProblems>>();
  let status = $state('No changes');
  let adjusted = $state.raw<string[]>([]);
  let confirmReload = $state(false);
  let search = $state(readSearch());
  let filter = $state<Filter>('all');
  let group = $state<string | null>(null);
  let lifetime: AbortSignal;
  let editor = $state<HTMLFieldSetElement>();
  const snapshot = $derived(config?.settings ?? []);
  const snapshotByKey = $derived(indexSettings(snapshot));
  const rangeBases = $derived(indexRangeBases(snapshot));
  const edits = $derived(nativeEdits(drafts, rangeBases));
  const conditions = $derived(config?.conditions ?? []);
  const originalInactive = $derived(
    config?.pending_change_count
      ? inactiveConditions(conditions, snapshotByKey, new Map())
      : undefined,
  );
  const inactive = $derived(inactiveConditions(conditions, snapshotByKey, edits));
  const fields = $derived(restoredFields(snapshot, originalInactive, inactive));
  const byKey = $derived(fields === snapshot ? snapshotByKey : indexSettings(fields));
  const editors = $derived(pairRanges(fields, byKey, rangeBases));
  const nested = $derived(config?.structured?.fields ?? []);
  const { conflicts, notices } = $derived.by(() => {
    const conflicts: Condition[] = [];
    const notices = drafts.size ? dependencyNotices(byKey, edits) : [];
    const warned = new Set<string>();
    for (const rule of conditions) {
      const edited = rule.targets.find(
        (key) => drafts.has(key) || nestedEdits.has(key) || byKey.get(key)?.has_pending_value,
      );
      if (!edited) continue;
      if (inactive.has(edited)) {
        if (rule.on_inactive === 'block') conflicts.push(rule);
      } else if (rule.on_inactive === 'discard' && !warned.has(rule.source)) {
        notices.push(
          `Changing ${byKey.get(rule.source)!.label} discards edits to fields that no longer apply.`,
        );
        warned.add(rule.source);
      }
    }
    return { conflicts, notices };
  });
  const total = $derived(editors.length + nested.length);
  const groups = $derived([
    ...new Set([...editors, ...nested].map((item) => item.group_label ?? 'General')),
  ]);
  const visible = $derived.by(() => {
    const excluded = filter === 'editable' ? inactive : undefined;
    const scalars = visibleGroups(editors, drafts, search, group, filter, excluded);
    const structured = visibleGroups(nested, nestedEdits, search, group, filter, excluded);
    return groups
      .filter((name) => scalars.has(name) || structured.has(name))
      .map((name) => ({
        name,
        items: scalars.get(name) ?? [],
        sections: structured.get(name) ?? [],
      }));
  });
  const nestedProblems = $derived.by(() => {
    const issues = new Map<string, string>();
    for (const item of nested) {
      const draft = nestedEdits.get(item.key);
      // Pool overrides are reapplied even when the user only changes a family slider.
      if (!draft && (item.renderer !== 'spawn-pools' || item.unavailable)) continue;
      const issue = structuredError(draft ?? item);
      if (issue) issues.set(item.key, issue);
    }
    return issues;
  });
  const problems = $derived.by(() => {
    const issues = new Map(nestedProblems);
    if (rejected) {
      for (const [key, issue] of rejected) {
        issues.set(rangeBases.get(key) ?? key, issue.message);
      }
    }
    for (const [key, value] of drafts) {
      const issue =
        typeof value === 'object' ? value.error : validationError(byKey.get(key)!, value);
      if (issue) issues.set(key, issue);
    }
    return issues;
  });
  const blocked = $derived(!!pending || unavailable || stale);
  const changed = $derived(!!editCount || !!config?.pending_change_count);
  const canSave = $derived(
    !blocked && config?.can_save && changed && !problems.size && !conflicts.length,
  );

  $effect(() => {
    if (!active || unavailable) return;
    lifetime = getAbortSignal();
    untrack(() => {
      if (!editCount && !pending) void load();
    });
    return () => {
      if (pending === 'load') pending = undefined;
      confirmReload = false;
    };
  });

  function indexSettings(items: Setting[]) {
    return new Map(items.map((item) => [item.key, item]));
  }

  function replace(data: Settings) {
    adjusted = pending === 'save' ? adjustedLabels(byKey, edits, data.settings) : [];
    config = data;
    drafts.clear();
    nestedEdits.clear();
    rejected = undefined;
    stale = expired = false;
    error = '';
    if (group !== null && !groups.includes(group)) group = null;
    if (filter === 'changed' && !changed) filter = 'all';
  }

  function failed(reason: unknown) {
    stale ||= reason instanceof ApiError && reason.status === 412;
    expired = sessionExpired(reason);
    if (config && pending === 'save' && reason instanceof ApiError && reason.issues.length) {
      rejected = fieldProblems(config, reason.issues, nestedEdits);
      if (rejected.size === reason.issues.length) return;
    }
    error = errorMessage(reason);
  }

  async function load() {
    if (pending || unavailable) return;
    const signal = lifetime;
    pending = 'load';
    error = '';
    try {
      const result = validatedData(
        await api.GET(settingsPath, {
          params: { path },
          signal: readSignal(signal),
        }),
        validationMessages,
      );
      if (!signal.aborted) replace(result);
    } catch (reason) {
      if (!signal.aborted) {
        if (!editCount) config = undefined;
        failed(reason);
      }
    } finally {
      if (!signal.aborted) pending = undefined;
    }
  }

  async function submit(action: 'save' | 'reload') {
    if (!config || blocked || (action === 'save' ? !canSave : !config.can_reload)) return;
    confirmReload = false;
    pending = action;
    error = '';
    const values = action === 'save' ? submittedValues(fields, edits) : {};
    try {
      const result = validatedData(
        await api.POST(settingsPath, {
          params: { path },
          body: {
            action,
            values,
            revision: config.revision,
            structured: action === 'save' ? structuredEdits(nestedEdits) : undefined,
          },
          signal: AbortSignal.timeout(45000),
        }),
        validationMessages,
      );
      replace(result);
      status = action === 'save' ? 'Saved' : 'Reloaded from disk';
    } catch (reason) {
      failed(reason);
    } finally {
      pending = undefined;
    }
  }

  function discard() {
    if (stale) return void load();
    drafts.clear();
    nestedEdits.clear();
    rejected = undefined;
    expired = false;
    error = '';
    status = 'Discarded';
    adjusted = [];
    if (filter === 'changed' && !changed) filter = 'all';
  }

  function edited() {
    // Cross-field errors refer to the submitted snapshot and may be resolved by a related field.
    rejected = undefined;
    for (const [key, rule] of inactive) {
      if (rule.on_inactive === 'discard') {
        drafts.delete(key);
        nestedEdits.delete(key);
      }
    }
    if (!stale && !expired) error = '';
    status = 'No changes';
    adjusted = [];
  }

  async function reviewProblems() {
    setSearch('');
    group = null;
    filter = [...problems.keys()].every((key) => drafts.has(key) || nestedEdits.has(key))
      ? 'changed'
      : 'all';
    await tick();
    const field = editor?.querySelector('[data-invalid]');
    const target =
      field?.querySelector<HTMLElement>('[aria-invalid="true"]:enabled') ??
      field?.querySelector<HTMLElement>('summary, button:enabled');
    target?.focus({ preventScroll: true });
    (target ?? field)?.scrollIntoView({ block: 'center' });
  }

  function readSearch() {
    return new URLSearchParams(location.search).get('search') ?? '';
  }

  function setSearch(value: string) {
    search = value;
    const url = new URL(location.href);
    if (value) url.searchParams.set('search', value);
    else url.searchParams.delete('search');
    history.replaceState(history.state, '', url);
  }
</script>

<svelte:window
  onpopstate={() => (search = readSearch())}
  onbeforeunload={(event) => {
    if (editCount || pending === 'save') event.preventDefault();
  }}
/>

<div class="editor" aria-busy={!!pending}>
  {#if !config}
    <div class="panel" role="status">
      {#if error}{error}
        {#if expired}
          <a href={signInHref(location.pathname + location.search)}>Sign in</a>
        {:else}
          <button disabled={!!pending || unavailable} onclick={load}>Retry</button>
        {/if}
      {:else}{unavailable ? 'Waiting for the node…' : 'Loading settings…'}{/if}
    </div>
  {:else}
    <div class="panel toolbar">
      <label class="search">
        <Icon name="search" />
        <input
          type="search"
          aria-label="Search settings"
          placeholder="Search settings"
          value={search}
          oninput={(e) => setSearch(e.currentTarget.value)}
        />
      </label>
      {#if groups.length > 1}
        <select aria-label="Settings group" bind:value={group}>
          <option value={null}>All groups</option>
          {#each groups as name}<option>{name}</option>{/each}
        </select>
      {/if}
      <select aria-label="Filter settings" bind:value={filter}>
        <option value="all">All settings</option>
        <option value="changed">Changed</option>
        <option value="editable">Editable</option>
        <option value="restricted">Restricted</option>
      </select>
      <button
        disabled={blocked || !config.can_reload}
        title="Reload from disk"
        onclick={() => (changed ? (confirmReload = true) : void submit('reload'))}
      >
        <Icon name="refresh" />Reload
      </button>
    </div>
    <fieldset bind:this={editor} disabled={!!pending} aria-label="Game settings">
      {#each visible as { name, items, sections } (name)}
        <section class="panel panel-stack" aria-label={name}>
          <div class="panel-heading">
            <h2>{name}</h2>
            <span class="heading-meta muted">{items.length + sections.length} of {total}</span>
          </div>
          {#if items.length}<div class="field-grid" class:wide={items.length >= 3}>
              {#each items as item (item.key)}
                <SettingField
                  {item}
                  {path}
                  active={active && !unavailable && !pending && !inactive.has(item.key)}
                  reason={inactive.get(item.key)?.reason}
                  revision={config.revision}
                  edit={drafts.get(item.key)}
                  error={problems.get(item.key)}
                  update={(value, clear) => {
                    if (!config) return;
                    change(config, drafts, item, value, clear);
                    edited();
                  }}
                />
              {/each}
            </div>{/if}
          {#each sections as item (item.key)}
            <StructuredField
              {item}
              draft={nestedEdits.get(item.key)}
              invalidPath={rejected?.get(item.key)?.path}
              reason={inactive.get(item.key)?.reason}
              settings={byKey}
              {edits}
              error={problems.get(item.key)}
              update={(next) => {
                if (unchanged(item, next)) nestedEdits.delete(item.key);
                else nestedEdits.set(item.key, next);
                edited();
              }}
            />
          {/each}
        </section>
      {:else}
        <div class="panel" role="status">
          {#if total}
            No matching settings.
            <button
              onclick={() => {
                setSearch('');
                filter = 'all';
                group = null;
              }}>Clear filters</button
            >
          {:else}No settings are available for this app.{/if}
        </div>
      {/each}
    </fieldset>
    <footer class="save-bar">
      <div class="save-bar-status" aria-live="polite">
        {#if pending}<Icon name="spinner" />{pending === 'save' ? 'Saving…' : 'Loading…'}
        {:else if unavailable}Node unavailable
        {:else}
          {#if editCount}<strong>{editCount} unsaved</strong>{/if}
          {#if config.pending_change_count}<span>{config.pending_change_count} pending on node</span
            >{/if}
          {#if !changed}
            <span>{status}</span>
            {#if adjusted.length}<span>Adjusted by node · {adjusted.join(', ')}</span>{/if}
          {/if}
        {/if}
      </div>
      <div class="save-bar-actions action-group">
        <button disabled={!!pending || (stale ? unavailable : !editCount)} onclick={discard}>
          <Icon name="undo" />{stale ? 'Discard & load latest' : 'Discard'}</button
        >
        <button class="primary" disabled={!canSave} onclick={() => submit('save')}>
          <Icon name="save" />{config.pending_change_count ? 'Save all' : 'Save'}</button
        >
      </div>
      {#if error || problems.size || notices.length || conflicts.length || !config.can_save}
        <div class="save-bar-feedback">
          {#if error}<div role="alert">
              {error}
              {#if expired}<a
                  target="_blank"
                  rel="noopener"
                  href={signInHref(location.pathname + location.search)}>Sign in ↗</a
                >{/if}
            </div>{/if}
          {#if !config.can_save}<p>You do not have permission to save the pending settings.</p>{/if}
          {#each conflicts as rule}
            <div role="alert">
              Resolve edits tied to {byKey.get(rule.source)?.label} before saving.
              {#if edits.get(rule.source) !== undefined}
                <button
                  onclick={() => {
                    drafts.delete(rangeBases.get(rule.source) ?? rule.source);
                    edited();
                  }}>Undo {byKey.get(rule.source)?.label} change</button
                >
              {/if}
              {#if rule.targets.some((key) => byKey.get(key)?.has_pending_value)}
                <span>Reload to clear pending node edits.</span>
              {:else}
                <button
                  onclick={() => {
                    discardEdits(rule.targets, drafts, nestedEdits);
                    edited();
                  }}>Discard conflicting edits</button
                >
              {/if}
            </div>
          {/each}
          {#if problems.size}
            <button onclick={reviewProblems}>Review invalid settings ({problems.size})</button>
          {/if}
          {#each notices as notice}<p role="status">{notice}</p>{/each}
        </div>
      {/if}
    </footer>
  {/if}
</div>

{#if confirmReload}
  <Dialog title="Reload settings from disk?" onclose={() => (confirmReload = false)}>
    <p>This discards your unsaved edits and your pending changes on the node.</p>
    <div class="actions">
      <button onclick={() => (confirmReload = false)}>Cancel</button>
      <button class="danger" disabled={blocked} onclick={() => submit('reload')}
        >Reload from disk</button
      >
    </div>
  </Dialog>
{/if}

<style>
  .editor,
  fieldset {
    display: grid;
    gap: var(--layout-gap);
    min-width: 0;
  }
  fieldset {
    border: 0;
    padding: 0;
    margin: 0;
  }
  .editor {
    padding-bottom: 10px;
  }
  .toolbar {
    display: flex;
    flex-wrap: wrap;
    background: var(--mod-border);
    padding: 0;
    gap: 1px;
  }
  .toolbar > * {
    flex: 1 1 8rem;
  }
  .toolbar .search {
    display: flex;
    flex: 5 1 16rem;
    align-items: center;
    padding-left: 12px;
    color: var(--mod-muted);
    background: var(--mod-card);
  }
  .toolbar :is(select, input, button) {
    width: 0;
    min-width: 0;
    background: var(--mod-card);
    border: 0;
  }
  .toolbar input {
    flex: 1;
  }
  .panel-stack {
    padding: 0;
    gap: 0;
  }
  .panel-heading {
    margin: 0;
  }
  .heading-meta,
  .save-bar-status,
  .save-bar-feedback {
    font-size: 0.78rem;
  }
  .save-bar-status {
    color: var(--mod-muted);
    flex-wrap: wrap;
  }
  strong,
  a {
    color: var(--mod-accent-text);
  }
  .save-bar-feedback {
    max-height: 24dvh;
    overflow: auto;
  }
  .save-bar-feedback p {
    margin: 0;
  }
  [role='alert'] {
    color: var(--mod-negative-text);
  }
  fieldset :global(:is(input, select, button, textarea)) {
    scroll-margin-block: calc(var(--pinned) + 64px) 100px;
  }
  @media (min-width: 1000px) {
    .field-grid.wide {
      grid-template-columns: repeat(3, minmax(0, 1fr));
    }
  }
  @media (max-width: 680px) {
    .toolbar .search {
      flex-basis: 100%;
    }
    .toolbar > * {
      flex-basis: 6rem;
    }
  }
</style>
