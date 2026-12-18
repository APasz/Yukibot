<script lang="ts">
  import { onMount, tick, untrack } from 'svelte';
  import { redirectToSignIn } from './lib/signin';
  import AppShell from './lib/AppShell.svelte';
  import Timeline from './lib/Timeline.svelte';
  import ProbeSummary from './lib/ProbeSummary.svelte';
  import ServerContext from './lib/ServerContext.svelte';
  import ProcessTelemetry from './lib/ProcessTelemetry.svelte';
  import BandwidthResults from './lib/BandwidthResults.svelte';
  import ExpandablePanel from './lib/ExpandablePanel.svelte';
  import Tabs from './lib/Tabs.svelte';
  import Icon from './lib/Icon.svelte';
  import { runBandwidthTest, type BandwidthProgress } from './lib/bandwidth';
  import { api, errorMessage, requireData, sessionExpired } from './lib/api';
  import { notificationsFor, retryNotices } from './lib/notifications';
  import { readDraft, writeDraft } from './lib/drafts';
  import { bandwidthSpeedGuide, dataSize, duration, probeLabel } from './lib/metrics';
  import { Recorder } from './lib/recorder';
  import type { NetworkPreview } from './lib/notice-previews';
  import type {
    AppList,
    MonitoredApp,
    Configuration,
    Identity,
    Recording,
    Report,
    ReportSummary,
    BandwidthTest,
    BandwidthSize,
    BandwidthDuration,
  } from './lib/types';

  let { preview: initialPreview }: { preview?: NetworkPreview } = $props();
  const preview = untrack(() => initialPreview);
  let configuration = $state.raw<Configuration | null>(preview?.configuration ?? null);
  let loading = $state(!preview);
  let running = $state(false);
  let recording = $state.raw<Recording | null>(null);
  let comparison = $state.raw<Report | null>(null);
  let reports = $state<ReportSummary[]>([]);
  let selectedIds = $state<string[]>(
    preview?.configuration.targets.map((target) => target.id) ?? [],
  );
  let title = $state('Game connection check');
  let notes = $state('');
  let markerLabel = $state('Interaction delayed');
  let targetId = $state('');
  let selectedOffset = $state<number | null>(null);
  let pending = $state<'save' | 'load' | 'refresh' | null>(null);
  let pageError = $state<string | null>(null);
  let saved = $state(false);
  let owner = $state<Pick<Identity, 'user_id' | 'display_name'> | null>(null);
  let apps = $state.raw<AppList | null>(null);
  let appsLoading = $state(false);
  let selectedAppKey = $state('');
  let includeBandwidth = $state(false);
  let bandwidthTargetId = $state('');
  let bandwidthSize = $state<BandwidthSize | null>(null);
  let bandwidthDuration = $state<BandwidthDuration | null>(null);
  let bandwidthProgress = $state<BandwidthProgress | null>(null);
  let bandwidthResult = $state.raw<BandwidthTest | null>(null);
  let bandwidthError = $state<string | null>(null);
  let bandwidthAbort: AbortController | null = null;
  let recorder: Recorder | null = null;
  let draftPending: Promise<void> = Promise.resolve();
  let draftError: unknown = null;
  let redirecting = false;
  let sessionInvalid = false;
  let destroyed = false;
  let detailsTimer: ReturnType<typeof setTimeout> | undefined;
  type WorkspaceTab = 'recording' | 'speed' | 'sessions';
  let activeTab = $state<WorkspaceTab>('recording');
  const workspaceTabs = $derived([
    { id: 'recording' as const, label: 'Recording', icon: 'activity' as const },
    { id: 'speed' as const, label: 'Speed test', icon: 'speed' as const },
    {
      id: 'sessions' as const,
      label: 'Saved sessions',
      icon: 'history' as const,
      count: reports.length,
    },
  ]);

  const plotted = $derived(
    recording
      ? [
          { label: owner?.display_name ?? title, recording },
          ...(comparison
            ? [{ label: comparison.summary.owner_name, recording: comparison.recording }]
            : []),
        ]
      : [],
  );
  const visibleProbes = $derived(
    recording?.probes
      .filter((probe) => !targetId || probe.target_id === targetId)
      .slice(-100)
      .reverse() ?? [],
  );
  const owned = $derived(owner === null || owner.user_id === configuration?.identity.user_id);
  const selectedApp = $derived(apps?.apps.find((app) => appKey(app) === selectedAppKey) ?? null);
  const notifications = $derived(notificationsFor(configuration?.identity.user_id ?? null));
  const feedback = retryNotices(() => notifications, 'network');
  const bandwidthTargets = $derived(
    configuration?.targets.filter((target) =>
      configuration?.bandwidth_target_ids.includes(target.id),
    ) ?? [],
  );

  function appKey(app: MonitoredApp): string {
    return JSON.stringify([app.target_id, app.app_name]);
  }

  async function refreshApps(): Promise<void> {
    if (appsLoading || destroyed) return;
    appsLoading = true;
    try {
      apps = requireData(
        await api.GET('/api/network/apps', { signal: AbortSignal.timeout(15000) }),
      );
      feedback.clear('apps');
    } catch (error) {
      if (sessionExpired(error)) fail(error);
      else feedback.show('apps', `App list unavailable: ${errorMessage(error)}`, refreshApps);
    } finally {
      appsLoading = false;
    }
  }

  function fail(error: unknown): void {
    if (destroyed) return;
    if (sessionExpired(error)) {
      sessionInvalid = true;
      void reauthenticate();
      return;
    }
    pageError = errorMessage(error);
  }

  async function reauthenticate(): Promise<void> {
    if (redirecting || destroyed) return;
    redirecting = true;
    bandwidthAbort?.abort();
    try {
      await recorder?.stop();
      keepDraft();
      await draftPending;
      if (draftError !== null) throw draftError;
      if (!destroyed) redirectToSignIn();
    } catch (error) {
      redirecting = false;
      feedback.clear('draft');
      feedback.show(
        'signin',
        `Could not preserve this recording before signing in: ${errorMessage(error)}. Export it to keep a copy.`,
        reauthenticate,
      );
    }
  }

  function keepDraft(): void {
    clearTimeout(detailsTimer);
    detailsTimer = undefined;
    if (preview || !configuration || !recording || !owned) return;
    const userId = configuration.identity.user_id;
    const copy = structuredClone({ ...recording, title: title.trim() || recording.title, notes });
    draftPending = draftPending
      .then(async () => {
        await writeDraft(userId, copy);
        draftError = null;
        feedback.clear('draft');
      })
      .catch((error: unknown) => {
        draftError = error;
        if (sessionInvalid) return;
        feedback.show(
          'draft',
          `Draft save failed: ${errorMessage(error)}. Export to keep this recording.`,
          async () => {
            keepDraft();
            await draftPending;
          },
        );
      });
  }

  function updateDetails(field: 'title' | 'notes', value: string): void {
    if (field === 'title') title = value;
    else notes = value;
    saved = false;
    clearTimeout(detailsTimer);
    detailsTimer = setTimeout(keepDraft, 500);
  }

  async function fetchReports(): Promise<void> {
    reports = requireData(
      await api.GET('/api/network/reports', { signal: AbortSignal.timeout(15000) }),
    ).reports;
    feedback.clear('reports');
  }

  async function refreshReports(): Promise<void> {
    if (pending !== null) return;
    pending = 'refresh';
    try {
      await fetchReports();
    } catch (error) {
      if (sessionExpired(error)) fail(error);
      else
        feedback.show(
          'reports',
          `Saved sessions unavailable: ${errorMessage(error)}`,
          refreshReports,
        );
    } finally {
      pending = null;
    }
  }

  async function initialize(): Promise<void> {
    loading = true;
    try {
      const config = requireData(
        await api.GET('/api/network/config', { signal: AbortSignal.timeout(15000) }),
      );
      if (destroyed) return;
      configuration = config;
      feedback.clear('config');
      selectedIds = config.targets.map((target) => target.id);
      bandwidthTargetId = config.bandwidth_target_ids[0] ?? '';
      bandwidthSize =
        config.bandwidth_sizes.find(
          (size) => size === config.bandwidth_limits.max_bytes_per_direction,
        ) ??
        config.bandwidth_sizes[0] ??
        null;
      bandwidthDuration =
        config.bandwidth_durations.find(
          (duration) => duration === config.bandwidth_limits.transfer_duration_ms,
        ) ??
        config.bandwidth_durations[0] ??
        null;
      void refreshApps();
      try {
        const draft = await readDraft(config.identity.user_id);
        if (destroyed) return;
        if (draft) {
          recording = draft;
          owner = config.identity;
          title = draft.title;
          notes = draft.notes ?? '';
          selectedAppKey = draft.monitored_app ? appKey(draft.monitored_app) : '';
        }
      } catch (error) {
        fail(error);
      }
      await refreshReports();
    } catch (error) {
      if (sessionExpired(error)) fail(error);
      else if (!destroyed)
        feedback.show('config', errorMessage(error), initialize, {
          title: 'Network configuration unavailable',
        });
    } finally {
      if (!destroyed) loading = false;
    }
  }

  onMount(() => {
    if (preview) {
      if (preview.error && !preview.needsLogin)
        feedback.show('reports', preview.error, refreshReports, {
          title: 'Saved sessions unavailable',
        });
      return () => clearTimeout(detailsTimer);
    }
    void initialize();
    const timer = setInterval(() => {
      if (running) keepDraft();
    }, 5000);
    const appsTimer = setInterval(() => {
      if (configuration && !destroyed && !running) void refreshApps();
    }, 10000);
    return () => {
      destroyed = true;
      clearInterval(timer);
      clearInterval(appsTimer);
      keepDraft();
      bandwidthAbort?.abort();
      if (recorder) void recorder.stop();
    };
  });

  function start(): void {
    if (preview || !configuration || running || pending !== null || bandwidthProgress) return;
    const targets = configuration.targets.filter((target) => selectedIds.includes(target.id));
    if (!targets.length || !title.trim() || (selectedAppKey && !selectedApp)) return;
    const app = selectedApp;
    comparison = null;
    selectedOffset = null;
    targetId = '';
    pageError = null;
    saved = false;
    notes = '';
    owner = configuration.identity;
    running = true;
    recorder = new Recorder(
      targets,
      title.trim(),
      configuration.limits,
      (next) => {
        recording = next;
      },
      async (signal) => {
        try {
          return requireData(
            await api.GET('/api/network/context', {
              signal,
              params: { query: app ? { node_name: app.target_id, app_name: app.app_name } : {} },
            }),
          );
        } catch (error) {
          if (sessionExpired(error)) fail(error);
          throw error;
        }
      },
      () => {
        running = false;
        keepDraft();
      },
      app,
    );
    keepDraft();
    if (includeBandwidth) void speedTest(recorder);
  }

  async function speedTest(activeRecorder: Recorder | null): Promise<void> {
    if (!configuration || bandwidthProgress || bandwidthSize === null || bandwidthDuration === null)
      return;
    const target = bandwidthTargets.find((item) => item.id === bandwidthTargetId);
    if (!target) return;
    try {
      activeRecorder?.requireBandwidthCapacity(configuration.bandwidth_limits);
    } catch (error) {
      bandwidthError = errorMessage(error);
      return;
    }
    const controller = new AbortController();
    bandwidthAbort = controller;
    const signal = AbortSignal.any([
      controller.signal,
      ...(activeRecorder ? [activeRecorder.signal] : []),
    ]);
    bandwidthProgress = { phase: 'connecting', transferred_bytes: 0 };
    bandwidthResult = null;
    bandwidthError = null;
    try {
      const endpoint = requireData(
        await api.POST('/api/network/bandwidth/{target_id}', {
          params: { path: { target_id: target.id } },
          body: { size_bytes: bandwidthSize, duration_ms: bandwidthDuration },
          signal: AbortSignal.any([signal, AbortSignal.timeout(10000)]),
        }),
        {
          409: 'This server is already being tested.',
          429: 'Wait a minute before testing this server again.',
          503: 'Speed test unavailable. This server may need updating.',
          422: 'Unsupported test limits. Refresh this page and try again.',
        },
      );
      signal.throwIfAborted();
      const onProgress = (progress: BandwidthProgress) => {
        bandwidthProgress = progress;
      };
      const result = activeRecorder
        ? await activeRecorder.measureBandwidth(target, endpoint, signal, onProgress)
        : await runBandwidthTest({
            target,
            endpoint,
            signal,
            timeoutMs: configuration.limits.timeout_ms,
            onProgress,
          });
      if (activeRecorder) {
        saved = false;
        keepDraft();
      } else bandwidthResult = result;
    } catch (error) {
      if (!signal.aborted) {
        if (sessionExpired(error)) fail(error);
        else bandwidthError = errorMessage(error);
      }
    } finally {
      bandwidthProgress = null;
      bandwidthAbort = null;
    }
  }

  function exportJson(data: object, filename: string): void {
    const url = URL.createObjectURL(
      new Blob([JSON.stringify(data, null, 2)], { type: 'application/json' }),
    );
    const link = document.createElement('a');
    link.href = url;
    link.download = filename;
    link.click();
    setTimeout(() => URL.revokeObjectURL(url), 1000);
  }

  async function save(): Promise<void> {
    if (!recording || running || pending !== null || !owned || saved) return;
    pending = 'save';
    pageError = null;
    try {
      const report = requireData(
        await api.POST('/api/network/reports', {
          body: { ...recording, title: title.trim() || recording.title, notes },
          signal: AbortSignal.timeout(15000),
        }),
      );
      recording = report.recording;
      saved = true;
      keepDraft();
      await fetchReports();
    } catch (error) {
      fail(error);
    } finally {
      pending = null;
    }
  }

  async function loadReport(summary: ReportSummary, compare = false): Promise<void> {
    if (running || pending !== null) return;
    if (!compare && detailsTimer !== undefined) keepDraft();
    pending = 'load';
    try {
      const report = requireData(
        await api.GET('/api/network/reports/{report_id}', {
          params: { path: { report_id: summary.id } },
          signal: AbortSignal.timeout(15000),
        }),
      );
      if (compare) comparison = report;
      else {
        recording = report.recording;
        title = recording.title;
        notes = recording.notes ?? '';
        owner = { user_id: report.summary.owner_id, display_name: report.summary.owner_name };
        selectedAppKey = recording.monitored_app ? appKey(recording.monitored_app) : '';
        comparison = null;
        targetId = '';
        selectedOffset = null;
        saved = true;
      }
      await showWorkspace('recording');
    } catch (error) {
      fail(error);
    } finally {
      pending = null;
    }
  }

  async function showWorkspace(tab: WorkspaceTab): Promise<void> {
    activeTab = tab;
    await tick();
    document.getElementById(`network-${tab}-panel`)?.focus();
  }

  function exportReport(): void {
    if (!recording) return;
    const data = { ...recording, title: title.trim() || recording.title, notes };
    exportJson(data, `yukibot-network-${recording.id}.json`);
  }

  function mark(): void {
    try {
      recorder?.mark(markerLabel);
    } catch (error) {
      fail(error);
    }
  }
