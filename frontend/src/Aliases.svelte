<script lang="ts">
  import { onMount, tick, untrack } from 'svelte';
  import { SvelteMap } from 'svelte/reactivity';
  import { redirectToSignIn } from './lib/signin';
  import AppShell from './lib/AppShell.svelte';
  import AliasField from './lib/AliasField.svelte';
  import Icon from './lib/Icon.svelte';
  import { api, ApiError, errorMessage, requireData, sessionExpired } from './lib/api';
  import { notificationsFor, retryNotices } from './lib/notifications';
  import { restoreAliasDrafts, saveAliasDrafts } from './lib/alias-drafts';
  import {
    aliasDraft,
    aliasDraftDirty,
    emptyAliasValues,
    type AliasConfiguration,
    type AliasDraft,
    type AliasNotice,
    type AliasProfile,
  } from './lib/aliases';
  import type { AliasesPreview } from './lib/notice-previews';

  let { preview: initialPreview }: { preview?: AliasesPreview } = $props();
  const preview = untrack(() => initialPreview);
  let configuration = $state.raw<AliasConfiguration | null>(preview?.configuration ?? null);
  let draft = $state<AliasDraft | null>(preview?.draft ?? null);
  let selectedId = $state(preview?.draft.profile.user_id ?? '');
  let loading = $state(!preview);
  let saving = $state(false);
  let redirecting = false;
  let notice = $state<AliasNotice | null>(preview?.notice ?? null);
  let manualId = $state('');
  let manualName = $state('');
  let manualPanel = $state<HTMLDetailsElement>();
  let noticeElement = $state<HTMLDivElement>();
  let saveBarHeight = $state(0);
  let identityRequest = 0;
  let syncUserId: string | null = null;
  const pendingSyncMessage = 'Alias changes are saved locally; remote synchronization is pending.';
  let syncMessage = $state(preview?.notice?.text ?? pendingSyncMessage);
  const drafts = new SvelteMap<string, AliasDraft>();
  const dirty = $derived(draft !== null && aliasDraftDirty(draft));
  const notifications = $derived(notificationsFor(configuration?.identity.user_id ?? null));
  const feedback = retryNotices(() => notifications, 'aliases');
  $effect(() => {
    const userId = draft?.profile.user_id ?? null;
    if (syncUserId !== userId) {
      feedback.clear('sync');
      syncUserId = userId;
    }
    if (draft?.syncPending && !draft.conflicted && !dirty)
      feedback.show('sync', syncMessage, save, { tone: 'warning' });
    else feedback.clear('sync');
  });
  const linkedAccounts: ReadonlyArray<{
    key: 'steam_id' | 'minecraft_uuid';
    label: string;
    hint?: string;
    placeholder?: string;
    inputmode: 'text' | 'numeric';
  }> = [
    {
      key: 'steam_id',
      label: 'Steam ID',
      placeholder: '7656119…',
      inputmode: 'numeric',
    },
    {
      key: 'minecraft_uuid',
      label: 'Minecraft UUID',
      hint: 'Hyphens optional.',
      inputmode: 'text',
    },
  ];

  function rememberDraft(): void {
    if (!draft) return;
    if (dirty || draft.syncPending || draft.conflicted)
      drafts.set(draft.profile.user_id, $state.snapshot(draft));
    else drafts.delete(draft.profile.user_id);
  }

  function hasUnsavedChanges(): boolean {
    return (
      dirty ||
      [...drafts.entries()].some(([id, value]) => id !== selectedId && aliasDraftDirty(value))
    );
  }

  function fail(error: unknown, retry?: () => Promise<void>): void {
    if (sessionExpired(error)) {
      try {
        rememberDraft();
        if (configuration) saveAliasDrafts(configuration.identity.user_id, selectedId, drafts);
        redirecting = true;
        redirectToSignIn();
      } catch (cause) {
        redirecting = false;
        feedback.show(
          'signin',
          `Could not preserve your draft before signing in: ${errorMessage(cause)}`,
          () => fail(error),
        );
      }
      return;
    }
    if (retry) {
      feedback.show('load', errorMessage(error), retry, { title: 'Alias profile unavailable' });
      return;
    }
    notice = { tone: 'error', text: errorMessage(error) };
    void tick().then(() => noticeElement?.focus());
  }

  function updateUserUrl(userId: string): void {
    const url = new URL(window.location.href);
    if (configuration?.can_manage_users && userId !== configuration.identity.user_id)
      url.searchParams.set('user', userId);
    else url.searchParams.delete('user');
    window.history.replaceState(null, '', url);
  }

  function updateUserOption(profile: AliasProfile): void {
    if (
      !configuration ||
      configuration.users.some(
        (user) => user.user_id === profile.user_id && user.label === profile.label,
      )
    )
      return;
    const users = configuration.users.filter((user) => user.user_id !== profile.user_id);
    users.push({ user_id: profile.user_id, label: profile.label });
    configuration = {
      ...configuration,
      users: users.sort((a, b) => a.label.localeCompare(b.label)),
    };
  }

  function aliasData<T>(result: { data?: T; error?: unknown; response: Response }): T {
    const messages: Partial<Record<number, string>> = {
      413: 'These values are too large to save. Check your entries and try again.',
      422: 'Some values are invalid. Check your entries and try again.',
    };
    const error = result.error;
    if (
      error &&
      typeof error === 'object' &&
      'detail' in error &&
      typeof error.detail === 'string'
    ) {
      messages[result.response.status] = error.detail;
    }
    return requireData(result, messages);
  }

  async function selectUser(userId: string, reload = false): Promise<void> {
    if (saving || loading) return;
    rememberDraft();
    loading = true;
    notice = null;
    try {
      const saved = reload ? undefined : drafts.get(userId);
      const next =
        saved ??
        aliasDraft(
          aliasData(
            await api.GET('/api/aliases/users/{user_id}', {
              params: { path: { user_id: userId } },
              signal: AbortSignal.timeout(15000),
            }),
          ),
        );
      draft = next;
      syncMessage = pendingSyncMessage;
      drafts.delete(userId);
      if (!draft.createManual) updateUserOption(draft.profile);
      selectedId = userId;
      feedback.clear('load');
      updateUserUrl(userId);
      if (draft.conflicted)
        notice = { tone: 'warning', text: 'This draft conflicts with a newer saved profile.' };
    } catch (error) {
      fail(error, () => selectUser(userId, reload));
    } finally {
      loading = false;
    }
  }

  async function initialize(): Promise<void> {
    if (saving) return;
    loading = true;
    notice = null;
    try {
      configuration = aliasData(
        await api.GET('/api/aliases/config', { signal: AbortSignal.timeout(15000) }),
      );
      let restored: ReturnType<typeof restoreAliasDrafts> = null;
      try {
        restored = restoreAliasDrafts(configuration.identity.user_id);
        feedback.clear('drafts');
      } catch (error) {
        feedback.show(
          'drafts',
          `Could not restore alias drafts: ${errorMessage(error)}`,
          initialize,
        );
      }
      if (restored) for (const [id, draft] of restored.drafts) drafts.set(id, draft);
      const requested = new URLSearchParams(window.location.search).get('user');
      let userId = configuration.identity.user_id;
      let invalidUser = false;
      if (
        restored &&
        drafts.has(restored.selectedId) &&
        (configuration.can_manage_users || restored.selectedId === userId)
      )
        userId = restored.selectedId;
      else if (requested && configuration.can_manage_users) {
        if (configuration.users.some((user) => user.user_id === requested)) userId = requested;
        else invalidUser = true;
      }
      loading = false;
      await selectUser(userId);
      if (invalidUser && draft)
        notifications.notify({
          tone: 'warning',
          message: 'The requested user is unavailable. Showing your profile.',
        });
    } catch (error) {
      fail(error, initialize);
    } finally {
      loading = false;
    }
  }

  onMount(() => {
    if (preview?.notification) notifications.notify(preview.notification);
    if (preview?.draft.syncPending && preview.notice) {
      notice = null;
    }
    if (!preview) void initialize();
  });

  function addGeneralAlias(): boolean {
    if (!draft) return false;
    const value = draft.newAlias.trim();
    if (!value) return true;
    if (draft.values.general_aliases.some((alias) => alias.toLowerCase() === value.toLowerCase())) {
      notice = { tone: 'error', text: 'That general alias is already in this draft.' };
      return false;
    }
    draft.values.general_aliases = [...draft.values.general_aliases, value];
    draft.newAlias = '';
    notice = null;
    return true;
  }

  async function save(): Promise<void> {
    if (!draft || saving || loading || draft.conflicted || !addGeneralAlias()) return;
    saving = true;
    notice = null;
    try {
      const result = aliasData(
        await api.PUT('/api/aliases/users/{user_id}', {
          params: { path: { user_id: draft.profile.user_id } },
          body: {
            values: $state.snapshot(draft.values),
            expected_revision: draft.profile.revision,
            create_manual: draft.createManual,
            manual_display_name: draft.manualDisplayName,
          },
          signal: AbortSignal.timeout(45000),
        }),
      );
      draft = aliasDraft(result.profile);
      draft.syncPending = result.sync_state === 'pending';
      drafts.delete(result.profile.user_id);
      updateUserOption(result.profile);
      syncMessage = result.message;
      updateUserUrl(result.profile.user_id);
      if (result.profile.user_id === configuration?.identity.user_id) void refreshIdentity();
    } catch (error) {
      if (error instanceof ApiError && error.status === 409) draft.conflicted = true;
      fail(error);
    } finally {
      saving = false;
    }
  }

  async function refreshIdentity(): Promise<void> {
    const request = ++identityRequest;
    try {
      const latest = aliasData(
        await api.GET('/api/aliases/config', { signal: AbortSignal.timeout(15000) }),
      );
      if (request === identityRequest && configuration)
        configuration = { ...configuration, identity: latest.identity };
    } catch (error) {
      if (sessionExpired(error)) fail(error);
      // A saved edit remains successful if refreshing the header is temporarily unavailable.
    }
  }

  async function discard(): Promise<void> {
    if (!draft || saving || loading) return;
    if (draft.conflicted) {
      await selectUser(draft.profile.user_id, true);
      return;
    }
    drafts.delete(draft.profile.user_id);
    notice = null;
    if (draft.createManual && configuration) {
      draft = null;
      await selectUser(configuration.identity.user_id);
    } else {
      const syncPending = draft.syncPending;
      draft = aliasDraft($state.snapshot(draft.profile));
      draft.syncPending = syncPending;
    }
  }

  async function prepareManualUser(): Promise<void> {
    if (!configuration?.can_manage_users || saving || loading) return;
    const userId = manualId.trim();
    if (
      userId === selectedId ||
      configuration.users.some((user) => user.user_id === userId) ||
      drafts.has(userId)
    ) {
      notice = {
        tone: 'error',
        text: 'This user is already listed. Select them from Editing user.',
      };
      return;
    }
    loading = true;
    try {
      const result = await api.GET('/api/aliases/users/{user_id}', {
        params: { path: { user_id: userId } },
        signal: AbortSignal.timeout(15000),
      });
      if (result.response.status !== 404) {
        const profile = aliasData(result);
        updateUserOption(profile);
        fail(new Error('This user is already cached. Select them from Editing user.'));
        return;
      }
    } catch (error) {
      fail(error);
      return;
    } finally {
      loading = false;
    }
    rememberDraft();
    const profile: AliasProfile = {
      user_id: userId,
      label: manualName.trim() ? `${manualName.trim()} (${userId})` : userId,
      is_manual: true,
      values: emptyAliasValues(configuration.scopes.map((scope) => scope.key)),
      revision: null,
    };
    draft = { ...aliasDraft(profile), createManual: true, manualDisplayName: manualName.trim() };
    selectedId = userId;
    manualId = '';
    manualName = '';
    if (manualPanel) manualPanel.open = false;
    notice = null;
  }
