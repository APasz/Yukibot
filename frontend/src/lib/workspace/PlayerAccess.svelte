<script lang="ts">
  import { onDestroy, tick } from 'svelte';
  import Icon from '../Icon.svelte';
  import Avatar from '../Avatar.svelte';
  import { api, validatedData, errorMessage, readSignal } from '../api';
  import { settingsPath, type InstancePath } from './api';
  import {
    changeRole,
    connectedPlayers,
    indexedChanges,
    member,
    playerIssue,
    roleCounts,
    roles,
    undoPlayer,
    verifiedPlayer,
    type PlayerAccess,
    type Player,
    type Role,
  } from './player-access';

  let {
    field,
    path,
    online,
    reviewing,
    update,
  }: {
    field: PlayerAccess;
    path: InstancePath;
    online: readonly string[];
    reviewing: boolean;
    update: (field: PlayerAccess) => void;
  } = $props();

  const id = $props.id();
  const pageSize = 12;
  let filter = $state<Role | 'all'>('all');
  let search = $state('');
  let page = $state(0);
  let expanded = $state<string>();
  let adding = $state(false);
  let username = $state('');
  let lookup = $state<AbortController>();
  let lookupError = $state('');
  let found = $state.raw<Player>();
  let nameInput = $state<HTMLInputElement>();
  const counts = $derived(roleCounts(field));
  const changes = $derived(indexedChanges(field.value.changes));
  const issue = $derived(playerIssue(field));
  const players = $derived(
    found && field.can_edit ? verifiedPlayer(field, found).players : field.players,
  );
  const connected = $derived(connectedPlayers(players, online));
  const matches = $derived.by(() => {
    const query = search.trim().toLowerCase();
    if (!query && filter === 'all') return players;
    const uuid = query.replaceAll('-', '');
    return players.filter((player) => {
      if (filter !== 'all' && !member(player, filter) && !changes.get(player.uuid)?.[filter])
        return false;
      return (
        !query ||
        player.name.toLowerCase().includes(query) ||
        player.discord_name?.toLowerCase().includes(query) ||
        (uuid && player.uuid.replaceAll('-', '').includes(uuid))
      );
    });
  });
  const last = $derived(Math.max(0, Math.ceil(matches.length / pageSize) - 1));
  const start = $derived(Math.min(page, last) * pageSize);

  onDestroy(() => lookup?.abort());

  $effect(() => {
    if (!reviewing || !issue) return;
    const invalid = issue.change;
    filter = 'all';
    search = '';
    expanded = invalid.uuid;
    page = Math.floor(players.findIndex((player) => player.uuid === invalid.uuid) / pageSize);
  });

  async function toggleAdd() {
    lookup?.abort();
    lookup = undefined;
    lookupError = username = '';
    adding = !adding;
    await tick();
    if (adding) nameInput?.focus();
  }

  async function find(event: SubmitEvent) {
    event.preventDefault();
    if (!field.can_edit || lookup || !username.trim()) return;
    const controller = new AbortController();
    const revision = field.value.revision;
    lookup = controller;
    lookupError = '';
    try {
      const player = validatedData(
        await api.POST(`${settingsPath}/player`, {
          params: { path },
          body: { name: username.trim() },
          signal: readSignal(controller.signal),
        }),
      );
      if (controller.signal.aborted || !field.can_edit || field.value.revision !== revision) return;
      found = player;
      if (changes.has(player.uuid)) update(verifiedPlayer(field, player));
      expanded = player.uuid;
      filter = 'all';
      search = player.name;
      page = Math.floor(matches.findIndex((row) => row.uuid === player.uuid) / pageSize);
      adding = false;
      await tick();
      document
        .getElementById(id + '-details')
        ?.querySelector('input')
        ?.focus();
    } catch (error) {
      if (!controller.signal.aborted) lookupError = errorMessage(error);
    } finally {
      if (lookup === controller) lookup = undefined;
    }
  }
</script>

