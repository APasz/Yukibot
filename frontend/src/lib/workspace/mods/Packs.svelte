<script lang="ts">
  import EdgeLatch from '../../EdgeLatch.svelte';
  import { untrack } from 'svelte';
  import { SvelteMap } from 'svelte/reactivity';
  import { api } from '../../api';
  import Icon from '../../Icon.svelte';
  import SelectionLabel from '../../SelectionLabel.svelte';
  import { resource } from '../../resource.svelte';
  import { minimumPageSize, type AppSettingsPageSize } from '../../user-settings';
  import { modsPath, type InstancePath } from '../api';
  import SettingsPages from '../SettingsPages.svelte';
  import { settingsPage } from '../settings-list';
  import { sameFields, type Catalogue, type Row, type PackConfig } from './catalogue';
  import PackChangelog from './PackChangelog.svelte';
  import PackPolicy from './PackPolicy.svelte';
  import { PackDraft, packDetails } from './packDraft.svelte';
  import { result } from '../requests';
  import type { Run } from './requests';

  let {
    path,
    defaultPageSize,
    catalogue,
    run,
    blocked,
    stale,
    onstale,
  }: {
    path: InstancePath;
    defaultPageSize: AppSettingsPageSize;
    catalogue: Catalogue;
    run: Run;
    blocked: boolean;
    stale: boolean;
    onstale: () => void;
  } = $props();
  const disabled = $derived(blocked || stale);
  const reviewed = untrack(() => catalogue);
  const { capabilities, revision, pack_settings: settings } = reviewed;
  const details = resource(
    'client pack',
    () => capabilities.supports_client_pack,
    (signal) => packDetails(path, signal),
  );
  const local = reviewed.mods.filter((row) => row.source === 'local' && row.mod_type !== 'builtin');
  const eligible = local.filter((row) => row.client_pack_eligible);
  const optional = eligible.filter((row) => row.client_pack.policy === 'optional');
  const groups = new Map<string, Row[]>();
  for (const row of eligible) {
    const group = row.client_pack.choice_group;
    if (group) {
      const members = groups.get(group);
      if (members) members.push(row);
      else groups.set(group, [row]);
    }
  }
  let choices = $state(
    Array.from(groups, ([name, options]) => ({
      name,
      options,
      selected: options.find((row) => row.client_pack.default_choice)?.name,
    })),
  );
  let selected = $state(
    optional.filter((row) => row.client_pack.default_selected).map((row) => row.name),
  );
  let includeKubeJs = $state(true);
  const previewFiles = [
    ['servers.dat', 'include_servers_dat'],
    ['options.txt', 'include_options_txt'],
  ] as const;
  let overrides = $state({ include_servers_dat: true, include_options_txt: true });
  let format = $state(capabilities.supports_launcher_formats ? 'mrpack' : 'generic_zip');
  const draft = $derived(
    reviewed.can_publish_pack && details.data?.draft
      ? new PackDraft(path, revision, details.data.draft, details.data.changelog_limit)
      : undefined,
  );
  let filter = $state('');
  let metadata = $state(settings?.metadata ? { ...settings.metadata } : null);
  const kubeJsFiles = settings?.kubejs_scripts ?? [];
  const initiallyIncluded = kubeJsFiles.reduce((count, file) => count + Number(file.included), 0);
  const fileChanges = new SvelteMap<string, boolean>();
  const includedCount = $derived.by(() => {
    let count = initiallyIncluded;
    for (const included of fileChanges.values()) count += included ? 1 : -1;
    return count;
  });
  let showKubeJs = $state(false);
  let fileFilter = $state('');
  let filePageSize = $state(untrack(() => defaultPageSize));
  let filePage = $state(0);
  const visibleFiles = $derived.by(() => {
    const term = fileFilter.trim().toLowerCase();
    return term
      ? kubeJsFiles.filter((file) => file.relative_path.toLowerCase().includes(term))
      : kubeJsFiles;
  });
  const files = $derived(settingsPage(visibleFiles, filePageSize, filePage));
  const changed = new SvelteMap<string, PackConfig>();
  const base = $derived(
    `/api/node-proxy/${encodeURIComponent(path.node_name)}/apps/${encodeURIComponent(path.app_name)}/mods/download`,
  );
  const published = reviewed.published_version && !reviewed.pack_dirty;
  const href = $derived.by(() => {
    if (
      disabled ||
      !published ||
      !details.data ||
      details.failed ||
      choices.some((group) => !group.selected)
    )
      return undefined;
    const query = new URLSearchParams({
      pack_purpose: 'client',
      pack_format: format,
      selected_only: 'true',
      include_kubejs_scripts: String(includeKubeJs),
      include_servers_dat: String(overrides.include_servers_dat),
      include_options_txt: String(overrides.include_options_txt),
    });
    for (const name of selected) query.append('mod_name', name);
    for (const group of choices) if (group.selected) query.append('mod_name', group.selected);
    return base + '?' + query;
  });

  function updatePolicy(row: Row, config: PackConfig) {
    if (sameFields(config, row.client_pack)) changed.delete(row.id);
    else changed.set(row.id, config);
  }

  const metadataChanged = $derived(
    !!metadata && !!settings?.metadata && !sameFields(metadata, settings.metadata),
  );
  const dirty = $derived(changed.size > 0 || metadataChanged || fileChanges.size > 0);
  let configuring = $state(false);
  let editingNotes = $state(false);
  const filtered = $derived.by(() => {
    const term = filter.trim().toLowerCase();
    return term ? local.filter((row) => row.friendly.toLowerCase().includes(term)) : local;
  });
  function save() {
    void run(
      async () => {
        if (draft && !(await draft.save())) {
          editingNotes = true;
          return;
        }
        return result(
          await api.PUT(`${modsPath}/pack`, {
            params: { path },
            body: {
              revision,
              mods: Object.fromEntries(changed),
              metadata: metadataChanged ? metadata : undefined,
              kubejs_scripts: fileChanges.size
                ? kubeJsFiles.map((file) => ({
                    relative_path: file.relative_path,
                    included: fileChanges.get(file.relative_path) ?? file.included,
                  }))
                : undefined,
            },
          }),
        ).message;
      },
      { pending: () => !!draft?.conflict },
    );
  }
