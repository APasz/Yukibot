<script lang="ts">
  import { api, errorMessage } from '../api';
  import { resource } from '../resource.svelte';
  import { result, type Clock, type Schema } from './model';
  import Dialog from '../Dialog.svelte';

  let {
    clock,
    source,
    operation,
    online,
    initial,
  }: {
    clock: Clock;
    source: Schema['OperationSource'];
    operation: Schema['MonitorOperation'];
    online: boolean;
    initial: boolean;
  } = $props();
  let expanded = $state(false),
    confirming = $state(false),
    cancelling = $state(false),
    cancelled = $state(false);
  let error = $state('');
  const revision = $derived(operation.revision);
  const name = $derived(source.name);
  const id = $derived(operation.operation_id);
  const params = $derived({ path: { node_name: name, operation_id: id } });
  const detail = resource(
    'operation details',
    () => online && expanded,
    async (signal) => {
      revision;
      return result(
        await api.GET('/api/monitor/{node_name}/operations/{operation_id}', { params, signal }),
      );
    },
  );
  $effect(() => {
    expanded = initial;
  });
  async function cancel() {
    if (!online || cancelling || !operation.cancellable) return;
    cancelling = true;
    error = '';
    try {
      result(
        await api.POST('/api/monitor/{node_name}/operations/{operation_id}/cancel', { params }),
      );
      cancelled = true;
      confirming = false;
    } catch (cause) {
      error = errorMessage(cause);
    } finally {
      cancelling = false;
    }
  }
</script>

<article data-state={operation.state}>
  <div class="row">
    <button aria-expanded={expanded} class="toggle" onclick={() => (expanded = !expanded)}>
      <span>{source.label} · {operation.kind}</span>
      <b>{operation.subject}</b>
      <span>{operation.summary}</span>
      <strong>{operation.state.replaceAll('_', ' ')}{online ? '' : ' · stale'}</strong>
    </button>
    {#if operation.cancellable}<button
        disabled={!online || cancelled}
        class="danger"
        onclick={() => {
          confirming = true;
          error = '';
        }}>{cancelled ? 'Cancellation requested' : 'Cancel'}</button
      >{/if}
  </div>
  {#if operation.percent != null}<progress
      aria-label="Operation progress"
      value={operation.percent}
      max="100"
    ></progress>{/if}
  {#if expanded}
    <div class="row">
      <span>{id}</span>
      <span>Created · {clock.timestampMs(operation.created)}</span>
      {#if operation.started != null}<span>Started · {clock.timestampMs(operation.started)}</span
        >{/if}
      {#if operation.finished != null}<span>Finished · {clock.timestampMs(operation.finished)}</span
        >{/if}
      {#if operation.phase}<b>{operation.phase}</b>{/if}
      {#if operation.percent != null}<b>{operation.percent}%</b>{/if}
      {#if detail.data?.requested_by}<span>Requested by {detail.data.requested_by}</span>{/if}
    </div>
    {#if detail.data}
      {#if detail.data.detail}<p>{detail.data.detail}</p>{/if}
      {#if detail.data.result}<p>{detail.data.result}</p>{/if}
      {#if detail.data.lines.length}<pre>{detail.data.lines.join('\n')}</pre>{/if}
    {:else if detail.loading}<p>Loading…</p>{/if}
  {/if}
</article>
{#if confirming}
  <Dialog title="Cancel operation?" busy={cancelling} onclose={() => (confirming = false)}>
    <p>{source.label} · {operation.kind} · {operation.subject}</p>
    {#if error}<div class="notice error" role="alert">{error}</div>{/if}
    <div class="action-group">
      <button disabled={cancelling} onclick={() => (confirming = false)}>Keep running</button>
      <button
        class="danger"
        disabled={!online || !operation.cancellable || cancelling}
        onclick={cancel}>Cancel operation</button
      >
    </div>
  </Dialog>
{/if}

<style>
  .toggle {
    display: flex;
    justify-content: flex-start;
    flex-wrap: wrap;
    text-align: left;
    white-space: normal;
    flex: 1;
    min-width: 0;
    background: transparent;
    border: 0;
  }
  .toggle span {
    color: var(--mod-muted);
    font-weight: 500;
  }
  .toggle strong {
    margin-left: auto;
    text-transform: capitalize;
    color: var(--mod-accent-text);
  }
  [data-state='succeeded'] strong {
    color: var(--mod-positive-text);
  }
  [data-state='failed'] strong,
  [data-state='interrupted'] strong {
    color: var(--mod-negative-text);
  }
  progress {
    display: block;
    width: 100%;
    height: 4px;
    accent-color: var(--mod-accent);
  }
  p {
    padding: 8px 16px;
  }
</style>
