<script lang="ts">
  import { onMount } from 'svelte';
  import { validateMonitorSnapshot } from './generated/monitor-validator';
  import AppShell from './lib/AppShell.svelte';
  import HomePing from './lib/HomePing.svelte';
  import Icon, { type IconName } from './lib/Icon.svelte';
  import TooltipControl from './lib/TooltipControl.svelte';
  import Tabs from './lib/Tabs.svelte';
  import { api } from './lib/api';
  import { watchLive } from './lib/live';
  import { provideRecovery } from './lib/notifications';
  import { resource } from './lib/resource.svelte';
  import {
    discordStates,
    eventsUrl,
    monitorClock,
    nodeName,
    path,
    type Section,
    propertySections,
    requestedTab,
    startStatus,
    result,
    type Config,
    type Snapshot,
    type Tab,
  } from './lib/monitor/model';
  import Overview from './lib/monitor/Overview.svelte';
  import Restarts from './lib/monitor/Restarts.svelte';
  import Editor from './lib/monitor/Editor.svelte';
  import Operations from './lib/monitor/Operations.svelte';
  import Logs from './lib/monitor/Logs.svelte';
  import './monitor.css';

  const name = nodeName(location);
  let config = $state.raw<Config | null>(null);
  const recovery = provideRecovery(() => config?.identity.user_id ?? null);
  const clock = $derived(config && monitorClock(config.use_24_hour_time));
  let avatar = $derived(config?.avatar);
  let snapshot = $state.raw<Snapshot | null>(null);
  let connected = $state(false);
  let stopReason = $state<string | null>(null);
  let requested = $state(requestedTab(location.search));
  let operationId = $state(new URLSearchParams(location.search).get('operation_id'));
  const online = $derived(connected && snapshot?.availability === 'online');
  const capabilities = resource(
    'node capabilities',
    () => !!config?.operator && online,
    async (signal) =>
      result(
        await api.GET('/api/monitor/{node_name}/capabilities', { params: path(name), signal }),
      ),
  );
  const tabs = $derived.by(() => {
    const items: { id: Tab; label: string; icon: IconName }[] = [
      { id: 'overview', label: 'Overview', icon: 'activity' },
    ];
    if (config?.operator) {
      items.push(
        { id: 'restarts', label: 'Restarts', icon: 'power' },
        { id: 'operations', label: 'Operations', icon: 'history' },
        { id: 'properties', label: 'Properties', icon: 'settings' },
      );
      if (capabilities.data?.supports_discord_settings)
        items.push({ id: 'discord', label: 'Discord', icon: 'chat' });
      items.push({ id: 'logs', label: 'Logs', icon: 'document' });
    }
    return items;
  });
  const active = $derived(tabs.some((tab) => tab.id === requested) ? requested : 'overview');
  const hardware = $derived(snapshot?.hardware);
  const starts = $derived(startStatus(hardware?.blocked));
  const discordWarning = $derived.by(() => {
    const state = hardware?.discord_state;
    if (!state || state === 'starting' || !discordStates[state].tone) return null;
    return discordStates[state].label;
  });
  const status = $derived.by(() => {
    if (online) return hardware?.high_latency || discordWarning ? 'Degraded' : 'Online';
    return connected && snapshot?.availability === 'offline' ? 'Offline' : 'Connecting';
  });
  const discordSections: Section[] = ['discord'];
  const sections = $derived(
    config && capabilities.data
      ? propertySections(config, capabilities.data, hardware ?? null)
      : [],
  );
  let visited = $state<Partial<Record<Tab, boolean>>>({});
  $effect(() => {
    visited[active] = true;
  });
  function select(tab: Tab) {
    if (tab === active) return;
    requested = tab;
    operationId = null;
    const url = new URL(location.href);
    url.searchParams.delete('operation_id');
    if (tab === 'overview') url.searchParams.delete('tab');
    else url.searchParams.set('tab', tab);
    history.pushState(null, '', url);
  }
  function restore() {
    requested = requestedTab(location.search);
    operationId = new URLSearchParams(location.search).get('operation_id');
  }
  onMount(() => {
    const live = watchLive({
      ...recovery.stream('Monitoring'),
      url: eventsUrl(name),
      denied: 'Access changed. Reload the page to check your permissions.',
      async prepare(signal) {
        const data = result(
          await api.GET('/api/monitor/{node_name}/config', { params: path(name), signal }),
        );
        signal.throwIfAborted();
        if (
          config &&
          (config.identity.user_id !== data.identity.user_id ||
            config.root !== data.root ||
            config.operator !== data.operator)
        ) {
          config = null;
          location.reload();
          throw new Error('Access changed.');
        }
        config = data;
        snapshot = data.snapshot;
        return data.heartbeat_seconds;
      },
      receive(value) {
        if (!validateMonitorSnapshot(value)) throw new Error('Invalid monitoring update.');
        snapshot = value;
        connected = true;
      },
      onDisconnect() {
        connected = false;
      },
      onStop(message) {
        stopReason = message;
        config = null;
        snapshot = null;
      },
    });
    return live.close;
  });
