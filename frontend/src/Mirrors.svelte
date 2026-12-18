<script lang="ts">
  import { onMount, untrack } from 'svelte';
  import { SvelteSet } from 'svelte/reactivity';
  import AppShell from './lib/AppShell.svelte';
  import Dialog from './lib/Dialog.svelte';
  import Icon from './lib/Icon.svelte';
  import MirrorFields from './lib/MirrorFields.svelte';
  import { api, ApiError, errorMessage, sessionExpired } from './lib/api';
  import { redirectToSignIn } from './lib/signin';
  import { notificationsFor, retryNotices, truncateMessage } from './lib/notifications';
  import {
    emptyMirrorDraft,
    mirrorData,
    mirrorTimestamp,
    referenceLabel,
    referenceOptions,
    uploadMirror,
    type GitSource,
    type Mirror,
    type MirrorAction,
    type MirrorConfiguration,
    type MirrorDraft,
    type MirrorReferences,
    type MirrorResult,
    type MirrorSetup,
    type ReferenceOption,
    type TrackingMode,
    type MirrorPanel,
  } from './lib/mirrors';
  import type { MirrorsPreview } from './lib/notice-previews';

  let { preview: initialPreview }: { preview?: MirrorsPreview } = $props();
  const preview = untrack(() => initialPreview);
  type ReferenceSelection = { options: ReferenceOption[]; ref: string };
  const ACTION_MESSAGES: Readonly<Record<MirrorAction, string>> = {
    sync: 'Mirror published.',
    pin: 'Mirror revision pinned.',
    disable: 'Mirror disabled.',
    enable: 'Mirror enabled.',
  };
  const API_TIMEOUT_MS = 15_000;
  const INSPECTION_TIMEOUT_MS = 120_000;
  const REFERENCES_TIMEOUT_MS = 45_000;
  const IDLE_POLL_MS = 30_000;
  const BUSY_POLL_MS = 2_000;
  const RETRY_DELAY_MS = 5_000;
  const MAX_RETRY_DELAY_MS = 60_000;
  const MAX_RETRY_EXPONENT = 4;
  let configuration = $state.raw<MirrorConfiguration | null>(preview?.configuration ?? null);
  let loading = $state(!preview);
  let accessError = $state<string | null>(null);
  let redirecting = false;
  let accessLost = $state(false);
  let panel = $state<MirrorPanel | null>(preview?.panel ?? null);
  let panelError = $state<string | null>(preview?.panelError ?? null);
  let panelTask = $state<'idle' | 'loading' | 'saving'>('idle');
  const panelBusy = $derived(panelTask !== 'idle');
  const panelSaving = $derived(panelTask === 'saving');
  let draft = $state<MirrorDraft>(emptyMirrorDraft());
  let repositoryUrl = $state('');
  let inspection = $state.raw<MirrorReferences | null>(null);
  let source = $state<GitSource | null>(null);
  let options = $state.raw<ReferenceOption[]>([]);
  let cachedReferences: Partial<Record<TrackingMode, ReferenceSelection>> = {};
  let selectedFiles = $state<FileList>();
  let branch = $state('');
  let setup = $state.raw<MirrorSetup | null>(preview?.setup ?? null);
  const pending = new SvelteSet<string>();
  let panelVersion = 0;
  let projectsVersion = 0;
  let alive = true;
  let panelRequests = new AbortController();
  let configurationRequests = new AbortController();
  let pollTimer: ReturnType<typeof setTimeout> | undefined;
  let pollRunning = false;
  let pollFailures = 0;
  const projects = $derived(configuration?.projects ?? []);
  const notifications = $derived(notificationsFor(configuration?.identity.user_id ?? null));
  const feedback = retryNotices(() => notifications, 'mirrors');

  async function retryProject(projectId: string, action: MirrorAction): Promise<void> {
    const project = projects.find((project) => project.project_id === projectId);
    if (!project) throw new Error('This mirror is no longer available.');
    await act(project, action);
  }

  function notifyResult(
    project: Mirror,
    message: string,
    error: boolean,
    retry?: () => Promise<void>,
  ): void {
    const key = `project.${project.project_id}`;
    if (error && retry) {
      feedback.show(key, message, retry, { title: `Mirror: ${project.display_name}` });
      return;
    }
    feedback.clear(key);
    notifications.notify({
      title: `Mirror: ${project.display_name}`,
      tone: error ? 'negative' : 'positive',
      message: truncateMessage(message),
      group_key: `mirrors.result:${project.project_id}`,
    });
  }

  function fail(error: unknown, project?: Mirror, retry?: () => Promise<void>): void {
    if (!alive) return;
    recordAccessError(error);
    if (sessionExpired(error)) return;
    const message = errorMessage(error);
    if (!project) panelError = message;
    else if (accessLost) accessError = message;
    else notifyResult(project, message, true, retry);
  }

  function recordAccessError(error: unknown, configurationRequest = false): void {
    if (
      !(error instanceof ApiError) ||
      !([401, 403].includes(error.status) || (configurationRequest && error.status === 404))
    )
      return;
    if (sessionExpired(error)) {
      redirecting = true;
      redirectToSignIn();
    }
    accessLost = true;
    projectsVersion++;
    clearTimeout(pollTimer);
    configurationRequests.abort();
  }

  function closePanel(): void {
    panelRequests.abort();
    panelVersion++;
    panel = null;
    panelError = null;
    setup = null;
    selectedFiles = undefined;
  }

  function openPanel(next: MirrorPanel): void {
    panelRequests.abort();
    panelRequests = new AbortController();
    panelVersion++;
    panel = next;
    panelError = null;
    panelTask = 'idle';
    draft = emptyMirrorDraft();
    repositoryUrl = '';
    inspection = null;
    source = null;
    options = [];
    cachedReferences = {};
    selectedFiles = undefined;
    branch = '';
    setup = null;
    if (next.kind === 'branch' || next.kind === 'setup') void loadPanel(next);
  }

  async function loadPanel(
    next: Extract<MirrorPanel, { kind: 'branch' | 'setup' }>,
  ): Promise<void> {
    const version = panelVersion;
    panelTask = 'loading';
    try {
      if (next.kind === 'branch') {
        const references = mirrorData(
          await api.GET('/api/mirrors/projects/{project_id}/branches', {
            params: { path: { project_id: next.project.project_id } },
            signal: AbortSignal.any([
              panelRequests.signal,
              AbortSignal.timeout(INSPECTION_TIMEOUT_MS),
            ]),
          }),
        );
        if (version !== panelVersion || !alive) return;
        branch = references.inspection.default_branch;
        options = referenceOptions(references.options, references.inspection.source);
      } else {
        const result = mirrorData(
          await api.GET('/api/mirrors/projects/{project_id}/setup', {
            params: { path: { project_id: next.project.project_id } },
            signal: AbortSignal.any([panelRequests.signal, AbortSignal.timeout(API_TIMEOUT_MS)]),
          }),
        );
        if (version !== panelVersion || !alive) return;
        setup = result;
      }
    } catch (error) {
      if (version === panelVersion) fail(error);
    } finally {
      if (version === panelVersion) panelTask = 'idle';
    }
  }

  function applyResult(result: MirrorResult, message: string): void {
    if (!alive || !configuration) return;
    projectsVersion++;
    configuration = {
      ...configuration,
      projects: [
        ...configuration.projects.filter(
          (project) => project.project_id !== result.project.project_id,
        ),
        result.project,
      ].sort(
        (a, b) =>
          a.display_name.localeCompare(b.display_name) || a.project_id.localeCompare(b.project_id),
      ),
    };
    notifyResult(
      result.project,
      result.error ? `Mirror saved. Sync failed: ${result.error}` : message,
      result.error != null,
      () => retryProject(result.project.project_id, 'sync'),
    );
  }

  async function inspectRepository(): Promise<void> {
    if (panelBusy || accessLost) return;
    panelTask = 'loading';
    panelError = null;
    const version = panelVersion;
    try {
      const result = mirrorData(
        await api.POST('/api/mirrors/inspect', {
          body: { repository_url: repositoryUrl },
          signal: AbortSignal.any([
            panelRequests.signal,
            AbortSignal.timeout(INSPECTION_TIMEOUT_MS),
          ]),
        }),
      );
      if (version !== panelVersion || !alive) return;
      inspection = result;
      source = { ...result.inspection.source };
      options = referenceOptions(result.options, source);
      cachedReferences = { [source.tracking_mode]: { options, ref: source.ref } };
      draft = {
        project_id: result.inspection.suggested_project_id,
        display_name: result.inspection.display_name,
        publish_root: '',
      };
    } catch (error) {
      if (version === panelVersion) fail(error);
    } finally {
      if (version === panelVersion) panelTask = 'idle';
    }
  }

  async function changeMode(mode: TrackingMode): Promise<void> {
    if (!source || !inspection || panelBusy || accessLost || mode === source.tracking_mode) return;
    panelTask = 'loading';
    panelError = null;
    const version = panelVersion;
    const previous = source;
    cachedReferences[previous.tracking_mode] = { options, ref: previous.ref };
    try {
      const detected = inspection.inspection;
      const cached = cachedReferences[mode];
      const preferred =
        cached?.ref ??
        (mode === detected.source.tracking_mode
          ? detected.source.ref
          : mode === 'branch'
            ? detected.default_branch
            : null);
      const requestSource = {
        host: previous.host,
        repository: previous.repository,
        tracking_mode: mode,
      };
      const fetched =
        cached?.options ??
        mirrorData(
          await api.POST('/api/mirrors/references', {
            body: requestSource,
            signal: AbortSignal.any([
              panelRequests.signal,
              AbortSignal.timeout(REFERENCES_TIMEOUT_MS),
            ]),
          }),
        );
      if (version !== panelVersion || !alive) return;
      const first = fetched[0];
      if (!first) throw new Error('The repository has no selectable references.');
      source = { ...previous, tracking_mode: mode, ref: preferred ?? first.ref };
      options = referenceOptions(fetched, source);
      cachedReferences[mode] = { options, ref: source.ref };
    } catch (error) {
      if (version === panelVersion) fail(error);
    } finally {
      if (version === panelVersion) panelTask = 'idle';
    }
  }

  async function createMirror(): Promise<void> {
    if (panelBusy || accessLost || !panel || !configuration) return;
    const current = panel;
    if (current.kind !== 'git' && current.kind !== 'upload') return;
    panelTask = 'saving';
    panelError = null;
    projectsVersion++;
    try {
      let result: MirrorResult;
      if (current.kind === 'git') {
        if (!source) throw new Error('Fetch a repository first.');
        result = mirrorData(await api.POST('/api/mirrors/git', { body: { ...draft, source } }));
      } else {
        const file = selectedFiles?.[0];
        if (!file) throw new Error('Choose one ZIP archive.');
        if (file.size > configuration.archive_max_bytes)
          throw new Error('This ZIP archive exceeds the upload limit.');
        result = await uploadMirror(file, { ...draft, filename: file.name });
      }
      applyResult(result, 'Mirror published.');
      closePanel();
    } catch (error) {
      fail(error);
    } finally {
      panelTask = 'idle';
    }
  }

  async function act(project: Mirror, action: MirrorAction): Promise<void> {
    if (
      pending.has(project.project_id) ||
      (project.sync_state === 'disabled') !== (action === 'enable') ||
      accessLost
    )
      return;
    const inPanel = action === 'disable';
    pending.add(project.project_id);
    projectsVersion++;
    if (inPanel) {
      panelTask = 'saving';
    }
    try {
      const result = mirrorData(
        await api.POST('/api/mirrors/projects/{project_id}/actions', {
          params: { path: { project_id: project.project_id } },
          body: { action },
        }),
      );
      applyResult(result, ACTION_MESSAGES[action]);
      if (inPanel) closePanel();
    } catch (error) {
      fail(error, inPanel ? undefined : project, () => retryProject(project.project_id, action));
    } finally {
      pending.delete(project.project_id);
      if (inPanel) {
        panelTask = 'idle';
      }
    }
  }

  async function trackBranch(): Promise<void> {
    if (panel?.kind !== 'branch' || panelBusy || accessLost) return;
    panelTask = 'saving';
    panelError = null;
    projectsVersion++;
    try {
      const result = mirrorData(
        await api.PUT('/api/mirrors/projects/{project_id}/branch', {
          params: { path: { project_id: panel.project.project_id } },
          body: { branch },
        }),
      );
      applyResult(result, `Tracking ${branch}. Sync now to publish it.`);
      closePanel();
    } catch (error) {
      fail(error);
    } finally {
      panelTask = 'idle';
    }
  }

  async function copy(text: string): Promise<void> {
    const version = panelVersion;
    try {
      await navigator.clipboard.writeText(text);
      if (!alive || version !== panelVersion) return;
      notifications.notify({ tone: 'positive', message: 'Copied.', group_key: 'mirrors.copy' });
    } catch {
      if (!alive || version !== panelVersion) return;
      notifications.notify({
        tone: 'negative',
        message: 'Could not copy. Select the text and copy it manually.',
        group_key: 'mirrors.copy',
      });
    }
  }

  async function pollConfiguration(): Promise<void> {
    if (pollRunning || !alive || document.hidden || accessLost) return;
    clearTimeout(pollTimer);
    pollRunning = true;
    if (!configuration) loading = true;
    const signal = configurationRequests.signal;
    const version = projectsVersion;
    try {
      const result = mirrorData(
        await api.GET('/api/mirrors/config', {
          signal: AbortSignal.any([signal, AbortSignal.timeout(API_TIMEOUT_MS)]),
        }),
      );
      if (!alive || signal.aborted || version !== projectsVersion) return;
      configuration = result;
      feedback.clear('config');
      accessError = null;
      accessLost = false;
      pollFailures = 0;
    } catch (error) {
      if (!alive || signal.aborted || version !== projectsVersion) return;
      pollFailures++;
      recordAccessError(error, true);
      if (!sessionExpired(error))
        feedback.show(
          'config',
          `${errorMessage(error)}${configuration ? ' Status may be out of date.' : ''}`,
          retryConfiguration,
          { title: 'Mirror status unavailable' },
        );
    } finally {
      pollRunning = false;
      loading = false;
      if (alive && !document.hidden && !accessLost) {
        const publishing =
          projects.some((project) => project.sync_state === 'publishing') || pending.size > 0;
        pollTimer = setTimeout(
          () => void pollConfiguration(),
          signal.aborted
            ? 0
            : pollFailures
              ? Math.min(
                  MAX_RETRY_DELAY_MS,
                  RETRY_DELAY_MS * 2 ** Math.min(pollFailures - 1, MAX_RETRY_EXPONENT),
                )
              : publishing
                ? BUSY_POLL_MS
                : IDLE_POLL_MS,
        );
      }
    }
  }

  function refreshConfiguration(): void {
    clearTimeout(pollTimer);
    configurationRequests.abort();
    configurationRequests = new AbortController();
    if (!document.hidden) void pollConfiguration();
  }

  async function retryConfiguration(): Promise<void> {
    accessLost = false;
    pollFailures = 0;
    configurationRequests.abort();
    configurationRequests = new AbortController();
    await pollConfiguration();
  }

  onMount(() => {
    if (preview?.configurationError)
      feedback.show(
        'config',
        `${preview.configurationError} Status may be out of date.`,
        retryConfiguration,
        { title: 'Mirror status unavailable' },
      );
    if (preview?.notification) notifications.notify(preview.notification);
    if (!preview) {
      document.addEventListener('visibilitychange', refreshConfiguration);
      void pollConfiguration();
    }
    return () => {
      alive = false;
      panelVersion++;
      configurationRequests.abort();
      panelRequests.abort();
      clearTimeout(pollTimer);
      document.removeEventListener('visibilitychange', refreshConfiguration);
    };
  });
