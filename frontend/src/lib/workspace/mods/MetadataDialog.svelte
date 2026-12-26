<script lang="ts">
  import { getAbortSignal, onDestroy, untrack } from 'svelte';
  import { api, ApiError, errorMessage, readSignal } from '../../api';
  import { useRecovery, type NotificationHandle } from '../../notifications';
  import { jobOutcome, type MetadataNotices } from './metadataNotices';
  import Dialog from '../../Dialog.svelte';
  import Icon from '../../Icon.svelte';
  import type { AppSettingsPageSize } from '../../user-settings';
  import { metadataPath, type InstancePath } from '../api';
  import { quantity } from '../files';
  import { result } from '../requests';
  import { inProgress, onExpiry, type Job } from './metadata';
  import MetadataReview from './MetadataReview.svelte';

  let {
    path,
    notices,
    active,
    blocked,
    ids,
    revision,
    pageSize,
    onclose,
    reload,
  }: {
    path: InstancePath;
    notices: MetadataNotices;
    active: boolean;
    blocked: boolean;
    ids?: string[];
    revision: string;
    pageSize: AppSettingsPageSize;
    onclose: () => void;
    reload: () => void;
  } = $props();

  const pollMs = 1500;
  const lifetime = new AbortController();
  let failure = $state.raw<NotificationHandle>();
  onDestroy(() => {
    lifetime.abort();
    failure?.dismiss();
  });

  let visible = $state(!document.hidden);
  let busy = $state(false);
  let readFailed = $state(false);
  const statusNotice = useRecovery().load('metadata job status', retryRead);
  let job = $state.raw<Job | null>();
  // Keep the reviewed selection mounted across status checks and a cancelled or failed apply.
  let scan = $state.raw<Job>();
  let expired = $state(false);
  const running = $derived(inProgress(job));
  const review = $derived(scan?.result && 'entries' in scan.result ? scan.result : null);
  const reviewing = $derived(!!scan && job === scan);
  const scanLabel = $derived(ids ? `Scan ${ids.length} selected` : 'Scan all mods');

  function clearFailure() {
    failure?.dismiss();
    failure = undefined;
  }

  function receive(next: Job | null) {
    statusNotice.clear();
    readFailed = false;
    if (notices.observe(next)) {
      clearFailure();
      if (next?.kind === 'apply') reload();
    }
    if (next?.result && 'entries' in next.result) {
      if (scan?.job_id !== next.job_id) {
        scan = next;
        expired = false;
        // An instance-wide scan can finish while a narrower selection is open.
        const selection = ids && new Set(ids);
        if (
          selection &&
          (job === undefined || next.result.entries.some(({ id }) => !selection.has(id)))
        ) {
          job = null;
          return;
        }
      }
      job = scan;
    } else {
      if (!next || next.state === 'succeeded') scan = undefined;
      job = next;
    }
  }

  async function observe(signal: AbortSignal, job_id?: string) {
    try {
      const response = result(
        await api.POST(`${metadataPath}/job`, {
          params: { path },
          body: { job_id },
          signal: readSignal(signal),
        }),
      );
      if (!signal.aborted) receive(response.job);
    } catch (cause) {
      if (signal.aborted) return;
      if (job_id && cause instanceof ApiError && cause.status === 404) {
        refresh();
        return;
      }
      readFailed = true;
      statusNotice.failed(cause);
    }
  }

  $effect(() => {
    if (!active) {
      statusNotice.clear();
      return;
    }
    if (!visible || busy || readFailed) return;
    const signal = getAbortSignal();
    if (job === undefined) {
      void untrack(() => observe(signal));
    } else if (job && running) {
      const id = job.job_id;
      const timer = setTimeout(() => void observe(signal, id), pollMs);
      return () => clearTimeout(timer);
    }
  });

  $effect(() => {
    if (scan?.expires_at) return onExpiry(scan.expires_at, () => (expired = true));
  });

  async function run(request: () => Promise<Job>) {
    if (busy) return;
    busy = true;
    clearFailure();
    try {
      const next = await request();
      if (!lifetime.signal.aborted) receive(next);
    } catch (cause) {
      if (lifetime.signal.aborted) return;
      // The node can finish between a status read and a cancel. Poll for the outcome.
      if (cause instanceof ApiError && cause.status === 404 && inProgress(job)) return;
      if (cause instanceof ApiError && cause.status === 412) {
        expired = true;
        reload();
      }
      failure = notices.notify({
        tone:
          cause instanceof ApiError && [409, 412, 422].includes(cause.status)
            ? 'warning'
            : 'negative',
        message: errorMessage(cause),
      });
    } finally {
      busy = false;
    }
  }

  function discover() {
    void run(async () =>
      result(
        await api.POST(`${metadataPath}/discover`, {
          params: { path },
          body: { revision, ids },
          signal: lifetime.signal,
        }),
      ),
    );
  }

  function apply(ids: string[], type_ids: string[]) {
    if (!job || !reviewing || expired || blocked) return;
    const discovery_id = job.job_id;
    void run(async () =>
      result(
        await api.POST(`${metadataPath}/apply`, {
          params: { path },
          body: { revision, discovery_id, ids, type_ids },
          signal: lifetime.signal,
        }),
      ),
    );
  }

  function cancel(job_id: string) {
    void run(async () =>
      result(
        await api.POST(`${metadataPath}/cancel`, {
          params: { path },
          body: { job_id },
          signal: lifetime.signal,
        }),
      ),
    );
  }

  function retryRead() {
    if (readFailed && active && !busy) readFailed = false;
  }

  function refresh() {
    job = undefined;
    clearFailure();
  }
