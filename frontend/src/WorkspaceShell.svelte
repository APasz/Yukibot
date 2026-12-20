<script lang="ts">
  import { untrack } from 'svelte';
  import AppShell from './lib/AppShell.svelte';
  import Dialog from './lib/Dialog.svelte';
  import Icon from './lib/Icon.svelte';
  import PropertiesDrawer from './lib/workspace/PropertiesDrawer.svelte';
  import { withProperties, type Snapshot } from './lib/workspace/properties';
  import InstanceInfo from './lib/workspace/InstanceInfo.svelte';
  import Hero from './lib/workspace/Hero.svelte';
  import {
    workspaceIcon,
    type Configuration,
    type Runtime,
    type Action,
  } from './lib/workspace/model';

  let {
    initial,
    selectTab,
    action,
  }: {
    initial: Configuration;
    selectTab: (tab: string) => void;
    action: (action: Action) => void;
  } = $props();
  let runtime = $state.raw<Runtime>(untrack(() => initial.runtime));
  let propertiesOpen = $state(untrack(() => initial.open_properties));
  let saved = $state.raw<Snapshot>();
  const config = $derived(
    saved
      ? { ...initial, title: saved.values.friendly_name, title_style: saved.title_style }
      : initial,
  );
  let active = $state(untrack(() => initial.active_tab));
  let nodeDown = $state(false);
  let confirmKill = $state(false);
  let nav = $state<HTMLElement>();

  export function update(value: Runtime) {
    // Runtime events contain the resource points from the original page model.
    runtime = saved ? { ...value, cpu: runtime.cpu, ram: runtime.ram } : value;
    if (!value.kill || value.kill.disabled) confirmKill = false;
  }
  export function select(value: string) {
    active = value;
  }
  export function setNodeDown(value: boolean) {
    nodeDown = value;
  }

  $effect(() => {
    if (!active || !nav) return;
    const current = nav.querySelector<HTMLElement>('[aria-current]');
    if (!current) return;
    const offset = current.offsetLeft - nav.scrollLeft;
    if (offset < 0) nav.scrollLeft = current.offsetLeft;
    else if (offset + current.offsetWidth > nav.clientWidth)
      nav.scrollLeft = current.offsetLeft + current.offsetWidth - nav.clientWidth;
  });
</script>

<div
  class="workspace"
  class:library={initial.mode === 'library'}
  style:--app-color={initial.color ?? 'var(--mod-accent)'}
>
  <AppShell identity={initial.identity} pageTitle="App" currentPage={location.pathname} />
  <Hero {config} {runtime} {nodeDown} />
  <InstanceInfo {config} {runtime} {nodeDown} />
  {#if runtime.start_stop || initial.properties || runtime.kill}
    <div class="controls">
      {#if runtime.start_stop}
        {@const control = runtime.start_stop}
        <button
          class="power"
          class:stop={control.tone === 'danger'}
          disabled={control.disabled}
          onclick={() => action(control.action)}
        >
          <Icon name={control.tone === 'danger' ? 'stop' : 'power'} />{control.label}
        </button>
      {/if}
      {#if initial.properties}
        <button class="properties" onclick={() => (propertiesOpen = true)}
          ><Icon name="settings" />Properties</button
        >
      {/if}
      {#if runtime.kill}
        <button
          class="kill danger"
          disabled={runtime.kill.disabled}
          onclick={() => (confirmKill = true)}><Icon name="disabled" />{runtime.kill.label}</button
        >
      {/if}
    </div>
  {/if}
  {#if initial.tabs.length}
    <div class="sections">
      <nav aria-label="App sections" bind:this={nav}>
        {#each initial.tabs as tab (tab.id)}
          <button
            aria-current={active === tab.id ? 'page' : undefined}
            onclick={() => selectTab(tab.id)}
          >
            <Icon name={workspaceIcon(tab.id, 'grid')} />{tab.label}
          </button>
        {/each}
      </nav>
      <label class="jump">
        <Icon name="grid" />
        <select
          aria-label="All sections"
          value={active ?? ''}
          onchange={(event) => selectTab(event.currentTarget.value)}
        >
          {#each initial.tabs as tab (tab.id)}<option value={tab.id}>{tab.label}</option>{/each}
        </select>
      </label>
    </div>
  {/if}
  {#if initial.properties}
    <PropertiesDrawer
      bind:open={propertiesOpen}
      path={{ node_name: initial.node, app_name: initial.app_name }}
      {runtime}
      onsync={(snapshot) => {
        saved = snapshot;
        runtime = withProperties(runtime, snapshot.values);
      }}
    />
  {/if}
  {#if confirmKill && runtime.kill}
    <Dialog title="Kill {config.title}?" onclose={() => (confirmKill = false)}>
      <p>This skips a normal shutdown. Unsaved progress could be lost.</p>
      <div class="confirm">
        <button onclick={() => (confirmKill = false)}>Cancel</button>
        <button
          class="danger"
          onclick={() => {
            confirmKill = false;
            action('kill');
          }}>Kill server</button
        >
      </div>
    </Dialog>
  {/if}
</div>

<style>
  /* Sticky descendants must share a containing block with the NiceGUI panels. */
  .workspace {
    display: contents;
    --full-height: 176px;
    --short-height: 70px;
    --edge: 3px;
    --pinned: calc(var(--short-height) + var(--edge));
  }
  .workspace.library {
    --pinned: 0px;
  }
  .workspace :global(.app-shell.header-only) {
    width: 100%;
    margin-bottom: var(--layout-gap);
    padding-top: 0;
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
  .confirm {
    display: flex;
    justify-content: end;
    gap: 8px;
    margin-top: 16px;
  }
  .sections {
    width: 100%;
    position: sticky;
    top: var(--pinned);
    background: var(--mod-card);
    display: flex;
    border-bottom: 1px solid var(--mod-border);
    z-index: 4;
    margin-bottom: var(--layout-gap);
  }
  nav {
    display: flex;
    position: relative;
    flex: 1;
    min-width: 0;
    overflow-x: auto;
    scrollbar-width: none;
    scroll-snap-type: x proximity;
  }
  nav button {
    flex: 1 0 auto;
    border: none;
    border-bottom: 2px solid transparent;
    background: transparent;
    color: var(--mod-muted);
    padding-inline: 12px;
    min-height: 46px;
    scroll-snap-align: start;
    outline-offset: -2px;
  }
  nav button[aria-current] {
    color: var(--mod-accent-text);
    background: linear-gradient(transparent, var(--mod-accent-wash));
    border-color: var(--mod-accent);
  }
  .jump {
    display: none;
  }
  @media (max-width: 1100px) {
    .jump {
      position: relative;
      display: grid;
      place-items: center;
      width: 44px;
      border-left: 1px solid var(--mod-border);
      background: var(--mod-card-2);
      color: var(--mod-accent-text);
    }
    .jump select {
      position: absolute;
      inset: 0;
      opacity: 0;
      cursor: pointer;
    }
    .jump:focus-within {
      outline: 2px solid var(--mod-accent);
      outline-offset: -2px;
    }
  }
  @media (max-width: 700px) {
    .workspace {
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
    nav button {
      flex-basis: 33.333%;
      padding-inline: 4px;
      gap: 6px;
      font-size: 12px;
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
    nav button {
      flex-basis: 50%;
    }
  }
</style>