<div class="toolbar">
  <div class="filters" role="group" aria-label="Player lists">
    <button
      type="button"
      aria-pressed={filter === 'all'}
      onclick={() => {
        filter = 'all';
        page = 0;
      }}>All players <small>{players.length}</small></button
    >
    {#each roles as role}
      <button
        type="button"
        aria-pressed={filter === role.key}
        onclick={() => {
          filter = role.key;
          page = 0;
        }}>{role.label} <small>{counts[role.key]}</small></button
      >
    {/each}
  </div>
  <label class="search">
    <Icon name="search" />
    <input
      type="search"
      aria-label="Search players"
      placeholder="Name or UUID"
      bind:value={search}
      oninput={() => (page = 0)}
    />
  </label>
  {#if field.can_edit}
    <button type="button" class="add" aria-expanded={adding} onclick={toggleAdd}>
      {#if adding}Cancel{:else}<Icon name="plus" />Add player{/if}
    </button>
  {/if}
</div>
{#if adding && field.can_edit}
  <form onsubmit={find}>
    <input
      aria-label="Minecraft username"
      placeholder="Minecraft username"
      required
      pattern={field.name_pattern}
      disabled={!!lookup}
      bind:this={nameInput}
      bind:value={username}
    />
    <button type="submit" class="primary" disabled={!!lookup || !username.trim()}
      >{lookup ? 'Checking…' : 'Verify name'}</button
    >
    {#if lookupError}<span role="alert">{lookupError}</span>{/if}
  </form>
{/if}
{#if field.read_only_reason}
  <p>{field.read_only_reason}</p>
{:else if !field.can_edit}
  <p>Only Sudo and Root can change player access.</p>
{/if}

{#each matches.slice(start, start + pageSize) as player (player.uuid)}
  {@const draft = changes.get(player.uuid)}
  {@const open = expanded === player.uuid}
  {@const active = connected.has(player.uuid)}
  {@const banConflict = !!player.ban && !!draft?.ban?.enabled}
  <div class="player" class:edited={!!draft}>
    <div class="identity">
      <span class="head" aria-hidden="true">
        <Avatar src={player.avatar} loading="lazy">{player.name[0]?.toUpperCase()}</Avatar>
      </span>
      <div>
        <strong>{player.name}</strong>
        {#if active}<span class="online">Online</span>{/if}
        {#if player.discord_name}<small>Discord · {player.discord_name}</small>{/if}
      </div>
    </div>
    <div class="flags">
      {#each roles as role}
        {@const edit = draft?.[role.key]}
        {#if member(player, role.key) || edit}
          <span
            class:banned={role.key === 'ban'}
            class:changed={!!edit}
            class:removed={edit?.enabled === false}
          >
            {#if edit}{edit.enabled ? '+' : '−'}{/if}{role.flag}
          </span>
        {/if}
      {/each}
    </div>
    <button
      class="manage"
      type="button"
      aria-label={`${open ? 'Close' : field.can_edit ? 'Manage' : 'View'} ${player.name}`}
      aria-expanded={open}
      aria-controls={open ? id + '-details' : undefined}
      onclick={() => (expanded = open ? undefined : player.uuid)}
    >
      {open ? 'Close' : field.can_edit ? 'Manage' : 'View'}
      <Icon name={open ? 'chevron-down' : 'arrow-right'} />
    </button>
  </div>
  {#if open}
    <div class="details" id={id + '-details'}>
      <code>{player.uuid}</code>
      {#if player.operator_level != null}<span>Operator level {player.operator_level}</span>{/if}
      {#if player.ban}
        <div class="ban">
          <strong>{player.ban.reason || 'No reason given'}</strong>
          {#if player.ban.source}<span>By {player.ban.source}</span>{/if}
          {#if player.ban.created}<span>On {player.ban.created}</span>{/if}
          <span
            >{player.ban.expires && player.ban.expires !== 'forever'
              ? 'Expires ' + player.ban.expires
              : 'Permanent'}</span
          >
        </div>
      {/if}
      {#if field.can_edit}
        <div class="roles" role="group" aria-label={'Access for ' + player.name}>
          {#each roles as role}
            <label>
              <input
                type="checkbox"
                disabled={role.key === 'ban' && banConflict}
                checked={draft?.[role.key]?.enabled ?? member(player, role.key)}
                onchange={(event) => {
                  update(changeRole(field, player, role.key, event.currentTarget.checked));
                  if (found?.uuid === player.uuid) found = undefined;
                }}
              />
              {role.flag}
            </label>
          {/each}
          {#if draft}
            <button type="button" onclick={() => update(undoPlayer(field, player.uuid))}>
              <Icon name="undo" />Undo player
            </button>
          {/if}
        </div>
        {#if draft?.ban?.enabled}
          <label class="reason"
            >Permanent ban
            <input
              aria-label="Ban reason"
              placeholder="Reason (optional)"
              readonly={banConflict}
              maxlength={field.reason_limit}
              aria-invalid={issue?.change.uuid === player.uuid}
              value={draft.ban.reason}
              oninput={(event) =>
                update(changeRole(field, player, 'ban', true, event.currentTarget.value))}
            />
            {#if banConflict}
              <button type="button" onclick={() => update(undoPlayer(field, player.uuid, 'ban'))}>
                <Icon name="undo" />Undo ban edit
              </button>
            {/if}
          </label>
        {:else if !draft && found?.uuid === player.uuid}
          <span>Select access, then save Settings.</span>
        {/if}
      {/if}
    </div>
  {/if}
{:else}
  <p>
    {search.trim()
      ? 'No players match your search.'
      : filter !== 'all'
        ? 'This list is empty.'
        : 'No known players.'}
  </p>
{/each}
{#if last}
  <div class="pages">
    <span>{start + 1}–{Math.min(start + pageSize, matches.length)} of {matches.length}</span>
    <button type="button" disabled={!start} onclick={() => (page = start / pageSize - 1)}
      >Previous</button
    >
    <button type="button" disabled={page >= last} onclick={() => page++}>Next</button>
  </div>
{/if}

<style>
  .toolbar,
  .filters,
  .identity,
  .flags,
  .details,
  .roles,
  .pages,
  .ban,
  label,
  form {
    display: flex;
    align-items: center;
    gap: 8px;
    flex-wrap: wrap;
    min-width: 0;
  }
  .toolbar,
  .player,
  form,
  .pages,
  p {
    padding: 8px 12px;
  }
  .filters {
    gap: 0;
  }
  .filters button + button {
    margin-left: -1px;
  }
  .filters button[aria-pressed='true'],
  .manage[aria-expanded='true'] {
    color: var(--mod-accent-text);
    border-color: var(--mod-accent-text);
    background: var(--mod-accent-surface);
    z-index: 1;
  }
  .search {
    position: relative;
    flex: 1 1 150px;
  }
  .search :global(svg) {
    position: absolute;
    left: 9px;
    pointer-events: none;
    color: var(--mod-muted);
  }
  .search input {
    padding-left: 32px;
    width: 100%;
  }
  input:not([type='checkbox']) {
    min-width: 0;
    flex: 1;
  }
  .player,
  .pages,
  form,
  p {
    border-top: 1px solid var(--mod-border);
  }
  .player {
    display: grid;
    grid-template-columns: minmax(160px, 1fr) auto auto;
    gap: 12px;
    align-items: center;
  }
  .edited {
    background: var(--mod-accent-surface);
  }
  .identity {
    flex-wrap: nowrap;
  }
  .identity div,
  .details,
  p {
    overflow-wrap: anywhere;
  }
  .head {
    display: grid;
    place-items: center;
    width: 32px;
    height: 32px;
    flex: none;
    background: var(--mod-accent-surface);
    color: var(--mod-accent-text);
    font-weight: bold;
  }
  .head :global(img) {
    width: 100%;
    height: 100%;
    image-rendering: pixelated;
  }
  small,
  .details,
  p,
  .pages {
    color: var(--mod-muted);
  }
  .identity small {
    display: block;
  }
  .online {
    color: var(--mod-positive-text);
    font-size: 0.75rem;
    margin-left: 8px;
  }
  .flags {
    justify-content: end;
  }
  .flags span {
    font-size: 0.75rem;
    padding: 2px 6px;
    border: 1px solid var(--mod-border-hot);
  }
  .flags .changed {
    border-color: var(--mod-accent);
    color: var(--mod-accent-text);
  }
  .flags .removed {
    text-decoration: line-through;
  }
  [role='alert'],
  .flags .banned:not(.removed) {
    color: var(--mod-negative-text);
  }
  .details {
    padding: 4px 12px 12px 52px;
    font-size: 0.8rem;
    gap: 10px 20px;
  }
  .ban,
  .roles,
  .reason {
    width: 100%;
  }
  .ban strong {
    color: var(--mod-negative-text);
  }
  .roles {
    gap: 8px 18px;
  }
  .roles label {
    cursor: pointer;
    min-height: 32px;
  }
  .roles button {
    margin-left: auto;
  }
  .pages {
    justify-content: end;
  }
  @container (max-width:680px) {
    .filters {
      width: 100%;
    }
    .filters button {
      flex: 1;
      padding-inline: 5px;
    }
    .player {
      grid-template-columns: minmax(0, 1fr) auto;
      gap: 6px;
    }
    .manage {
      grid-area: 1/2;
    }
    .flags:not(:empty) {
      grid-column: 1/-1;
      justify-content: start;
    }
    .flags:empty {
      display: none;
    }
    .details {
      padding-left: 12px;
    }
  }
  @container (max-width:425px) {
    .filters {
      display: grid;
      grid-template-columns: 1fr 1fr;
    }
    .filters button {
      white-space: normal;
    }
    .toolbar,
    .player,
    form,
    .pages {
      padding-inline: 8px;
    }
    .roles button {
      margin-left: 0;
    }
  }
</style>
