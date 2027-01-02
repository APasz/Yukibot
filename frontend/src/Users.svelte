<script lang="ts">
  import { onMount, tick } from 'svelte';
  import { SvelteSet } from 'svelte/reactivity';
  import {
    actions,
    defaultView,
    filters,
    filterProfiles,
    lifecycle,
    linkDecisions,
    loadDirectoryView,
    profileSubtitle,
    saveDirectoryView,
    sortOptions,
    sortProfiles,
    type DirectoryView,
    type Entry,
    type ProfileFilter,
  } from './lib/users';
  import type { components } from './generated/api';
  import AccountId from './lib/AccountId.svelte';
  import { portalClock } from './lib/portal-clock';
  import AppShell from './lib/AppShell.svelte';
  import Avatar from './lib/Avatar.svelte';
  import Dialog from './lib/Dialog.svelte';
  import Icon from './lib/Icon.svelte';
  import { stageManualProfile } from './lib/alias-drafts';
  import { api, ApiError, errorMessage, readSignal, validatedData } from './lib/api';
  import { discordAvatar, fetchProfile } from './lib/profile-api';

  type Models = components['schemas'];
  type Change = Models['ProfileChange'];
  type Edit = Omit<Change, 'revision' | 'profile_id'>;
  let page = $state.raw<Models['UsersPage']>();
  const clock = $derived(portalClock(page?.identity.date_time));
  const timestamp = (value: number | null) =>
    value == null ? 'Unknown' : clock.dateTime(value * 1000);
  let selected = $state<number>();
  let user = $derived(
    selected === undefined
      ? undefined
      : page?.directory.users.find((u) => u.profile_id === selected),
  );
  let levels = $derived(Object.entries(page?.directory.levels ?? {}));
  let myLevel = $derived(page?.directory.actor_level);
  const canAddUser = $derived(
    page &&
      page.directory.levels.Sudo !== undefined &&
      page.directory.actor_level >= page.directory.levels.Sudo,
  );
  let manual = $state<{ userId: string; name: string }>();
  const profilesByDiscordId = $derived.by(() => {
    const profiles = new Map<string, Entry>();
    for (const entry of page?.directory.users ?? []) {
      if (entry.discord_id) profiles.set(entry.discord_id, entry);
    }
    return profiles;
  });
  let view = $state<DirectoryView>({ ...defaultView });
  let viewWarning = $state('');
  const owner = $derived(page?.identity.user_id);
  const filtered = $derived(
    !!view.search || view.role !== null || view.filter !== defaultView.filter,
  );
  let reviewCount = $derived(page?.directory.users.filter(filters['Needs review']).length ?? 0);
  let outcome = $state<Change['action']>();
  let busy = $state(false);
  let error = $state('');
  let edit = $state<Edit>();
  const excluded = new SvelteSet<Models['LinkedID']>();
  let noIdsSelected = $derived(edit?.action === 'block' && excluded.size === user?.accounts.length);
  let note = $state('');
  let noteDirty = $derived(user !== undefined && note !== user.note);
  let actionsDisabled = $derived(busy || noteDirty);
  let level = $state<Entry['level']>(0);
  let section = $state<string | null>(null);
  let history = $state.raw<Models['ProfileHistory'][] | null>();
  let ordered = $derived(sortProfiles(page?.directory.users ?? [], view.sort));
  let rows = $derived(filterProfiles(ordered, view.filter, view.role, view.search));
  let levelNames = $derived(new Map(levels.map(([name, value]) => [value, name])));

  function sectionLabel(key: string): string {
    switch (key) {
      case 'web_chat':
        return 'Date and time';
      case 'timestamp':
        return 'Discord timestamps';
      case 'user_plate':
        return 'Pinned actions';
      default:
        return key.charAt(0).toUpperCase() + key.slice(1).replaceAll('_', ' ');
    }
  }
  const profileHref = (userId: string) => `/profile?user=${encodeURIComponent(userId)}`;
  $effect(() => {
    if (!owner) return;
    try {
      saveDirectoryView(owner, view);
    } catch {
      viewWarning = 'Cannot save filters in this tab.';
    }
  });
  function resetFilters(group: ProfileFilter = defaultView.filter) {
    view.search = '';
    view.filter = group;
    view.role = null;
  }
  function select(row?: Entry) {
    outcome = undefined;
    selected = row?.profile_id;
    note = row?.note ?? '';
    level = row?.level ?? 0;
    section = null;
    edit = undefined;
    excluded.clear();
    history = undefined;
    error = '';
  }
  function reviewChange(change: Edit) {
    error = '';
    outcome = undefined;
    edit = change;
  }
  function showError(cause: unknown) {
    outcome = undefined;
    if (cause instanceof ApiError && (cause.status === 401 || cause.status === 403)) {
      page = undefined;
      view = { ...defaultView };
      manual = undefined;
      select();
    }
    error = errorMessage(cause);
  }
  function canLeave() {
    return !busy && (!noteDirty || window.confirm('Discard changes to the admin note?'));
  }
  async function refresh() {
    if (!canLeave()) return;
    busy = true;
    error = '';
    try {
      const next = validatedData(await api.GET('/api/users', { signal: readSignal() }));
      if (next.identity.user_id !== owner) {
        selected = undefined;
        viewWarning = '';
        try {
          view = loadDirectoryView(next.identity.user_id, next.directory.levels);
        } catch {
          view = { ...defaultView };
          viewWarning = 'Cannot restore filters. Using defaults.';
        }
      }
      page = next;
      select(page.directory.users.find((u) => u.profile_id === selected));
    } catch (e) {
      showError(e);
    } finally {
      busy = false;
    }
  }
  onMount(() => {
    void refresh();
  });
  async function openDraft(): Promise<void> {
    if (!page || !canAddUser || !manual || busy) return;
    const userId = manual.userId.trim();
    const duplicate = 'This user is already listed. Open their existing profile.';
    const existing = profilesByDiscordId.get(userId);
    if (existing) {
      error = existing.state === 'blocked' ? 'This Discord ID is blocked.' : duplicate;
      return;
    }
    busy = true;
    error = '';
    try {
      if (await fetchProfile(userId)) {
        error = duplicate;
        return;
      }
      stageManualProfile(page.identity.user_id, userId, manual.name);
      window.location.assign(profileHref(userId));
    } catch (cause) {
      showError(cause);
    } finally {
      busy = false;
    }
  }
  async function loadHistory(row: Entry) {
    if (history !== undefined) return;
    history = null;
    error = '';
    try {
      const data = validatedData(
        await api.GET('/api/users/{profile_id}/history', {
          params: { path: { profile_id: row.profile_id } },
          signal: readSignal(),
        }),
      );
      if (user === row) history = data;
    } catch (e) {
      if (user === row) {
        history = undefined;
        showError(e);
      }
    }
  }
  async function save(row: Entry, change: Edit) {
    if (!page || busy) return;
    busy = true;
    error = '';
    const body: Change = { ...change, profile_id: row.profile_id, revision: row.revision };
    if (change.action === 'block') body.exclude = [...excluded];
    try {
      const directory = validatedData(await api.POST('/api/users', { body }));
      if (!page) return;
      page = { ...page, directory };
      select(directory.users.find((u) => u.profile_id === row.profile_id));
      outcome = change.action;
    } catch (e) {
      showError(e);
    } finally {
      busy = false;
    }
  }
