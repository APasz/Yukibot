<script lang="ts">
  import ErrorToast from '../../notifications/ErrorToast.svelte';
  import { onMount, untrack } from 'svelte';
  import { api, ApiError, errorMessage } from '../../api';
  import Dialog from '../../Dialog.svelte';
  import Icon from '../../Icon.svelte';
  import { bytes } from '../../metrics';
  import { useNotificationBar } from '../../notifications';
  import SelectionLabel from '../../SelectionLabel.svelte';
  import { modsPath, type InstancePath } from '../api';
  import { offlineChangeBlock, type Runtime } from '../model';
  import { quantity } from '../files';
  import { result } from '../requests';
  import ReleaseSteps from '../update/ReleaseSteps.svelte';
  import VersionPair from '../update/VersionPair.svelte';
  import { modTitle, type Row, type Schema } from './catalogue';
  import { releaseUpload, uploadMods } from './requests';
  import {
    actions,
    applyRequest,
    defaultRelease,
    fileChangeCount,
    skipped,
    type Change,
    type Preview,
    type Versions,
  } from './factorio';
  import ModPlan from './ModPlan.svelte';

  let {
    path,
    runtime,
    revision,
    limits,
    row,
    review,
    blocked,
    stale,
    onclose,
    reload,
  }: {
    path: InstancePath;
    runtime: Runtime;
    revision: string;
    limits: Schema['ModCatalogue']['upload_limits'];
    row?: Row;
    review: boolean;
    blocked: boolean;
    stale: boolean;
    onclose: () => void;
    reload: () => void;
  } = $props();

  const controller = new AbortController();
  const { signal } = controller;
  const date = new Intl.DateTimeFormat(undefined, { dateStyle: 'medium' });
  let url = $state('');
  let archives = $state.raw<File[]>([]);
  let upload = $state.raw<Schema['NodeModUploadPreview']>();
  const uploadSize = $derived(archives.reduce((size, file) => size + file.size, 0));
  const uploadError = $derived(
    archives.some((file) => !file.name.toLowerCase().endsWith('.zip'))
      ? 'Select Factorio ZIP files only.'
      : limits && uploadSize > limits.max_bytes
        ? 'The selected files exceed the upload limit.'
        : '',
  );
  let releases = $state.raw<Versions>();
  let version = $state<string>();
  let preview = $state.raw<Preview>();
  let skip = $state.raw<string[]>([]);
  let reviewing = $state(untrack(() => review));
  let receipt = $state('');
  let error = $state('');
  let pending = $state<'versions' | 'upload' | 'preview' | 'apply'>();
  let acceptedSkip = $state(false);
  let acceptedConflict = $state(false);
  let expired = $state(false);
  const notificationBar = useNotificationBar();
  const step = $derived(receipt ? 2 : reviewing ? 1 : 0);
  const disabled = $derived(blocked || stale || !!pending);
  const serverBlock = $derived(offlineChangeBlock(runtime.state));
  const idle = $derived(serverBlock === undefined);
  const canUpload = $derived(idle && !!limits && !uploadError);
  const changedVersion = $derived(!!releases && version !== defaultRelease(releases)?.version);
  const selection = $derived(releases?.versions.find((item) => item.version === version));
  const plan = $derived(preview?.plan);
  const info = $derived(reviewing ? (archives.length ? undefined : plan?.root) : releases);
  const files = $derived(plan ? fileChangeCount(plan) : 0);
  const command = $derived(
    preview && !expired && !error && idle
      ? applyRequest(revision, preview, acceptedSkip, acceptedConflict)
      : undefined,
  );
  const expires = $derived(preview?.expires_at ? Date.parse(preview.expires_at) : null);
  const target = $derived<Schema['FactorioModLookup']['target']>(
    row ? { id: row.id } : { url: url.trim() },
  );

  onMount(() => {
    if (row) {
      if (reviewing) void inspect();
      else void lookup();
    }
    return () => {
      controller.abort();
      if (pending !== 'apply') discard();
    };
  });

  function discard() {
    if (upload) releaseUpload(path, upload.upload_id);
    upload = undefined;
  }

  function chooseFiles(files: FileList | null) {
    discard();
    archives = Array.from(files ?? []);
    reset();
  }

  $effect(() => {
    if (!expires || receipt) return;
    const timer = setTimeout(() => (expired = true), Math.max(0, expires - Date.now()));
    return () => clearTimeout(timer);
  });

  function reset() {
    error = '';
    acceptedSkip = false;
    acceptedConflict = false;
    expired = false;
  }

  function failed(cause: unknown) {
    if (signal.aborted) return;
    error =
      cause instanceof ApiError && cause.status === 422 && pending === 'versions' && !row
        ? 'Enter a Factorio Mod Portal link, for example https://mods.factorio.com/mod/example.'
        : errorMessage(cause);
    if (cause instanceof ApiError && cause.status === 412) reload();
  }

  async function lookup() {
    if (disabled || archives.length || (!row && !url.trim())) return;
    const preferred = version;
    pending = 'versions';
    releases = undefined;
    version = undefined;
    reset();
    try {
      const reply = result(
        await api.POST(`${modsPath}/factorio/versions`, {
          params: { path },
          body: { revision, target },
          signal,
        }),
      );
      if (signal.aborted) return;
      releases = reply;
      version =
        preferred && reply.versions.some((release) => release.version === preferred)
          ? preferred
          : defaultRelease(reply)?.version;
    } catch (cause) {
      failed(cause);
    } finally {
      pending = undefined;
    }
  }

  function back() {
    reviewing = false;
    reset();
    preview = undefined;
    if (row && !releases) void lookup();
  }

  function toggleSkip(dep: Change) {
    void inspect(
      dep.action === 'skip' ? skip.filter((id) => id !== dep.mod_id) : [...skip, dep.mod_id],
    );
  }

  async function inspect(omit: string[] = []) {
    if (disabled || (archives.length && !canUpload)) return;
    reset();
    try {
      if (upload && Date.parse(upload.expires_at) <= Date.now()) discard();
      if (archives.length && !upload) {
        pending = 'upload';
        const staged = await uploadMods(path, archives, { inspect: true, signal });
        if (!('upload_id' in staged)) throw new Error('The node did not return an upload preview.');
        upload = staged;
        if (signal.aborted) return discard();
      }
      pending = 'preview';
      reviewing = true;
      const reply = result(
        await api.POST(`${modsPath}/factorio/preview`, {
          params: { path },
          signal,
          body: {
            revision,
            target: upload ? { upload_id: upload.upload_id } : target,
            version,
            skip: omit,
            prune_skips: true,
          },
        }),
      );
      if (signal.aborted) return;
      preview = reply;
      skip = skipped(reply.plan);
      expired = false;
      // A direct review starts on the latest release. Keep that target across dependency edits.
      const { root } = reply.plan;
      if (!upload && !root.reason && root.target_version) version ??= root.target_version;
    } catch (cause) {
      if (signal.aborted) return;
      preview = undefined;
      skip = omit;
      if (cause instanceof ApiError && (cause.status === 404 || cause.status === 410)) discard();
      failed(cause);
    } finally {
      pending = undefined;
    }
  }

  async function apply() {
    if (disabled || !command) return;
    if (!expires || expires <= Date.now()) {
      expired = true;
      return;
    }
    pending = 'apply';
    try {
      const response = result(
        await api.POST(`${modsPath}/factorio/apply`, { params: { path }, body: command }),
      );
      receipt = response.message;
      upload = undefined;
      reload();
    } catch (cause) {
      // The node may already have consumed the preview, even if the reply was lost.
      discard();
      failed(cause);
    } finally {
      acceptedSkip = false;
      acceptedConflict = false;
      pending = undefined;
    }
  }