</script>

<svelte:document onvisibilitychange={() => (visible = !document.hidden)} />

<Dialog
  title="Launcher metadata"
  {busy}
  {onclose}
  expandable
  flush
  closeOnBackdrop
  reserveNotifications
>
  {#if readFailed}
    <p>Status unavailable. Recheck the job before starting another scan.</p>
    {#if statusNotice.fallback}<button onclick={statusNotice.fallback}>Retry job status</button
      >{/if}
  {:else if job === undefined}
    <p role="status"><Icon name="spinner" spin /> Checking for an existing job…</p>
  {:else if job && running}
    <div class="status" role="status">
      <strong
        ><Icon name="spinner" spin />
        {job.state === 'cancel_requested'
          ? 'Cancelling…'
          : job.kind === 'apply'
            ? 'Applying metadata…'
            : 'Looking for exact matches…'}
      </strong>
      {#if job.kind === 'apply'}
        <progress aria-label="Prepared mods" value={job.staged} max={job.total}></progress>
        {job.staged} of {job.total} prepared. Changes are saved together.
      {:else}
        Checking {quantity(job.total, 'file')} for missing launcher data.
      {/if}
      <span>You can close this dialog and return to the job from Mods.</span>
    </div>
  {:else}
    {#if job && !reviewing}
      {@const outcome = jobOutcome(job)}
      <details>
        <summary>Last {job.kind === 'apply' ? 'update' : 'scan'} · {job.state}</summary>
        <p>{outcome.message}</p>
        {#if outcome.details}<p>{outcome.details}</p>{/if}
      </details>
    {/if}
    {#if !reviewing}
      <p>
        Find missing project pages and file links for {ids
          ? quantity(ids.length, 'selected mod')
          : 'all eligible local mods'}. Review exact matches before saving.
      </p>
      {#if scan}
        <button disabled={busy} onclick={() => (job = scan)}
          >Review previous scan · {quantity(scan.total, 'mod')}</button
        >
      {/if}
    {:else if expired}
      <div class="notice warning" role="alert">
        This review is out of date. Scan again before applying changes.
      </div>
    {/if}
  {/if}

  {#if failure && !readFailed}
    <button disabled={busy} onclick={refresh}><Icon name="refresh" />Check latest job</button>
  {/if}

  {#if review && scan}
    {#key scan.job_id}
      <div hidden={!reviewing}>
        <MetadataReview
          {review}
          {pageSize}
          {apply}
          {scanLabel}
          {discover}
          expires={scan.expires_at}
          disabled={blocked || busy}
          {expired}
        />
      </div>
    {/key}
  {/if}

  {#snippet footer()}
    {#if !reviewing}
      <div class="action-group">
        <button disabled={busy} onclick={onclose}>Close</button>
        {#if job && running}
          {@const current = job}
          <button
            class="danger"
            disabled={busy || readFailed || current.state !== 'running'}
            onclick={() => cancel(current.job_id)}
            >Cancel {current.kind === 'apply' ? 'update' : 'scan'}</button
          >
        {:else}
          <button class="primary" disabled={blocked || busy || job === undefined} onclick={discover}
            ><Icon name="search" />{scanLabel}</button
          >
        {/if}
      </div>
    {/if}
  {/snippet}
</Dialog>

<style>
  summary {
    cursor: pointer;
    border-bottom: 1px solid var(--mod-border);
  }
  p,
  summary,
  .notice,
  .status {
    padding: 12px 16px;
    color: var(--mod-muted);
    font-size: 0.8rem;
    line-height: 1.6;
    overflow-wrap: anywhere;
  }
  .status {
    display: grid;
    gap: 8px;
  }
  progress,
  button {
    width: 100%;
  }
  progress {
    accent-color: var(--mod-accent);
  }
  strong {
    display: flex;
    gap: 8px;
    align-items: center;
    color: var(--mod-text);
  }
  .action-group {
    flex-wrap: nowrap;
    flex-shrink: 0;
    border-width: 1px 0 0;
  }
</style>
