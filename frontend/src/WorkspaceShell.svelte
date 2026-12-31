<script lang="ts">
  import { untrack, type Snippet } from 'svelte';
  import { gameUpdate } from './lib/workspace/update/session.svelte';
  import { recoveryMessage } from './lib/workspace/update/model';
  import UpdateProgress from './lib/UpdateProgress.svelte';
  import MapTab from './map/MapTab.svelte';
  import PowerControls from './lib/PowerControls.svelte';
  import Icon from './lib/Icon.svelte';
  import Tabs from './lib/Tabs.svelte';
  import ConsoleTab from './lib/workspace/ConsoleTab.svelte';
  import type AppSettings from './lib/workspace/AppSettings.svelte';
  import DeferredPanel from './lib/workspace/DeferredPanel.svelte';
  import {
    canOpenProperties,
    drawerLoaders,
    readTab,
    requestedDrawer,
    sectionLoaders,
    selectedSection,
  } from './lib/workspace/sections';
  import { withProperties, type Snapshot } from './lib/workspace/properties';
  import type { InstancePath } from './lib/workspace/api';
  import InstanceInfo from './lib/workspace/InstanceInfo.svelte';
  import Hero from './lib/workspace/Hero.svelte';
  import {
    sectionInfo,
    type Configuration,
    type Runtime,
    type Section,
    type WorkspaceSnapshot,
  } from './lib/workspace/model';

  let {
    initial,
    runtime: live,
    nodeDown,
    progress,
    path,
    connected,
  }: {
    initial: Configuration;
    runtime: Runtime;
    nodeDown: boolean;
    progress: WorkspaceSnapshot['update'];
    path: InstancePath;
    connected: boolean;
  } = $props();

  let sync = $state.raw<{ initial: Configuration; runtime: Runtime; saved: Snapshot }>();
  const config = $derived(
    sync?.initial === initial ? withProperties(initial, sync.saved) : initial,
  );
  const unavailable = $derived(nodeDown || !connected);
  const runtime = $derived.by(() => {
    if (sync?.runtime !== live || sync.initial !== initial) return live;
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
  const hasProperties = $derived(canOpenProperties(initial));
  type Drawer = keyof typeof drawerLoaders | 'update-from-properties';
  let drawer = $state<Drawer | undefined>(untrack(() => requestedDrawer(initial, requested)));
  const propertiesOpen = $derived(drawer === 'properties');
  function prepareProperties() {
    void drawerLoaders.properties();
  }
  const updateOpen = $derived(drawer === 'update' || drawer === 'update-from-properties');
  function showUpdate() {
    drawer = drawer === 'properties' ? 'update-from-properties' : 'update';
  }
  function closeDrawer() {
    drawer = undefined;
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
      return progress;
    },
    show: showUpdate,
  });
  const active = $derived(selectedSection(tabs, requested));

  let settings = $state<ReturnType<typeof AppSettings>>();
  let openPlayers = $state(false);
  function showPlayers() {
    openPlayers = true;
    selectTab('settings');
  }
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

  let controls = $state<ReturnType<typeof PowerControls>>();
</script>

