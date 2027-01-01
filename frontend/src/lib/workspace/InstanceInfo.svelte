<script lang="ts">
  import Detail from './Detail.svelte';
  import { gameLabel } from '../app-icons';
  import Icon from '../Icon.svelte';
  import type { Configuration, Runtime } from './model';
  let {
    config,
    runtime,
    nodeDown,
    onupdate,
    updateOpen,
  }: {
    config: Configuration;
    runtime: Runtime;
    nodeDown: boolean;
    onupdate?: () => void;
    updateOpen: boolean;
  } = $props();
  const phases = ['running', 'startup'] as const;
  const resources = ['cpu', 'ram'] as const;
  const versionLabel = $derived(
    config.install_profile === 'undead_legacy'
      ? runtime.version?.split(' · Game ', 1)[0]
      : runtime.version,
  );
</script>

{#snippet support(enabled: boolean)}
  <dd class="support" class:enabled>
    <Icon name={enabled ? 'check' : 'close'} />
    <span class="sr-only">{enabled ? 'Supported' : 'Unsupported'}</span>
  </dd>
{/snippet}

<div
  class="facts"
  role="group"
  aria-label="Instance information"
  style:--node-color={config.node_color}
>
  <Detail title="Node details">
    {#snippet trigger()}
      <span class="cell node-cell">
        <Icon name="server" /><b class="node" class:down={nodeDown}>{config.node}</b>
      </span>
    {/snippet}
    <dl>
      <dt>Node</dt>
      <dd>{config.node}</dd>
      <dt>Node status</dt>
      <dd>{nodeDown ? 'Unavailable' : 'Online'}</dd>
      {#if config.address}<dt>Address</dt>
        <dd>{config.address}</dd>{/if}
      {#if config.direct_address}<dt>Direct IP</dt>
        <dd>{config.direct_address}</dd>{/if}
    </dl>
  </Detail>
  <div class="version">
    <Detail title="Game version">
      {#snippet trigger()}
        <span class="cell"><Icon name="branch" /><b>{versionLabel ?? '—'}</b></span>
      {/snippet}
      <dl>
        <dt>Game</dt>
        <dd>{gameLabel(config.game, config.scope, runtime.minecraft_loader)}</dd>
        <dt>Version</dt>
        <dd>{runtime.version ?? 'Unknown'}</dd>
        {#if runtime.version_source}<dt>Source</dt>
          <dd>{runtime.version_source}</dd>{/if}
      </dl>
    </Detail>
    {#if onupdate}
      <button
        class="update"
        onclick={onupdate}
        aria-expanded={updateOpen}
        aria-haspopup="dialog"
        aria-label="Update"
        data-tooltip="Game update"
      >
        <Icon name="download" /><span>Update</span>
      </button>
    {/if}
  </div>
  <Detail title="Resource points">
    {#snippet trigger()}
      {#each resources as key}
        {@const points = config[key]}
        <span class="cell"
          ><Icon name={key === 'cpu' ? 'cpu' : 'memory'} /><em>{key}</em>
          <b
            >{points?.running ?? '—'}{#if points && points.startup !== points.running}<span
                class="startup"
              >
                ({points.startup})</span
              >{/if}</b
          >
        </span>
      {/each}
    {/snippet}
    {#if config.cpu || config.ram}
      <table>
        <thead
          ><tr
            ><th>Phase</th>{#each resources as key}<th scope="col">{key.toUpperCase()}</th
              >{/each}</tr
          ></thead
        >
        <tbody
          >{#each phases as phase}
            <tr
              ><th scope="row">{phase === 'running' ? 'Running' : 'Startup'}</th>
              {#each resources as key}<td>{config[key]?.[phase] ?? '—'}</td>{/each}</tr
            >
          {/each}</tbody
        >
      </table>
      <p>Values in parentheses apply at startup</p>
    {:else}Resource points are unavailable{/if}
  </Detail>
  <Detail title="Chat relay">
    {#snippet trigger()}
      <span class="cell"
        ><Icon name="chat" /><em>Relay</em><b>{runtime.relay?.label ?? '—'}</b></span
      >
    {/snippet}
    {#if runtime.relay}
      <dl class="relay">
        <dt>Game → Chat</dt>
        {@render support(runtime.relay.outbound)}
        <dt>Chat → Game</dt>
        {@render support(runtime.relay.inbound)}
      </dl>
    {:else}Relay information is unavailable{/if}
  </Detail>
</div>

<style>
  .facts {
    width: 100%;
    display: grid;
    grid-template-columns:
      clamp(76px, 9.5%, 120px) minmax(0, 1fr)
      clamp(192px, 21%, 264px) clamp(168px, 18%, 224px);
    background: linear-gradient(
      90deg,
      color-mix(in srgb, var(--node-color, var(--mod-card-2)) 7%, var(--mod-card-2)),
      var(--mod-card-2) 28%
    );
    border-left: 1px solid var(--mod-border);
  }
  .version {
    display: grid;
    grid-template-columns: minmax(0, 1fr) auto;
    min-width: 0;
  }
  .facts :global(button:hover:enabled) {
    border-right-color: var(--mod-border);
  }
  dl.relay {
    grid-template-columns: max-content 1fr;
  }
  .relay .support {
    display: flex;
    align-items: center;
    justify-content: end;
    color: var(--mod-negative);
  }
  .relay .enabled {
    color: var(--mod-positive);
  }
  .update {
    min-height: 32px;
    padding: 4px 10px;
    font-size: 0.75rem;
    color: var(--mod-accent-text);
    border-width: 1px 1px 0 0;
  }
  .update[aria-expanded='true'] {
    background: var(--mod-accent-surface);
  }
  @media (max-width: 800px) {
    .update {
      padding: 4px 7px;
    }
    .update span {
      display: none;
    }
  }
  .cell {
    display: flex;
    align-items: center;
    justify-content: center;
    gap: clamp(5px, 0.7vw, 8px);
    min-width: 0;
    max-width: 100%;
    padding-inline: 4px;
  }
  .cell + .cell {
    margin-left: clamp(8px, 1.5vw, 20px);
  }
  em {
    color: var(--mod-muted);
    font-size: 10px;
    text-transform: uppercase;
    letter-spacing: 0.075em;
    font-style: normal;
  }
  b {
    font-size: 13px;
    letter-spacing: 0.02em;
    overflow: hidden;
    text-overflow: ellipsis;
    max-width: 100%;
  }
  .cell :global(.icon) {
    width: 14px;
    height: 14px;
    color: var(--mod-muted);
  }
  .node-cell :global(.icon) {
    color: var(--node-color, var(--mod-muted));
  }
  .node {
    text-transform: uppercase;
  }
  .node.down {
    color: var(--mod-negative);
  }
  .startup {
    margin-inline-start: 0.25em;
    color: var(--mod-muted);
    font-weight: 500;
  }
  table {
    border-collapse: collapse;
    width: 100%;
    font-variant-numeric: tabular-nums;
    text-align: right;
  }
  th,
  td {
    padding: 3px 8px;
    border-bottom: 1px solid var(--mod-border-hot);
  }
  thead th {
    color: var(--mod-muted);
    font-size: inherit;
    text-transform: uppercase;
  }
  tr > :first-child {
    text-align: left;
    padding-left: 0;
  }
  p {
    font-size: 12px;
    margin-top: 5px;
    color: var(--mod-muted);
  }
  @media (max-width: 800px) {
    .facts {
      grid-template-columns:
        clamp(42px, 14%, 80px) minmax(0, 1fr)
        clamp(72px, 25%, 160px) clamp(72px, 26%, 144px);
    }
    .cell :global(.icon) {
      display: none;
    }
    .cell {
      flex-direction: column;
      flex: 1;
      gap: 2px;
      padding: 0 1px;
    }
    .cell + .cell {
      margin: 0;
    }
    b {
      font-size: clamp(10px, 3vw, 12px);
      letter-spacing: 0;
    }
    em {
      font-size: clamp(8px, 2.4vw, 10px);
    }
  }
</style>