</script>

<Dialog
  title={row ? 'Mod Portal' : 'Install mods'}
  layout="drawer"
  flush
  {onclose}
  --drawer-width="574px"
  --notification-top-offset="52px"
  busy={pending === 'apply'}
  closeLabel={row ? 'Close Mod Portal' : 'Close installer'}
>
  {#snippet headerActions()}<strong class="state" class:warn={!idle}>{runtime.status}</strong
    >{/snippet}
  <div
    class="portal"
    aria-busy={!!pending}
    data-dialog-draft={!receipt &&
      (!!pending || !!url || !!archives.length || !!upload || !!skip.length || changedVersion)}
  >
    <ReleaseSteps {step} />
    {#if !receipt}
      {#if stale}
        <div class="notice warning" role="alert">
          The catalogue changed. Close this drawer and review the latest mods.
        </div>
      {:else if blocked}
        <div class="notice" role="status">Waiting for the mod catalogue…</div>
      {:else if serverBlock && !plan?.blocked}
        <div class="notice warning"><Icon name="alert" />{serverBlock}</div>
      {/if}
    {/if}
    {#if !row && !reviewing}
      <form
        onsubmit={(event) => {
          event.preventDefault();
          void lookup();
        }}
      >
        <label
          ><span class="field-label">Factorio Mod Portal link</span>
          <input
            type="url"
            required
            placeholder="https://mods.factorio.com/mod/…"
            spellcheck="false"
            autocomplete="off"
            disabled={disabled || !!archives.length}
            bind:value={url}
            oninput={() => {
              releases = undefined;
              version = undefined;
              reset();
            }}
          />
        </label>
        <button class="primary" disabled={disabled || !url.trim()}
          ><Icon name="search" />Find mod</button
        >
      </form>
      {#if !releases && limits}
        <section class="upload">
          <div class="summary">
            <b>Or upload ZIP files</b><span>{bytes(uploadSize)} of {bytes(limits.max_bytes)}</span>
          </div>
          {#if archives.length}
            {#each archives as file}
              <div class="archive">
                <Icon name="package" /><code>{file.name}</code><span>{bytes(file.size)}</span>
              </div>
            {/each}
            <button {disabled} onclick={() => chooseFiles(null)}
              ><Icon name="close" />Clear files</button
            >
          {:else}
            <label class="picker">
              <Icon name="upload" />Choose ZIP files
              <input
                type="file"
                multiple
                accept=".zip"
                aria-label="Choose ZIP files"
                disabled={disabled || !!url.trim() || !idle}
                onchange={(event) => chooseFiles(event.currentTarget.files)}
              />
            </label>
          {/if}
          {#if uploadError}<ErrorToast title="Factorio mods" message={uploadError} />{/if}
        </section>
      {/if}
    {/if}
    {#if info}
      <div class="identity">
        <div>
          {#if reviewing && plan?.root.page_url}
            <a href={plan.root.page_url} target="_blank" rel="noopener noreferrer"
              >{info.title}<Icon name="external" /></a
            >
          {:else}<strong>{info.title}</strong>{/if}
          <code>{info.mod_id}</code>
        </div>
        <span>Factorio {reviewing ? plan?.game_version : releases?.game_version}</span>
      </div>
      <VersionPair
        before={{ value: info.installed_version ?? 'Not installed' }}
        after={{
          value: reviewing
            ? (plan?.root.target_version ?? 'Unavailable')
            : (version ?? 'Select a release'),
        }}
        result={!!receipt}
      />
    {:else if row}
      <div class="identity"><strong>{modTitle(row)}</strong></div>
    {/if}
    {#if error}<ErrorToast title="Factorio mods" message={error} />{/if}
    {#if pending}
      <div role="status" class="notice">
        <Icon name="spinner" spin />{pending === 'versions'
          ? 'Loading releases…'
          : pending === 'upload'
            ? 'Uploading ZIP files…'
            : pending === 'preview'
              ? 'Checking dependencies…'
              : 'Applying mod changes…'}
      </div>
    {/if}
    {#if receipt}<div class="notice success" role="status"><Icon name="check" />{receipt}</div>{/if}
    {#if !reviewing && releases}
      <div class="summary">
        <b>Compatible releases</b><span>{releases.versions.length} available</span>
      </div>
      {#each releases.versions as release, i}
        {@const released = release.released_at ? Date.parse(release.released_at) : NaN}
        <button
          class="release"
          class:picked={release.version === version}
          aria-pressed={release.version === version}
          {disabled}
          onclick={() => (version = release.version)}
        >
          <span class="tick"
            >{#if release.version === version}<Icon name="check" />{/if}</span
          >
          <b>{release.version}</b>
          {#if release.action === 'keep'}<span class="muted">Installed</span>
          {:else if release.action === 'downgrade'}<span class="warn"
              ><Icon name="alert" />Downgrade</span
            >
          {:else if i === 0}<span class="latest">Latest compatible</span>{/if}
          {#if release.released_at && Number.isFinite(released)}
            <time datetime={release.released_at}>{date.format(released)}</time>
          {/if}
        </button>
      {:else}
        <div class="notice warning">
          No compatible release for Factorio {releases.game_version}.
        </div>
      {/each}
      {#if selection?.action === 'downgrade'}
        <div class="notice warning">
          <Icon name="alert" />This release is older than the installed version.
        </div>
      {/if}
    {:else if reviewing && plan}
      <ModPlan
        {plan}
        uploaded={!!archives.length}
        omitted={skip.length}
        {disabled}
        completed={!!receipt}
        ontoggle={toggleSkip}
      />
      {#if !receipt && !error && !pending}
        {#if expired}
          <div class="notice warning" role="alert">
            The preview expired. Review the changes again.
          </div>
        {:else if !plan.blocked && !files}
          <div class="notice" role="status"><Icon name="check" />No file changes required.</div>
        {:else if preview?.preview_id}
          {#if skip.length}
            <label class="selection-row"
              ><input type="checkbox" {disabled} bind:checked={acceptedSkip} /><SelectionLabel
                text="I accept the skipped dependencies."
              /></label
            >
          {/if}
          {#if plan.conflicts.length}
            <label class="selection-row"
              ><input type="checkbox" {disabled} bind:checked={acceptedConflict} /><SelectionLabel
                text="I accept the new conflicts with enabled mods."
              /></label
            >
          {/if}
        {/if}
      {/if}
    {/if}
  </div>
  {#snippet footer()}
    <footer class="save-bar" {@attach notificationBar}>
      <span class="save-bar-status muted">
        {#if receipt}<Icon name="check" />Complete
        {:else if reviewing && plan}<Icon name="package" />{quantity(files, 'file change')}
        {:else if selection}<Icon name="branch" />{actions[selection.action]}{/if}
      </span>
      <div class="save-bar-actions action-group">
        {#if receipt}<button class="primary" onclick={onclose}>Done<Icon name="check" /></button>
        {:else if reviewing}
          <button disabled={!!pending} onclick={back}><Icon name="arrow-left" />Back</button>
          {#if expired || error}
            <button class="primary" {disabled} onclick={() => inspect(skip)}
              ><Icon name="refresh" />Refresh preview</button
            >
          {:else}
            <button class="primary" disabled={disabled || !command} onclick={apply}
              ><Icon name="download" />
              {archives.length
                ? 'Apply changes'
                : plan?.root.action === 'downgrade'
                  ? 'Downgrade mod'
                  : plan?.root.action === 'install'
                    ? 'Install mod'
                    : 'Apply changes'}
            </button>
          {/if}
        {:else}
          <button onclick={onclose}>Cancel</button>
          {#if row && !releases && !pending}
            <button class="primary" {disabled} onclick={lookup}><Icon name="refresh" />Retry</button
            >
          {:else}
            <button
              class="primary"
              disabled={disabled || (archives.length ? !canUpload : !selection)}
              onclick={() => inspect()}
              >{error && archives.length && !upload ? 'Retry upload' : 'Review changes'}<Icon
                name="arrow-right"
              /></button
            >
          {/if}
        {/if}
      </div>
    </footer>
  {/snippet}
</Dialog>

<style>
  .upload,
  .archive {
    border-bottom: 1px solid var(--mod-border);
  }
  .archive,
  .picker,
  .upload button {
    display: flex;
    align-items: center;
    gap: 8px;
    min-height: 44px;
    padding: 8px 12px;
  }
  .archive span {
    margin-left: auto;
    white-space: nowrap;
    color: var(--mod-muted);
  }
  .picker,
  .upload button {
    position: relative;
    width: 100%;
    border: 0;
    justify-content: center;
    background: transparent;
    color: var(--mod-accent-text);
    font-weight: 650;
  }
  .picker input {
    position: absolute;
    inset: 0;
    height: 100%;
    opacity: 0;
    cursor: pointer;
  }
  .picker:has(input:disabled) {
    opacity: 0.5;
  }
  .picker:has(input:enabled:hover),
  .upload button:hover:enabled {
    background: var(--mod-accent-wash);
  }
  .picker:has(input:focus-visible) {
    outline: 2px solid var(--mod-accent);
    outline-offset: -2px;
  }
  .portal :global(svg) {
    flex-shrink: 0;
  }
  .portal {
    font-size: 0.8rem;
    font-variant-numeric: tabular-nums;
    overflow-wrap: anywhere;
  }
  .state,
  .identity,
  .identity a,
  .portal :global(.summary),
  .portal :global(.notice),
  .release,
  .release span,
  form {
    display: flex;
    align-items: center;
    gap: 8px;
  }
  .state,
  .portal :global(.summary span),
  .identity span,
  .identity code,
  time {
    font-size: 0.75rem;
    color: var(--mod-muted);
  }
  .state {
    padding-inline: 12px;
  }
  .warn {
    color: var(--mod-warning-text);
  }
  .state:before {
    content: '';
    width: 6px;
    height: 6px;
    background: currentColor;
  }
  .identity,
  .portal :global(.summary) {
    background: var(--mod-card-2);
    justify-content: space-between;
    padding: 9px 12px;
    font-size: 0.875rem;
  }
  .identity strong {
    display: block;
  }
  .identity strong,
  .identity a {
    font-size: 1rem;
    letter-spacing: -0.016em;
    font-weight: 700;
  }
  .identity a :global(svg) {
    width: 13px;
    height: 13px;
    color: var(--mod-muted);
  }
  .identity span {
    flex: none;
  }
  .identity,
  .portal :global(.summary),
  .selection-row,
  form,
  .portal :global(.notice) {
    border-bottom: 1px solid var(--mod-border);
  }
  .portal :global(.notice) {
    padding: 11px 12px;
    align-items: flex-start;
    font-size: 0.8rem;
  }
  .portal :global(.notice.warning) {
    background: var(--mod-warning-surface);
    border-color: var(--mod-warning-border);
  }
  .portal :global(.notice.error) {
    background: var(--mod-negative-surface);
    border-color: var(--mod-negative-border);
  }
  .portal :global(.notice svg) {
    margin-top: 3px;
  }
  .selection-row {
    padding-inline: 12px;
    min-height: 44px;
    font-size: 0.8rem;
  }
  .selection-row :global(.selection-check) {
    visibility: visible;
    border: 1px solid var(--mod-border-hot);
    color: var(--mod-accent-text);
  }
  .selection-row:has(input:not(:checked)) :global(.selection-check svg) {
    visibility: hidden;
  }
  .success,
  .latest {
    color: var(--mod-positive-text);
  }
  .save-bar {
    border-width: 1px 0 0;
    font-size: 0.75rem;
    bottom: 0;
    box-shadow: none;
  }
  .save-bar button {
    min-height: 46px;
  }
  .save-bar .primary {
    min-width: 144px;
  }
  .release {
    width: 100%;
    background: transparent;
    border: 0;
    border-bottom: 1px solid var(--mod-border);
    min-height: 50px;
    justify-content: start;
    padding: 9px 12px;
    font-weight: 500;
    outline-offset: -2px;
  }
  .release b {
    min-width: 58px;
    text-align: left;
  }
  .release .tick {
    width: 16px;
  }
  .release.picked {
    box-shadow: inset 0 0 0 2px var(--mod-accent);
    background: var(--mod-accent-wash);
  }
  time {
    margin-left: auto;
  }
  form {
    gap: 0;
    align-items: stretch;
  }
  form label {
    padding: 8px 12px 0;
    flex: 1;
    min-width: 0;
    display: grid;
  }
  form input {
    min-width: 0;
    padding: 4px 0;
    background: none;
    border: 0;
  }
  @media (max-width: 510px) {
    .portal :global(.summary),
    .identity {
      padding-inline: 8px;
    }
    .identity strong,
    .identity a {
      font-size: 0.94rem;
    }
    .identity span,
    .portal :global(.summary span) {
      font-size: 0.69rem;
    }
    form {
      display: grid;
      grid-template-columns: minmax(0, 1fr);
    }
    form input {
      font-size: 0.78rem;
    }
    .save-bar .save-bar-status {
      display: none;
    }
    .save-bar .save-bar-actions {
      width: 100%;
      border: 0;
    }
    .release {
      font-size: 0.76rem;
      padding: 8px;
      gap: 5px;
    }
    .release b {
      min-width: 48px;
    }
    .release time {
      font-size: 0.68rem;
    }
    .portal :global(.notice),
    .selection-row {
      font-size: 0.75rem;
    }
    .state {
      padding-inline: 8px;
    }
  }
</style>