</script>

{#if capabilities.supports_client_pack}
  <div class="status" data-dialog-draft={dirty || !!draft?.dirty}>
    <strong
      >{reviewed.published_version
        ? 'Version ' + reviewed.published_version
        : 'No published version'}</strong
    >
    {#if reviewed.pack_dirty}<span>Unpublished changes</span>{/if}
  </div>
  {#if details.failed}<p role="alert">Could not load pack details.</p>
  {:else if details.data}
    {#if published}
      {#if capabilities.supports_launcher_formats}
        <label
          >Format<select bind:value={format}>
            <option value="mrpack">Modrinth</option><option value="curseforge">CurseForge</option
            ><option value="generic_zip">Generic ZIP</option>
          </select></label
        >
      {/if}
      {#each choices as group (group.name)}
        <label
          >{group.name}
          <select bind:value={group.selected}>
            {#each group.options as row}<option value={row.name}>{row.friendly}</option>{/each}
          </select>
        </label>
      {/each}
      {#if optional.length}
        <details open>
          <summary>Optional mods ({selected.length} of {optional.length})</summary>
          {#each optional as row (row.id)}
            <label class="selection-row"
              ><input type="checkbox" value={row.name} bind:group={selected} /><SelectionLabel
                text={row.friendly}
              /></label
            >
          {/each}
        </details>
      {/if}
      {#if details.data.has_scripts}
        <label class="selection-row"
          ><input type="checkbox" bind:checked={includeKubeJs} /><SelectionLabel
            text="Include KubeJS scripts, assets and data"
          /></label
        >
      {/if}
      {#each previewFiles as [name, field]}
        {@const contents = details.data.file_previews[name]}
        {#if contents !== undefined}
          <label class="selection-row"
            ><input type="checkbox" bind:checked={overrides[field]} /><SelectionLabel
              text={'Include ' + name}
            /></label
          >
          <details>
            <summary>Preview {name}</summary>
            <pre>{contents}</pre>
          </details>
        {/if}
      {/each}
      <div class="action-group">
        <a class="primary" {href} download aria-disabled={!href}
          ><Icon name="download" />Download client pack</a
        >
      </div>
    {:else}<p>The current pack must be published before download.</p>{/if}
    {#if Object.keys(details.data.releases).length}
      <details>
        <summary>Release history</summary>
        {#each Object.entries(details.data.releases) as [version, text]}
          <p><strong>{version}</strong></p>
          <pre>{text}</pre>
        {/each}
      </details>
    {/if}
  {:else}<p role="status">Loading pack details…</p>{/if}
  {#if settings}
    <details bind:open={configuring}>
      <summary>Configure client pack</summary>
      {#if configuring}
        <form
          inert={stale}
          onsubmit={(e) => {
            e.preventDefault();
            save();
          }}
        >
          {#if metadata}
            <label>Pack name<input required bind:value={metadata.name} /></label>
            <label>Description<textarea bind:value={metadata.description}></textarea></label>
            <label
              >Filename template<input required bind:value={metadata.filename_template} /></label
            >
            <EdgeLatch label="Offer servers.dat" bind:checked={metadata.include_servers_dat} />
            <EdgeLatch label="Offer options.txt" bind:checked={metadata.include_options_txt} />
          {/if}
          {#if kubeJsFiles.length}
            <details bind:open={showKubeJs}>
              <summary>KubeJS files ({includedCount} of {kubeJsFiles.length})</summary>
              {#if showKubeJs}
                <p>New files are included by default. Clear a checkbox to exclude a file.</p>
                <label
                  >Filter by path<input
                    type="search"
                    bind:value={fileFilter}
                    oninput={() => (filePage = 0)}
                  /></label
                >
                {#if visibleFiles.length > minimumPageSize}
                  <SettingsPages
                    total={visibleFiles.length}
                    start={files.start}
                    limit={files.limit}
                    bind:pageSize={filePageSize}
                    onpage={(index) => (filePage = Math.floor(index / files.limit))}
                  />
                {/if}
                {#each files.rows as file (file.relative_path)}
                  <label class="selection-row">
                    <input
                      type="checkbox"
                      checked={fileChanges.get(file.relative_path) ?? file.included}
                      onchange={(event) => {
                        const included = event.currentTarget.checked;
                        if (included === file.included) fileChanges.delete(file.relative_path);
                        else fileChanges.set(file.relative_path, included);
                      }}
                    />
                    <SelectionLabel text={file.relative_path} />
                  </label>
                {:else}
                  <p>No files match this path.</p>
                {/each}
              {/if}
            </details>
          {/if}
          <label
            >Mod policies<input
              type="search"
              placeholder="Filter mods"
              bind:value={filter}
            /></label
          >
          {#each filtered as row (row.id)}
            <div class="policy">
              <PackPolicy
                canChangeInclusion={row.can_change_pack_inclusion}
                label={row.friendly}
                config={changed.get(row.id) ?? row.client_pack}
                update={(config) => updatePolicy(row, config)}
              />
            </div>
          {/each}
          <button class="primary" disabled={stale || !dirty || draft?.tooLong || !!draft?.conflict}
            ><Icon name="save" />{draft?.dirty
              ? 'Save configuration and draft'
              : 'Save configuration'}</button
          >
        </form>
      {/if}
    </details>
  {/if}
  {#if draft}
    <details bind:open={editingNotes}>
      <summary
        >Changelog and publication
        {#if draft.tooLong}<span>Draft too long</span>
        {:else if draft.conflict}<span>Review draft</span>
        {:else if draft.dirty}<span>Unsaved notes</span>
        {:else if draft.saved.revision}<span>Draft saved</span>{/if}
      </summary>
      {#if editingNotes}
        <PackChangelog {draft} configurationChanged={dirty} {run} {stale} {onstale} />
      {/if}
    </details>
  {/if}
{/if}
{#if reviewed.can_download_private_packs}
  <div class="action-group">
    {#each ['server', 'admin'] as purpose}
      <a href={disabled ? undefined : base + '?pack_purpose=' + purpose} download
        ><Icon name="download" />Download {purpose} pack</a
      >
    {/each}
  </div>
{/if}

<style>
  p,
  .status,
  label,
  summary,
  pre {
    margin: 0;
    font-size: 0.8rem;
    padding: 10px 13px;
  }
  .status {
    display: flex;
    align-items: center;
    gap: 12px;
    background: var(--mod-card-2);
  }
  .status span {
    color: var(--mod-warning);
  }
  details {
    padding: 0;
  }
  summary {
    font-weight: 650;
  }
  summary span {
    margin-inline-start: 0.5rem;
    color: var(--mod-muted);
    font-weight: 400;
  }
  .policy,
  .selection-row,
  form > :global(.latch) {
    border-top: 1px solid var(--mod-border);
  }
  pre {
    white-space: pre-wrap;
    max-height: 18rem;
    overflow: auto;
  }
  .action-group {
    border: 0;
    border-top: 1px solid var(--mod-border);
  }
  .action-group > a {
    flex: 1 1 9rem;
  }
  .action-group a.primary {
    background: var(--mod-accent-surface);
    font-weight: 700;
  }
  a:not([href]) {
    opacity: 0.5;
  }
  form > button {
    width: 100%;
    position: sticky;
    bottom: 0;
  }
</style>