</script>

<svelte:head><title>{config?.label ?? name} · Monitoring · Yukibot</title></svelte:head>
<svelte:window onpopstate={restore} />
<AppShell
  identity={config?.identity ?? null}
  pageTitle="Monitoring"
  currentPage={location.pathname}
  connectHeader
>
  <div class="monitor">
    {#if config && snapshot && clock}
      <header class="node-heading" data-healthy={status === 'Online'}>
        <div class="node-id">
          {#if avatar}
            <img alt="" src={avatar} referrerpolicy="no-referrer" onerror={() => (avatar = null)} />
          {/if}
          <div class="node-details">
            {#if !avatar}<Icon name="server" />{/if}
            <h2 style:color={config.color}>{config.label}</h2>
            <span class="state"><Icon name={online ? 'signal' : 'history'} />{status}</span>
            {#if online}<HomePing url={config.probe_url} settings={config} />{/if}
            <TooltipControl
              class="start-status"
              tone={starts.tone}
              tooltip={starts.text}
              aboveOnTouch={config.identity.tooltip_above_on_touch_device}
            >
              <Icon name={starts.icon} />
            </TooltipControl>
          </div>
        </div>
        {#if hardware}
          {#each [['System', hardware.system_uptime], ['Bot', hardware.bot_uptime]] as [label, value]}
            {#if value}<span class="node-cell">{label} uptime <strong>{value}</strong></span>{/if}
          {/each}
          {#each [hardware.cpu_points, hardware.ram_points] as points, i}
            {#if points}<span class="node-cell"
                >{i === 0 ? 'CPU' : 'RAM'} points
                <strong>{points.available}/{points.capacity}</strong></span
              >{/if}
          {/each}
        {/if}
      </header>
      {#if status !== 'Online'}
        <div class="notice warning connection-notice" role="status">
          <strong
            ><Icon name="alert" />{status}{!online && config.operator
              ? ' · Changes disabled'
              : ''}</strong
          >
          {#if online}
            {#if hardware?.high_latency}<span
                >High portal latency · {hardware.portal_latency_ms} ms</span
              >{/if}
            {#if discordWarning}<span>Discord {discordWarning}</span>{/if}
          {:else if !snapshot.sample}
            <span>Waiting for telemetry…</span>
          {/if}
        </div>
      {/if}
      {#if tabs.length > 1}<Tabs
          id="monitor"
          label="Node sections"
          {tabs}
          {active}
          onselect={select}
        />{/if}
      {#each tabs as tab (tab.id)}
        <div
          hidden={active !== tab.id}
          role={tabs.length > 1 ? 'tabpanel' : undefined}
          id={'monitor-' + tab.id + '-panel'}
          aria-labelledby={tabs.length > 1 ? 'monitor-' + tab.id + '-tab' : undefined}
        >
          {#if tab.id === 'overview' && visited.overview}
            <Overview active={active === 'overview'} {snapshot} {config} {online} {clock} />
          {:else if active === 'operations' && tab.id === 'operations'}
            <Operations {config} {clock} {online} {operationId} />
          {:else if active === 'logs' && tab.id === 'logs'}
            <Logs {name} {online} {clock} />
          {:else if tab.id === 'restarts' && visited.restarts}
            <Restarts
              {name}
              {clock}
              {online}
              active={active === 'restarts'}
              capabilities={capabilities.data}
            />
          {:else if visited[tab.id] && (tab.id === 'properties' || tab.id === 'discord')}
            {#if capabilities.data}
              {#each tab.id === 'properties' ? sections : discordSections as section (section)}
                <Editor {config} {section} online={online && active === tab.id} />
              {:else}<div class="panel muted">No editable properties on this node.</div>{/each}
            {:else}<div class="panel muted">
                {capabilities.failed ? 'Properties unavailable.' : 'Waiting for node capabilities…'}
              </div>{/if}
          {/if}
        </div>
      {/each}
    {:else if stopReason}<div class="panel" role="alert">{stopReason}</div>
    {:else}<div class="panel" role="status">Connecting to {name}…</div>{/if}
  </div>
</AppShell>
