<script lang="ts">
  import EdgeLatch from './lib/EdgeLatch.svelte';
  import ErrorToast from './lib/notifications/ErrorToast.svelte';
  import { onMount, tick, untrack } from 'svelte';
  import { redirectToSignIn } from './lib/signin';
  import { portalClock } from './lib/portal-clock';
  import AppShell from './lib/AppShell.svelte';
  import Timeline from './lib/Timeline.svelte';
  import ProbeSummary from './lib/ProbeSummary.svelte';
  import ServerContext from './lib/ServerContext.svelte';
  import ProcessTelemetry from './lib/ProcessTelemetry.svelte';
  import BandwidthResults from './lib/BandwidthResults.svelte';
  import BandwidthActivity from './lib/BandwidthActivity.svelte';
  import ExpandablePanel from './lib/ExpandablePanel.svelte';
  import Tabs from './lib/Tabs.svelte';
  import Icon from './lib/Icon.svelte';
  import SelectionLabel from './lib/SelectionLabel.svelte';
  import {
    bandwidthCooldown,
    bandwidthSessionErrors,
    releaseUnusedGrant,
    runBandwidthTest,
    type BandwidthProgress,
  } from './lib/bandwidth';
  import { api, errorMessage, readSignal, requireData, sessionExpired } from './lib/api';
  import { notificationsFor, retryNotices, type Countdown } from './lib/notifications';
  import { readDraft, writeDraft } from './lib/drafts';
  import { bandwidthSpeedGuide, dataSize, duration, milliseconds, probeLabel } from './lib/metrics';
  import { Recorder } from './lib/recorder';
  import { latestProbes, VISIBLE_PROBE_LIMIT } from './lib/probes';
  import { plotRecording, selectTarget } from './lib/chart';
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
  let reports = $state.raw<ReportSummary[]>([]);
  let selectedIds = $state<string[]>(
    preview?.configuration.targets.map((target) => target.id) ?? [],
  );
  let title = $state('Game connection check');
  let notes = $state('');
  let markerLabel = $state('Interaction delayed');
  let targetId = $state('');
  let probesExpanded = $state(false);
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
  let bandwidthProgress = $state.raw<BandwidthProgress | null>(null);
  let bandwidthResult = $state.raw<BandwidthTest | null>(null);
  let bandwidthError = $state.raw<string | Countdown | null>(null);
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

  const sessionPlot = $derived(recording && plotRecording(recording));
  const comparisonPlot = $derived(comparison && plotRecording(comparison.recording, 1));
  const primary = $derived(sessionPlot && selectTarget(sessionPlot, targetId));
  const plotted = $derived(
    primary
      ? [
          { ...primary, label: owner?.display_name ?? title },
          ...(comparisonPlot && comparison
            ? [{ ...selectTarget(comparisonPlot, targetId), label: comparison.summary.owner_name }]
            : []),
        ]
      : [],
  );
  const visibleProbes = $derived(latestProbes(recording?.probes ?? [], targetId || null));
  const recordingTargets = $derived(recording?.targets);
  const targetLabels = $derived(
    new Map(recordingTargets?.map((target) => [target.id, target.label])),
  );
  const clock = $derived(portalClock(configuration?.identity.date_time));
  const owned = $derived(owner === null || owner.user_id === configuration?.identity.user_id);
  const selectedApp = $derived(apps?.apps.find((app) => appKey(app) === selectedAppKey) ?? null);
  const appListNote = $derived(
    apps === null && appsLoading
      ? 'Loading apps…'
      : apps?.unavailable_nodes.length
        ? `Unavailable: ${apps.unavailable_nodes.join(', ')}.`
        : apps && !apps.apps.length
          ? 'No running apps.'
          : null,
  );
  const notifications = $derived(notificationsFor(configuration?.identity.user_id ?? null));
  const feedback = retryNotices(() => notifications, 'network');
  const bandwidthTargets = $derived(
    configuration?.targets.filter((target) =>
      configuration?.bandwidth_target_ids.includes(target.id),
    ) ?? [],
  );
  const bandwidthTarget = $derived(
    bandwidthTargets.find((target) => target.id === bandwidthTargetId) ?? null,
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
    const copy = { ...recording, title: title.trim() || recording.title, notes };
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
      const config = requireData(await api.GET('/api/network/config', { signal: readSignal() }));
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

  async function readSample<T>(request: Promise<{ data?: T; response: Response }>): Promise<T> {
    try {
      return requireData(await request);
    } catch (error) {
      if (sessionExpired(error)) fail(error);
      throw error;
    }
  }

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
    recorder = new Recorder({
      targets,
      title: title.trim(),
      limits: configuration.limits,
      monitoredApp: app,
      onChange: (next) => {
        recording = next;
      },
      loadContext: (signal) =>
        readSample(
          api.GET('/api/network/context', {
            signal,
            params: { query: app ? { node_name: app.target_id, app_name: app.app_name } : {} },
          }),
        ),
      loadPortal: (signal, after_ms) =>
        readSample(
          api.GET('/api/network/latency', {
            signal,
            params: { query: { after_ms } },
          }),
        ),
      onStop: () => {
        running = false;
        keepDraft();
      },
    });
    keepDraft();
    if (includeBandwidth) void speedTest(recorder);
  }

  async function speedTest(activeRecorder: Recorder | null): Promise<void> {
    if (!configuration || bandwidthProgress || bandwidthSize === null || bandwidthDuration === null)
      return;
    const target = bandwidthTarget;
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
    function clearProgress(): void {
      if (bandwidthAbort !== controller) return;
      bandwidthProgress = null;
      bandwidthAbort = null;
    }

    // A cancelled POST can still allocate a slot. Let it return the token we need to release it.
    signal.addEventListener('abort', clearProgress, { once: true });
    bandwidthProgress = { phase: 'connecting', transferred_bytes: 0 };
    bandwidthError = null;
    try {
      const session = await api.POST('/api/network/bandwidth/{target_id}', {
        params: { path: { target_id: target.id } },
        body: { size_bytes: bandwidthSize, duration_ms: bandwidthDuration },
        signal: AbortSignal.timeout(10_000),
      });
      signal.removeEventListener('abort', clearProgress);
      const cooldown = bandwidthCooldown(session.response);
      if (cooldown) {
        if (!signal.aborted) bandwidthError = cooldown;
        return;
      }
      const endpoint = requireData(session, bandwidthSessionErrors);
      if (signal.aborted) {
        await releaseUnusedGrant(target, endpoint);
        return;
      }
      const onProgress = (progress: BandwidthProgress) => {
        if (progress.phase === 'idle') bandwidthResult = null;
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
      signal.removeEventListener('abort', clearProgress);
      clearProgress();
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
        {
          413: 'This report is too large to save. Export it to keep a local copy.',
          422: 'The report did not pass validation. Export it to keep a local copy.',
        },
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

<svelte:head><title>Network · Yukibot</title></svelte:head>
<svelte:document
  onvisibilitychange={() => {
    // The transfer helper handles visibility after the connection grant arrives.
    if (document.hidden && bandwidthProgress?.phase === 'connecting') bandwidthAbort?.abort();
  }}
/>

<AppShell identity={configuration?.identity ?? null} liveTransfers={!preview} pageTitle="Network">
  <div class="network-page page-stack">
    <div class="panel page-toolbar network-toolbar">
      <p class="muted">Track connection delays alongside game and server activity.</p>
      <div class="session-status">
        <span class="status-label" role="status"
          ><span class:recording={running} class="status-dot"></span>{running
            ? 'Recording'
            : recording
              ? 'Review'
              : 'Ready'}</span
        >
        <strong>{recording ? duration(recording.duration_ms) : '0:00'}</strong>
      </div>
      {#if running && activeTab !== 'recording'}<div class="action-group">
          <button onclick={() => void showWorkspace('recording')}
            ><Icon name="activity" />View recording</button
          >
        </div>{/if}
    </div>

    {#if pageError}<ErrorToast title="Network" message={pageError} />{/if}

    {#if loading}<div class="panel" role="status">Loading diagnostics…</div>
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
        <section class="panel flush-panel session-panel" aria-label="Recording controls">
          <div class="section-heading panel-heading">
            <h2>{running ? 'Recording session' : recording ? 'Session setup' : 'New session'}</h2>
            {#if !recording || running}<span class="muted heading-meta"
                >{Math.round(configuration.limits.max_duration_ms / 60000)} min limit · Keep this tab
                open.</span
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
          <div class="field-grid">
            <label class="field-cell"
              ><span class="field-label">Session name</span><input
                value={title}
                oninput={(event) => updateDetails('title', event.currentTarget.value)}
                maxlength="120"
                disabled={running || pending !== null}
              /></label
            >
            <div class="field-cell">
              <label class="field-label" for="network-app"
                >{recording && !running ? 'App for next recording' : 'App to monitor'}</label
              >
              <select
                id="network-app"
                aria-describedby={appListNote ? 'network-app-note' : undefined}
                bind:value={selectedAppKey}
                disabled={running || pending !== null}
              >
                <option value="">Network only</option>
                {#if selectedAppKey && !selectedApp}<option value={selectedAppKey} disabled
                    >{recording?.monitored_app?.label ?? 'Selected app'} · unavailable</option
                  >{/if}
                {#each apps?.apps ?? [] as app}<option value={appKey(app)}
                    >{app.label} · {app.node_label}</option
                  >{/each}
              </select>
              {#if appListNote}<p class="field-note" id="network-app-note">{appListNote}</p>{/if}
            </div>
          </div>
          <div class="session-controls">
            <fieldset class="target-picker">
              <legend class="field-label">Destinations</legend>
              <div class="target-options">
                {#each configuration.targets as target (target.id)}<label class="selection-row"
                    ><input
                      type="checkbox"
                      bind:group={selectedIds}
                      value={target.id}
                      disabled={running || pending !== null}
                    /><SelectionLabel text={target.label} /></label
                  >{/each}
              </div>
            </fieldset>
            <EdgeLatch
              label="Speed test at start"
              icon="speed"
              bind:checked={includeBandwidth}
              disabled={running ||
                bandwidthProgress !== null ||
                pending !== null ||
                !bandwidthTargets.length}
            />
          </div>
          {#if recording && !running && owned && !saved}<p class="panel-note muted">
              A new recording replaces this draft.
            </p>{/if}
          {#if running}<div class="panel-body">
              <div class="control-group">
                <label class="sr-only" for="marker-label">Event description</label><input
                  id="marker-label"
                  bind:value={markerLabel}
                  maxlength="200"
                  placeholder="Describe the problem"
                /><button onclick={mark}><Icon name="marker" />Mark event</button>
              </div>
            </div>{/if}
          {#if bandwidthProgress && bandwidthTarget && activeTab === 'recording'}
            <div class="panel-body">
              <BandwidthActivity target={bandwidthTarget} progress={bandwidthProgress} />
            </div>
          {/if}
        </section>

        {#if recording && primary}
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
              offset={selectedOffset}
              onseek={(offset) => (selectedOffset = offset)}
            />
            <ProbeSummary plot={primary} />
            <p class="caption">
              Latency is the time to the first response byte. If unavailable, the chart uses total
              request time. HTTP failures do not measure game packet loss.
            </p>
            {#each recording.bandwidth_tests ?? [] as item}
              <details class="bandwidth-recorded">
                <summary
                  >Speed test · {item.test.target.label} · +{duration(item.offset_ms)}</summary
                >
                <BandwidthResults test={item.test} />
              </details>
            {/each}
            <details class="individual-probes" bind:open={probesExpanded}>
              <summary
                >Individual probes <span class="muted">· latest {VISIBLE_PROBE_LIMIT}</span
                ></summary
              >
              {#if probesExpanded}
                {#if recording.browser_delay_threshold_ms != null}
                  <p class="caption">
                    The summary counts a probe once if the start delay or the delay after the
                    response reaches
                    {milliseconds(recording.browser_delay_threshold_ms)}.
                  </p>
                {/if}
                <div class="table-scroll probe-table">
                  <table>
                    <thead
                      ><tr
                        ><th>Time</th><th>Destination</th><th>Result</th>
                        <th>Connect</th><th>Total</th><th>Start delay</th>
                        <th
                          ><abbr
                            data-tooltip="Time from the last byte to the end of the browser check."
                            >After response</abbr
                          ></th
                        ><th>Tab</th></tr
                      ></thead
                    >
                    <tbody>
                      {#each visibleProbes as probe}
                        {@const result = probe.status === 'ok' ? probe : null}
                        <tr>
                          <td>+{duration(probe.offset_ms)}</td>
                          <td>{targetLabels.get(probe.target_id) ?? probe.target_id}</td>
                          <td
                            class:bad={probe.status !== 'ok' && probe.status !== 'browser_delayed'}
                            >{probeLabel(probe)}</td
                          >
                          <td>{milliseconds(result?.resource?.connect_ms)}</td>
                          <td>{milliseconds(result?.rtt_ms)}</td>
                          <td>{milliseconds(probe.browser_delay_ms)}</td>
                          <td>{milliseconds(result?.resource?.after_response_ms)}</td>
                          <td>{probe.hidden ? 'Background' : 'Visible'}</td>
                        </tr>{/each}
                    </tbody>
                  </table>
                </div>{/if}
            </details>
          </ExpandablePanel>

          {#if recording.monitored_app}<section class="panel" aria-label="Game process telemetry">
              <ProcessTelemetry {recording} offset={selectedOffset} />
            </section>{/if}
          <section class="panel">
            <ServerContext {recording} portal={primary.portal} offset={selectedOffset} />
          </section>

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
              {owner?.display_name ?? configuration.identity.display_name} · {clock.withSeconds(
                recording.started_at_ms,
              )}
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
        <section class="panel flush-panel" aria-label="Speed test">
          <div class="section-heading panel-heading">
            <h2>Speed test</h2>
            <span class="muted heading-meta">Browser ↔ server</span>
            <div class="panel-actions action-group">
              <button
                class:primary={!bandwidthProgress}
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
          <p class="panel-note muted">
            Measure download speed, upload speed and latency under load. Active recordings include
            the results.
          </p>
          <div class="field-grid bandwidth-fields">
            <label class="field-cell"
              ><span class="field-label">Destination</span><select
                bind:value={bandwidthTargetId}
                onchange={() => (bandwidthError = null)}
                disabled={bandwidthProgress !== null}
              >
                {#each bandwidthTargets as target}<option value={target.id}>{target.label}</option
                  >{/each}
              </select></label
            >
            <label class="field-cell"
              ><span class="field-label">Data cap / direction</span><select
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
            <label class="field-cell"
              ><span class="field-label">Time cap / direction</span><select
                bind:value={bandwidthDuration}
                disabled={bandwidthProgress !== null}
              >
                {#each configuration.bandwidth_durations as duration}<option value={duration}
                    >{duration / 1000} s</option
                  >{/each}
              </select></label
            >
          </div>
          <div class="panel-body">
            <p class="muted">
              ~{Math.ceil(
                (configuration.bandwidth_limits.idle_duration_ms + 2 * (bandwidthDuration ?? 0)) /
                  1000,
              )} s · up to {dataSize(2 * (bandwidthSize ?? 0))} total · may slow other traffic
            </p>
            {#if bandwidthProgress && bandwidthTarget && activeTab === 'speed'}
              <BandwidthActivity target={bandwidthTarget} progress={bandwidthProgress} />
            {/if}
            {#if bandwidthError}<ErrorToast title="Speed test" message={bandwidthError} />{/if}
            {#if bandwidthResult}
              <BandwidthResults test={bandwidthResult} />
              <div class="actions action-group">
                <button
                  onclick={() =>
                    bandwidthResult &&
                    exportJson(
                      bandwidthResult,
                      `yukibot-speed-${bandwidthResult.started_at_ms}.json`,
                    )}><Icon name="download" />Export test</button
                >
              </div>
            {/if}
          </div>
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
            {configuration.identity.is_admin
              ? 'All players’ saved sessions, kept for'
              : 'Saved for'}
            {configuration.limits.retention_days} days.
          </p>
          {#if reports.length}<div class="report-list">
              {#each reports as report (report.id)}<article class="report-card">
                  <div class="report-identity">
                    <h3>{report.title}</h3>
                    <p class="muted">
                      {#if configuration.identity.is_admin}{report.owner_name} ·
                      {/if}{clock.withSeconds(report.started_at_ms)}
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
              Lines show browser requests. Diamonds show Portal requests. The recorder adjusts
              Portal times for measured clock differences. Dashed lines mark events. The table shows
              only browser requests.
            </dd>
          </div>
          <div>
            <dt>Variation</dt>
            <dd>Average absolute change in latency between consecutive successful requests.</dd>
          </div>
          <div>
            <dt>Browser delays</dt>
            <dd>
              Grey marks show browser delays. Latency statistics include all successful requests.
            </dd>
          </div>
          <div>
            <dt>Processes</dt>
            <dd>
              Totals include child processes. 100% CPU equals one logical core. RSS can count shared
              memory twice. The operating system reports disk activity.
            </dd>
          </div>
          <div>
            <dt>Limits</dt>
            <dd>
              Services on the same host share a network path. These measurements cannot locate an
              ISP fault or assess game performance.
            </dd>
          </div>
        </dl>
      </details>
    {/if}
  </div>
</AppShell>

<style>
  .network-page {
    gap: 0;
  }
  .interpretation {
    margin-block-start: var(--layout-gap);
  }
  .network-toolbar {
    align-items: stretch;
  }
  .network-toolbar:has(+ :global(.tabs)) {
    border-bottom: 0;
  }
  .session-status {
    display: flex;
    align-items: center;
    gap: 12px;
    padding: 8px 12px;
    border-inline-start: 1px solid var(--mod-border);
  }
  .session-status .status-label {
    display: flex;
    align-items: center;
    gap: 8px;
  }
  .session-status strong {
    font-size: 0.85rem;
    font-variant-numeric: tabular-nums;
  }
  .status-dot {
    width: 6px;
    height: 6px;
    background: var(--mod-dim);
  }
  .status-dot.recording {
    background: var(--mod-accent);
  }
  .panel-body,
  .panel-note {
    padding: var(--panel-padding);
  }
  .panel-body,
  .panel-note,
  .session-controls {
    border-top: 1px solid var(--mod-border);
  }
  .panel-heading + .panel-note {
    border-top: 0;
  }
  .session-controls {
    display: grid;
    grid-template-columns: minmax(0, 1fr) auto;
  }
  .target-picker {
    min-width: 0;
    margin: 0;
    padding: 0;
    border: 0;
  }
  .target-picker legend {
    padding: 8px 12px 0;
  }
  .target-options {
    display: flex;
    flex-wrap: wrap;
  }
  .target-options > .selection-row {
    flex: 1;
    padding-inline: 12px;
    box-shadow: inset -1px 0 var(--mod-border);
  }
  .session-controls > :global(.latch) {
    padding-inline: 12px;
    border-inline-start: 1px solid var(--mod-border);
  }
  .bandwidth-fields {
    grid-template-columns: repeat(3, minmax(0, 1fr));
    border-top: 1px solid var(--mod-border);
  }
  @media (max-width: 600px) {
    .network-toolbar {
      flex-wrap: wrap;
    }
    .network-toolbar > p {
      flex-basis: 100%;
    }
    .session-status {
      flex: 1;
      border-inline-start: 0;
      border-top: 1px solid var(--mod-border);
    }
    .network-toolbar > .action-group {
      border-top-width: 1px;
    }
    .session-controls,
    .bandwidth-fields {
      grid-template-columns: minmax(0, 1fr);
    }
    .session-controls > :global(.latch) {
      border-width: 1px 0 0;
      border-style: solid;
      border-color: var(--mod-border);
    }
  }
</style>
