<script lang="ts">
  import { untrack, type Snippet } from 'svelte';
  import { gameUpdate } from './lib/workspace/update/session.svelte';
  import { recoveryMessage } from './lib/workspace/update/model';
  import UpdateProgress from './lib/UpdateProgress.svelte';
  import MapTab from './map/MapTab.svelte';
  import Dialog from './lib/Dialog.svelte';
  import Icon from './lib/Icon.svelte';
  import Tabs from './lib/Tabs.svelte';
  import { api, errorMessage, sessionExpired, validatedData } from './lib/api';
  import { notificationsFor, truncateMessage } from './lib/notifications';
  import { redirectToSignIn } from './lib/signin';
  import ConsoleTab from './lib/workspace/ConsoleTab.svelte';
  import type AppSettings from './lib/workspace/AppSettings.svelte';
  import DeferredPanel from './lib/workspace/DeferredPanel.svelte';
  import PropertiesDrawer from './lib/workspace/PropertiesDrawer.svelte';
  import { withProperties, type Snapshot } from './lib/workspace/properties';
  import { workspacePath, validationMessages, type InstancePath } from './lib/workspace/api';
  import InstanceInfo from './lib/workspace/InstanceInfo.svelte';
  import Hero from './lib/workspace/Hero.svelte';
  import {
    sectionInfo,
    type Action,
    type Configuration,
    type Section,
    type WorkspaceSnapshot,
  } from './lib/workspace/model';

  let {
    initial,
    snapshot,
    path,
    connected,
  }: {
    initial: Configuration;
    snapshot: WorkspaceSnapshot;
    path: InstancePath;
    connected: boolean;
  } = $props();

  let sync = $state.raw<{ initial: Configuration; snapshot: WorkspaceSnapshot; saved: Snapshot }>();
  const config = $derived(
    sync?.initial === initial ? withProperties(initial, sync.saved) : initial,
  );
  const nodeDown = $derived(snapshot.node_down);
  const unavailable = $derived(nodeDown || !connected);
  const runtime = $derived.by(() => {
    const live = snapshot.runtime;
    if (sync?.snapshot !== snapshot || sync.initial !== initial) return live;
    const disabled = new Set(sync.saved.values.disabled_activity_provider_ids);
    return {
      ...live,
      activity: live.activity.filter(
        ({ id }) => (id === 'players' && live.player_count != null) || !disabled.has(id),
      ),
    };
  });

  const panels: Record<Section, Snippet<[active: boolean, label: string]>> = {
    mods: modsPanel,
    map: mapPanel,
    sandbox: sandboxPanel,
    recipes: recipesPanel,
    names: namesPanel,
    settings: settingsPanel,
    generation: generationPanel,
    saves: savesPanel,
    blueprints: blueprintsPanel,
    configs: configsPanel,
    console: consolePanel,
    chat: chatPanel,
  };
  const tabs = $derived(initial.tabs.map((tab) => ({ ...tab, ...sectionInfo[tab.id] })));
  let tabsHeight = $state(0);
  const hasSettings = $derived(tabs.some((tab) => tab.id === 'settings'));
  const userId = $derived(initial.identity.user_id);
  let requested = $state(readTab());
  type Drawer = 'properties' | 'update' | 'update-from-properties';
  function requestedDrawer(): Drawer | undefined {
    if (initial.properties && requested === 'properties') return 'properties';
    if (initial.updates && requested === 'update') return 'update';
  }
  let drawer = $state(untrack(requestedDrawer));
  const updateOpen = $derived(drawer === 'update' || drawer === 'update-from-properties');
  function showUpdate() {
    drawer = drawer === 'properties' ? 'update-from-properties' : 'update';
  }
  const update = gameUpdate({
    get path() {
      return path;
    },
    get userId() {
      return userId;
    },
    get enabled() {
      return initial.updates;
    },
    get open() {
      return updateOpen;
    },
    get unavailable() {
      return unavailable;
    },
    get runtime() {
      return runtime;
    },
    get progress() {
      return snapshot.update;
    },
    show: showUpdate,
  });
  const active = $derived(tabs.find((tab) => tab.id === requested)?.id ?? tabs[0]?.id);

  let settings = $state<ReturnType<typeof AppSettings>>();
  let selectingSave = $state(false);
  let writingConfig = $state(false);
  let writingGeneration = $state(false);
  const generationPending = $derived(
    writingGeneration ? 'Waiting for Generation to finish saving…' : undefined,
  );
  let writingSandbox = $state(false);
  const sandboxPending = $derived(
    writingSandbox ? 'Waiting for Sandbox to finish saving…' : undefined,
  );
  const selectionPending = $derived(
    selectingSave ? 'Waiting for the next start to be updated…' : undefined,
  );
  const configPending = $derived(
    writingConfig ? 'Waiting for Configs to finish saving…' : undefined,
  );
  const settingsBlock = $derived(settings?.writeBlockReason());

  function readTab() {
    return new URL(location.href).searchParams.get('tab')?.trim().toLowerCase();
  }
  function selectTab(tab: Section) {
    if (tab === active) return;
    const url = new URL(location.href);
    url.searchParams.set('tab', tab);
    history.pushState(null, '', url);
    requested = tab;
  }
  $effect(() => {
    if (requested === active) return;
    const url = new URL(location.href);
    if (active) url.searchParams.set('tab', active);
    else url.searchParams.delete('tab');
    history.replaceState(history.state, '', url);
    requested = active;
  });

  let confirmKill = $state(false);
  let pending = $state<Exclude<Action, 'kill'>>();
  let killing = $state(false);
  const powerBusy = 'Wait for the current action to finish.';
  const powerUnavailable = $derived(
    unavailable ? 'Node unavailable.' : killing ? powerBusy : undefined,
  );
  const powerBlock = $derived.by(() => {
    const control = runtime.start_stop;
    if (!control) return;
    if (powerUnavailable) return powerUnavailable;
    if (update.busy) return 'Wait for the game update to finish.';
    if (update.recovery && control.action === 'start') return recoveryMessage;
    if (pending) return powerBusy;
    if (!control.disabled && control.action) return;
    if (runtime.enabled === null) return 'App status unavailable.';
    if (!runtime.enabled) return 'This app is disabled.';
    if (control.label === runtime.status) return powerBusy;
    return update.recovery ? recoveryMessage : 'Check app requirements and node capacity.';
  });
  const killBlock = $derived(
    powerUnavailable ??
      (runtime.kill?.disabled
        ? runtime.running === null
          ? 'App status unavailable.'
          : 'No running process.'
        : undefined),
  );
  const notifications = $derived(notificationsFor(userId));
  $effect(() => {
    if (unavailable || !runtime.kill || runtime.kill.disabled) confirmKill = false;
  });

  async function run(action: Action | null) {
    if (unavailable || !action || (action === 'kill' ? killing : pending)) return;
    if (action === 'kill') killing = true;
    else pending = action;
    try {
      const result = validatedData(
        await api.POST(`${workspacePath}/actions`, { params: { path }, body: { action } }),
        validationMessages,
      );
      notifications.notify({ message: truncateMessage(result.message), tone: 'positive' });
    } catch (reason) {
      if (sessionExpired(reason)) return redirectToSignIn();
      notifications.notify({ message: truncateMessage(errorMessage(reason)), tone: 'negative' });
    } finally {
      if (action === 'kill') killing = false;
      else pending = undefined;
    }
  }
