<script lang="ts">
  import ErrorToast from '../notifications/ErrorToast.svelte';
  import { onMount, tick, untrack } from 'svelte';
  import { SvelteSet } from 'svelte/reactivity';
  import { api, ApiError, readSignal, validatedData, errorMessage } from '../api';
  import { useRecovery } from '../notifications';
  import Dialog from '../Dialog.svelte';
  import SelectionLabel from '../SelectionLabel.svelte';
  import type { components } from '../../generated/api';
  import { workspacePath, validationMessages, type InstancePath } from './api';

  type Schema = components['schemas'];
  type Backend = Schema['ProfileBackend'];
  type Migration = Schema['ProfileMigrationRequest'];
  type Row = {
    profile: Schema['PlayerProfile'];
    selected: boolean;
    target: string;
    replace: boolean;
    conflict?: Schema['ProfileConflict'];
  };
  const profilesPath = `${workspacePath}/profiles` as const;
  let { path, stopped, onclose }: { path: InstancePath; stopped: boolean; onclose: () => void } =
    $props();

  let fields = $state<HTMLFieldSetElement>();
  let inventory = $state.raw<Schema['ProfileInventory']>();
  let destination = $state<Backend>('Steam');
  let switchBackend = $state(true);
  let rows = $state<Row[]>([]);
  const saves = new SvelteSet<string>();
  let review = $state.raw<{ migration: Migration; preview: Schema['ProfileMigrationPreview'] }>();
  let result = $state.raw<Schema['ProfileMigrationResult']>();
  let busy = $state(false);
  let error = $state('');
  const lifetime = new AbortController();
  const loadNotice = useRecovery().load('player profiles', load);
  const initialDestination = $derived.by((): Backend => {
    if (!inventory?.eos_available) return 'Steam';
    const current = inventory.current_backend;
    if (inventory.profiles.some((profile) => profile.identity.backend !== current)) return current;
    return current === 'Steam' ? 'EOS' : 'Steam';
  });
  const edited = $derived(
    destination !== initialDestination ||
      !switchBackend ||
      saves.size !== inventory?.saves.length ||
      rows.some(
        ({ profile, selected, target, replace }) =>
          !selected || replace || target !== (profile.suggested_target?.user_id ?? ''),
      ),
  );

  const visible = $derived(
    rows.filter(
      ({ profile }) => profile.identity.backend !== destination && saves.has(profile.save_id),
    ),
  );
  const selected = $derived(visible.filter((row) => row.selected));
  const switching = $derived(destination !== inventory?.current_backend);
  const migration = $derived<Migration | undefined>(
    stopped
      ? {
          target_backend: destination,
          switch_backend: switching && switchBackend,
          profiles: selected.map(({ profile, target, replace }) => ({
            save_id: profile.save_id,
            source: profile.identity,
            target: { backend: destination, user_id: target.trim().toLowerCase() },
            replace_existing: replace,
          })),
        }
      : undefined,
  );
  // Any edit rebuilds the request. Only the exact request reviewed by the node can execute.
  const preview = $derived(review && review.migration === migration ? review.preview : undefined);
  const unresolved = $derived(preview?.conflicts.filter((c) => !c.replacement_allowed).length ?? 0);
  const canReview = $derived(
    stopped && selected.length > 0 && selected.every((row) => row.target.trim()),
  );

  function clearConflict(row: Row) {
    row.conflict = undefined;
    row.replace = false;
  }

  function resetReview() {
    review = undefined;
    rows.forEach(clearConflict);
  }

  $effect(() => {
    if (!stopped) untrack(resetReview);
  });

  function selectSave(id: string, checked: boolean) {
    if (checked) saves.add(id);
    else {
      saves.delete(id);
      for (const row of rows) {
        if (row.profile.save_id === id) clearConflict(row);
      }
    }
  }

  function saveLabel(id: string): string {
    return id.trim() === id ? id : JSON.stringify(id);
  }

  function migrationError(reason: unknown): string {
    if (reason instanceof ApiError) {
      const issue = reason.issues[0];
      if (issue) {
        const position = issue.path.indexOf('profiles');
        const index = position >= 0 ? issue.path[position + 1] : undefined;
        const profile = typeof index === 'number' && selected[index]?.profile;
        if (profile)
          return `${profile.player_name} · ${saveLabel(profile.save_id)} — ${issue.message}`;
      }
    }
    return errorMessage(reason);
  }

  async function run(operation: () => Promise<void>) {
    if (busy) return;
    busy = true;
    error = '';
    review = undefined;
    try {
      await operation();
    } catch (reason) {
      resetReview();
      if (inventory) error = migrationError(reason);
      else loadNotice.failed(reason);
    } finally {
      busy = false;
    }
  }

  function load() {
    return run(async () => {
      const data = validatedData(
        await api.GET(profilesPath, { params: { path }, signal: readSignal(lifetime.signal) }),
        validationMessages,
      );
      inventory = data;
      loadNotice.clear();
      destination = initialDestination;
      for (const save of data.saves) saves.add(save.id);
      rows = data.profiles.map((profile) => ({
        profile,
        selected: true,
        target: profile.suggested_target?.user_id ?? '',
        replace: false,
      }));
    });
  }

  onMount(() => {
    void load();
    return () => lifetime.abort();
  });

  function inspect() {
    if (!canReview || !migration) return;
    const request = migration;
    void run(async () => {
      const preview = validatedData(
        await api.POST(`${profilesPath}/preview`, { params: { path }, body: request }),
        validationMessages,
      );
      if (request !== migration) return;
      const conflicts = new Map(
        preview.conflicts.map((c) => [`${c.save_id}/${c.target.user_id}`, c]),
      );
      for (const row of selected) {
        row.conflict = conflicts.get(`${row.profile.save_id}/${row.target.trim().toLowerCase()}`);
        if (!row.conflict) row.replace = false;
      }
      review = { migration: request, preview };
      if (unresolved) {
        await tick();
        fields?.querySelector('[data-unresolved]')?.scrollIntoView({ block: 'nearest' });
      }
    });
  }

  function execute() {
    if (!preview || unresolved || !migration || result) return;
    const body = { migration, revision: preview.revision };
    void run(async () => {
      result = validatedData(
        await api.POST(`${profilesPath}/migrate`, { params: { path }, body }),
        validationMessages,
      );
    });
  }
