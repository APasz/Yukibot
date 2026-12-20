<script lang="ts">
  import { onMount } from 'svelte';
  import { validateMonitorOperations } from '../../generated/operations-validator';
  import { watchLive } from '../live';
  import { useRecovery } from '../notifications';
  import { eventsUrl, type Clock, type Config, type Schema } from './model';
  import Operation from './Operation.svelte';

  let {
    config,
    clock,
    online,
    operationId,
  }: { config: Config; clock: Clock; online: boolean; operationId: string | null } = $props();
  let snapshot = $state.raw<Schema['MonitorOperations'] | null>(null);
  let connected = $state(false);
  let stopReason = $state<string | null>(null);
  let node = $state(''),
    app = $state(''),
    kind = $state(''),
    status = $state(''),
    activity = $state<'all' | 'active' | 'completed'>('all');
  const rows = $derived.by(() => {
    if (!snapshot) return [];
    const sources = new Map(snapshot.sources.map((source) => [source.name, source]));
    return snapshot.rows.map((operation) => ({ source: sources.get(operation.node)!, operation }));
  });
  const kinds = $derived([...new Set(rows.map((row) => row.operation.kind))].sort());
  const apps = $derived(
    [...new Set(rows.flatMap(({ operation }) => (operation.app ? [operation.app] : [])))].sort(),
  );
  const states = $derived([...new Set(rows.map((row) => row.operation.state))].sort());
  const filtered = $derived(
    rows.filter(
      ({ source, operation }) =>
        (!node || source.name === node) &&
        (!app || operation.app === app) &&
        (!kind || operation.kind === kind) &&
        (!status || operation.state === status) &&
        (activity === 'all' || operation.active === (activity === 'active')),
    ),
  );
  const recovery = useRecovery();
  onMount(() => {
    const live = watchLive({
      ...recovery.stream('Operations'),
      url: eventsUrl(config.name, true),
      denied: 'You no longer have access to Operations.',
      prepare: async () => config.heartbeat_seconds,
      receive(value) {
        if (!validateMonitorOperations(value)) throw new Error('Invalid operations update.');
        snapshot = value;
        connected = true;
      },
      onDisconnect() {
        connected = false;
      },
      onStop(message) {
        snapshot = null;
        stopReason = message;
      },
    });
    return live.close;
  });
</script>

<section class="panel editor">
  <div class="panel-heading">
    <h2>Operations · {config.portal ? 'All nodes' : config.label}</h2>
    <span class="heading-meta muted">{filtered.length} / {rows.length}</span>
  </div>
  {#if snapshot}
    <div class="filters field-grid">
      {#if config.portal}<label class="field-cell"
          ><span class="field-label">Node</span><select bind:value={node}
            ><option value="">All nodes</option>{#each snapshot.sources as source}<option
                value={source.name}>{source.label}</option
              >{/each}</select
          ></label
        >{/if}
      <label class="field-cell"
        ><span class="field-label">Activity</span><select bind:value={activity}
          ><option value="all">All</option><option value="active">Active</option><option
            value="completed">Completed</option
          ></select
        ></label
      >
      <label class="field-cell"
        ><span class="field-label">Kind</span><select bind:value={kind}
          ><option value="">All kinds</option>{#each kinds as item}<option>{item}</option
            >{/each}</select
        ></label
      >
      <label class="field-cell"
        ><span class="field-label">App</span><select bind:value={app}
          ><option value="">All apps</option>{#each apps as item}<option>{item}</option
            >{/each}</select
        ></label
      >
      <label class="field-cell"
        ><span class="field-label">State</span><select bind:value={status}
          ><option value="">All states</option>{#each states as item}<option value={item}
              >{item.replaceAll('_', ' ')}</option
            >{/each}</select
        ></label
      >
    </div>
    <div class="row">
      {#each snapshot.sources as source}
        <span
          >{source.label} · {source.availability !== 'online'
            ? source.availability
            : !source.received
              ? 'Waiting for jobs'
              : connected
                ? 'Live'
                : 'Stale'}</span
        >
      {/each}
    </div>
    {#if operationId && !rows.some(({ operation }) => operation.operation_id === operationId)}
      <div class="row">The linked operation has not been reported by this node.</div>
    {/if}
    {#each filtered as { source, operation } (JSON.stringify( [source.name, operation.operation_id] ))}
      <Operation
        {clock}
        {source}
        {operation}
        initial={operation.operation_id === operationId}
        online={online && connected && source.availability === 'online'}
      />
    {:else}<div class="row">No matching operations.</div>{/each}
  {:else if stopReason}<div class="row" role="alert">{stopReason}</div>
  {:else}<div class="row">Connecting…</div>{/if}
</section>

<style>
  .filters {
    grid-template-columns: repeat(auto-fit, minmax(min(100%, 160px), 1fr));
  }
</style>