</script>

<svelte:head><title>Users · Yukibot</title></svelte:head>
<svelte:window
  onbeforeunload={(event) => {
    if (noteDirty) event.preventDefault();
  }}
/>

{#snippet avatar(row: Entry)}
  <span class="portrait" aria-hidden="true">
    <Avatar src={discordAvatar(row.discord_id, row.avatar_hash)} loading="lazy">
      {#if row.state === 'blocked'}
        <Icon name="disabled" />
      {:else if !row.discord_id}
        <Icon name="gamepad" />
      {:else if row.label === row.discord_id}
        <Icon name="account" />
      {:else}
        {@const [initial] = row.label}
        {initial?.toUpperCase()}
      {/if}
    </Avatar>
  </span>
{/snippet}

{#snippet feedback()}
  {#if error}
    <div
      class="failure line"
      role="alert"
      {@attach (node) => {
        node.scrollIntoView({ block: 'nearest' });
      }}
    >
      {error}
      {#if user}<button onclick={refresh} disabled={busy}>Refresh</button>{/if}
    </div>
  {:else if outcome && outcome !== 'note'}
    <div class="success line" role="status"><Icon name="check" />{actions[outcome].outcome}</div>
  {/if}
{/snippet}

<AppShell identity={page?.identity ?? null} currentPage="/users" pageTitle="Users">
  <div class="page-stack">
    <section class="panel panel-stack">
      <div class="panel-heading">
        <h2 aria-live="polite">
          Profiles {#if page}<span class="count"
              >{rows.length}{#if filtered}
                of {page.directory.users.length}{/if}</span
            >{/if}
        </h2>
        <div class="action-group panel-actions">
          {#if reviewCount}
            <button
              class="pending"
              aria-pressed={view.filter === 'Needs review'}
              onclick={() =>
                resetFilters(view.filter === 'Needs review' ? defaultView.filter : 'Needs review')}
            >
              <Icon name="link" />Needs review · {reviewCount}
            </button>
          {/if}
          {#if canAddUser}
            <button
              aria-haspopup="dialog"
              disabled={busy}
              onclick={() => {
                error = '';
                manual = { userId: '', name: '' };
              }}><Icon name="plus" />Add user</button
            >
          {/if}
          <button aria-label="Refresh" title="Refresh" onclick={refresh} disabled={busy}
            ><Icon name="refresh" /><span class="wide">Refresh</span></button
          >
        </div>
      </div>
      <div class="filters">
        <label
          >Search
          <span class="control-group"
            ><Icon name="search" /><input
              type="search"
              placeholder="Name, alias or ID"
              bind:value={view.search}
            /></span
          >
        </label>
        <label
          >Profiles<select bind:value={view.filter}>
            {#each Object.keys(filters) as key}<option>{key}</option>{/each}
          </select></label
        >
        <label
          >Access<select bind:value={view.role}>
            <option value={null}>All levels</option>
            {#each levels as [label, value]}<option {value}>{label}</option>{/each}
          </select></label
        >
        <label class="sort"
          >Sort by<select bind:value={view.sort}>
            {#each sortOptions as name}<option>{name}</option>{/each}
          </select></label
        >
      </div>
      {#if viewWarning}<small role="status">{viewWarning}</small>{/if}
      {#if filtered}
        <button class="clear" onclick={() => resetFilters()}
          ><Icon name="close" />Clear filters</button
        >
      {/if}
      {#if !user && !manual}{@render feedback()}{/if}
      <div class="list" aria-busy={busy}>
        <div class="columns headings" aria-hidden="true">
          <span>Profile</span><span class="providers">Accounts</span><span>Status</span><span
            >Access</span
          ><span>Last seen</span>
        </div>
        {#each rows as row (row.profile_id)}
          {@const plain = row.state === 'active' && !row.requests.length && !row.manual}
          <button
            class="columns person"
            onclick={() => select(row)}
            disabled={busy}
            aria-haspopup="dialog"
          >
            {@render avatar(row)}
            <span class="name">
              <strong>{row.label}</strong>
              <small>{profileSubtitle(row)}</small>
            </span>
            <span class="providers">{row.accounts.map((item) => item.provider).join(' · ')}</span>
            <span class="tags" class:plain>
              {#if row.requests.length}<b class="pending">Needs review</b>{/if}
              {#if row.state !== 'active'}<b class:blocked={row.state === 'blocked'}>{row.state}</b
                >{/if}
              {#if row.manual}<small>Manual</small>{/if}
              {#if plain}<small class="wide">Active</small>{/if}
            </span>
            <span class="level">{levelNames.get(row.level)}</span>
            <small class="seen" class:unknown={row.last_seen === null}
              >{#if row.last_seen !== null}<span>Last seen ·</span>{timestamp(
                  row.last_seen,
                )}{:else}—{/if}</small
            >
            <span class="arrow"><Icon name="right" /></span>
          </button>
        {:else}
          {#if !error}<p class="empty" role="status">
              {busy
                ? 'Loading profiles…'
                : filtered
                  ? 'No profiles match these filters.'
                  : 'No profiles yet.'}
            </p>{/if}
        {/each}
      </div>
    </section>
  </div>
  {#if manual && canAddUser}
    <Dialog
      title="Add user"
      {busy}
      onclose={() => {
        manual = undefined;
        error = '';
      }}
    >
      <form
        class="details"
        onsubmit={(event) => {
          event.preventDefault();
          void openDraft();
        }}
      >
        <label
          >Discord user ID<input
            bind:value={manual.userId}
            inputmode="numeric"
            pattern="[0-9]+"
            required
            autocomplete="off"
            disabled={busy}
            {@attach (node) => {
              void tick().then(() => node.focus());
            }}
          /></label
        >
        <label
          >Account display name (optional)<input
            bind:value={manual.name}
            autocomplete="off"
            disabled={busy}
          /></label
        >
        <small>The user is created when you save the profile.</small>
        {@render feedback()}
        <div class="action-group">
          <button class="primary" type="submit" disabled={busy || !manual.userId.trim()}
            ><Icon name="folder" />Open draft</button
          >
        </div>
      </form>
    </Dialog>
  {:else if user && page}
    {@const row = user}
    <Dialog
      title={row.label}
      layout="drawer"
      {busy}
      onclose={() => {
        if (canLeave()) select();
      }}
    >
      <div class="details">
        <div class="line">
          {@render avatar(row)}
          <div>
            <strong>{levelNames.get(row.level)}</strong><small
              >Profile #{row.profile_id} · {row.state}</small
            >
          </div>
          {#if row.discord_id && row.state !== 'blocked'}
            <a class="profile" href={profileHref(row.discord_id)} target="_blank" rel="noopener"
              >Open Profile <Icon name="external" /></a
            >
          {/if}
        </div>
        {@render feedback()}
        {#if edit}
          {@const change = edit}
          {@const details = actions[change.action]}
          {@const link = row.requests.find((request) => request.request_id === change.request_id)}
          <h2
            tabindex="-1"
            {@attach (node) => {
              node.focus();
            }}
          >
            {details.label}?
          </h2>
          {#if details.warning}<p>{details.warning}</p>{/if}
          {#if change.action === 'block'}
            {#each row.accounts as item}
              <label class="block-id"
                ><input
                  type="checkbox"
                  disabled={busy}
                  checked={!excluded.has(item)}
                  onchange={(event) => {
                    if (event.currentTarget.checked) excluded.delete(item);
                    else excluded.add(item);
                  }}
                />
                <span>{item.provider}<code>{item.identifier}</code></span></label
              >
            {/each}
            {#if noIdsSelected}<p role="alert">Select at least one ID to block.</p>{/if}
          {:else if change.action === 'level' && change.level !== undefined && change.level !== null}
            <p>{levelNames.get(row.level)} → {levelNames.get(change.level)}</p>
          {:else if change.action === 'reset'}
            <p>
              Restore defaults for {change.section ? sectionLabel(change.section) : 'all settings'}.
            </p>
          {:else if link}
            <p><strong>{link.player}</strong> → <strong>{row.label}</strong></p>
            <AccountId provider={link.account.provider} identifier={link.account.identifier} />
          {/if}
          <div class="action-group">
            <button
              disabled={busy}
              onclick={() => {
                edit = undefined;
                error = '';
                excluded.clear();
              }}>Cancel</button
            >
            <button
              class:primary={!details.destructive}
              class:danger={details.destructive}
              disabled={busy || noIdsSelected}
              onclick={() => save(row, change)}>{details.label}</button
            >
          </div>
        {:else}
          {#each row.requests as request}
            <section class="review">
              <h2><Icon name="link" /> Link request</h2>
              <p>Link <strong>{request.player}</strong> to <strong>{row.label}</strong>?</p>
              <AccountId
                provider={request.account.provider}
                identifier={request.account.identifier}
              />
              {#if row.actions.includes('approve')}
                <div class="action-group">
                  {#each linkDecisions as action}
                    <button
                      class:primary={action === 'approve'}
                      disabled={actionsDisabled}
                      onclick={() =>
                        reviewChange({
                          action,
                          request_id: request.request_id,
                        })}>{action === 'approve' ? 'Review link' : 'Reject'}</button
                    >
                  {/each}
                </div>
              {:else}
                <small
                  >{row.state === 'disabled'
                    ? 'Enable the profile before review.'
                    : 'A Sudo or Root user with higher access must review this request.'}</small
                >
              {/if}
            </section>
          {/each}
          {#if row.aliases.length}<section>
              <h2>Names and aliases</h2>
              <div class="aliases">
                {#each row.aliases as alias}<span>{alias}</span>{/each}
              </div>
            </section>{/if}
          <section>
            <h2>Account IDs</h2>
            {#each row.accounts as item (item)}
              <AccountId provider={item.provider} identifier={item.identifier} />
            {/each}
          </section>
          {#if row.state !== 'blocked'}
            <div class="dates">
              <span><small>First seen</small>{timestamp(row.first_seen)}</span>
              <span><small>Last seen</small>{timestamp(row.last_seen)}</span>
              <span><small>Last web login</small>{timestamp(row.last_login)}</span>
              <span><small>Last game activity</small>{timestamp(row.last_game)}</span>
            </div>
          {/if}
          {#if row.actions.includes('level')}
            <div class="line">
              <label
                >Access<select disabled={busy} bind:value={level}
                  >{#each levels as [label, value]}{#if myLevel && value < myLevel}<option {value}
                        >{label}</option
                      >{/if}{/each}</select
                ></label
              >
              <button
                disabled={actionsDisabled || level === row.level}
                onclick={() => reviewChange({ action: 'level', level })}
                >{actions.level.label}</button
              >
            </div>
          {/if}
          {#if !row.actions.length && row.state !== 'blocked'}
            <p>You can only manage profiles below your access level.</p>
          {/if}
          {#if row.actions.includes('note')}
            <label
              >Admin note<textarea
                placeholder="Only administrators can see this note."
                oninput={() => (outcome = undefined)}
                disabled={busy}
                maxlength="4000"
                rows="3"
                bind:value={note}
              ></textarea></label
            >
            <div class="action-group">
              <button
                class:primary={noteDirty}
                disabled={busy || !noteDirty}
                onclick={() => save(row, { action: 'note', note })}
                >{#if outcome === 'note'}<Icon name="check" />{actions.note.outcome}{:else}{actions
                    .note.label}{/if}</button
              >
              {#if noteDirty}
                <button disabled={busy} onclick={() => (note = row.note)}>Discard changes</button>
              {/if}
            </div>
            {#if noteDirty}<small>Save or discard the note before you make other changes.</small
              >{/if}
          {:else if row.note}<section>
              <h2>Admin note</h2>
              {row.note}
            </section>{/if}
          {#key row.revision}
            <details
              ontoggle={(event) => {
                if (event.currentTarget.open) void loadHistory(row);
              }}
            >
              <summary>History</summary>
              {#if history}
                {#each history as item}
                  <p class="event">
                    <small
                      >{timestamp(item.time)} · {item.actor
                        ? (profilesByDiscordId.get(item.actor)?.label ?? item.actor)
                        : 'Yuki'}</small
                    >{item.description}
                  </p>
                {:else}<p>No changes recorded.</p>{/each}
              {:else if history === null}Loading…{:else if error}<button
                  onclick={() => loadHistory(row)}>Retry history</button
                >{/if}
            </details>
          {/key}
          {#if row.actions.includes('reset')}
            <div class="line">
              <label
                >Preferences<select disabled={busy} bind:value={section}
                  ><option value={null}>All settings</option
                  >{#each page.directory.sections as key}<option value={key}
                      >{sectionLabel(key)}</option
                    >{/each}</select
                ></label
              >
              <button
                disabled={actionsDisabled}
                onclick={() => reviewChange({ action: 'reset', section })}
                >{actions.reset.label}</button
              >
            </div>
          {/if}
          <div class="line lifecycle">
            {#each lifecycle as action}
              {@const details = actions[action]}
              {#if row.actions.includes(action)}<button
                  disabled={actionsDisabled}
                  class:danger={details.destructive}
                  onclick={() => reviewChange({ action })}
                  >{#if details.icon}<Icon name={details.icon} />{/if}{details.label}</button
                >{/if}
            {/each}
          </div>
        {/if}
      </div>
    </Dialog>
  {/if}
</AppShell>

<style>
  .filters,
  .list,
  .details {
    --focus-outline-offset: -2px;
  }
  .filters,
  .dates {
    display: grid;
    grid-template-columns: 2fr repeat(3, 1fr);
    gap: 12px;
  }
  .filters label,
  .details label {
    min-width: 0;
  }
  select {
    font-weight: 400;
  }
  .count {
    margin-left: 6px;
    font-size: 0.8rem;
    font-weight: 500;
    color: var(--mod-muted);
  }
  .control-group {
    align-items: center;
    padding-left: 10px;
    background: var(--mod-bg);
  }
  .control-group:has(input:focus-visible) {
    outline: 2px solid var(--mod-accent);
    outline-offset: var(--focus-outline-offset);
  }
  .control-group input:focus-visible {
    outline: none;
  }
  .control-group input {
    min-height: calc(var(--control-height) - 2px);
  }
  .clear {
    justify-self: start;
    color: var(--mod-accent-text);
  }
  .list {
    display: grid;
    min-width: 0;
  }
  .columns {
    display: grid;
    grid-template-columns:
      40px minmax(0, 2fr) minmax(0, 1.55fr) minmax(0, 1fr) minmax(0, 0.7fr)
      minmax(0, 1.25fr) 16px;
    align-items: center;
    gap: 12px;
    padding: 10px 12px;
    overflow-wrap: anywhere;
    border: 0;
    border-bottom: 1px solid var(--mod-border);
  }
  .headings {
    color: var(--mod-muted);
    font-size: 0.76rem;
    font-weight: 600;
    background: var(--mod-card-2);
    border-top: 1px solid var(--mod-border);
  }
  .headings span:first-child {
    grid-column: span 2;
  }
  .person {
    width: 100%;
    background: transparent;
    font-size: 0.86rem;
    text-align: left;
    font-weight: 500;
    white-space: normal;
  }
  .person:last-child {
    border-bottom: 0;
  }
  .person .providers {
    text-transform: capitalize;
    color: var(--mod-muted);
    font-size: 0.8rem;
  }
  .person:hover:enabled,
  .person:focus-visible {
    border-color: var(--mod-border);
    background: var(--mod-accent-wash);
  }
  .pending[aria-pressed='true'] {
    background: var(--mod-accent-surface);
  }
  .pending {
    color: var(--mod-accent-text);
  }
  .seen span {
    display: none;
  }
  .empty {
    text-align: center;
    color: var(--mod-muted);
    padding: 32px 8px;
  }
  .portrait {
    display: grid;
    place-items: center;
    width: 40px;
    height: 40px;
    border-radius: 50%;
    overflow: hidden;
    background: var(--mod-accent-surface);
    color: var(--mod-accent-text);
    font-weight: bold;
  }
  .portrait :global(img) {
    width: 100%;
    height: 100%;
    object-fit: cover;
  }
  small {
    display: block;
    font-size: 0.78rem;
    color: var(--mod-muted);
    font-weight: 400;
  }
  .tags {
    display: flex;
    flex-wrap: wrap;
    gap: 6px;
    color: var(--mod-warning-text);
    font-size: 0.78rem;
  }
  .tags b {
    padding: 3px 7px;
    border: 1px solid color-mix(in srgb, currentColor 32%, transparent);
    background: color-mix(in srgb, currentColor 8%, transparent);
  }
  .tags b::first-letter {
    text-transform: uppercase;
  }
  .tags .blocked {
    color: var(--mod-negative-text);
  }
  .details {
    overflow-wrap: anywhere;
  }
  .details h2,
  .profile,
  .aliases {
    display: flex;
    align-items: center;
    gap: 6px;
  }
  .aliases {
    flex-wrap: wrap;
  }
  .aliases span {
    padding: 4px 8px;
    font-size: 0.8rem;
    background: var(--mod-card-2);
    border: 1px solid var(--mod-border);
  }
  .details,
  .details section {
    display: grid;
    gap: 14px;
    min-width: 0;
    font-size: 0.88rem;
  }
  .details section {
    gap: 6px;
  }
  .review {
    padding: 12px;
    background: var(--mod-accent-faint);
    border-left: 3px solid var(--mod-accent);
  }
  .line {
    display: flex;
    gap: 10px;
    align-items: center;
    flex-wrap: wrap;
  }
  .line label {
    flex: 1 1 185px;
  }
  .line:has(select) button {
    flex: 1 0 auto;
  }
  .line:has(select) {
    align-items: end;
  }
  .dates {
    grid-template-columns: repeat(2, 1fr);
  }
  .block-id {
    display: grid;
    grid-template-columns: auto minmax(0, 1fr);
    gap: 12px;
    align-items: center;
    padding: 10px;
    text-transform: capitalize;
    border: 1px solid var(--mod-border);
    cursor: pointer;
  }
  .block-id:has(:checked) {
    background: var(--mod-accent-wash);
    border-color: var(--mod-accent-border);
  }
  .block-id code {
    display: block;
    text-transform: none;
    font-size: 0.8rem;
    color: var(--mod-text);
  }
  .lifecycle:empty {
    display: none;
  }
  .lifecycle:not(:empty) {
    padding-top: 14px;
    border-top: 1px solid var(--mod-border);
  }
  .lifecycle {
    display: grid;
    grid-template-columns: repeat(2, minmax(0, 1fr));
  }
  .lifecycle button:first-child {
    grid-column: 1/-1;
  }
  .profile {
    margin-left: auto;
    color: var(--mod-accent-text);
    font-weight: 700;
  }
  summary {
    cursor: pointer;
    font-weight: bold;
  }
  .event,
  details,
  .dates {
    padding-block: 12px;
    border-block-start: 1px solid var(--mod-border);
  }
  .failure,
  [role='alert'] {
    color: var(--mod-negative-text);
  }
  .success {
    color: var(--mod-positive-text);
  }
  @media (max-width: 1000px) {
    .columns {
      grid-template-columns: 40px minmax(0, 1fr) 125px 75px 150px 16px;
    }
    .providers {
      display: none;
    }
  }
  @media (max-width: 800px) {
    .filters {
      grid-template-columns: repeat(2, minmax(0, 1fr));
    }
    .headings,
    .wide,
    .tags.plain,
    .seen.unknown {
      display: none;
    }
    .person {
      grid-template-columns: 40px minmax(0, 1fr) auto 16px;
      gap: 4px 8px;
      padding-inline: 0;
    }
    .name {
      grid-area: 1/2;
    }
    .level {
      grid-area: 1/3;
    }
    .arrow {
      grid-area: 1/4;
    }
    .tags,
    .seen {
      grid-column: 2/-1;
    }
    .seen span {
      display: inline;
      margin-right: 0.3em;
    }
  }
  @media (max-width: 480px) {
    .filters {
      grid-template-columns: minmax(0, 1.3fr) minmax(0, 1fr);
      gap: 8px;
    }
    .filters select,
    .control-group input {
      padding-inline: 6px;
    }
    .filters label:first-child {
      grid-column: 1/-1;
    }
    .filters .sort {
      grid-column: 1/-1;
      display: flex;
      align-items: center;
      gap: 10px;
    }
    .filters .sort select {
      flex: 1;
    }
    .panel-heading h2 {
      flex-basis: auto;
    }
    .panel-actions button {
      padding-inline: 8px;
    }
  }
</style>