</script>

<Dialog title="Migrate player profiles" {onclose} busy={busy && !!inventory} flush>
  {#if result}
    <div role="status" class="message">
      <strong>{result.message}</strong>
      <p>Backup</p>
      <code>{result.backup_path}</code>
    </div>
  {:else if inventory}
    <fieldset
      bind:this={fields}
      data-dialog-draft={edited}
      disabled={busy}
      oninput={() => {
        review = undefined;
        error = '';
      }}
    >
      <div class="field-grid">
        <label class="field-cell">
          <span class="field-label">Destination backend</span>
          <select
            bind:value={destination}
            onchange={resetReview}
            disabled={!inventory.eos_available}
          >
            <option>Steam</option>
            {#if inventory.eos_available}<option>EOS</option>{/if}
          </select>
        </label>
        <div class="current">Current backend <strong>{inventory.current_backend}</strong></div>
      </div>
      {#if inventory.eos_unavailable_reason}<p>{inventory.eos_unavailable_reason}</p>{/if}
      <p>{inventory.ownership_notice}</p>
      {#if switching && visible.length}
        <label class="selection-row">
          <input type="checkbox" bind:checked={switchBackend} />
          <SelectionLabel text="Switch server backend to {destination}" />
        </label>
        {#if switchBackend}<p>Unselected profiles may appear reset after switching.</p>{/if}
      {/if}
      <h3>Saves</h3>
      {#each inventory.saves as save (save.id)}
        <label class="selection-row">
          <input
            type="checkbox"
            checked={saves.has(save.id)}
            onchange={(e) => selectSave(save.id, e.currentTarget.checked)}
          />
          <SelectionLabel text={saveLabel(save.id) + (save.active ? ' (configured save)' : '')} />
        </label>
      {:else}
        <p>No saves found.</p>
      {/each}
      <h3>Profiles · {selected.length} of {visible.length}</h3>
      {#each visible as row (row)}
        {@const profile = row.profile}
        <div class="field-grid">
          <div class="player">
            <label class="selection-row">
              <input
                type="checkbox"
                bind:checked={row.selected}
                onchange={() => clearConflict(row)}
              />
              <SelectionLabel text={profile.player_name + ' · ' + saveLabel(profile.save_id)} />
            </label>
            <code>{profile.identity.backend}_{profile.identity.user_id}</code>
          </div>
          <label class="field-cell">
            <span class="field-label"
              >{destination === 'Steam' ? 'Steam ID64' : 'EOS product user ID'}</span
            >
            <input
              autocomplete="off"
              spellcheck="false"
              disabled={!row.selected}
              readonly={profile.ul_repair_only}
              value={row.target}
              oninput={(e) => {
                row.target = e.currentTarget.value;
                clearConflict(row);
              }}
            />
          </label>
        </div>
        {#if profile.ul_repair_only}<p>
            Repair Undead Legacy progression for the migrated character.
          </p>{/if}
        {#if row.selected && row.conflict}
          <p class="warning">
            Existing target · {row.conflict.file_count} files or records. {row.conflict.sample_files.join(
              ', ',
            )}
          </p>
          <label
            class="selection-row"
            data-unresolved={row.conflict.replacement_allowed ? undefined : ''}
          >
            <input type="checkbox" bind:checked={row.replace} />
            <SelectionLabel
              text={profile.ul_repair_only
                ? 'Replace existing UL progression (backed up)'
                : 'Replace existing profile (backed up)'}
            />
          </label>
        {/if}
      {:else}
        {#if !saves.size}<p>Select a save.</p>
        {:else if inventory.profiles.some((p) => saves.has(p.save_id))}<p>
            Selected profiles already use {destination}.
          </p>
        {:else}<p>No profiles in selected saves.</p>{/if}
      {/each}
    </fieldset>
  {:else if busy}
    <p role="status">Loading profiles…</p>
  {:else}
    <p role="status">Profiles unavailable.</p>
  {/if}

  {#snippet footer()}
    {#if !result}
      <div class="footer">
        {#if error}<ErrorToast title="Profile migration" message={error} />{/if}
        {#if !stopped}<p role="alert">Stop the server before migration.</p>
        {:else if preview}
          <p role="status">
            Profiles {preview.profile_count} · Saves {preview.save_count} · Files {preview.changed_file_count}.
            Backup included.
            {#if preview.backend_changed}Switch backend to {destination}.{/if}
            {#if unresolved}Resolve {unresolved}
              {unresolved === 1 ? 'conflict' : 'conflicts'}. Review again.{/if}
          </p>
        {:else if inventory}
          <p role="status">
            {!selected.length
              ? 'Select a profile.'
              : canReview
                ? 'Review before migration.'
                : 'Enter all destination IDs.'}
          </p>
        {/if}
        {#if inventory}
          <div class="action-group">
            <button type="button" disabled={busy || !canReview} onclick={inspect}>Review</button>
            <button
              type="button"
              class="primary"
              disabled={busy || !stopped || !preview || !!unresolved}
              onclick={execute}>Migrate</button
            >
          </div>
        {/if}
      </div>
    {/if}
  {/snippet}
</Dialog>

<style>
  fieldset {
    min-width: 0;
    padding: 0;
    border: 0;
    margin: 0;
    display: grid;
    gap: 1px;
    background: var(--mod-border);
  }
  h3,
  p,
  .message,
  .current,
  .player {
    margin: 0;
    padding: 10px 12px;
    font-size: 0.8125rem;
    background: var(--mod-card);
    overflow-wrap: anywhere;
  }
  h3 {
    font-size: 0.9375rem;
    background: var(--mod-card-2);
  }
  .selection-row {
    overflow-wrap: anywhere;
    padding-inline: 12px;
  }
  .current {
    display: grid;
    color: var(--mod-muted);
  }
  .current strong {
    color: var(--mod-text);
  }
  .player {
    padding: 0;
    min-width: 0;
  }
  .player code {
    display: block;
    padding: 6px 12px;
    color: var(--mod-muted);
    font-size: 0.75rem;
  }
  p {
    color: var(--mod-muted);
  }
  .warning,
  [role='alert'] {
    color: var(--mod-negative-text);
  }
  .footer {
    flex: none;
    display: flex;
    flex-wrap: wrap;
    align-items: center;
    border-top: 1px solid var(--mod-border);
    max-height: 35dvh;
    overflow: auto;
  }
  .footer p {
    flex: 1 1 14rem;
  }
  .footer .action-group {
    margin-left: auto;
    border-width: 0 0 0 1px;
    align-self: stretch;
  }
</style>
