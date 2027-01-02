<script lang="ts">
  import { gameTimestamp } from './files';
  import { usePortalClock } from '../portal-clock';
  import { onDestroy, tick } from 'svelte';
  import { SvelteMap } from 'svelte/reactivity';
  import Icon from '../Icon.svelte';
  import Avatar from '../Avatar.svelte';
  import { api, validatedData, errorMessage, readSignal } from '../api';
  import { settingsPath, type InstancePath } from './api';
  import { readNumber, showNumber } from './number-input';
  import PresetSlider from './PresetSlider.svelte';
  import {
    adminLevels,
    changeRole,
    connectedPlayers,
    indexedChanges,
    member,
    playerIssue,
    roleCounts,
    accessRoles,
    banMinutes,
    durationFactor,
    durationUnits,
    platformPlayer,
    playerId,
    dayMinutes,
    undoPlayer,
    verifiedPlayer,
    type PlayerAccess,
    type Player,
    type Role,
  } from './player-access';

  const clock = usePortalClock();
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
  let selection = $state.raw<{ player: Player; revision: string }>();
  const found = $derived(
    selection?.revision === field.value.revision ? selection.player : undefined,
  );
  let nameInput = $state<HTMLInputElement>();
  const options = $derived(field.sevendays);
  const levels = $derived(options && adminLevels(options.max_level));
  const roles = $derived(accessRoles(field));
  const selectedUnits = new SvelteMap<string, number>();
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
    const identifier = query.replaceAll('-', '');
    return players.filter((player) => {
      if (filter !== 'all' && !member(player, filter) && !changes.get(playerId(player))?.[filter])
        return false;
      return (
        !query ||
        player.name.toLowerCase().includes(query) ||
        player.discord_name?.toLowerCase().includes(query) ||
        (identifier && playerId(player).toLowerCase().replaceAll('-', '').includes(identifier))
      );
    });
  });
  const last = $derived(Math.max(0, Math.ceil(matches.length / pageSize) - 1));
  const start = $derived(Math.min(page, last) * pageSize);

  onDestroy(() => lookup?.abort());

  function setLevel(player: Player, level: number) {
    update(changeRole(field, player, 'operator', true, { level }));
  }

  $effect(() => {
    if (!reviewing || !issue) return;
    const invalid = issue.change;
    filter = 'all';
    search = '';
    expanded = playerId(invalid);
    page = Math.floor(
      players.findIndex((player) => playerId(player) === playerId(invalid)) / pageSize,
    );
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
      const player = options
        ? platformPlayer(field, username)
        : validatedData(
            await api.POST(`${settingsPath}/player`, {
              params: { path },
              body: { name: username.trim() },
              signal: readSignal(controller.signal),
            }),
          );
      if (controller.signal.aborted || !field.can_edit || field.value.revision !== revision) return;
      selection = { player, revision };
      const key = playerId(player);
      if (changes.has(key)) update(verifiedPlayer(field, player));
      expanded = key;
      filter = 'all';
      search = options ? key : player.name;
      page = Math.floor(matches.findIndex((row) => playerId(row) === key) / pageSize);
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

<div class="access">
  <div class="filters" role="group" aria-label="Player lists">
    <strong>Access lists</strong>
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
  <div class="players">
    <div class="toolbar">
      <label class="search">
        <Icon name="search" />
        <input
          type="search"
          aria-label="Search players"
          placeholder={options ? 'Name or ID' : 'Name or UUID'}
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
          aria-label={options ? 'Steam or EOS ID' : 'Minecraft username'}
          placeholder={options ? 'Steam or EOS ID' : 'Minecraft username'}
          required
          pattern={options ? undefined : field.name_pattern}
          disabled={!!lookup}
          bind:this={nameInput}
          bind:value={username}
        />
        <button type="submit" class="primary" disabled={!!lookup || !username.trim()}
          >{options ? 'Select player' : lookup ? 'Checking…' : 'Verify name'}</button
        >
        {#if options}<small>Check the ID before you save. Yukibot checks the format only.</small
          >{/if}
        {#if lookupError}<span role="alert">{lookupError}</span>{/if}
      </form>
    {/if}
    {#if field.read_only_reason}
      <p>{field.read_only_reason}</p>
    {:else if !field.can_edit}
      <p>Only Sudo and Root can change player access.</p>
    {/if}

    {#each matches.slice(start, start + pageSize) as player (playerId(player))}
      {@const key = playerId(player)}
      {@const label = options && player.name !== key ? player.name + ' · ' + key : player.name}
      {@const draft = changes.get(key)}
      {@const invalid = issue && playerId(issue.change) === key ? issue.control : undefined}
      {@const admin = draft?.operator}
      {@const level = admin && 'level' in admin ? admin.level : player.operator_level}
      {@const ban = draft?.ban}
      {@const minutes = ban && 'minutes' in ban ? ban.minutes : undefined}
      {@const open = expanded === key}
      {@const active = connected.has(key)}
      {@const banConflict = !!player.ban && !!draft?.ban?.enabled}
      <div class="player" class:edited={!!draft}>
        <div class="identity">
          <span class="head" aria-hidden="true">
            <Avatar src={'avatar' in player ? player.avatar : undefined} loading="lazy"
              >{player.name[0]?.toUpperCase()}</Avatar
            >
          </span>
          <div>
            {#if options && player.name === key}
              <code>{key}</code>
            {:else}
              <strong>{player.name}</strong>
              {#if options}<small>{key}</small>{/if}
            {/if}
            {#if active}<span class="online">Online</span>{/if}
            {#if player.discord_name}<small>Discord · {player.discord_name}</small>{/if}
          </div>
        </div>
        <div class="flags">
          {#each roles as role}
            {@const edit = draft?.[role.key]}
            {@const saved = member(player, role.key)}
            {#if saved || edit}
              <span
                class:banned={role.key === 'ban'}
                class:changed={!!edit}
                class:removed={edit?.enabled === false}
              >
                {#if edit && edit.enabled !== saved}{edit.enabled ? '+' : '−'}{/if}{role.flag}
                {#if options && role.key === 'operator' && level != null && Number.isInteger(level)}
                  · {level}{/if}
              </span>
            {/if}
          {/each}
        </div>
        <button
          class="manage"
          type="button"
          aria-label={`${open ? 'Close' : field.can_edit ? 'Manage' : 'View'} ${label}`}
          aria-expanded={open}
          aria-controls={open ? id + '-details' : undefined}
          onclick={() => (expanded = open ? undefined : key)}
        >
          {open ? 'Close' : field.can_edit ? 'Manage' : 'View'}
          <Icon name={open ? 'chevron-down' : 'arrow-right'} />
        </button>
      </div>
      {#if open}
        <div class="details" id={id + '-details'}>
          {#if !options}<code>{key}</code>{/if}
          {#if player.operator_level != null}<span
              >{options ? 'Admin' : 'Operator'} level {player.operator_level}</span
            >{/if}
          {#if player.ban}
            <div class="ban">
              <strong>{player.ban.reason || 'No reason given'}</strong>
              {#if player.ban.source}<span>By {player.ban.source}</span>{/if}
              {#if player.ban.created}<span>On {gameTimestamp(player.ban.created, clock())}</span
                >{/if}
              <span
                >{player.ban.expires && player.ban.expires !== 'forever'
                  ? 'Expires ' + gameTimestamp(player.ban.expires, clock())
                  : 'Permanent'}</span
              >
            </div>
          {/if}
          {#if field.can_edit}
            <div class="roles" role="group" aria-label={'Access for ' + label}>
              {#each roles as role}
                <label>
                  <input
                    type="checkbox"
                    disabled={role.key === 'ban' && banConflict}
                    checked={draft?.[role.key]?.enabled ?? member(player, role.key)}
                    onchange={(event) => {
                      if (role.key === 'ban') selectedUnits.delete(key);
                      update(changeRole(field, player, role.key, event.currentTarget.checked));
                      if (found && playerId(found) === key) selection = undefined;
                    }}
                  />
                  {role.flag}
                </label>
              {/each}
              {#if draft}
                <button type="button" onclick={() => update(undoPlayer(field, key))}>
                  <Icon name="undo" />Undo player
                </button>
              {/if}
            </div>
            {#if options && levels && (admin?.enabled ?? player.operator_level != null)}
              <div class="admin">
                <label for={id + '-level'}>{levels.label}</label>
                <div class="numeric">
                  <PresetSlider
                    item={levels}
                    text={level != null && Number.isFinite(level) ? String(level) : ''}
                    update={(next) => setLevel(player, Number(next))}
                  />
                  <input
                    id={id + '-level'}
                    type="number"
                    min="0"
                    max={options.max_level}
                    step="1"
                    required
                    aria-label={levels.label + ' numeric value'}
                    aria-invalid={invalid === 'level'}
                    {@attach showNumber(level ?? null)}
                    oninput={(event) => setLevel(player, readNumber(event.currentTarget) ?? NaN)}
                  />
                </div>
              </div>
              <span>0 gives full access. {options.max_level} gives standard player access.</span>
            {/if}
            {#if ban?.enabled}
              {#if options && minutes != null}
                {@const unit =
                  selectedUnits.get(key) ?? (minutes ? durationFactor(minutes) : dayMinutes)}
                <div class="duration">
                  <label
                    >Ban duration
                    <input
                      type="number"
                      min={1 / unit}
                      max={options.max_minutes / unit}
                      step="any"
                      aria-label="Ban duration"
                      readonly={banConflict}
                      aria-invalid={invalid === 'minutes'}
                      value={minutes / unit}
                      oninput={(event) => {
                        selectedUnits.set(key, unit);
                        update(
                          changeRole(field, player, 'ban', true, {
                            minutes: banMinutes(event.currentTarget.valueAsNumber, unit),
                            reason: ban.reason,
                          }),
                        );
                      }}
                    />
                  </label>
                  <select
                    aria-label="Ban duration unit"
                    disabled={banConflict}
                    value={unit}
                    onchange={(event) => {
                      const factor = Number(event.currentTarget.value);
                      const amount = minutes / unit;
                      selectedUnits.set(key, factor);
                      update(
                        changeRole(field, player, 'ban', true, {
                          minutes: banMinutes(amount, factor),
                          reason: ban.reason,
                        }),
                      );
                    }}
                  >
                    {#each durationUnits as option}
                      <option value={option.factor}>{option.label}</option>
                    {/each}
                  </select>
                </div>
              {/if}
              <label class="reason"
                >{options ? 'Ban reason' : 'Permanent ban'}
                <input
                  aria-label="Ban reason"
                  placeholder="Reason (optional)"
                  readonly={banConflict}
                  maxlength={field.reason_limit}
                  aria-invalid={invalid === 'reason'}
                  value={ban.reason}
                  oninput={(event) =>
                    update(
                      changeRole(field, player, 'ban', true, {
                        reason: event.currentTarget.value,
                        minutes,
                      }),
                    )}
                />
                {#if banConflict}
                  <button type="button" onclick={() => update(undoPlayer(field, key, 'ban'))}>
                    <Icon name="undo" />Undo ban edit
                  </button>
                {/if}
              </label>
            {:else if !draft && found && playerId(found) === key}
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
  </div>
</div>

<style>
  .toolbar,
  .filters,
  .identity,
  .flags,
  .details,
  .roles,
  .pages,
  .ban,
  .admin,
  .duration,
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

  .access {
    display: grid;
    grid-template-columns: var(--sidebar-width) minmax(0, 1fr);
  }
  .players {
    container-type: inline-size;
    min-width: 0;
  }
  .filters {
    gap: 0;
    flex-direction: column;
    align-items: stretch;
    background: var(--mod-card-2);
    border-right: 1px solid var(--mod-border-hot);
  }
  .filters strong,
  .filters button {
    display: flex;
    align-items: center;
    justify-content: space-between;
    font-size: 0.8rem;
    border: 0;
    border-bottom: 1px solid var(--mod-border);
    min-height: 44px;
    padding: 4px 12px;
  }
  .filters small {
    font-size: 0.75rem;
    color: var(--mod-accent-text);
  }
  .filters button[aria-pressed='true'] {
    box-shadow: inset 3px 0 var(--mod-accent);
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
  form small {
    width: 100%;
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
  .admin {
    flex: 1 1 22rem;
  }
  .numeric {
    display: flex;
    flex: 1 1 14rem;
    min-width: 0;
    --focus-outline-offset: -2px;
  }
  .numeric input[type='number'] {
    flex: 0 0 4.4rem;
    padding-inline: 4px;
    text-align: center;
    font-variant-numeric: tabular-nums;
  }
  .duration input[type='number'] {
    width: 7rem;
  }
  .duration select {
    width: auto;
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
  @container subview (max-width:730px) {
    .access {
      grid-template-columns: minmax(0, 1fr);
    }
    .filters strong {
      display: none;
    }
    .filters {
      flex-direction: row;
      border: 0;
    }
    .filters button {
      justify-content: center;
      flex: 1;
      padding-inline: 5px;
    }
  }
  @container (max-width:730px) {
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
    .duration label {
      flex: 1;
    }
    .duration input[type='number'] {
      width: 5rem;
    }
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
