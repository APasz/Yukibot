<script lang="ts">
  import ErrorToast from '../notifications/ErrorToast.svelte';
  import Dialog from '../Dialog.svelte';
  import Icon from '../Icon.svelte';
  import SelectionLabel from '../SelectionLabel.svelte';
  import { api, errorMessage } from '../api';
  import { resource } from '../resource.svelte';
  import { path, result, type Clock, type Capabilities, type Schema } from './model';
  import Schedule from './Schedule.svelte';
  let {
    name,
    clock,
    capabilities,
    online,
    active,
  }: {
    name: string;
    clock: Clock;
    capabilities: Capabilities | null;
    online: boolean;
    active: boolean;
  } = $props();
  const restarts = resource(
    'restart schedules',
    () => online && active,
    async (signal) =>
      result(await api.GET('/api/monitor/{node_name}/restarts', { params: path(name), signal })),
  );
  const labels = { restart_process: 'Restart process', reboot_host: 'Reboot host' };
  let pending = $state<Schema['NodeSystemAction'] | null>(null);
  let auto = $state(false),
    silent = $state(false),
    busy = $state(false);
  let error = $state(''),
    scheduled = $state('');
  $effect(() => {
    if (!online) {
      scheduled = '';
      pending = null;
    }
  });
  async function confirm() {
    if (!pending || !online || busy) return;
    busy = true;
    error = '';
    try {
      const data = result(
        await api.POST('/api/monitor/{node_name}/actions', {
          params: path(name),
          body: { action: pending, auto_restart_running_apps: auto, silent },
        }),
      );
      scheduled = data.message;
      pending = null;
    } catch (cause) {
      error = errorMessage(cause);
    } finally {
      busy = false;
    }
  }
</script>

<section class="panel editor">
  <div class="panel-heading">
    <h2>Node actions</h2>
    <div class="panel-actions action-group">
      {#each capabilities?.actions ?? [] as action}
        <button
          class="danger"
          disabled={!online || !!scheduled || busy}
          onclick={() => {
            pending = action;
            auto = !!capabilities?.supports_app_auto_restart;
            silent = false;
            error = '';
          }}><Icon name="power" />{labels[action]}</button
        >
      {/each}
    </div>
  </div>
  {#if scheduled}<div class="row" role="status">{scheduled}</div>{/if}
  {#if restarts.data}
    {@const state = restarts.data.state}
    <div class="row">
      {#each [state.process, state.voice] as record, i}
        {#if record}<span
            >Last {i ? 'voice' : 'process'} restart · <b>{clock.timestamp(record.timestamp)}</b> · {record.kind.replaceAll(
              '_',
              ' ',
            )}</span
          >{/if}
      {/each}
    </div>
  {/if}
</section>
{#if pending && capabilities}
  {@const label = labels[pending]}
  <Dialog title={label + ' on ' + name + '?'} {busy} onclose={() => (pending = null)}>
    <p>
      {pending === 'reboot_host'
        ? 'This affects every service running on the host.'
        : 'This disconnects the node while the process restarts.'}
    </p>
    {#if capabilities.supports_app_auto_restart}
      <label class="selection-row">
        <input type="checkbox" bind:checked={auto} />
        <SelectionLabel text="Restart previously running apps" />
      </label>
    {/if}
    {#if capabilities.supports_silent_restart}
      <label class="selection-row">
        <input type="checkbox" bind:checked={silent} />
        <SelectionLabel text="Suppress the restart notice" />
      </label>
    {/if}
    {#if error}<ErrorToast title="Restarts" message={error} />{/if}
    {#snippet footerActions()}
      <button disabled={busy} onclick={() => (pending = null)}>Cancel</button><button
        disabled={busy || !online}
        class="danger"
        onclick={confirm}>{label}</button
      >
    {/snippet}
  </Dialog>
{/if}
{#if restarts.loading}<div class="panel muted">Loading schedules…</div>{/if}
{#if restarts.data}
  {#each restarts.data.schedules as entry (entry.target)}
    <Schedule
      {name}
      {clock}
      {entry}
      options={restarts.data}
      online={online && !scheduled && !restarts.loading}
    />
  {:else}<div class="panel muted">This node has no restart schedules.</div>{/each}
{/if}