</script>

<svelte:head><title>Network Diagnostics · Yukibot</title></svelte:head>

<AppShell identity={configuration?.identity ?? null} notificationCenter={notifications}>
  <section class="page-hero">
    <div class="hero-main">
      <div class="hero-title">
        <h1>Network diagnostics</h1>
        <p class="hero-description">Track connection delays alongside game and server activity.</p>
      </div>
      <div class="session-status">
        <span class="status-label" role="status"
          ><span class:recording={running} class="status-dot"></span>{running
            ? 'Recording'
            : recording
              ? 'Review'
              : 'Ready'}</span
        >
        <strong>{recording ? duration(recording.duration_ms) : '0:00'}</strong>
        {#if running && activeTab !== 'recording'}<button
            class="text-button"
            onclick={() => void showWorkspace('recording')}
            ><Icon name="activity" />View recording</button
          >{/if}
      </div>
    </div>
    <div class="hero-meta">
      <span class="badge">Browser → servers</span>
      {#if configuration}<span class="badge"
          >{Math.round(configuration.limits.max_duration_ms / 60000)} min limit</span
        >{/if}
      {#if recording}<span class="badge">{recording.targets.length} destinations</span>{/if}
      {#if recording?.monitored_app}<span class="badge accent-badge"
          >{recording.monitored_app.label} · {recording.monitored_app.node_label}</span
        >{/if}
    </div>
  </section>

  {#if pageError}<div class="notice error" role="alert">{pageError}</div>{/if}

  {#if loading}<div class="panel empty-state">Loading…</div>
  {:else if configuration}
    <Tabs
      id="network"
      label="Diagnostics workspace"
      tabs={workspaceTabs}
      active={activeTab}
      onselect={(tab) => (activeTab = tab)}
    />
    <div
      class="workspace"
      id="network-recording-panel"
      role="tabpanel"
      aria-labelledby="network-recording-tab"
      hidden={activeTab !== 'recording'}
      tabindex="0"
    >
      <section class="panel session-panel" aria-label="Recording controls">
        <div class="section-heading panel-heading">
          <h2>{running ? 'Recording session' : recording ? 'Session setup' : 'New session'}</h2>
          {#if !recording || running}<span class="muted heading-meta"
              >Keep this tab open while recording.</span
            >
          {:else if owned && !saved}<span class="heading-meta accent-badge">Unsaved draft</span>
          {:else if saved}<span class="muted heading-meta">Saved report</span>{/if}
          <div class="panel-actions action-group">
            <button
              class="primary"
              class:stop={running}
              disabled={!running &&
                (pending !== null ||
                  bandwidthProgress !== null ||
                  !selectedIds.length ||
                  !title.trim() ||
                  Boolean(selectedAppKey && !selectedApp))}
              onclick={() => (running ? void recorder?.stop() : start())}
              ><Icon name={running ? 'stop' : 'activity'} />{running
                ? 'Stop recording'
                : recording
                  ? 'New recording'
                  : 'Start recording'}</button
            >
          </div>
        </div>
        <div class="control-grid">
          <label
            >Session name<input
              value={title}
              oninput={(event) => updateDetails('title', event.currentTarget.value)}
              maxlength="120"
              disabled={running || pending !== null}
            /></label
          >
          <div class="app-field">
            <label
              >{recording && !running ? 'App for next recording' : 'App to monitor'}
              <select bind:value={selectedAppKey} disabled={running || pending !== null}>
                <option value="">Network only</option>
                {#if selectedAppKey && !selectedApp}<option value={selectedAppKey} disabled
                    >{recording?.monitored_app?.label ?? 'Selected app'} · unavailable</option
                  >{/if}
                {#each apps?.apps ?? [] as app}<option value={appKey(app)}
                    >{app.label} · {app.node_label}</option
                  >{/each}
              </select>
            </label>
            {#if apps === null && appsLoading}<p class="caption">Loading apps…</p>
            {:else if apps?.unavailable_nodes.length}<p class="caption">
                Unavailable: {apps.unavailable_nodes.join(', ')}.
              </p>
            {:else if apps && !apps.apps.length}<p class="caption">No running apps.</p>{/if}
          </div>
        </div>
        <div class="session-controls">
          <fieldset class="target-picker">
            <legend class="field-label">Destinations</legend>
            <div>
              {#each configuration.targets as target}<label class="check-label"
                  ><input
                    type="checkbox"
                    bind:group={selectedIds}
                    value={target.id}
                    disabled={running || pending !== null}
                  />{target.label}</label
                >{/each}
            </div>
          </fieldset>
          <label class="check-label bandwidth-opt-in"
            ><input
              type="checkbox"
              bind:checked={includeBandwidth}
              disabled={running ||
                bandwidthProgress !== null ||
                pending !== null ||
                !bandwidthTargets.length}
            />Speed test at start</label
          >
        </div>
        {#if recording && !running && owned && !saved}<p class="caption">
            A new recording replaces this draft.
          </p>{/if}
        {#if running}<div class="marker-controls control-group">
            <label class="sr-only" for="marker-label">Event description</label><input
              id="marker-label"
              bind:value={markerLabel}
              maxlength="200"
              placeholder="Describe the problem"
            /><button onclick={mark}><Icon name="marker" />Mark event</button>
          </div>{/if}
      </section>

      {#if recording}
        <ExpandablePanel title="Connection timeline">
          {#snippet tools()}
            <label class="compact-label"
              ><span class="sr-only">Destination</span>
              <select bind:value={targetId}>
                <option value="">All destinations</option>
                {#each recording?.targets ?? [] as target}<option value={target.id}
                    >{target.label}</option
                  >{/each}
              </select>
            </label>
          {/snippet}
          {#if comparison}<div class="comparison-note">
              {comparison.summary.owner_name} · {comparison.summary.title} · aligned by clock time
              <button class="text-button" onclick={() => (comparison = null)}
                ><Icon name="close" />Remove</button
              >
            </div>{/if}
          <Timeline
            recordings={plotted}
            {targetId}
            offset={selectedOffset}
            onseek={(offset) => (selectedOffset = offset)}
          />
          <ProbeSummary {recording} />
          <p class="caption">HTTP probes · failures are not game packet loss.</p>
          {#each recording.bandwidth_tests ?? [] as item}
            <details class="bandwidth-recorded">
              <summary>Speed test · {item.test.target.label} · +{duration(item.offset_ms)}</summary>
              <BandwidthResults test={item.test} />
            </details>
          {/each}
          <details class="individual-probes">
            <summary>Individual probes <span class="muted">· latest 100</span></summary>
            <div class="table-scroll probe-table">
              <table>
                <thead
                  ><tr><th>Time</th><th>Destination</th><th>Result</th><th>Browser state</th></tr
                  ></thead
                >
                <tbody>
                  {#each visibleProbes as probe}<tr>
                      <td>+{duration(probe.offset_ms)}</td>
                      <td
                        >{recording.targets.find((target) => target.id === probe.target_id)
                          ?.label ?? probe.target_id}</td
                      >
                      <td class:bad={probe.status !== 'ok' && probe.status !== 'browser_delayed'}
                        >{probeLabel(probe)}</td
                      >
                      <td
                        >{probe.hidden ? 'Background' : 'Visible'}{probe.browser_delay_ms > 0
                          ? ` · ${probe.browser_delay_ms} ms late`
                          : ''}</td
                      >
                    </tr>{/each}
                </tbody>
              </table>
            </div>
          </details>
        </ExpandablePanel>

        {#if recording.monitored_app}<section class="panel" aria-label="Game process telemetry">
            <ProcessTelemetry {recording} offset={selectedOffset} />
          </section>{/if}
        <section class="panel"><ServerContext {recording} offset={selectedOffset} /></section>

        <section class="panel">
          <div class="section-heading panel-heading">
            <h2>Events &amp; notes</h2>
            <div class="panel-actions action-group">
              {#if owned}<button
                  class="primary"
                  aria-live="polite"
                  disabled={running || pending !== null || !title.trim() || saved}
                  onclick={() => void save()}
                  ><Icon name={saved ? 'check' : 'save'} />{pending === 'save'
                    ? 'Saving…'
                    : saved
                      ? 'Saved'
                      : 'Save report'}</button
                >{/if}
              <button disabled={running} onclick={exportReport}
                ><Icon name="download" />Export JSON</button
              >
            </div>
          </div>
          <p class="section-description">
            {owner?.display_name ?? configuration.identity.display_name} · {new Date(
              recording.started_at_ms,
            ).toLocaleString()}
          </p>
          {#if recording.markers.length}<div class="event-list">
              {#each recording.markers as marker}<button
                  class="event-pill"
                  onclick={() => (selectedOffset = marker.offset_ms)}
                >
                  <time>+{duration(marker.offset_ms)}</time>{marker.label}</button
                >{/each}
            </div>{/if}
          <label class="notes-field"
            ><span class="sr-only">Session notes</span><textarea
              value={notes}
              maxlength="2000"
              rows="2"
              disabled={!owned || pending !== null}
              placeholder="Notes"
              oninput={(event) => updateDetails('notes', event.currentTarget.value)}
            ></textarea></label
          >
          <p class="caption">Owner &amp; admins · {configuration.limits.retention_days} days</p>
        </section>
      {:else}
        <section class="panel empty-timeline" aria-label="Connection timeline">
          <Icon name="activity" />
          <h2>Ready when you are</h2>
          <p class="muted">Start a recording to see connection and server activity.</p>
          <button onclick={() => void showWorkspace('sessions')}
            ><Icon name="history" />Browse saved sessions</button
          >
        </section>
      {/if}
    </div>

    <div
      class="workspace"
      id="network-speed-panel"
      role="tabpanel"
      aria-labelledby="network-speed-tab"
      hidden={activeTab !== 'speed'}
      tabindex="0"
    >
      <section class="panel" aria-label="Speed test">
        <div class="section-heading panel-heading">
          <h2>Speed test</h2>
          <span class="muted heading-meta">Browser ↔ server</span>
          <div class="panel-actions action-group">
            <button
              disabled={!bandwidthProgress &&
                (!bandwidthTargetId ||
                  bandwidthSize === null ||
                  bandwidthDuration === null ||
                  pending !== null)}
              onclick={() =>
                bandwidthProgress
                  ? bandwidthAbort?.abort()
                  : void speedTest(running ? recorder : null)}
              ><Icon name={bandwidthProgress ? 'close' : 'speed'} />{bandwidthProgress
                ? 'Cancel test'
                : 'Run speed test'}</button
            >
          </div>
        </div>
        <p class="section-description">
          Test download, upload and latency under load. Results join any active recording.
        </p>
        <div class="bandwidth-controls">
          <label
            >Destination<select
              bind:value={bandwidthTargetId}
              disabled={bandwidthProgress !== null}
            >
              {#each bandwidthTargets as target}<option value={target.id}>{target.label}</option
                >{/each}
            </select></label
          >
          <label
            >Data cap / direction<select
              bind:value={bandwidthSize}
              disabled={bandwidthProgress !== null}
            >
              {#each configuration.bandwidth_sizes as size}<option value={size}
                  >{dataSize(size)} · ~{bandwidthSpeedGuide(
                    size,
                    bandwidthDuration ?? configuration.bandwidth_limits.transfer_duration_ms,
                  )} Mbps</option
                >{/each}
            </select></label
          >
          <label
            >Time cap / direction<select
              bind:value={bandwidthDuration}
              disabled={bandwidthProgress !== null}
            >
              {#each configuration.bandwidth_durations as duration}<option value={duration}
                  >{duration / 1000} s</option
                >{/each}
            </select></label
          >
        </div>
        <p class="caption">
          ~{Math.ceil(
            (configuration.bandwidth_limits.idle_duration_ms + 2 * (bandwidthDuration ?? 0)) / 1000,
          )} s · up to {dataSize(2 * (bandwidthSize ?? 0))} total · loads connection
        </p>
        {#if bandwidthProgress}<p class="caption" role="status">
            {(
              {
                connecting: 'Connecting…',
                idle: 'Measuring idle latency…',
                download: 'Downloading…',
                upload: 'Uploading…',
              } as const
            )[bandwidthProgress.phase]}{#if bandwidthProgress.transferred_bytes}
              {dataSize(bandwidthProgress.transferred_bytes)}{/if}
          </p>{/if}
        {#if bandwidthError}<p class="caption bad" role="alert">{bandwidthError}</p>{/if}
        {#if bandwidthResult}
          <BandwidthResults test={bandwidthResult} />
          <button
            onclick={() =>
              bandwidthResult &&
              exportJson(bandwidthResult, `yukibot-speed-${bandwidthResult.started_at_ms}.json`)}
            ><Icon name="download" />Export test</button
          >
        {/if}
      </section>
    </div>

    <div
      class="workspace"
      id="network-sessions-panel"
      role="tabpanel"
      aria-labelledby="network-sessions-tab"
      hidden={activeTab !== 'sessions'}
      tabindex="0"
    >
      <section class="panel report-library">
        <div class="section-heading panel-heading">
          <h2>{configuration.identity.is_admin ? 'Player sessions' : 'Saved sessions'}</h2>
          <div class="panel-actions action-group">
            <button disabled={pending !== null} onclick={() => void refreshReports()}
              ><Icon name="refresh" />Refresh</button
            >
          </div>
        </div>
        <p class="section-description">
          {configuration.identity.is_admin ? 'All players’ saved sessions, kept for' : 'Saved for'}
          {configuration.limits.retention_days} days.
        </p>
        {#if reports.length}<div class="report-list">
            {#each reports as report}<article class="report-card">
                <div class="report-identity">
                  <h3>{report.title}</h3>
                  <p class="muted">
                    {#if configuration.identity.is_admin}{report.owner_name} ·
                    {/if}{new Date(report.started_at_ms).toLocaleString()}
                  </p>
                </div>
                <dl class="report-stats">
                  <div>
                    <dt>Duration</dt>
                    <dd>{duration(report.duration_ms)}</dd>
                  </div>
                  <div>
                    <dt>Probes</dt>
                    <dd>{report.probe_count}</dd>
                  </div>
                </dl>
                <div class="row-actions action-group">
                  <button
                    class="primary"
                    disabled={running || pending !== null}
                    onclick={() => void loadReport(report)}><Icon name="folder" />Open</button
                  >
                  {#if recording}<button
                      disabled={running || pending !== null || report.id === recording.id}
                      onclick={() => void loadReport(report, true)}
                      ><Icon name="compare" />Compare</button
                    >{/if}
                </div>
              </article>{/each}
          </div>{:else}<p class="empty-state">
            No saved sessions. Record and save a session to see it here.
          </p>{/if}
        {#if running}<p class="caption">Stop recording to open or compare sessions.</p>{/if}
      </section>
    </div>

    <details class="panel interpretation">
      <summary>About measurements</summary>
      <dl class="measurement-guide">
        <div>
          <dt>Timeline</dt>
          <dd>
            Dashed lines mark events; missing RTTs stay blank. Browser scheduling delays are
            excluded from latency statistics.
          </dd>
        </div>
        <div>
          <dt>Variation</dt>
          <dd>Mean absolute change between consecutive successful RTTs.</dd>
        </div>
        <div>
          <dt>Processes</dt>
          <dd>
            Totals include child processes. 100% CPU = one logical core. RSS may double-count shared
            memory; disk I/O is OS-reported.
          </dd>
        </div>
        <div>
          <dt>Limits</dt>
          <dd>
            Shared hosts are one reference. These measurements cannot locate ISP faults or establish
            game tick health.
          </dd>
        </div>
      </dl>
    </details>
  {/if}
</AppShell>