</script>

<svelte:head><title>Update Mirrors · Yukibot</title></svelte:head>
<svelte:window
  onbeforeunload={(event) => {
    if (!redirecting && (panelSaving || pending.size > 0)) event.preventDefault();
  }}
/>
<AppShell
  identity={configuration?.identity ?? null}
  currentPage="/mod-web/mirrors"
  notificationCenter={notifications}
>
  <div class="mirrors-page">
    <header class="section-heading page-heading">
      <div>
        <h1>Update Mirrors</h1>
        <p class="muted">Publish ComputerCraft programs from GitHub, GitLab or ZIP.</p>
      </div>
      <div class="mirror-actions action-group">
        <button
          class="primary"
          disabled={!configuration || accessLost}
          onclick={() => openPanel({ kind: 'git' })}
          ><Icon name="branch" />Link Git repository</button
        ><button
          disabled={!configuration || accessLost}
          onclick={() => openPanel({ kind: 'upload' })}><Icon name="upload" />Upload ZIP</button
        >
      </div>
    </header>
    {#if accessError}<div class="notice error" role="alert">{accessError}</div>{/if}
    {#if loading}<p role="status">Loading mirrors…</p>
    {:else if configuration && projects.length === 0}<section class="panel">
        <h2>No mirrors yet</h2>
        <p class="muted">Link a public repository or upload a ZIP to get started.</p>
      </section>
    {:else}
      <div class="mirror-grid">
        {#each projects as project (project.project_id)}
          {@const git = 'repository' in project.source ? project.source : null}
          {@const busy = pending.has(project.project_id) || project.sync_state === 'publishing'}
          {@const disabled = project.sync_state === 'disabled' || busy || accessLost}
          <article
            class="panel mirror-card"
            aria-labelledby={`mirror-${project.project_id}`}
            aria-busy={busy}
          >
            <div class="card-heading panel-heading">
              <div>
                <h2 id={`mirror-${project.project_id}`}>{project.display_name}</h2>
                <p class="muted source-description">
                  {git
                    ? `${git.host === 'github' ? 'GitHub' : 'GitLab'} · ${git.repository}`
                    : 'original_filename' in project.source
                      ? `Uploaded ZIP · ${project.source.original_filename}`
                      : ''}
                </p>
                {#if git}<p class="muted source-description">
                    {git.tracking_mode === 'branch'
                      ? `Tracking ${git.ref}`
                      : `Pinned ${git.ref.slice(0, 12)}`}
                  </p>{/if}
              </div>
              <span
                class="mirror-state heading-meta"
                class:failed={project.sync_state === 'failed'}
                role="status">{busy ? 'Working…' : project.sync_state}</span
              >
            </div>
            <dl>
              <div>
                <dt>ID</dt>
                <dd>{project.project_id}</dd>
              </div>
              {#if project.published_revision}<div>
                  <dt>Revision</dt>
                  <dd>
                    <code title={project.published_revision}
                      >{project.published_revision.slice(0, 12)}</code
                    >
                  </dd>
                </div>{/if}
              {#each [['Published', project.published_at], ['Last check', project.last_checked_at], ['Next check', project.next_check_at]] as [label, timestamp]}
                {#if timestamp}{@const time = mirrorTimestamp(timestamp)}
                  <div>
                    <dt>{label}</dt>
                    <dd><time datetime={timestamp} title={time.title}>{time.text}</time></dd>
                  </div>{/if}
              {/each}
              {#if project.publish_root}<div>
                  <dt>Publish root</dt>
                  <dd>{project.publish_root}</dd>
                </div>{/if}
            </dl>
            {#if project.status_detail}<p
                class="status-detail"
                class:failed={project.sync_state === 'failed'}
              >
                {project.status_detail}
              </p>{/if}
            {#if project.sync_state === 'disabled'}<div class="card-controls">
                <div class="mirror-actions action-group">
                  <button
                    class="primary"
                    disabled={busy || accessLost}
                    onclick={() => act(project, 'enable')}
                    ><Icon name="power" />Enable mirror</button
                  >
                </div>
              </div>{:else}<div class="card-controls">
                <div class="mirror-actions action-group">
                  <button class="primary" {disabled} onclick={() => act(project, 'sync')}
                    ><Icon name="refresh" />Sync now</button
                  >
                  {#if project.snapshot_available}<button
                      disabled={accessLost}
                      aria-label="ComputerCraft setup"
                      onclick={() => openPanel({ kind: 'setup', project })}
                      ><Icon name="terminal" />Set up…</button
                    >{/if}
                </div>
                <div class="mirror-actions utility-actions action-group">
                  {#if git}{#if git.tracking_mode === 'branch'}<button
                        disabled={disabled || !project.published_revision}
                        onclick={() => act(project, 'pin')}><Icon name="pin" />Pin current</button
                      >{:else}<button
                        {disabled}
                        onclick={() => openPanel({ kind: 'branch', project })}
                        ><Icon name="branch" />Track branch…</button
                      >{/if}{/if}
                  <button onclick={() => copy(project.base_url)}
                    ><Icon name="copy" />Copy base URL</button
                  >
                  {#if project.snapshot_available}<a
                      class="mirror-link"
                      href={`${project.base_url}/manifest.json`}
                      target="_blank"
                      rel="noopener">Manifest ↗</a
                    >{/if}
                  <button
                    class="disable-action danger"
                    {disabled}
                    onclick={() => openPanel({ kind: 'disable', project })}
                    ><Icon name="power" />Disable</button
                  >
                </div>
              </div>{/if}
          </article>
        {/each}
      </div>
    {/if}
  </div>
</AppShell>

{#snippet commandBlock(command: string, accessibleLabel: string, label = 'Copy command')}
  <div class="command-block">
    <pre>{command}</pre>
    <button aria-label={accessibleLabel} onclick={() => copy(command)}
      ><Icon name="copy" />{label}</button
    >
  </div>
{/snippet}

{#if panel}
  <Dialog
    title={panel.kind === 'git'
      ? inspection
        ? 'Configure mirror'
        : 'Link Git repository'
      : panel.kind === 'upload'
        ? 'Upload ZIP'
        : panel.kind === 'branch'
          ? 'Track branch'
          : panel.kind === 'disable'
            ? 'Disable mirror'
            : 'ComputerCraft setup'}
    busy={panelSaving}
    onclose={closePanel}
  >
    {#if panelError}<div class="notice error" role="alert">{panelError}</div>{/if}
    {#if panel.kind === 'git'}
      {#if !inspection}<form
          onsubmit={(event) => {
            event.preventDefault();
            void inspectRepository();
          }}
        >
          <p class="muted">Use a public GitHub or GitLab repository, branch or commit URL.</p>
          <label
            ><span class="field-label">Repository URL</span><input
              required
              type="url"
              bind:value={repositoryUrl}
              disabled={panelBusy || accessLost}
              placeholder="https://github.com/owner/repository"
            /></label
          ><button class="primary" disabled={panelBusy || accessLost}
            ><Icon name="download" />{panelBusy
              ? 'Fetching repository…'
              : 'Fetch repository'}</button
          >
        </form>
      {:else if source}<form
          onsubmit={(event) => {
            event.preventDefault();
            void createMirror();
          }}
        >
          <p class="muted">
            {source.repository} · Default branch: {inspection.inspection.default_branch}
          </p>
          <MirrorFields bind:draft disabled={panelBusy || accessLost} />
          <div class="control-grid">
            <label
              ><span class="field-label">Source mode</span><select
                value={source.tracking_mode}
                disabled={panelBusy || accessLost}
                onchange={(event) => {
                  const value = event.currentTarget.value;
                  if (source) event.currentTarget.value = source.tracking_mode;
                  if (value === 'branch' || value === 'pinned_commit') void changeMode(value);
                }}
                ><option value="branch">Track branch</option><option value="pinned_commit"
                  >Pin exact commit</option
                ></select
              ></label
            ><label
              ><span class="field-label">Branch or commit</span><select
                bind:value={source.ref}
                disabled={panelBusy || accessLost}
                >{#each options as option}<option value={option.ref}
                    >{referenceLabel(option)}</option
                  >{/each}</select
              ></label
            >
          </div>
          <p class="field-help muted">Branches check daily. Pinned commits stay fixed.</p>
          <div class="mirror-actions action-group">
            <button
              type="button"
              disabled={panelBusy || accessLost}
              onclick={() => {
                inspection = null;
                source = null;
                panelError = null;
              }}><Icon name="undo" />Change URL</button
            ><button class="primary" disabled={panelBusy || accessLost}
              ><Icon name="plus" />{panelBusy ? 'Creating…' : 'Create mirror'}</button
            >
          </div>
        </form>{/if}
    {:else if panel.kind === 'upload'}
      <form
        onsubmit={(event) => {
          event.preventDefault();
          void createMirror();
        }}
      >
        <p class="muted">
          Publish a fixed snapshot. To replace it, create a new mirror. ZIP limit:
          {Math.round((configuration?.archive_max_bytes ?? 0) / 1024 / 1024)} MiB.
        </p>
        <MirrorFields bind:draft disabled={panelBusy || accessLost} /><label
          ><span class="field-label">ZIP archive</span><input
            required
            type="file"
            accept=".zip"
            bind:files={selectedFiles}
            disabled={panelBusy || accessLost}
          /></label
        ><button class="primary" disabled={panelBusy || accessLost}
          ><Icon name="upload" />{panelBusy ? 'Uploading and publishing…' : 'Publish ZIP'}</button
        >
      </form>
    {:else if panel.kind === 'branch'}
      <form
        onsubmit={(event) => {
          event.preventDefault();
          void trackBranch();
        }}
      >
        <p class="muted">
          Track a branch for <strong>{panel.project.display_name}</strong>. The default branch is
          preselected. Sync afterwards to publish it.
        </p>
        <label
          ><span class="field-label">Branch</span><select
            bind:value={branch}
            disabled={panelBusy || accessLost || options.length === 0}
            >{#each options as option}<option value={option.ref}>{referenceLabel(option)}</option
              >{/each}</select
          ></label
        ><button class="primary" disabled={panelBusy || !branch || accessLost}
          ><Icon name="branch" />{panelSaving
            ? 'Saving…'
            : panelBusy
              ? 'Loading branches…'
              : 'Track selected branch'}</button
        >
      </form>
    {:else if panel.kind === 'disable'}
      <p>
        Stop public downloads and scheduled checks for <strong>{panel.project.display_name}</strong
        >? You can enable this mirror again from its card.
      </p>
      <button
        class="stop"
        disabled={panelBusy || accessLost}
        onclick={() => {
          if (panel?.kind === 'disable') void act(panel.project, 'disable');
        }}><Icon name="power" />{panelSaving ? 'Disabling…' : 'Disable mirror'}</button
      >
    {:else if setup}
      <div class="setup-content">
        <p class="muted">
          Run once in the ComputerCraft terminal to install <strong
            >{panel.project.display_name}</strong
          >
          in <code>/{panel.project.project_id}</code>.
        </p>
        {#if setup.has_startup}
          <section class="setup-section">
            <h3>Install and start on boot</h3>
            <p class="muted">
              Checks for updates at each boot, then runs startup.lua. Starts the installed copy if
              Yukibot is unreachable.
            </p>
            {@render commandBlock(setup.automatic_command, 'Copy recommended command')}
          </section>
          <details>
            <summary>Use an existing startup.lua</summary>
            <div class="setup-section">
              <p class="muted">
                Add this at the top of your startup.lua to update all Yukibot programs and start
                this one.
              </p>
              {@render commandBlock(setup.startup_snippet, 'Copy startup snippet', 'Copy snippet')}
            </div>
          </details>
          <details>
            <summary>Install without automatic updates</summary>
            <div class="setup-section">
              {@render commandBlock(setup.manual_command, 'Copy manual command')}
            </div>
          </details>
        {:else}
          <p class="notice">
            This snapshot has no top-level startup.lua. Install it, then run your program manually.
          </p>
          {@render commandBlock(setup.manual_command, 'Copy manual command')}
        {/if}
        <details>
          <summary>Startup layout and storage</summary>
          <div class="setup-section">
            <p class="muted">
              For automatic start-up, put startup.lua directly in the published root.
            </p>
            <pre>startup.lua{'\n'}example/{'\n'}  example.lua</pre>
            <p class="muted">
              Yukibot only changes files it installed. Update state is stored in <code
                >{setup.state_root}</code
              >.
            </p>
          </div>
        </details>
      </div>
    {:else if panelBusy}<p role="status">Loading setup…</p>{/if}
  </Dialog>
{/if}

<style>
  .mirrors-page {
    display: grid;
    gap: var(--layout-gap);
    padding-block: 24px;
  }
  h1 {
    margin: 0;
    font-size: 1.6rem;
  }
  h2 {
    margin: 0;
    font-size: 1.1rem;
  }
  h3 {
    margin: 0;
    font-size: 0.95rem;
  }
  p {
    margin: 8px 0;
  }
  .page-heading {
    margin: 0;
    align-items: start;
    flex-wrap: wrap;
  }
  .page-heading > div:first-child {
    max-width: 650px;
  }
  .mirror-grid {
    display: grid;
    grid-template-columns: repeat(auto-fit, minmax(min(100%, 28rem), 1fr));
    align-items: start;
    gap: var(--layout-gap);
  }
  .card-heading {
    display: grid;
    grid-template-columns: minmax(0, 1fr) auto;
    align-items: start;
    gap: 0;
  }
  .card-heading > div,
  dl > div {
    min-width: 0;
  }
  .source-description {
    margin: 4px 0 0;
  }
  .card-controls {
    display: grid;
    margin: 12px calc(-1 * var(--panel-padding)) calc(-1 * var(--panel-padding));
    border-top: 1px solid var(--mod-border);
  }
  .card-controls > .mirror-actions {
    border: 0;
  }
  .card-controls > .utility-actions {
    border-top: 1px solid var(--mod-border);
  }
  .mirror-state {
    color: var(--mod-muted);
    font-size: 0.7rem;
  }
  .utility-actions button,
  .mirror-link {
    min-height: var(--control-height);
    padding: 8px 10px;
    border: 0;
    border-inline-start: 1px solid var(--mod-border);
    background: transparent;
    color: var(--mod-muted);
    font-size: 0.8rem;
    font-weight: 400;
  }
  .mirror-link {
    display: inline-flex;
    align-items: center;
  }
  .utility-actions button:hover:enabled,
  .mirror-link:hover {
    color: var(--mod-text);
    border-color: var(--mod-border-hot);
    background: var(--mod-card-2);
  }
  .utility-actions .disable-action {
    margin-left: auto;
  }
  .utility-actions .disable-action,
  .utility-actions .disable-action:hover:enabled {
    color: var(--mod-negative-text);
  }
  dl {
    display: flex;
    flex-wrap: wrap;
    gap: 10px 20px;
    margin: 12px 0;
    font-size: 0.8rem;
  }
  dt {
    color: var(--mod-muted);
    font-size: 0.7rem;
  }
  dd {
    margin: 3px 0 0;
    font-size: 0.8rem;
  }
  .status-detail {
    margin: 0;
    color: var(--mod-muted);
    font-size: 0.8rem;
  }
  .failed {
    border-color: var(--mod-negative-border);
    color: var(--mod-negative-text);
  }
  form,
  .setup-content {
    display: grid;
    gap: 14px;
  }
  form > p,
  .setup-content p {
    margin: 0;
  }
  form > button {
    justify-self: start;
  }
  .field-help {
    font-size: 0.8rem;
  }
  .setup-section,
  .command-block {
    display: grid;
    gap: 8px;
  }
  .command-block {
    gap: 0;
  }
  .command-block > button {
    justify-self: stretch;
    border-top: 0;
  }
  .setup-content details {
    padding: 0;
    border: 0;
    border-top: 1px solid var(--mod-border);
  }
  .setup-content summary {
    padding: 10px 0;
    cursor: pointer;
    font-size: 0.85rem;
    font-weight: 700;
  }
  .setup-content summary:hover {
    color: var(--mod-accent-text);
  }
  .setup-content details .setup-section {
    padding-bottom: 4px;
  }
  pre {
    margin: 0;
    padding: 12px;
    background: var(--mod-bg);
    border: 1px solid var(--mod-border);
    font-size: 0.8rem;
    white-space: pre-wrap;
    overflow-wrap: anywhere;
  }
  @media (max-width: 600px) {
    .control-grid {
      grid-template-columns: 1fr;
    }
  }
</style>