{#snippet modsPanel(active: boolean, label: string)}
  <DeferredPanel {active} {label} load={sectionLoaders.mods}>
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
  <DeferredPanel {active} {label} load={sectionLoaders.sandbox}>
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
  <DeferredPanel {active} {label} load={sectionLoaders.recipes}>
    {#snippet children(Recipes)}
      <Recipes {path} {active} {unavailable} {userId} initialGrid={initial.recipe_grid} />
    {/snippet}
  </DeferredPanel>
{/snippet}

{#snippet namesPanel(active: boolean, label: string)}
  <DeferredPanel {active} {label} load={sectionLoaders.names}>
    {#snippet children(Names)}
      <Names {path} {active} {unavailable} {userId} />
    {/snippet}
  </DeferredPanel>
{/snippet}

{#snippet settingsPanel(active: boolean, label: string)}
  <DeferredPanel {active} {label} load={sectionLoaders.settings}>
    {#snippet children(Editor)}
      <Editor
        bind:this={settings}
        online={runtime.players}
        {openPlayers}
        playersOpened={() => (openPlayers = false)}
        {path}
        {active}
        hiddenValueStyle={initial.hidden_value_style}
        disabledReason={unavailable
          ? 'Node unavailable'
          : (selectionPending ?? configPending ?? sandboxPending)}
        defaultPageSize={initial.app_settings_page_size}
      />
    {/snippet}
  </DeferredPanel>
{/snippet}

{#snippet generationPanel(active: boolean, label: string)}
  <DeferredPanel {active} {label} load={sectionLoaders.generation}>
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
  <DeferredPanel {active} {label} load={sectionLoaders.saves}>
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
  <DeferredPanel {active} {label} load={sectionLoaders.blueprints}>
    {#snippet children(Blueprints)}
      <Blueprints {path} {active} {unavailable} {userId} />
    {/snippet}
  </DeferredPanel>
{/snippet}

{#snippet configsPanel(active: boolean, label: string)}
  <DeferredPanel {active} {label} load={sectionLoaders.configs}>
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
  <DeferredPanel {active} {label} load={sectionLoaders.chat}>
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
    drawer = requestedDrawer(initial, requested);
  }}
/>

<div
  class="app-workspace"
  class:chat-open={active === 'chat'}
  class:library={initial.mode === 'library'}
  style:--tabs-height={`${tabsHeight}px`}
  style:--app-color={initial.color ?? 'var(--mod-accent)'}
>
  <Hero
    {path}
    {config}
    {runtime}
    {nodeDown}
    {unavailable}
    showPlayers={hasSettings && config.player_access ? showPlayers : undefined}
  />
  <InstanceInfo
    {config}
    {runtime}
    {nodeDown}
    onupdate={initial.updates ? showUpdate : undefined}
    {updateOpen}
  />
  {#if runtime.start_stop || hasProperties || runtime.kill}
    <div class="controls">
      <PowerControls
        bind:this={controls}
        {path}
        title={config.title}
        {runtime}
        {unavailable}
        updating={update.busy}
        recovery={update.recovery}
      >
        {#if hasProperties}
          <button
            class="properties"
            onpointerenter={prepareProperties}
            onfocus={prepareProperties}
            onclick={() => (drawer = 'properties')}><Icon name="settings" />Properties</button
          >
        {/if}
      </PowerControls>
    </div>
  {/if}
  {#if !unavailable && progress}
    <div class="update-status">
      <UpdateProgress update={progress} />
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

  {#if hasProperties}
    <DeferredPanel
      active={propertiesOpen}
      label="Properties"
      load={drawerLoaders.properties}
      dialog={{ layout: 'drawer', onclose: closeDrawer }}
    >
      {#snippet children(PropertiesDrawer)}
        <PropertiesDrawer
          canEdit={initial.properties}
          artwork={initial.artwork}
          open={propertiesOpen}
          onclose={closeDrawer}
          onupdate={initial.updates ? showUpdate : undefined}
          updateHint={update.busy
            ? 'View progress'
            : update.recovery
              ? 'Update required to launch'
              : runtime.version}
          {path}
          {runtime}
          onsync={(saved) => (sync = { initial, runtime: live, saved })}
        />
      {/snippet}
    </DeferredPanel>
  {/if}
  {#if initial.updates && updateOpen}
    <DeferredPanel
      active
      label="Game Update"
      load={drawerLoaders.update}
      dialog={{ layout: 'drawer', onclose: closeDrawer }}
    >
      {#snippet children(UpdateDrawer)}
        <UpdateDrawer
          session={update}
          {runtime}
          {unavailable}
          {progress}
          node={initial.node}
          pending={controls?.isPending() ?? false}
          onstop={controls?.stopAction()}
          onclose={closeDrawer}
          onback={drawer === 'update-from-properties' ? () => (drawer = 'properties') : undefined}
        />
      {/snippet}
    </DeferredPanel>
  {/if}
</div>

<style>
  .app-workspace {
    container-type: inline-size;
    min-width: 0;
    /* Keep the sticky offset and measured scroll distance on the same pixel. */
    --full-height: clamp(176px, round(100cqi / 6.25, 1px), 260px);
    --short-height: 70px;
    --strip-size: 10px;
    --pinned: calc(var(--short-height) + var(--strip-size));
    --below-tabs: calc(var(--pinned) + var(--tabs-height));
    --panel-scroll-margin: calc(var(--below-tabs) + var(--layout-gap));
  }
  :global(main):has(> .chat-open) {
    flex: 1 0 auto;
    padding-block: 0;
  }
  .chat-open,
  .chat-open > [role='tabpanel'] {
    display: flex;
    flex-direction: column;
    flex: 1 0 auto;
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
  .controls > :global(button) {
    min-height: 42px;
    min-width: 0;
    font-size: 14px;
    white-space: normal;
    line-height: 1.25;
    overflow-wrap: anywhere;
  }
  .properties {
    width: 148px;
  }
  .controls > :global(.kill) {
    width: 96px;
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
    .controls > :global(button) {
      min-height: 44px;
      padding-inline: 5px;
      gap: 5px;
      font-size: 13px;
    }
    .properties {
      width: 110px;
    }
    .controls > :global(.kill) {
      width: 60px;
    }
    .controls > :global(.kill .icon) {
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
    .controls > :global(button .icon) {
      display: none;
    }
    .properties {
      width: 90px;
    }
    .controls > :global(.kill) {
      width: 52px;
    }
  }
</style>
