<script lang="ts">
  import { onMount } from 'svelte';
  import { validateMonitorSnapshot } from './generated/monitor-validator';
  import AppShell from './lib/AppShell.svelte';
  import HomePing from './lib/HomePing.svelte';
  import Icon, { type IconName } from './lib/Icon.svelte';
  import TooltipControl from './lib/TooltipControl.svelte';
  import Tabs from './lib/Tabs.svelte';
  import { api } from './lib/api';
  import { imageSource } from './lib/image-source.svelte';
  import { watchLive } from './lib/live';
  import { nodeStates, uptimeRows, validateProbeSettings } from './lib/node-status';
  import { provideRecovery } from './lib/notifications';
  import { resource } from './lib/resource.svelte';
  import {
    eventsUrl,
    monitorClock,
    monitorStatus,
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
  import Logs from './lib/monitor/Logs.svelte';
  import './monitor.css';

  const name = nodeName(location);
  let config = $state.raw<Config | null>(null);
  const recovery = provideRecovery(() => config?.identity.user_id ?? null);
  const clock = $derived(config && monitorClock(config.identity.date_time));
  const avatar = imageSource(() => config?.avatar);
  let snapshot = $state.raw<Snapshot | null>(null);
  let connected = $state(false);
  let stopReason = $state<string | null>(null);
  let requested = $state(requestedTab(location.search));
  const availability = $derived(connected && snapshot ? snapshot.availability : 'connecting');
  const online = $derived(availability === 'online');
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
  const status = $derived(monitorStatus(availability, hardware));
  const presentation = $derived(nodeStates[status]);
  const starts = $derived(startStatus(hardware?.blocked));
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
    const url = new URL(location.href);
    if (tab === 'overview') url.searchParams.delete('tab');
    else url.searchParams.set('tab', tab);
    history.pushState(null, '', url);
  }
  function restore() {
    requested = requestedTab(location.search);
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
        validateProbeSettings(data);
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
>
  <div class="monitor">
    {#if config && snapshot && clock}
      <header class="node-heading" data-healthy={status === 'online'}>
        <div class="node-id">
          {#if avatar.src}
            <img alt="" src={avatar.src} referrerpolicy="no-referrer" onerror={avatar.failed} />
          {/if}
          <div class="node-details">
            {#if !avatar.src}<Icon name="server" />{/if}
            <h2 style:color={config.color}>{config.label}</h2>
            <span class="state" role="status">
              {#if presentation.icon}<Icon name={online ? presentation.icon : 'history'} />{/if}
              {presentation.label}
            </span>
            {#if status === 'online'}
              <HomePing
                kind={config.portal ? 'portal' : 'node'}
                url={config.probe_url}
                settings={config}
              />
            {/if}
            <TooltipControl class="start-status" tone={starts.tone} tooltip={starts.text}>
              <Icon name={starts.icon} />
            </TooltipControl>
          </div>
        </div>
        {#if hardware}
          {#each uptimeRows(config.portal) as { key, label } (key)}
            {#if hardware[key]}<span class="node-cell"
                >{label} <strong>{hardware[key]}</strong></span
              >{/if}
          {/each}
          {#each [hardware.cpu_points, hardware.ram_points] as points, i}
            {#if points}<span class="node-cell"
                >{i === 0 ? 'CPU' : 'RAM'} points
                <strong>{points.available}/{points.capacity}</strong></span
              >{/if}
          {/each}
        {/if}
      </header>
      {#if tabs.length > 1}<Tabs
          id="monitor"
          label="Node sections"
          {tabs}
          {active}
          onselect={select}
        />{/if}
      {#each tabs as tab (tab.id)}
        <div
          class="node-panel"
          hidden={active !== tab.id}
          role={tabs.length > 1 ? 'tabpanel' : undefined}
          id={'monitor-' + tab.id + '-panel'}
          aria-labelledby={tabs.length > 1 ? 'monitor-' + tab.id + '-tab' : undefined}
        >
          {#if tab.id === 'overview' && visited.overview}
            <Overview active={active === 'overview'} {snapshot} {config} {online} {clock} />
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
