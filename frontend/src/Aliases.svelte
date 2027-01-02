<script lang="ts">
  import ErrorToast from './lib/notifications/ErrorToast.svelte';
  import { onMount, untrack } from 'svelte';
  import { SvelteMap } from 'svelte/reactivity';
  import AccountId from './lib/AccountId.svelte';
  import Avatar from './lib/Avatar.svelte';
  import AliasField from './lib/AliasField.svelte';
  import AppShell from './lib/AppShell.svelte';
  import Icon from './lib/Icon.svelte';
  import { restoreAliasDrafts, saveAliasDrafts, takeManualProfile } from './lib/alias-drafts';
  import {
    aliasDraft,
    aliasDraftDirty,
    profileMessages,
    resumeAliasDraft,
    type AliasConfiguration,
    type AliasDraft,
    type AliasNotice,
    type AliasProfile,
  } from './lib/aliases';
  import {
    api,
    ApiError,
    errorMessage,
    readSignal,
    sessionExpired,
    validatedData,
  } from './lib/api';
  import type { AliasesPreview } from './lib/notice-previews';
  import { notificationsFor, retryNotices } from './lib/notifications';
  import { discordAvatar, fetchProfile } from './lib/profile-api';
  import { redirectToSignIn } from './lib/signin';

  let { preview: initialPreview }: { preview?: AliasesPreview } = $props();
  const preview = untrack(() => initialPreview);
  let configuration = $state.raw<AliasConfiguration | null>(preview?.configuration ?? null);
  let draft = $state<AliasDraft | null>(preview?.draft ?? null);
  const selectedId = $derived(draft?.profile.user_id ?? '');
  let loading = $state(!preview);
  let saving = $state(false);
  let redirecting = false;
  let notice = $state<AliasNotice | null>(
    preview?.draft.syncPending ? null : (preview?.notice ?? null),
  );
  let saveBarHeight = $state(0);
  let actionBar = $state<HTMLElement>();
  let syncUserId: string | null = null;
  const pendingSyncMessage = 'Changes saved locally. Waiting for Yuki to sync.';
  let syncMessage = $state(preview?.notice?.text ?? pendingSyncMessage);
  const drafts = new SvelteMap<string, AliasDraft>();
  const otherDrafts = $derived(
    [...drafts.values()].filter((value) => value.profile.user_id !== selectedId),
  );
  const readOnly = $derived(
    draft?.profile.read_only ||
      (configuration &&
        selectedId !== configuration.identity.user_id &&
        !configuration.can_manage_users),
  );
  const ownProfile = $derived(selectedId === configuration?.identity.user_id);
  const dirty = $derived(draft !== null && aliasDraftDirty(draft));
  const saveStates = {
    saving: { icon: 'refresh', text: 'Saving changes…' },
    loading: { icon: 'refresh', text: 'Loading profile…' },
    conflict: { icon: 'alert', text: 'Profile changed' },
    dirty: { icon: 'pencil', text: 'Unsaved changes' },
    pending: { icon: 'alert', text: 'Sync pending' },
    saved: { icon: 'check', text: 'All changes saved' },
  } as const;
  const saveState = $derived.by(() => {
    if (saving) return 'saving';
    if (loading) return 'loading';
    if (draft?.conflicted) return 'conflict';
    if (dirty) return 'dirty';
    return draft?.syncPending ? 'pending' : 'saved';
  });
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
      hint: 'Steam64',
      placeholder: '7656119…',
      inputmode: 'numeric',
    },
    {
      key: 'minecraft_uuid',
      label: 'Minecraft UUID',
      hint: 'Hyphens optional',
      placeholder: '12345678-1234-1234-1234-…',
      inputmode: 'text',
    },
  ];

  function rememberDraft(): void {
    if (!draft) return;
    if (dirty || draft.syncPending || draft.conflicted)
      drafts.set(draft.profile.user_id, $state.snapshot(draft));
    else drafts.delete(draft.profile.user_id);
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
      feedback.show('load', errorMessage(error), retry, { title: 'Profile unavailable' });
      return;
    }
    notice = { tone: 'error', text: errorMessage(error) };
  }

  function updateUserUrl(userId: string): void {
    const url = new URL(window.location.href);
    if (configuration?.identity.is_admin && userId !== configuration.identity.user_id)
      url.searchParams.set('user', userId);
    else url.searchParams.delete('user');
    window.history.replaceState(null, '', url);
  }

  function updateOwnAlias(profile: AliasProfile): void {
    if (!configuration || profile.user_id !== configuration.identity.user_id) return;
    const alias = profile.values.display_name || null;
    if (alias !== configuration.identity.display_alias)
      configuration = {
        ...configuration,
        identity: { ...configuration.identity, display_alias: alias },
      };
  }

  async function loadDraft(userId: string, reload: boolean): Promise<AliasDraft | null> {
    if (userId !== configuration?.identity.user_id && !/^\d+$/.test(userId)) return null;
    try {
      const current = await fetchProfile(userId);
      return resumeAliasDraft(current, reload ? undefined : drafts.get(userId));
    } catch (error) {
      if (error instanceof ApiError && error.status === 422) return null;
      throw error;
    }
  }

  async function selectUser(userId: string, reload = false): Promise<void> {
    if (!configuration || saving || loading) return;
    rememberDraft();
    loading = true;
    notice = null;
    try {
      const owner = configuration.identity.user_id;
      let next = await loadDraft(userId, reload);
      if (!next && userId !== owner) {
        drafts.delete(userId);
        next = await loadDraft(owner, false);
        notifications.notify({
          tone: 'warning',
          message: profileMessages.unavailable,
        });
      }
      if (!next) throw new Error('Cannot load your profile.');
      draft = next;
      syncMessage = pendingSyncMessage;
      drafts.delete(next.profile.user_id);
      updateOwnAlias(next.profile);
      feedback.clear('load');
      updateUserUrl(next.profile.user_id);
      if (next.conflicted)
        notice = {
          tone: 'warning',
          text: profileMessages.conflict,
        };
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
      configuration = validatedData(await api.GET('/api/aliases/config', { signal: readSignal() }));
      feedback.clear('load');
      const { identity, can_manage_users } = configuration;
      const owner = identity.user_id;
      const requested = identity.is_admin
        ? new URLSearchParams(window.location.search).get('user')
        : null;
      let userId = requested || owner;
      let manual: AliasDraft | null = null;
      try {
        if (requested) manual = takeManualProfile(configuration, requested);
        const restored = restoreAliasDrafts(owner);
        if (restored) {
          for (const [id, saved] of restored.drafts) {
            if (id === owner || can_manage_users) drafts.set(id, saved);
          }
          if (!requested && drafts.has(restored.selectedId)) userId = restored.selectedId;
          if (drafts.size < restored.drafts.size)
            notifications.notify({
              tone: 'warning',
              message: 'Access changed. Some drafts are unavailable.',
            });
        }
      } catch (error) {
        notifications.notify({
          tone: 'warning',
          message: `Cannot restore drafts. ${errorMessage(error)}`,
        });
      }
      if (manual && !drafts.has(userId)) {
        draft = manual;
        return;
      }
      loading = false;
      await selectUser(userId);
    } catch (error) {
      fail(error, initialize);
    } finally {
      loading = false;
    }
  }

  onMount(() => {
    if (preview?.notification) notifications.notify(preview.notification);
    if (!preview) void initialize();
  });

  function addGeneralAlias(): boolean {
    if (!draft) return false;
    const value = draft.newAlias.trim();
    if (!value) return true;
    if (draft.values.general_aliases.some((alias) => alias.toLowerCase() === value.toLowerCase())) {
      notice = { tone: 'error', text: profileMessages.duplicate };
      return false;
    }
    draft.values.general_aliases = [...draft.values.general_aliases, value];
    draft.newAlias = '';
    notice = null;
    return true;
  }

  async function save(): Promise<void> {
    if (!draft || readOnly || saving || loading || draft.conflicted || !addGeneralAlias()) return;
    saving = true;
    notice = null;
    try {
      const result = validatedData(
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
        { 413: 'The profile is too large. Shorten your entries and try again.' },
      );
      draft = aliasDraft(result.profile);
      draft.syncPending = result.sync_state === 'pending';
      drafts.delete(result.profile.user_id);
      updateOwnAlias(result.profile);
      syncMessage = result.message;
      updateUserUrl(result.profile.user_id);
    } catch (error) {
      if (error instanceof ApiError && error.status === 409) draft.conflicted = true;
      fail(error);
    } finally {
      saving = false;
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
    if (draft.createManual) {
      draft = null;
      const previous = otherDrafts[0];
      if (previous) await selectUser(previous.profile.user_id);
      else window.location.replace('/users');
    } else {
      const syncPending = draft.syncPending;
      draft = aliasDraft($state.snapshot(draft.profile));
      draft.syncPending = syncPending;
    }
  }
</script>

<svelte:head><title>Profile · Yukibot</title></svelte:head>
<svelte:window
  onbeforeunload={(event) => {
    if (!preview && !redirecting && (dirty || otherDrafts.some(aliasDraftDirty)))
      event.preventDefault();
  }}
/>

<AppShell
  {actionBar}
  identity={configuration?.identity ?? null}
  currentPage="/profile"
  pageTitle="Profile"
  liveTransfers={!preview}
>
  <div class="aliases-page page-stack">
    {#if configuration && draft}
      <section class="panel alias-management" aria-label="Profile identity">
        <div class="alias-person">
          <span class="profile-avatar">
            <Avatar
              src={ownProfile
                ? configuration.identity.avatar_uri
                : discordAvatar(selectedId, draft.profile.avatar_hash)}
            >
              <Icon name={draft.createManual ? 'plus' : 'account'} />
            </Avatar>
          </span>
          <div class="profile-owner">
            <strong>{draft.profile.label}</strong>
            <div class="profile-meta">
              {#if draft.createManual}
                <span class="mode">New draft</span>
              {:else}
                {#if ownProfile}<span>Your profile</span>{/if}
                {#if draft.profile.level_label}<span>{draft.profile.level_label} access</span>{/if}
                {#if readOnly}<span class="mode">Read only</span>{/if}
              {/if}
            </div>
          </div>
        </div>
        <div class="discord-id">
          {#key selectedId}<AccountId provider="Discord" identifier={selectedId} />{/key}
        </div>
        {#if configuration.identity.is_admin}
          <a class="directory-link" href="/users" target="_blank" rel="noopener"
            ><Icon name="players" />Users<Icon name="external" /></a
          >
        {/if}
      </section>
      {#if otherDrafts.length}
        <div class="action-group">
          {#each otherDrafts as saved (saved.profile.user_id)}
            <button
              type="button"
              disabled={saving || loading}
              onclick={() => selectUser(saved.profile.user_id)}
              >Resume draft · {saved.profile.label}</button
            >
          {/each}
        </div>
      {/if}
    {/if}

    {#if notice}
      <ErrorToast
        title="Profile"
        message={notice.text}
        tone={notice.tone === 'warning' ? 'warning' : 'negative'}
      />
    {/if}
    {#if loading && !draft}<div class="panel alias-loading" role="status">
        Loading profile…
      </div>{/if}

    {#if configuration && draft}
      <form
        class="alias-editor"
        style:--save-bar-height={`${saveBarHeight}px`}
        aria-label="Profile details"
        onsubmit={(event) => {
          event.preventDefault();
          void save();
        }}
      >
        <fieldset disabled={readOnly || saving || loading}>
          <div class="alias-layout">
            <section class="panel panel-stack flush-panel alias-section" aria-label="Names">
              <div class="panel-heading"><h2><Icon name="tag" />Names</h2></div>
              <div class="field-grid alias-name-fields">
                <AliasField
                  id="display-name"
                  label="Display name"
                  bind:value={draft.values.display_name}
                  hint="Leave blank to use Discord"
                  placeholder={ownProfile
                    ? (configuration.identity.discord_name ?? 'Discord name')
                    : 'Discord name'}
                />
                <div class="field-cell alias-general">
                  <label class="field-label" for="new-alias">General aliases</label>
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
                  <div class="alias-add action-group">
                    <button
                      type="button"
                      disabled={!draft.newAlias.trim()}
                      onclick={addGeneralAlias}><Icon name="plus" />Add</button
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
              </div>
            </section>
            <section
              class="panel panel-stack flush-panel alias-section alias-accounts"
              aria-labelledby="accounts-heading"
            >
              <div class="panel-heading">
                <h2 id="accounts-heading"><Icon name="link" />Linked accounts</h2>
              </div>
              <div class="field-grid">
                {#each linkedAccounts as account}<AliasField
                    id={account.key}
                    label={account.label}
                    hint={account.hint}
                    placeholder={account.placeholder}
                    inputmode={account.inputmode}
                    bind:value={draft.values[account.key]}
                  />{/each}
              </div>
              {#if !readOnly}
                <p class="account-note">
                  Save other changes before you link a game-only profile. A Sudo or Root user must
                  approve the link.
                </p>
              {/if}
            </section>
            <section
              class="panel panel-stack flush-panel alias-section alias-apps"
              aria-labelledby="apps-heading"
            >
              <div class="panel-heading">
                <h2 id="apps-heading"><Icon name="gamepad" />App aliases</h2>
                {#if !readOnly}<span class="heading-meta">One alias per app</span>{/if}
              </div>
              <div class="field-grid">
                {#each configuration.scopes as scope}<AliasField
                    id={`app-alias-${scope.key}`}
                    label={scope.label}
                    appScope={scope.key}
                    placeholder={readOnly ? 'No alias' : '—'}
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
          </div>
        </fieldset>
        {#if !readOnly}<footer
            class="alias-save-bar save-bar"
            bind:this={actionBar}
            bind:offsetHeight={saveBarHeight}
          >
            <div
              class="alias-save-status save-bar-status"
              class:changed={saveState === 'dirty'}
              class:warning={saveState === 'conflict' || saveState === 'pending'}
              aria-live="polite"
            >
              <Icon name={saveStates[saveState].icon} spin={saving || loading} />
              <span>{saveStates[saveState].text}</span>
            </div>
            <div class="alias-save-actions save-bar-actions action-group">
              <button
                type="button"
                disabled={saving || loading || (!dirty && !draft.conflicted)}
                onclick={discard}
                ><Icon name={draft.conflicted ? 'folder' : 'undo'} />{draft.conflicted
                  ? 'Reload profile'
                  : 'Discard changes'}</button
              >
              <button
                class="primary"
                type="submit"
                disabled={saving || loading || draft.conflicted || !dirty}
                ><Icon name="save" />{saving ? 'Saving…' : 'Save changes'}</button
              >
            </div>
          </footer>{/if}
      </form>
    {/if}
  </div>
</AppShell>

<style>
  .alias-management {
    display: flex;
    align-items: stretch;
    padding: 0;
  }
  .alias-person,
  .directory-link,
  .alias-section h2 {
    display: flex;
    align-items: center;
    gap: 8px;
  }
  .alias-person {
    flex: 1;
    min-width: 0;
    padding-inline: 12px;
  }
  .profile-avatar {
    display: grid;
    place-items: center;
    overflow: hidden;
    background: var(--mod-accent-surface);
    color: var(--mod-accent-text);
    flex: 0 0 40px;
    height: 40px;
    border-radius: 50%;
    font-size: 1.3rem;
  }
  .profile-avatar :global(img) {
    width: 100%;
    height: 100%;
    object-fit: cover;
  }
  .profile-owner {
    display: grid;
    min-width: 0;
    overflow-wrap: anywhere;
    padding: 12px 4px;
    font-size: 0.92rem;
  }
  .profile-meta {
    display: flex;
    flex-wrap: wrap;
    gap: 2px 8px;
    font-size: 0.76rem;
    color: var(--mod-muted);
  }
  .profile-meta span + span {
    border-inline-start: 1px solid var(--mod-border-hot);
    padding-inline-start: 8px;
  }
  .mode {
    color: var(--mod-warning-text);
  }
  .discord-id,
  .directory-link {
    padding: 8px 12px;
    border-inline-start: 1px solid var(--mod-border);
  }
  .discord-id {
    display: grid;
    align-items: center;
    min-width: 0;
    width: min(33%, 260px);
  }
  .directory-link {
    justify-content: center;
    font-size: 0.76rem;
    font-weight: 700;
  }
  .directory-link:hover {
    background: var(--mod-accent-wash);
  }
  .alias-section h2 :global(svg) {
    color: var(--mod-accent-text);
  }
  .heading-meta {
    color: var(--mod-muted);
    font-size: 0.75rem;
  }
  .alias-accounts .field-grid {
    grid-template-columns: minmax(0, 1fr);
  }
  .alias-accounts :global(input) {
    font-family: monospace;
    font-size: 0.8rem;
  }
  @media (max-width: 760px) {
    .alias-management {
      flex-wrap: wrap;
    }
    .alias-person {
      flex-basis: 100%;
      border-bottom: 1px solid var(--mod-border);
    }
    .discord-id {
      flex: 1;
      border: 0;
      padding-right: 4px;
    }
    .directory-link {
      gap: 4px;
      padding: 8px;
    }
    .directory-link :global(svg:last-child) {
      display: none;
    }
  }
  .alias-name-fields {
    grid-template-columns: minmax(0, 1fr);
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
  .alias-apps {
    grid-column: 2;
    grid-row: 1 / span 2;
  }
  .alias-apps :global(.field-cell:last-child:nth-child(odd)) {
    grid-column: 1 / -1;
  }
  .alias-general {
    grid-template-columns: minmax(0, 1fr) auto;
  }
  .alias-add {
    --hover-accent-edge: 2px 0;
    grid-column: 2;
    grid-row: 1 / span 2;
    border-width: 0 0 0 1px;
  }
  .alias-chips {
    grid-column: 1 / -1;
    display: flex;
    flex-wrap: wrap;
    gap: 8px;
    list-style: none;
    padding: 12px;
    border-top: 1px solid var(--mod-border);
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
    font-size: 0.75rem;
    font-weight: 400;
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
  .account-note {
    border-top: 1px solid var(--mod-border);
  }
  .account-note,
  .alias-empty {
    padding: 12px;
    color: var(--mod-muted);
    font-size: 0.8rem;
  }
  .alias-save-status {
    font-size: 0.75rem;
    color: var(--mod-muted);
  }
  .alias-save-status.changed {
    color: var(--mod-accent-text);
  }
  .alias-save-status.warning {
    color: var(--mod-warning-text);
  }
  .alias-loading {
    color: var(--mod-muted);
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
  }
  @media (max-width: 430px) {
    .alias-person,
    .discord-id {
      padding-inline: 8px 2px;
      gap: 0;
    }
    .discord-id {
      width: auto;
    }
    .profile-avatar {
      flex-basis: 32px;
      height: 32px;
    }
  }
  @media (max-width: 480px) {
    .alias-editor {
      --save-bar-inset: 6px;
    }
    .alias-save-actions button {
      flex: 1;
      padding-inline: 8px;
      font-size: 0.75rem;
    }
  }
</style>