</script>

<svelte:head><title>Identity &amp; Aliases · Yukibot</title></svelte:head>
<svelte:window
  onbeforeunload={(event) => {
    if (!preview && !redirecting && hasUnsavedChanges()) event.preventDefault();
  }}
  onkeydown={(event) => {
    if (event.key === 'Escape' && manualPanel?.open) {
      manualPanel.open = false;
      manualPanel.querySelector('summary')?.focus();
    }
  }}
  onpointerdown={(event) => {
    if (manualPanel?.open && event.target instanceof Node && !manualPanel.contains(event.target))
      manualPanel.open = false;
  }}
/>

<AppShell
  identity={configuration?.identity ?? null}
  currentPage="/aliases"
  notificationCenter={notifications}
>
  <div class="aliases-page">
    <header class="aliases-heading">
      <h1>Identity &amp; Aliases</h1>
      {#if configuration?.can_manage_users && draft}
        <section class="alias-management" aria-label="User management">
          <label class="alias-user-select"
            >Editing user
            <select
              value={selectedId}
              disabled={saving || loading}
              onchange={(event) => {
                const userId = event.currentTarget.value;
                event.currentTarget.value = selectedId;
                void selectUser(userId);
              }}
            >
              {#each configuration.users as user}<option value={user.user_id}>{user.label}</option
                >{/each}
              {#each [...drafts.values()].filter((value) => value.createManual) as value}<option
                  value={value.profile.user_id}>{value.profile.label} · New</option
                >{/each}
              {#if draft.createManual && !drafts.has(selectedId)}<option value={selectedId}
                  >{draft.profile.label} · New</option
                >{/if}
            </select>
          </label>
          <details
            class="alias-manual"
            bind:this={manualPanel}
            ontoggle={() => {
              if (manualPanel?.open) manualPanel.querySelector('input')?.focus();
            }}
          >
            <summary>Add user</summary>
            <form
              onsubmit={(event) => {
                event.preventDefault();
                void prepareManualUser();
              }}
            >
              <label
                >Discord user ID<input
                  bind:value={manualId}
                  inputmode="numeric"
                  required
                  autocomplete="off"
                  disabled={saving || loading}
                /></label
              >
              <label
                >Account display name (optional)<input
                  bind:value={manualName}
                  autocomplete="off"
                  disabled={saving || loading}
                /></label
              >
              <button type="submit" disabled={saving || loading}
                ><Icon name="folder" />Open draft</button
              >
            </form>
          </details>
        </section>
      {/if}
    </header>

    {#snippet draftNotice()}
      {#if notice}
        <div
          class={`notice alias-feedback ${notice.tone}`}
          bind:this={noticeElement}
          tabindex="-1"
          role={notice.tone === 'error' ? 'alert' : 'status'}
        >
          <Icon name="alert" /><span>{notice.text}</span>
        </div>
      {/if}
    {/snippet}
    {#if !configuration || !draft}{@render draftNotice()}{/if}
    {#if loading && !draft}<div class="panel alias-loading" role="status">
        Loading profile…
      </div>{/if}

    {#if configuration && draft}
      <form
        class="alias-editor"
        style:--save-bar-height={`${saveBarHeight}px`}
        aria-label="Alias profile"
        onsubmit={(event) => {
          event.preventDefault();
          void save();
        }}
      >
        <fieldset disabled={saving || loading}>
          <div class="alias-layout">
            <section class="panel alias-section" aria-label="Names">
              <AliasField
                id="display-name"
                label="Display name"
                bind:value={draft.values.display_name}
                hint="Leave blank to use the Discord name."
              />
              <div class="alias-general">
                <label for="new-alias">General aliases</label>
                <div class="alias-add-row">
                  <input
                    id="new-alias"
                    bind:value={draft.newAlias}
                    placeholder="Add an alias"
                    autocomplete="off"
                    onkeydown={(event) => {
                      if (event.key === 'Enter' && !event.isComposing) {
                        event.preventDefault();
                        addGeneralAlias();
                      }
                    }}
                  />
                  <button type="button" disabled={!draft.newAlias.trim()} onclick={addGeneralAlias}
                    ><Icon name="plus" />Add</button
                  >
                </div>
                {#if draft.values.general_aliases.length}
                  <ul class="alias-chips" aria-label="General aliases">
                    {#each draft.values.general_aliases as alias}<li>
                        <span>{alias}</span><button
                          type="button"
                          aria-label={`Remove ${alias}`}
                          onclick={() => {
                            if (draft)
                              draft.values.general_aliases = draft.values.general_aliases.filter(
                                (value) => value !== alias,
                              );
                          }}><Icon name="close" /></button
                        >
                      </li>{/each}
                  </ul>
                {/if}
              </div>
            </section>
            <section class="panel alias-section alias-apps" aria-labelledby="apps-heading">
              <h2 id="apps-heading">App aliases</h2>
              <div class="alias-field-grid">
                {#each configuration.scopes as scope}<AliasField
                    id={`app-alias-${scope.key}`}
                    label={scope.label}
                    appScope={scope.key}
                    bind:value={
                      () => draft?.values.app_aliases[scope.key] ?? '',
                      (value) => {
                        if (draft) draft.values.app_aliases[scope.key] = value;
                      }
                    }
                  />{/each}
              </div>
              {#if !configuration.scopes.length}<p class="alias-empty">No apps available.</p>{/if}
            </section>
            <section class="panel alias-section" aria-labelledby="accounts-heading">
              <h2 id="accounts-heading">Linked accounts</h2>
              <div class="alias-field-grid">
                {#each linkedAccounts as account}<AliasField
                    id={account.key}
                    label={account.label}
                    hint={account.hint}
                    placeholder={account.placeholder}
                    inputmode={account.inputmode}
                    bind:value={draft.values[account.key]}
                  />{/each}
              </div>
            </section>
          </div>
        </fieldset>
        <footer class="alias-save-bar" bind:offsetHeight={saveBarHeight}>
          <div class="alias-save-status" aria-live="polite">
            <span class:changed={dirty} class="alias-status-dot"></span>
            <span
              >{saving
                ? 'Saving changes…'
                : loading
                  ? 'Loading profile…'
                  : draft.conflicted
                    ? 'Saved profile has changed'
                    : dirty
                      ? 'Unsaved changes'
                      : draft.syncPending
                        ? 'Authority sync pending'
                        : 'All changes saved'}</span
            >
          </div>
          {@render draftNotice()}
          <div class="alias-save-actions">
            <button
              type="button"
              disabled={saving || loading || (!dirty && !draft.conflicted)}
              onclick={discard}
              ><Icon name={draft.conflicted ? 'folder' : 'undo'} />{draft.conflicted
                ? 'Load saved profile'
                : 'Discard changes'}</button
            >
            <button
              class="primary"
              type="submit"
              disabled={saving || loading || draft.conflicted || !dirty}
              ><Icon name="save" />{saving ? 'Saving…' : 'Save changes'}</button
            >
          </div>
        </footer>
      </form>
    {/if}
  </div>
</AppShell>

<style>
  .aliases-page {
    display: grid;
    gap: var(--layout-gap);
  }
  .aliases-heading {
    display: grid;
    grid-template-columns: auto minmax(0, 520px);
    justify-content: space-between;
    align-items: end;
    gap: 16px;
  }
  .alias-management {
    display: flex;
    align-items: end;
    gap: 12px;
    min-width: 0;
  }
  .alias-user-select {
    flex: 1;
    min-width: 0;
  }
  .alias-manual {
    position: relative;
    flex-shrink: 0;
    padding: 0;
    border: 0;
  }
  .alias-manual summary {
    display: flex;
    align-items: center;
    min-height: var(--control-height);
    font-size: 0.8rem;
    color: var(--mod-accent-text);
    padding: 0.45rem 0.8rem;
    border: 1px solid var(--mod-border-hot);
    list-style: none;
  }
  .alias-manual summary::-webkit-details-marker {
    display: none;
  }
  .alias-manual summary:hover,
  .alias-manual[open] summary {
    background: var(--mod-accent-wash);
    border-color: var(--mod-accent-border);
  }
  .alias-manual form {
    display: grid;
    gap: 16px;
    padding: 20px;
    position: absolute;
    right: 0;
    top: calc(100% + 8px);
    width: min(360px, calc(100vw - 2 * var(--layout-gutter) - 16px));
    background: var(--mod-card);
    border: 1px solid var(--mod-border-hot);
    z-index: 5;
    box-shadow: 0 16px 40px #000b;
  }
  .alias-editor {
    --save-bar-inset: 12px;
    display: grid;
    gap: var(--layout-gap);
    min-width: 0;
  }
  .alias-editor :global(input),
  .alias-editor :global(button) {
    /* Keep focused controls above the sticky save bar when the browser scrolls them into view. */
    scroll-margin-block: calc(var(--save-bar-height) + var(--save-bar-inset) + var(--layout-gap));
  }
  fieldset {
    border: 0;
    padding: 0;
    margin: 0;
    min-width: 0;
  }
  .alias-layout {
    display: grid;
    grid-template-columns: minmax(0, 1fr) minmax(0, 1.15fr);
    grid-template-rows: min-content 1fr;
    align-items: start;
    gap: var(--layout-gap);
  }
  .alias-section {
    display: grid;
    gap: 16px;
  }
  .alias-apps {
    grid-column: 2;
    grid-row: span 2;
  }
  .alias-field-grid {
    display: grid;
    grid-template-columns: repeat(auto-fit, minmax(min(100%, 220px), 1fr));
    gap: 16px;
  }
  .alias-general {
    display: grid;
    gap: 8px;
    min-width: 0;
  }
  .alias-add-row {
    display: flex;
    gap: 8px;
  }
  .alias-chips {
    display: flex;
    flex-wrap: wrap;
    gap: 8px;
    list-style: none;
    padding: 0;
    margin: 0;
  }
  .alias-chips li {
    display: flex;
    align-items: center;
    gap: 4px;
    max-width: 100%;
    border: 1px solid var(--mod-accent-border);
    background: var(--mod-accent-wash);
    padding-left: 12px;
    font-size: 0.8rem;
  }
  .alias-chips li span {
    min-width: 0;
    overflow-wrap: anywhere;
  }
  .alias-chips button {
    border: 0;
    background: transparent;
    min-height: var(--control-height);
    min-width: var(--control-height);
    padding: 0 10px;
    font-size: 1.2rem;
  }
  .alias-empty {
    color: var(--mod-muted);
    font-size: 0.8rem;
  }
  .alias-save-bar {
    position: sticky;
    bottom: var(--save-bar-inset);
    z-index: 4;
    display: grid;
    grid-template-columns: auto minmax(0, 1fr) auto;
    align-items: center;
    gap: 16px;
    padding: 12px 16px;
    background: var(--mod-card);
    border: 1px solid var(--mod-border-hot);
    box-shadow: 0 8px 28px #0009;
  }
  .alias-save-status {
    display: flex;
    align-items: center;
    gap: 10px;
    font-size: 0.8rem;
    color: var(--mod-muted);
  }
  .alias-feedback {
    display: flex;
    align-items: start;
    gap: 8px;
    min-width: 0;
  }
  .alias-feedback :global(.icon) {
    flex-shrink: 0;
    width: 16px;
    height: 16px;
    margin-top: 2px;
  }
  .alias-save-bar .alias-feedback {
    justify-content: center;
    text-align: center;
    max-height: min(10rem, 25dvh);
    overflow-y: auto;
  }
  .alias-status-dot {
    width: 6px;
    height: 6px;
    background: var(--mod-muted);
    flex-shrink: 0;
  }
  .alias-status-dot.changed {
    background: var(--mod-accent);
  }
  .alias-save-actions {
    grid-column: 3;
    display: flex;
    flex-wrap: wrap;
    gap: 8px;
  }
  .alias-loading {
    color: var(--mod-muted);
  }
  @media (max-width: 960px) {
    .aliases-heading {
      grid-template-columns: minmax(0, 1fr);
    }
  }
  @media (max-width: 760px) {
    .alias-layout {
      grid-template-columns: minmax(0, 1fr);
      grid-template-rows: auto;
    }
    .alias-apps {
      grid-column: auto;
      grid-row: auto;
    }
    .alias-save-bar {
      grid-template-columns: minmax(0, 1fr);
      align-items: stretch;
      gap: 10px;
    }
    .alias-save-bar .alias-feedback {
      justify-content: start;
      text-align: start;
    }
    .alias-save-actions {
      grid-column: auto;
      justify-content: flex-end;
    }
  }
  @media (max-width: 480px) {
    .alias-editor {
      --save-bar-inset: 6px;
    }
    .alias-section {
      padding: 16px;
    }
    .alias-save-bar {
      padding: 12px;
    }
    .alias-save-actions button {
      flex: 1;
      padding-inline: 8px;
      font-size: 0.75rem;
    }
  }
</style>
