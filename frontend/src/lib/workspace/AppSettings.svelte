<script lang="ts">
  import ErrorToast from '../notifications/ErrorToast.svelte';
  import { getAbortSignal, tick, untrack } from 'svelte';
  import { SvelteMap } from 'svelte/reactivity';
  import Icon from '../Icon.svelte';
  import Dialog from '../Dialog.svelte';
  import {
    api,
    ApiError,
    errorMessage,
    readSignal,
    requireData,
    sessionExpired,
    validatedData,
  } from '../api';
  import { signInHref } from '../signin';
  import { useNotificationBar } from '../notifications';
  import type { AppSettingsPageSize, HiddenValueStyle } from '../user-settings';
  import SettingsToolbar from './SettingsToolbar.svelte';
  import SettingsPages from './SettingsPages.svelte';
  import { settingsPage } from './settings-list';
  import { settingsPath, validationMessages, type InstancePath } from './api';
  import { indexRangeBases, pairRanges } from './ranges';
  import { change, nativeEdits, type ScalarDraft } from './settings-draft.svelte';
  import SettingField from './SettingField.svelte';
  import StructuredField from './StructuredField.svelte';
  import { fieldProblems, structuredEdits, structuredError, unchanged } from './structured';
  import { remainingAccess, type PlayerAccess } from './player-access';
  import {
    adjustedLabels,
    dependencyNotices,
    inactiveConditions,
    initialValue,
    linkedMaximums,
    restoredFields,
    submittedValues,
    validationError,
    groupedSettings,
    settingGroup,
    settingSource,
    visibleSettings,
    type Dependency,
    type Order,
    type Condition,
    type Filter,
    type RevealResult,
    type Setting,
    type Settings,
    type StructuredSetting,
  } from './settings';

  let {
    path,
    active,
    online,
    openPlayers,
    playersOpened,
    disabledReason,
    defaultPageSize,
    hiddenValueStyle,
  }: {
    path: InstancePath;
    active: boolean;
    online: readonly string[];
    openPlayers: boolean;
    playersOpened: () => void;
    disabledReason?: string;
    defaultPageSize: AppSettingsPageSize;
    hiddenValueStyle: HiddenValueStyle;
  } = $props();
  const notificationBar = useNotificationBar();
  let config = $state.raw<Settings>();
  const drafts = new SvelteMap<string, ScalarDraft>();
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
  let disconnects = $state.raw<PlayerAccess['disconnects']>([]);
  let search = $state(readSearch());
  let filter = $state<Filter>('all');
  let editingKey = $state<string>();
  let pressedKey = $state<string>();
  let group = $state<string | null>(null);
  let source = $state<string | null>(null);
  let order = $state<Order>('group');
  let pageSize = $state(untrack(() => defaultPageSize));
  let page = $state(0);
  let focusedKey = $state<string>();
  let reviewing = $state<string>();
  let lifetime: AbortSignal;
  let editor = $state<HTMLFieldSetElement>();
  let saveBarHeight = $state(0);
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
  const limits = $derived(linkedMaximums(byKey, edits));
  const editors = $derived(pairRanges(fields, byKey, rangeBases));
  const nested = $derived(config?.structured?.fields ?? []);
  const focused = $derived(nested.find((item) => item.key === focusedKey));
  const playerAccess = $derived(nested.find((item) => item.renderer === 'player-access'));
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
  const allRows = $derived([...editors, ...nested]);
  const sources = $derived([...new Set(allRows.map(settingSource))]);
  const groups = $derived(groupedSettings(allRows, source));
  const rows = $derived(group === null ? [...groups.values()].flat() : (groups.get(group) ?? []));
  const visible = $derived(
    visibleSettings(rows, {
      search,
      order,
      filter,
      edited: (key) => drafts.has(key) || nestedEdits.has(key) || keepVisible(key),
      inactive: (key) => inactive.has(key),
      invalid: (key) => problems.has(key) || keepVisible(key),
    }),
  );
  const { limit, start, rows: pageRows } = $derived(settingsPage(visible, pageSize, page));
  const showGroups = $derived(
    order === 'group' &&
      !search.trim() &&
      visible.length > 1 &&
      settingGroup(visible[0]!) !== settingGroup(visible[visible.length - 1]!),
  );

  const nestedProblems = $derived.by(() => {
    const issues = new Map<string, string>();
    for (const item of nested) {
      const draft = nestedEdits.get(item.key);
      // The server validates the installed spawn rules on every save.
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
    for (const [key, draft] of drafts) {
      if (draft.error) issues.set(key, draft.error);
    }
    for (const [key, item] of limits) {
      if (issues.has(key)) continue;
      const source = byKey.get(item.hints.max_value_key!)!;
      if (
        !drafts.has(key) &&
        !drafts.has(source.key) &&
        !item.has_pending_value &&
        !source.has_pending_value
      )
        continue;
      const value = edits.get(key) ?? initialValue(item);
      if (!validationError(item, value)) continue;
      const message = `${item.label} cannot exceed ${source.label} (${item.max_value}).`;
      issues.set(key, message);
      if (drafts.has(source.key)) issues.set(source.key, message);
    }
    return issues;
  });
  const unavailable = $derived(!!disabledReason);
  const writeBlock = $derived.by(() => {
    if (disabledReason) return disabledReason;
    if (pending) return 'Wait for the current action to finish.';
    if (stale) return 'Load the latest settings first.';
  });
  const changed = $derived(!!editCount || !!config?.pending_change_count);
  export function writeBlockReason() {
    if (pending === 'save' || pending === 'reload')
      return 'Waiting for Settings to finish updating…';
    if (editCount) return 'Save or discard your Settings edits before continuing.';
  }

  const reloadBlock = $derived(
    writeBlock ?? (config?.can_reload ? undefined : 'You cannot reload these settings.'),
  );
  const savePermissionMessage = 'You do not have permission to save these settings.';
  const saveBlock = $derived.by(() => {
    if (writeBlock) return writeBlock;
    if (!config?.can_save) return savePermissionMessage;
    if (!changed) return 'No changes to save.';
    if (problems.size) return 'Correct the invalid settings first.';
    if (conflicts.length) return 'Resolve the conflicting changes first.';
  });

  $effect(() => {
    if (!active || unavailable) return;
    lifetime = getAbortSignal();
    untrack(() => {
      if (!editCount && !pending) void load();
    });
    return () => {
      if (pending === 'load') pending = undefined;
      confirmReload = false;
      disconnects = [];
      cancelReview();
    };
  });

  $effect(() => {
    if (!active || !openPlayers || pending || !config) return;
    playersOpened();
    if (playerAccess) untrack(() => revealField(playerAccess.key));
    else error = 'Player Access is unavailable on this node.';
  });

  function indexSettings(items: Setting[]) {
    return new Map(items.map((item) => [item.key, item]));
  }

  function clearDrafts() {
    drafts.clear();
    nestedEdits.clear();
    rejected = undefined;
    stale = expired = false;
    error = '';
    cancelReview();
    clearEmptyFilter();
  }

  function replace(data: Settings) {
    adjusted = pending === 'save' ? adjustedLabels(byKey, edits, data.settings) : [];
    config = data;
    clearDrafts();
    clearUnavailableFilters();
    if (!focused) focusedKey = undefined;
  }

  function staleRevision(reason: unknown) {
    return reason instanceof ApiError && reason.status === 412;
  }

  function failed(reason: unknown) {
    stale ||= staleRevision(reason);
    expired = sessionExpired(reason);
    if (config && pending === 'save' && reason instanceof ApiError && reason.issues.length) {
      rejected = fieldProblems(config, reason.issues, nestedEdits);
      if (rejected.size === reason.issues.length) return;
    }
    error = errorMessage(reason);
  }

  async function reveal(key: string, signal: AbortSignal): Promise<RevealResult | undefined> {
    if (!config) return;
    try {
      // Never display a response body or a parser diagnostic as a reveal error.
      const value = requireData(
        await api.POST(`${settingsPath}/reveal`, {
          params: { path },
          body: { revision: config.revision, key },
          signal: readSignal(signal),
        }),
        { 412: 'Settings changed elsewhere. Load the latest settings before continuing.' },
      );
      if (signal.aborted) return;
      if (typeof value !== 'string') throw new Error('Invalid reveal response.');
      if (expired) {
        expired = false;
        error = '';
      }
      return { status: 'revealed', value };
    } catch (reason) {
      if (signal.aborted) return;
      // Only failures that require editor-wide recovery belong in the save bar.
      if (sessionExpired(reason) || staleRevision(reason)) {
        failed(reason);
        return;
      }
      return {
        status: 'failed',
        message: reason instanceof ApiError ? reason.message : 'Unable to reveal the saved value.',
      };
    }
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
    if (!config || (action === 'save' ? saveBlock : reloadBlock)) return;
    confirmReload = false;
    const confirmed = disconnects.map((player) => player.player_id ?? player.name);
    disconnects = [];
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
            structured: action === 'save' ? structuredEdits(nestedEdits, confirmed) : undefined,
          },
          signal: AbortSignal.timeout(45000),
        }),
        validationMessages,
      );
      const access = result.structured?.fields.find((item) => item.renderer === 'player-access');
      const previous = action === 'save' && playerAccess && nestedEdits.get(playerAccess.key);
      if (previous && !access) {
        stale = true;
        error = 'Cannot verify Player Access. Load the latest settings before saving again.';
        return;
      }
      if (access?.disconnects.length) {
        disconnects = access.disconnects;
        return;
      }
      const remaining =
        access && previous && previous.renderer === 'player-access'
          ? remainingAccess(access, previous)
          : undefined;
      replace(result);
      if (access && (access.failure || remaining)) {
        if (remaining) nestedEdits.set(access.key, remaining);
        stale = !access.can_edit;
        error =
          access.failure ?? 'Player access changed during the save. Review the remaining edits.';
        status = 'Check Player Access';
        revealField(access.key);
        return;
      }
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
    clearDrafts();
    status = 'Discarded';
    adjusted = [];
  }

  function discardField(key: string) {
    drafts.delete(key);
    nestedEdits.delete(key);
  }

  function edited() {
    // Cross-field errors refer to the submitted snapshot and may be resolved by a related field.
    rejected = undefined;
    for (const [key, rule] of inactive) {
      if (rule.on_inactive === 'discard') discardField(key);
    }
    if (!stale && !expired) error = '';
    status = 'No changes';
    if (adjusted.length) adjusted = [];
  }

  function clearUnavailableFilters() {
    if (source !== null && !sources.includes(source)) {
      source = null;
      page = 0;
    }
    if (group !== null && !groups.has(group)) {
      group = null;
      page = 0;
    }
  }

  function setSource(value: string | null) {
    source = value;
    clearUnavailableFilters();
    page = 0;
  }

  function showSettings(next: Filter) {
    focusedKey = undefined;
    setSearch('');
    group = null;
    source = null;
    filter = next;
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

  async function toggleFocus(key: string) {
    cancelReview();
    focusedKey = focusedKey === key ? undefined : key;
    if (!focusedKey) clearEmptyFilter();
    await tick();
    const target = focused
      ? editor?.querySelector<HTMLButtonElement>('[data-back]')
      : (editor?.querySelector<HTMLButtonElement>(
          `[data-setting="${CSS.escape(key)}"] [data-open]`,
        ) ?? editor?.querySelector<HTMLButtonElement>('button:enabled'));
    target?.focus({ preventScroll: true });
    (target ?? editor)?.scrollIntoView({ block: focused ? 'start' : 'nearest' });
  }

  function revealField(key?: string) {
    if (key === undefined) {
      const invalid = allRows.find((item) => problems.has(item.key));
      if (!invalid) return;
      // A blocked draft stays intact, but only its selector can re-enable it.
      const selector = inactive.get(invalid.key)?.source;
      key = selector ? (rangeBases.get(selector) ?? selector) : invalid.key;
    }
    if (nested.some((item) => item.key === key)) {
      focusedKey = reviewing = key;
      return;
    }
    showSettings('all');
    void showRow(
      visible.findIndex((item) => item.key === key),
      'input',
    );
  }

  async function showRow(index: number, focus: 'row' | 'input' = 'row') {
    const item = visible[index];
    if (!item) return;
    page = Math.floor(index / limit);
    await tick();
    const field = editor?.querySelector<HTMLElement>(`[data-setting="${CSS.escape(item.key)}"]`);
    if (!field) return;
    if (focus === 'row') {
      (index === start ? editor : field)?.scrollIntoView({ block: 'start' });
      field
        .querySelector<HTMLButtonElement>('button[aria-expanded]')
        ?.focus({ preventScroll: true });
      return;
    }
    focusInput(field);
  }

  function cancelReview() {
    reviewing = undefined;
  }

  // A nested editor must finish loading and selecting the affected subfield before focus moves.
  function reviewEditor(element: HTMLElement) {
    const signal = getAbortSignal();
    void tick().then(() => {
      if (signal.aborted || !reviewing) return;
      cancelReview();
      const field = element.closest<HTMLElement>('[data-setting]');
      if (field) focusInput(field);
    });
  }

  function focusInput(field: HTMLElement) {
    const target =
      field.querySelector<HTMLElement>('[aria-invalid="true"]:enabled') ??
      field.querySelector<HTMLElement>(
        ':is([data-draft],.nested) :is(input:not([type=range]), select, button, textarea):enabled',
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
  onfocusin={cancelReview}
  onpointerdown={cancelReview}
  onpointerup={releasePress}
  onpointercancel={releasePress}
  onpopstate={() => {
    cancelReview();
    focusedKey = undefined;
    page = 0;
    search = readSearch();
  }}
  onbeforeunload={(event) => {
    if (editCount || pending === 'save') event.preventDefault();
  }}
/>

<div
  class="editor"
  style:--save-bar-height={saveBarHeight + 'px'}
  aria-busy={!!pending}
  onpointerdowncapture={() => (pressedKey = editingKey)}
>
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
    {#snippet reload()}
      <button
        disabled={!!reloadBlock}
        aria-label="Reload"
        data-tooltip={reloadBlock ?? 'Reload from disk'}
        onclick={() => (changed ? (confirmReload = true) : void submit('reload'))}
      >
        <Icon name="refresh" /><span>Reload</span>
      </button>
    {/snippet}
    {#if !focused}
      <SettingsToolbar
        {search}
        onsearch={setSearch}
        {groups}
        bind:group
        resetPage={() => (page = 0)}
      >
        {#snippet sourcesFilter()}
          {#if sources.length > 1}
            <select aria-label="Source" bind:value={() => source, setSource}>
              <option value={null}>All sources</option>
              {#each sources as name}<option>{name}</option>{/each}
            </select>
          {/if}
        {/snippet}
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
        {@render reload()}
      </SettingsToolbar>
    {/if}
    <fieldset
      bind:this={editor}
      disabled={!!pending || unavailable}
      aria-label="Game settings"
      onfocusin={keepEditing}
      onfocusout={() => (editingKey = undefined)}
    >
      {#if !focused}<div class="heading" aria-hidden="true">
          <span>Setting</span><span>Saved</span><span>Draft</span>
        </div>
      {/if}
      {#each focused ? [focused] : pageRows as item, index (item.key)}
        {@const previous = pageRows[index - 1]}
        {@const error = problems.get(item.key)}
        {@const restriction = dependency(item.key)}
        {#if !focused && showGroups && (!previous || settingGroup(item) !== settingGroup(previous))}
          <h3 class="group-heading">{settingGroup(item)}</h3>
        {/if}
        {#if 'renderer' in item}
          <StructuredField
            {item}
            {path}
            {online}
            draft={nestedEdits.get(item.key)}
            open={!!focused}
            {reload}
            review={reviewing === item.key ? reviewEditor : undefined}
            toggle={() => toggleFocus(item.key)}
            invalidPath={rejected?.get(item.key)?.path}
            dependency={restriction}
            {error}
            update={(next) => {
              if (unchanged(item, next)) nestedEdits.delete(item.key);
              else nestedEdits.set(item.key, next);
              edited();
            }}
          />
        {:else}
          {@const field = limits.get(item.key) ?? item}
          {@const edit = drafts.get(item.key)?.value}
          <SettingField
            item={field}
            reveal={stale ? undefined : reveal}
            {hiddenValueStyle}
            active={active && !unavailable && !pending && !restriction}
            dependency={restriction}
            revision={config.revision}
            {edit}
            {error}
            update={(value, clear) => {
              change(fields, drafts, item, value, clear);
              edited();
            }}
          />
        {/if}
      {:else}
        <div class="panel" role="status">
          {#if allRows.length}
            No matching settings.
            <button onclick={() => showSettings('all')}>Clear filters</button>
          {:else}No settings are available for this app.{/if}
        </div>
      {/each}
      {#if !focused}<SettingsPages
          total={visible.length}
          {start}
          bind:pageSize
          {limit}
          onpage={showRow}
        />{/if}
    </fieldset>
    <footer
      class="save-bar"
      bind:offsetHeight={saveBarHeight}
      {@attach active ? notificationBar : undefined}
    >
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
        <button
          class="primary"
          disabled={!!saveBlock}
          data-tooltip={saveBlock}
          onclick={() => submit('save')}
        >
          <Icon name="save" />{config.pending_change_count ? 'Save all' : 'Save'}</button
        >
      </div>
      {#if error}
        <ErrorToast
          title="App settings"
          message={error}
          signIn={expired ? signInHref(location.pathname + location.search) : undefined}
        />
      {/if}
      {#if notices.length || conflicts.length || !config.can_save}
        <div class="save-bar-feedback">
          {#if !config.can_save}<p>{savePermissionMessage}</p>{/if}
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
                    rule.targets.forEach(discardField);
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

{#if disconnects.length && active}
  <Dialog title="Save player access changes?" onclose={() => (disconnects = [])}>
    <p>The server may disconnect these players.</p>
    <ul class="disconnects">
      {#each disconnects as player}
        <li>
          <strong>{player.name}</strong> · {player.reason}
          {#if player.player_id && player.name !== player.player_id}<br /><code
              >{player.player_id}</code
            >{/if}
        </li>
      {/each}
    </ul>
    {#snippet footerActions()}
      <button onclick={() => (disconnects = [])}>Cancel</button>
      <button class="danger" disabled={!!saveBlock} onclick={() => submit('save')}
        >Save changes</button
      >
    {/snippet}
  </Dialog>
{:else if confirmReload}
  <Dialog title="Reload settings from disk?" onclose={() => (confirmReload = false)}>
    <p>This discards your unsaved edits and your pending changes on the node.</p>
    {#snippet footerActions()}
      <button onclick={() => (confirmReload = false)}>Cancel</button>
      <button
        class="danger"
        disabled={!!reloadBlock}
        data-tooltip={reloadBlock}
        onclick={() => submit('reload')}>Reload from disk</button
      >
    {/snippet}
  </Dialog>
{/if}

<style>
  .disconnects {
    overflow-wrap: anywhere;
  }
  .editor,
  fieldset {
    display: grid;
    min-width: 0;
  }
  fieldset {
    --control-height: 44px;
    --slider-borders: 1px 0 1px 1px;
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
    --save-bar-gap: var(--layout-gap);
  }
  .heading {
    display: grid;
    align-items: center;
    background: var(--mod-card-2);
    color: var(--mod-muted);
    font-size: 0.76rem;
    grid-template-columns: var(--columns);
    gap: var(--row-gap);
    padding: 8px var(--row-pad);
    font-weight: 650;
  }
  fieldset > :global(*) {
    --row-pad: 10px;
    --row-gap: 12px;
    --indent: calc(var(--row-pad) + 24px);
    --columns: minmax(150px, 1fr) minmax(var(--saved-min, 80px), 0.59fr) minmax(280px, 1.86fr)
      var(--undo-width, var(--control-height));
  }
  fieldset:has(:global(.line.masked)) {
    --saved-min: 126px;
  }
  .heading span:first-child {
    padding-left: 24px;
  }
  .group-heading {
    margin: 0;
    padding: 4px var(--row-pad);
    border-top: 1px solid var(--mod-border);
    background: var(--mod-card-2);
    color: var(--mod-accent-text);
    font-size: 0.8rem;
    font-weight: 600;
  }
  .review {
    background: transparent;
    color: var(--mod-muted);
    font-size: inherit;
    border: 0;
    width: auto;
    min-height: 0;
    padding: 0 4px;
  }
  .review.bad {
    color: var(--mod-negative-text);
  }
  @media (pointer: fine) {
    @container settings (width > 640px) {
      fieldset > :global(*) {
        --control-height: 36px;
        --undo-width: 24px;
      }
      fieldset :global(:is(input:not([type='range'], [type='checkbox']), select, button)) {
        padding-block: 4px;
      }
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
  fieldset :global(:is(input, select, button, textarea)) {
    scroll-margin-block: var(--panel-scroll-margin) 100px;
  }
</style>