</script>

{#snippet modsPanel(active: boolean, label: string)}
  <DeferredPanel {active} {label} load={() => import('./lib/workspace/mods/Mods.svelte')}>
    {#snippet children(Mods)}
      <Mods
        {runtime}
        {path}
        {unavailable}
        {active}
        {userId}
        defaultPageSize={initial.app_settings_page_size}
      />
    {/snippet}
  </DeferredPanel>
{/snippet}

{#snippet mapPanel(active: boolean)}
  <MapTab
    {path}
    {unavailable}
    {userId}
    {active}
    openSettings={hasSettings ? () => selectTab('settings') : undefined}
  />
{/snippet}

{#snippet sandboxPanel(active: boolean, label: string)}
  <DeferredPanel {active} {label} load={() => import('./lib/workspace/sandbox/Sandbox.svelte')}>
    {#snippet children(Sandbox)}
      <Sandbox
        {path}
        {active}
        {unavailable}
        consoleReady={runtime.console_ready}
        canReadCode={hasSettings}
        defaultPageSize={initial.app_settings_page_size}
        writeBlock={selectionPending ?? configPending ?? settingsBlock}
        bind:writing={writingSandbox}
      />
    {/snippet}
  </DeferredPanel>
{/snippet}

{#snippet recipesPanel(active: boolean, label: string)}
  <DeferredPanel {active} {label} load={() => import('./lib/workspace/recipes/Recipes.svelte')}>
    {#snippet children(Recipes)}
      <Recipes {path} {active} {unavailable} {userId} initialGrid={initial.recipe_grid} />
    {/snippet}
  </DeferredPanel>
{/snippet}

{#snippet namesPanel(active: boolean, label: string)}
  <DeferredPanel {active} {label} load={() => import('./lib/workspace/names/Names.svelte')}>
    {#snippet children(Names)}
      <Names {path} {active} {unavailable} {userId} />
    {/snippet}
  </DeferredPanel>
{/snippet}

{#snippet settingsPanel(active: boolean, label: string)}
  <DeferredPanel {active} {label} load={() => import('./lib/workspace/AppSettings.svelte')}>
    {#snippet children(Editor)}
      <Editor
        bind:this={settings}
        {path}
        {active}
        disabledReason={unavailable
          ? 'Node unavailable'
          : (selectionPending ?? configPending ?? sandboxPending)}
        defaultPageSize={initial.app_settings_page_size}
      />
    {/snippet}
  </DeferredPanel>
{/snippet}

{#snippet generationPanel(active: boolean, label: string)}
  <DeferredPanel
    {active}
    {label}
    load={() => import('./lib/workspace/generation/Generation.svelte')}
  >
    {#snippet children(Generation)}
      <Generation
        {path}
        {active}
        {unavailable}
        {userId}
        running={runtime.running}
        defaultPageSize={initial.app_settings_page_size}
        writeBlock={configPending}
        bind:writing={writingGeneration}
      />
    {/snippet}
  </DeferredPanel>
{/snippet}

{#snippet savesPanel(active: boolean, label: string)}
  <DeferredPanel {active} {label} load={() => import('./lib/workspace/saves/Saves.svelte')}>
    {#snippet children(Saves)}
      <Saves
        {path}
        {unavailable}
        {active}
        {userId}
        running={runtime.running}
        selectionBlock={configPending ?? sandboxPending ?? settingsBlock}
        bind:selecting={selectingSave}
      />
    {/snippet}
  </DeferredPanel>
{/snippet}

{#snippet blueprintsPanel(active: boolean, label: string)}
  <DeferredPanel
    {active}
    {label}
    load={() => import('./lib/workspace/blueprints/Blueprints.svelte')}
  >
    {#snippet children(Blueprints)}
      <Blueprints {path} {active} {unavailable} {userId} />
    {/snippet}
  </DeferredPanel>
{/snippet}

{#snippet configsPanel(active: boolean, label: string)}
  <DeferredPanel {active} {label} load={() => import('./lib/workspace/configs/Configs.svelte')}>
    {#snippet children(Configs)}
      <Configs
        {path}
        {unavailable}
        {active}
        {userId}
        writeBlock={generationPending ?? selectionPending ?? sandboxPending ?? settingsBlock}
        bind:writing={writingConfig}
      />
    {/snippet}
  </DeferredPanel>
{/snippet}

{#snippet consolePanel(active: boolean)}
  <ConsoleTab {path} {runtime} {unavailable} {active} {userId} logs={initial.logs} />
{/snippet}

{#snippet chatPanel(active: boolean, label: string)}
  <DeferredPanel {active} {label} load={() => import('./Chat.svelte')}>
    {#snippet children(Chat)}
      <Chat
        nodeName={initial.node}
        appName={initial.app_name}
        {userId}
        {active}
        popout={config.chat_url}
      />
    {/snippet}
  </DeferredPanel>
{/snippet}

<svelte:window
  onpopstate={() => {
    requested = readTab();
    drawer = requestedDrawer();
  }}
/>

<div
  class="app-workspace"
  class:library={initial.mode === 'library'}
  style:--tabs-height={`${tabsHeight}px`}
  style:--app-color={initial.color ?? 'var(--mod-accent)'}
>
  <Hero {config} {runtime} {nodeDown} />
  <InstanceInfo
    {config}
    {runtime}
    {nodeDown}
    onupdate={initial.updates ? showUpdate : undefined}
    {updateOpen}
  />
  {#if runtime.start_stop || initial.properties || runtime.kill}
    <div class="controls">
      {#if runtime.start_stop}
        {@const control = runtime.start_stop}
        <button
          class="power"
          class:stop={control.tone === 'danger'}
          disabled={powerBlock !== undefined}
          data-tooltip={powerBlock}
          onclick={() => run(control.action)}
        >
          <Icon name={control.tone === 'danger' ? 'stop' : 'power'} />
          {pending === 'start' ? 'Starting…' : pending === 'stop' ? 'Stopping…' : control.label}
        </button>
      {/if}
      {#if initial.properties}
        <button class="properties" onclick={() => (drawer = 'properties')}
          ><Icon name="settings" />Properties</button
        >
      {/if}
      {#if runtime.kill}
        <button
          class="kill danger"
          disabled={killBlock !== undefined}
          data-tooltip={killBlock ?? 'Stop immediately. Unsaved changes can be lost.'}
          onclick={() => (confirmKill = true)}
        >
          <Icon name="disabled" />{killing ? 'Killing…' : runtime.kill.label}
        </button>
      {/if}
    </div>
  {/if}
  {#if !unavailable && snapshot.update}
    <div class="update-status">
      <UpdateProgress update={snapshot.update} />
      {#if initial.updates}<button onclick={showUpdate}>View progress <Icon name="right" /></button
        >{/if}
    </div>
  {:else if initial.updates && update.recovery && !update.busy && !updateOpen && !unavailable}
    <div class="update-status recovery" role="status">
      <span><Icon name="alert" />{recoveryMessage}</span>
      <button onclick={showUpdate}>Open Update</button>
    </div>
  {/if}

  {#if active}
    <div class="sections" bind:offsetHeight={tabsHeight}>
      <Tabs {tabs} {active} onselect={selectTab} id="app" label="App sections" />
    </div>
    {#each tabs as tab (tab.id)}
      <div
        role="tabpanel"
        id="app-{tab.id}-panel"
        aria-labelledby="app-{tab.id}-tab"
        hidden={active !== tab.id}
        tabindex="0"
      >
        {@render panels[tab.id](active === tab.id, tab.label)}
      </div>
    {/each}
  {:else}
    <p class="panel muted">No sections are available for this app.</p>
  {/if}

  {#if initial.properties}
    <PropertiesDrawer
      open={drawer === 'properties'}
      onclose={() => (drawer = undefined)}
      onupdate={initial.updates ? showUpdate : undefined}
      updateHint={update.busy
        ? 'View progress'
        : update.recovery
          ? 'Update required to launch'
          : runtime.version}
      {path}
      {runtime}
      onsync={(saved) => (sync = { initial, snapshot, saved })}
    />
  {/if}
  {#if initial.updates && updateOpen}
    <DeferredPanel
      active
      label="Game update"
      load={() => import('./lib/workspace/update/UpdateDrawer.svelte')}
    >
      {#snippet children(UpdateDrawer)}
        <UpdateDrawer
          session={update}
          {runtime}
          {unavailable}
          progress={snapshot.update}
          node={initial.node}
          pending={!!pending || killing}
          onstop={() => run('stop')}
          onclose={() => (drawer = undefined)}
          onback={drawer === 'update-from-properties' ? () => (drawer = 'properties') : undefined}
        />
      {/snippet}
    </DeferredPanel>
  {/if}
  {#if confirmKill && runtime.kill}
    <Dialog title="Kill {config.title}?" onclose={() => (confirmKill = false)}>
      <p>This skips a normal shutdown. Unsaved progress could be lost.</p>
      {#snippet footerActions()}
        <button onclick={() => (confirmKill = false)}>Cancel</button>
        <button
          class="danger"
          onclick={() => {
            confirmKill = false;
            void run('kill');
          }}>Kill server</button
        >
      {/snippet}
    </Dialog>
  {/if}
</div>

<style>
  .app-workspace {
    min-width: 0;
    --full-height: 176px;
    --short-height: 70px;
    --edge: 6px;
    --pinned: calc(var(--short-height) + var(--edge));
    --below-tabs: calc(var(--pinned) + var(--tabs-height));
    --panel-scroll-margin: calc(var(--below-tabs) + var(--layout-gap));
  }
  .app-workspace.library {
    --pinned: 0px;
  }
  .update-status {
    display: grid;
    grid-template-columns: minmax(0, 1fr) auto;
    align-items: center;
    background: var(--mod-card);
    border: 1px solid var(--mod-border);
    font-size: 0.8rem;
  }
  .controls:has(+ .update-status, + .sections),
  .update-status:has(+ .sections) {
    border-bottom: 0;
  }
  .update-status button {
    min-height: 42px;
    border-width: 0 0 0 1px;
    font-size: 0.75rem;
  }
  .recovery span {
    display: flex;
    gap: 8px;
    align-items: center;
    padding: 10px 12px;
    color: var(--mod-warning-text);
  }
  .controls {
    width: 100%;
    display: flex;
    justify-content: flex-end;
    gap: 8px;
    padding: 8px;
    background: var(--mod-card);
    border: 1px solid var(--mod-border);
    scroll-margin-top: var(--pinned);
  }
  .controls button {
    min-height: 42px;
    min-width: 0;
    font-size: 14px;
    white-space: normal;
    line-height: 1.25;
    overflow-wrap: anywhere;
  }
  .power {
    flex: 1;
  }
  .power:not(.stop) {
    background: var(--mod-accent);
    border-color: var(--mod-accent);
    color: var(--mod-control-foreground);
  }
  .power:not(.stop):hover:enabled {
    background: color-mix(in srgb, var(--mod-accent) 88%, white);
  }
  .power.stop {
    background: var(--mod-accent-surface);
    border-color: var(--mod-accent-border);
    color: var(--mod-accent-text);
  }
  .power.stop:hover:enabled {
    border-color: var(--mod-accent);
  }
  .properties {
    width: 148px;
  }
  .kill {
    width: 96px;
  }
  .kill:enabled {
    background: var(--mod-negative-surface);
    color: var(--mod-negative);
    border-color: var(--mod-negative-border);
  }
  .kill:hover:enabled {
    background: var(--mod-negative-dark);
  }
  .sections {
    container: sections / inline-size;
    position: sticky;
    top: var(--pinned);
    z-index: 4;
    background: var(--mod-card);
    /* Cover the panel's top rule in place and keep the same divider when pinned. */
    box-shadow: 0 1px var(--mod-border-hot);
  }
  @media (max-width: 700px) {
    .app-workspace {
      --full-height: 158px;
      --short-height: 74px;
    }
    .controls {
      padding: 6px;
      gap: 5px;
    }
    .controls button {
      min-height: 44px;
      padding-inline: 5px;
      gap: 5px;
      font-size: 13px;
    }
    .properties {
      width: 110px;
    }
    .kill {
      width: 60px;
    }
    .kill :global(.icon) {
      display: none;
    }
  }
  @container sections (width < 980px) {
    .sections :global(.tabs:has(> :nth-child(5)) > button) {
      flex-direction: column;
      min-width: 0;
      gap: 4px;
      padding-inline: 2px;
      font-size: clamp(0.52rem, 2.5vw, 0.68rem);
    }
    .sections :global(.tabs:has(> :nth-child(5)) .icon) {
      display: block;
    }
  }
  @container sections (width < 550px) {
    .sections :global(.tabs:has(> :nth-child(9)) > button) {
      font-size: 0;
      gap: 0;
    }
  }
  @container sections (width < 490px) {
    .sections :global(.tabs:has(> :nth-child(7)) > button) {
      font-size: 0;
      gap: 0;
    }
  }
  @media (max-width: 380px) {
    .controls button :global(.icon) {
      display: none;
    }
    .properties {
      width: 90px;
    }
    .kill {
      width: 52px;
    }
  }
</style>
