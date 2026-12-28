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
  import {
    canOpenProperties,
    drawerLoaders,
    readTab,
    requestedDrawer,
    sectionLoaders,
    selectedSection,
  } from './lib/workspace/sections';
  import { withProperties, type Snapshot } from './lib/workspace/properties';
  import { workspacePath, validationMessages, type InstancePath } from './lib/workspace/api';
  import InstanceInfo from './lib/workspace/InstanceInfo.svelte';
  import Hero from './lib/workspace/Hero.svelte';
  import {
    sectionInfo,
    type Action,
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

  let confirmKill = $state(false);
  type PowerRequest = { action: Action; from: Runtime['state'] };
  let submitting = $state.raw<PowerRequest>();
  let submittingKill = $state(false);
  let accepted = $state.raw<PowerRequest>();
  const pending = $derived(submitting?.action ?? accepted?.action);
  const killing = $derived(submittingKill || accepted?.action === 'kill');
  const liveState = $derived(runtime.state);
  const liveAction = $derived(
    runtime.start_stop?.disabled ? undefined : runtime.start_stop?.action,
  );
  const canKill = $derived(runtime.kill?.disabled === false);

  // Cover a fallback refresh without locking the button if a short-lived task leaves no event.
  const actionSyncMs = 3_000;
  $effect(() => {
    if (!accepted) return;
    const stillOffered = accepted.action === 'kill' ? canKill : liveAction === accepted.action;
    if (unavailable || liveState !== accepted.from || !stillOffered) {
      accepted = undefined;
      return;
    }
    const timer = setTimeout(() => (accepted = undefined), actionSyncMs);
    return () => clearTimeout(timer);
  });

  const powerBusy = 'Wait for the current action to finish.';
  const powerUnavailable = $derived(
    unavailable ? 'Node unavailable.' : killing ? powerBusy : undefined,
  );
  const powerTransition = $derived.by(() => {
    // The live snapshot can change before the action request has settled.
    if (pending && pending !== 'kill') return pending;
    if (liveState === 'starting') return 'start';
    if (liveState === 'stopping') return 'stop';
  });
  const powerBlock = $derived.by(() => {
    const control = runtime.start_stop;
    if (!control) return;
    if (powerUnavailable) return powerUnavailable;
    if (update.busy) return 'Wait for the game update to finish.';
    if (update.recovery && control.action === 'start') return recoveryMessage;
    if (powerTransition || liveAction) return;
    if (runtime.enabled === null) return 'App status unavailable.';
    if (!runtime.enabled) return 'This app is disabled.';
    return update.recovery ? recoveryMessage : 'Check app requirements and node capacity.';
  });
  const killBlock = $derived(
    powerUnavailable ??
      (canKill
        ? undefined
        : liveState === null
          ? 'App status unavailable.'
          : 'No running process.'),
  );
  const notifications = $derived(notificationsFor(userId));
  $effect(() => {
    if (killBlock) confirmKill = false;
  });

  async function run(action: Action | null) {
    if (!action) return;
    const request = { action, from: liveState };
    if (action === 'kill') {
      if (killBlock) return;
      submittingKill = true;
    } else {
      if (action !== liveAction || powerBlock || powerTransition) return;
      submitting = request;
    }
    try {
      const result = validatedData(
        await api.POST(`${workspacePath}/actions`, { params: { path }, body: { action } }),
        validationMessages,
      );
      // Kill supersedes an in-flight request, even if that response arrives after the next launch.
      if (action === 'kill' || submitting === request) {
        submitting = undefined;
        accepted = request;
      }
      notifications.notify({ message: truncateMessage(result.message), tone: 'positive' });
    } catch (reason) {
      if (sessionExpired(reason)) return redirectToSignIn();
      notifications.notify({ message: truncateMessage(errorMessage(reason)), tone: 'negative' });
    } finally {
      if (action === 'kill') submittingKill = false;
      else if (submitting === request) submitting = undefined;
    }
  }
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
  <Hero {path} {config} {runtime} {nodeDown} {unavailable} />
  <InstanceInfo
    {config}
    {runtime}
    {nodeDown}
    onupdate={initial.updates ? showUpdate : undefined}
    {updateOpen}
  />
  {#if runtime.start_stop || hasProperties || runtime.kill}
    <div class="controls">
      {#if runtime.start_stop}
        {@const control = runtime.start_stop}
        {@const action = powerTransition ?? control.action}
        {@const busy = !!powerTransition && powerBlock === undefined}
        <button
          class="power"
          data-action={action}
          aria-busy={busy}
          disabled={busy || powerBlock !== undefined}
          data-tooltip={busy ? powerBusy : powerBlock}
          onclick={() => run(control.action)}
        >
          <Icon name={action === 'stop' ? 'stop' : 'power'} />
          {powerTransition === 'start'
            ? 'Starting…'
            : powerTransition === 'stop'
              ? 'Stopping…'
              : control.label}
        </button>
      {/if}
      {#if hasProperties}
        <button
          class="properties"
          onpointerenter={prepareProperties}
          onfocus={prepareProperties}
          onclick={() => (drawer = 'properties')}><Icon name="settings" />Properties</button
        >
      {/if}
      {#if runtime.kill}
        <button
          class="kill"
          data-action={runtime.kill.action}
          aria-busy={killing && !unavailable}
          disabled={killBlock !== undefined}
          data-tooltip={killBlock ?? 'Stop immediately. Unsaved changes can be lost.'}
          onclick={() => (confirmKill = true)}
        >
          <Icon name="disabled" />{killing ? 'Killing…' : runtime.kill.label}
        </button>
      {/if}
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
          pending={!!pending || killing}
          onstop={() => run('stop')}
          onclose={closeDrawer}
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
    container-type: inline-size;
    min-width: 0;
    /* Keep the sticky offset and measured scroll distance on the same pixel. */
    --full-height: clamp(176px, round(100cqi / 6.25, 1px), 260px);
    --short-height: 70px;
    --strip-size: 6px;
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
    position: relative;
    isolation: isolate;
    overflow: hidden;
  }
  [data-action='start'] {
    --signal: var(--mod-positive);
    --surface: var(--mod-positive-surface);
    --hover: var(--mod-positive-dark);
    --border: var(--mod-positive-border);
    --label: var(--mod-positive-text);
  }
  [data-action='stop'] {
    --signal: var(--mod-warning);
    --surface: var(--mod-warning-surface);
    --hover: var(--mod-warning-dark);
    --border: var(--mod-warning-border);
    --label: var(--mod-warning-text);
    --sweep-direction: reverse;
  }
  [data-action='kill'] {
    --signal: var(--mod-negative);
    --surface: var(--mod-negative-surface);
    --hover: var(--mod-negative-dark);
    --border: var(--mod-negative-border);
    --label: var(--mod-negative-text);
  }
  .controls [data-action]:is(:enabled, [aria-busy='true']) {
    background-color: var(--surface);
    border-color: var(--border);
    color: var(--label);
    opacity: 1;
  }
  .controls [data-action]:is(:enabled, [aria-busy='true']) :global(.icon) {
    color: var(--signal);
  }
  .controls [data-action]:enabled:is(:hover, :focus-visible) {
    background-color: var(--hover);
    border-color: var(--signal);
  }
  .controls [data-action]:enabled:active {
    box-shadow: inset 0 0 0 1px var(--signal);
  }
  .controls button[aria-busy='false']:disabled {
    color: var(--mod-muted);
    border-color: var(--mod-border);
    opacity: 1;
  }
  @media (prefers-reduced-motion: no-preference) {
    .controls button[aria-busy] {
      transition-property: background-color, color, border-color, box-shadow;
      transition-duration: var(--mod-motion-fast);
      transition-timing-function: var(--mod-motion-ease);
    }
    .power[aria-busy='true']::before,
    .power[aria-busy='true']::after {
      content: '';
      position: absolute;
      inset: 0 25%;
      z-index: -1;
      background: linear-gradient(90deg, transparent, var(--signal), transparent);
      animation: power-sweep var(--power-sweep-duration, 2.4s) ease-in-out infinite
        var(--sweep-direction, normal);
    }
    .power::before {
      scale: -1 1;
    }
  }
  @keyframes power-sweep {
    0% {
      opacity: 0;
      transform: translateX(0);
    }
    25%,
    65% {
      opacity: var(--power-sweep-opacity, 0.12);
    }
    100% {
      opacity: 0;
      transform: translateX(150%);
    }
  }
  .properties {
    width: 148px;
  }
  .kill {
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
