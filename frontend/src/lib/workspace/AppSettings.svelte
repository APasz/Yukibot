<script lang="ts">
  import { getAbortSignal, tick, untrack } from 'svelte';
  import { SvelteMap, SvelteSet } from 'svelte/reactivity';
  import Icon from '../Icon.svelte';
  import Dialog from '../Dialog.svelte';
  import { api, ApiError, errorMessage, readSignal, sessionExpired, validatedData } from '../api';
  import { signInHref } from '../signin';
  import { minimumPageSize, pageSizeOptions, type AppSettingsPageSize } from '../user-settings';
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
    groupedSettings,
    settingSource,
    visibleSettings,
    type Dependency,
    type Order,
    type Condition,
    type Filter,
    type Setting,
    type Settings,
    type StructuredSetting,
  } from './settings';

  let {
    path,
    active,
    disabledReason,
    defaultPageSize,
  }: {
    path: InstancePath;
    active: boolean;
    disabledReason?: string;
    defaultPageSize: AppSettingsPageSize;
  } = $props();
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
  let editingKey = $state<string>();
  let pressedKey = $state<string>();
  let group = $state<string | null>(null);
  let source = $state<string | null>(null);
  let order = $state<Order>('group');
  let pageSize = $state(untrack(() => defaultPageSize));
  let page = $state(0);
  const openEditors = new SvelteSet<string>();
  let reviewing = $state<string>();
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
  const groups = $derived(groupedSettings([...editors, ...nested]));
  const rows = $derived([...groups.values()].flat());
  const sources = $derived([...new Set(rows.map(settingSource))]);
  const visible = $derived(
    visibleSettings(rows, {
      search,
      group,
      source,
      order,
      filter,
      edited: (key) => drafts.has(key) || nestedEdits.has(key) || keepVisible(key),
      inactive: (key) => inactive.has(key),
      invalid: (key) => problems.has(key) || keepVisible(key),
    }),
  );
  const limit = $derived(pageSize === 'all' ? Math.max(1, visible.length) : pageSize);
  const lastPage = $derived(Math.max(0, Math.ceil(visible.length / limit) - 1));
  const currentPage = $derived(Math.min(page, lastPage));
  const start = $derived(currentPage * limit);
  const pageRows = $derived(lastPage ? visible.slice(start, start + limit) : visible);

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
  const unavailable = $derived(!!disabledReason);
  const blocked = $derived(!!pending || unavailable || stale);
  const changed = $derived(!!editCount || !!config?.pending_change_count);
  export function writeBlockReason() {
    if (pending === 'save' || pending === 'reload')
      return 'Waiting for Settings to finish updating…';
    if (editCount) return 'Save or discard your Settings edits before continuing.';
  }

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
    if (group !== null && !groups.has(group)) group = null;
    if (source !== null && !sources.includes(source)) source = null;
    for (const key of openEditors)
      if (!nested.some((field) => field.key === key)) openEditors.delete(key);
    clearEmptyFilter();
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

  function clearEmptyFilter() {
    editingKey = pressedKey = undefined;
    if ((filter === 'changed' && !changed) || (filter === 'errors' && !problems.size))
      filter = 'all';
  }

  // A partial input can match the saved value or clear an error mid-keystroke.
  function keepEditing({ target }: FocusEvent) {
    if (
      (target instanceof HTMLInputElement && target.type !== 'checkbox') ||
      target instanceof HTMLTextAreaElement
    )
      editingKey = target.closest<HTMLElement>('[data-setting]')?.dataset.setting;
  }

  function keepVisible(key: string) {
    return key === editingKey || key === pressedKey;
  }

  // Blur precedes click. Removing the row during a press moves the button under the pointer.
  function releasePress() {
    if (pressedKey) requestAnimationFrame(() => (pressedKey = undefined));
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
    clearEmptyFilter();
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

  function showSettings(next: Filter) {
    setSearch('');
    group = null;
    source = null;
    filter = next;
  }

  function resizePage(size: AppSettingsPageSize) {
    const first = start;
    pageSize = size;
    void showRow(first);
  }

  function dependency(key: string): Dependency | undefined {
    const rule = inactive.get(key);
    if (!rule) return;
    const owner = rangeBases.get(rule.source) ?? rule.source;
    return {
      reason: rule.reason,
      label: byKey.get(owner)!.label,
      show: () => revealField(owner),
    };
  }

  function revealField(key?: string) {
    // Keep a row mounted while the user corrects an error, even if it stops matching.
    showSettings('all');
    if (key === undefined) {
      const invalid = visible.find((item) => problems.has(item.key));
      if (!invalid) return;
      // A blocked draft stays intact, but only its selector can re-enable it.
      const selector = inactive.get(invalid.key)?.source;
      key = selector ? (rangeBases.get(selector) ?? selector) : invalid.key;
    }
    void showRow(
      visible.findIndex((item) => item.key === key),
      'input',
    );
  }

  async function showRow(index: number, focus: 'row' | 'input' = 'row') {
    const item = visible[index];
    if (!item) return;
    page = Math.floor(index / limit);
    if (focus === 'input' && 'renderer' in item) {
      openEditors.add(item.key);
      // Let the editor reveal the affected subfield before looking for a focus target.
      reviewing = item.key;
    }
    await tick();
    reviewing = undefined;
    const field = editor?.querySelector<HTMLElement>(`[data-setting="${CSS.escape(item.key)}"]`);
    if (!field) return;
    if (focus === 'row') {
      (index === start ? editor : field)?.scrollIntoView({ block: 'start' });
      field
        .querySelector<HTMLButtonElement>('button[aria-expanded]')
        ?.focus({ preventScroll: true });
      return;
    }
    const target =
      field.querySelector<HTMLElement>('[aria-invalid="true"]:enabled') ??
      field.querySelector<HTMLElement>(
        '[data-draft] :is(input:not([type=range]), select, button, textarea):enabled',
      ) ??
      field.querySelector<HTMLElement>('button:enabled');
    (target ?? field).scrollIntoView({ block: 'center' });
    target?.focus({ preventScroll: true });
  }

  function readSearch() {
    return new URLSearchParams(location.search).get('search') ?? '';
  }

  function setSearch(value: string) {
    page = 0;
    if (value === search) return;
    search = value;
    const url = new URL(location.href);
    if (value) url.searchParams.set('search', value);
    else url.searchParams.delete('search');
    history.replaceState(history.state, '', url);
  }
</script>

<svelte:window
  onpointerup={releasePress}
  onpointercancel={releasePress}
  onpopstate={() => {
    page = 0;
    search = readSearch();
  }}
  onbeforeunload={(event) => {
    if (editCount || pending === 'save') event.preventDefault();
  }}
/>

<div class="editor" aria-busy={!!pending} onpointerdowncapture={() => (pressedKey = editingKey)}>
  {#if !config}
    <div class="panel" role="status">
      {#if error}{error}
        {#if expired}
          <a href={signInHref(location.pathname + location.search)}>Sign in</a>
        {:else}
          <button disabled={!!pending || unavailable} onclick={load}>Retry</button>
        {/if}
      {:else}{disabledReason ?? 'Loading settings…'}{/if}
    </div>
  {:else}
    <div class="panel toolbar">
      <label class="search">
        <Icon name="search" />
        <input
          type="search"
          aria-label="Search settings"
          placeholder="Search settings or keys"
          value={search}
          oninput={(e) => setSearch(e.currentTarget.value)}
        />
      </label>
      {#if sources.length > 1}
        <select aria-label="Source" bind:value={source} onchange={() => (page = 0)}>
          <option value={null}>All sources</option>
          {#each sources as name}<option>{name}</option>{/each}
        </select>
      {/if}
      {#if groups.size > 1}
        <select aria-label="Settings group" bind:value={group} onchange={() => (page = 0)}>
          <option value={null}>All groups</option>
          {#each groups.keys() as name}<option>{name}</option>{/each}
        </select>
      {/if}
      <select aria-label="Filter settings" bind:value={filter} onchange={() => (page = 0)}>
        <option value="all">All settings</option>
        <option value="changed">Changed</option>
        <option value="editable">Editable</option>
        <option value="restricted">Restricted</option>
        <option value="errors">Errors</option>
      </select>
      <select aria-label="Order" bind:value={order} onchange={() => (page = 0)}>
        <option value="group">By group</option>
        <option value="label">Name A–Z</option>
        <option value="source">By source</option>
      </select>
      <button
        disabled={blocked || !config.can_reload}
        aria-label="Reload"
        title="Reload from disk"
        onclick={() => (changed ? (confirmReload = true) : void submit('reload'))}
      >
        <Icon name="refresh" /><span>Reload</span>
      </button>
    </div>
    <fieldset
      bind:this={editor}
      disabled={!!pending}
      aria-label="Game settings"
      onfocusin={keepEditing}
      onfocusout={() => (editingKey = undefined)}
    >
      <div class="heading" aria-hidden="true">
        <span>Setting</span><span>Saved</span><span>Draft</span>
      </div>
      {#each pageRows as item (item.key)}
        {#if 'renderer' in item}
          <StructuredField
            {item}
            draft={nestedEdits.get(item.key)}
            open={openEditors.has(item.key)}
            reviewing={reviewing === item.key}
            toggle={() =>
              openEditors.has(item.key) ? openEditors.delete(item.key) : openEditors.add(item.key)}
            invalidPath={rejected?.get(item.key)?.path}
            dependency={dependency(item.key)}
            settings={byKey}
            {edits}
            error={problems.get(item.key)}
            update={(next) => {
              if (unchanged(item, next)) nestedEdits.delete(item.key);
              else nestedEdits.set(item.key, next);
              edited();
            }}
          />
        {:else}
          <SettingField
            {item}
            {path}
            active={active && !unavailable && !pending && !inactive.has(item.key)}
            dependency={dependency(item.key)}
            revision={config.revision}
            edit={drafts.get(item.key)}
            error={problems.get(item.key)}
            update={(value, clear) => {
              if (!config) return;
              change(config, drafts, item, value, clear);
              edited();
            }}
          />
        {/if}
      {:else}
        <div class="panel" role="status">
          {#if rows.length}
            No matching settings.
            <button onclick={() => showSettings('all')}>Clear filters</button>
          {:else}No settings are available for this app.{/if}
        </div>
      {/each}
      {#if visible.length}
        <div class="pages">
          <span aria-live="polite">{start + 1}–{start + pageRows.length} of {visible.length}</span>
          {#if visible.length > minimumPageSize}
            <select aria-label="Rows per page" bind:value={() => pageSize, resizePage}>
              {#each pageSizeOptions as { size, label }}
                <option value={size}>{label}</option>
              {/each}
            </select>
          {/if}
          {#if lastPage}
            <button
              aria-label="Previous page"
              disabled={!currentPage}
              onclick={() => showRow(start - limit)}><Icon name="arrow-left" /></button
            >
            <button
              aria-label="Next page"
              disabled={currentPage === lastPage}
              onclick={() => showRow(start + limit)}><Icon name="arrow-right" /></button
            >
          {/if}
        </div>
      {/if}
    </fieldset>
    <footer class="save-bar">
      <div class="save-bar-status" aria-live="polite">
        {#if pending}<Icon name="spinner" />{pending === 'save' ? 'Saving…' : 'Loading…'}
        {:else if disabledReason}{disabledReason}
        {:else}
          {#if editCount}<strong>{editCount} unsaved</strong>{/if}
          {#if config.pending_change_count}<span>{config.pending_change_count} pending on node</span
            >{/if}
          {#if problems.size}
            <button class="review bad" onclick={() => revealField()}>
              Review invalid settings ({problems.size})
            </button>
          {:else if changed}
            <button
              class="review"
              onclick={() => showSettings(filter === 'changed' ? 'all' : 'changed')}
            >
              {filter === 'changed' ? 'Show all' : 'Review changes'}
            </button>
          {/if}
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
      {#if error || notices.length || conflicts.length || !config.can_save}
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
    min-width: 0;
  }
  fieldset {
    container: settings / inline-size;
    grid-template-columns: minmax(0, 1fr);
    border: 1px solid var(--mod-border);
    border-top: 0;
    padding: 0;
    margin: 0;
  }
  .editor {
    padding-bottom: 10px;
  }
  .save-bar {
    margin-top: var(--layout-gap);
  }
  .toolbar,
  .pages {
    --focus-outline-offset: -2px;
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
  .heading,
  .pages {
    display: grid;
    align-items: center;
    background: var(--mod-card-2);
    color: var(--mod-muted);
    font-size: 0.76rem;
  }
  fieldset > :global(*) {
    --row-pad: 10px;
    --row-gap: 12px;
    --indent: calc(var(--row-pad) + 24px);
    --columns: minmax(150px, 1fr) minmax(80px, 0.59fr) minmax(280px, 1.86fr)
      var(--undo-width, var(--control-height));
  }
  .heading {
    grid-template-columns: var(--columns);
    gap: var(--row-gap);
    padding: 8px var(--row-pad);
    font-weight: 650;
  }
  .heading span:first-child {
    padding-left: 24px;
  }
  .pages {
    display: flex;
    border-top: 1px solid var(--mod-border);
  }
  .pages span {
    margin-right: auto;
    padding: 6px 10px;
  }
  .pages :is(button, select),
  .review {
    background: transparent;
    color: var(--mod-muted);
    font-size: inherit;
    border: 0;
    width: auto;
  }
  .pages button {
    width: var(--control-height);
    padding: 0;
  }
  .review {
    min-height: 0;
    padding: 0 4px;
  }
  .review.bad {
    color: var(--mod-negative-text);
  }
  @media (pointer: fine) and (min-width: 721px) {
    fieldset {
      --control-height: 32px;
      --undo-width: 24px;
    }
    @container settings (width > 640px) {
      fieldset > :global(.setting) {
        --row-inset: 0px;
        --row-control-border: 0px;
      }
    }
    fieldset :global(:is(input:not([type='range'], [type='checkbox']), select, button)) {
      padding-block: 4px;
    }
  }
  @container settings (max-width:800px) {
    fieldset > :global(*) {
      --row-pad: 7px;
      --row-gap: 7px;
    }
  }
  @container settings (max-width:640px) {
    .heading {
      display: none;
    }
    fieldset > :global(*) {
      --row-pad: 9px;
      --indent: 16px;
      --columns: minmax(0, 1fr) minmax(0, 32%) var(--control-height);
    }
  }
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
  fieldset,
  fieldset > :global(.setting),
  .toolbar :is(input, select, button),
  fieldset :global(:is(input, select, button, textarea)) {
    scroll-margin-block: calc(var(--pinned) + 64px) 100px;
  }
  @media (max-width: 680px) {
    .toolbar > * {
      flex-basis: calc(50% - 1px);
    }
    .toolbar .search {
      order: -2;
      flex-basis: calc(100% - var(--control-height) - 1px);
    }
    .toolbar button {
      order: -1;
      flex: 0 0 var(--control-height);
      padding: 0;
    }
    .toolbar button span {
      display: none;
    }
  }
</style>
