<script lang="ts">
  import Icon from '../lib/Icon.svelte';
  import { formatCoordinates } from './coordinates';
  import type { MapController } from './client.svelte';

  let {
    client,
    narrow,
    pinned,
    togglePin,
    close,
  }: {
    client: MapController;
    narrow: boolean;
    pinned: boolean;
    togglePin: () => void;
    close: () => void;
  } = $props();
</script>

<aside class:sheet={narrow} aria-label="Map index">
  <header class="action-group">
    <strong>Map index</strong>
    {#if !narrow}<button
        aria-label="Pin index"
        data-tooltip={pinned ? 'Unpin index' : 'Pin index'}
        aria-pressed={pinned}
        onclick={togglePin}><Icon name="pin" /></button
      >{/if}
    <button aria-label="Close index" onclick={close}><Icon name="close" /></button>
  </header>
  <div class="rows">
    {#if client.world?.player_tracker}
      <h3>Players <small>{client.players.length}</small></h3>
      {#each client.players as player (player.id)}
        <button
          class="row player"
          onclick={() => {
            client.focusPlayer(player.id);
            if (!pinned) close();
          }}
        >
          <Icon name="players" /><span>{player.name}</span><small
            >{formatCoordinates(client.world, player)}</small
          >
        </button>
      {:else}
        <p>No live player positions.</p>
      {/each}
    {/if}
    <h3>Annotations <small>{client.annotations.length}</small></h3>
    {#each client.annotations as item (item.annotation_id)}
      {@const point = item.shape === 'marker' && item.points[0]}
      <button
        class="row"
        style:--color={item.color_hex}
        aria-pressed={client.selected?.annotation_id === item.annotation_id}
        disabled={client.busy || !!client.draft}
        onclick={() => {
          client.select(item.annotation_id, true);
          if (!pinned) close();
        }}
      >
        <Icon name={point ? 'location' : 'route'} /><span>{item.label}</span>
        <small
          >{point && client.world
            ? formatCoordinates(client.world, point)
            : item.points.length + ' points'}</small
        >
      </button>
    {:else}
      <p>No annotations yet.</p>
    {/each}
  </div>
</aside>

<style>
  aside {
    display: flex;
    flex-direction: column;
    width: clamp(16rem, 27%, 21rem);
    min-height: 0;
    background: var(--mod-card);
    border-right: 1px solid var(--mod-border);
  }
  header.action-group {
    border: 0;
  }
  header strong {
    flex: 1;
    align-self: center;
    padding-inline: 12px;
    font-size: 0.9rem;
  }
  header button {
    flex: none;
  }
  header button[aria-pressed='true'] {
    background: var(--mod-accent-surface);
    color: var(--mod-accent-text);
    box-shadow: inset 0 2px var(--mod-accent);
  }
  .rows {
    overflow: auto;
    overscroll-behavior: contain;
  }
  h3,
  .row,
  p {
    margin: 0;
    min-height: var(--control-height);
    padding: 9px 12px;
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 10px;
    border: 0;
    border-top: 1px solid var(--mod-border);
    font-size: 0.8rem;
  }
  h3 {
    background: var(--mod-card-2);
  }
  .row {
    width: 100%;
    background: transparent;
    white-space: normal;
    text-align: left;
    min-height: 49px;
  }
  @media screen {
    .row {
      content-visibility: auto;
    }
  }
  .row span {
    flex: 1;
    min-width: 0;
    overflow-wrap: anywhere;
  }
  .row :global(svg) {
    color: var(--color, var(--mod-positive));
    flex: none;
  }
  .row[aria-pressed='true'] {
    box-shadow: inset 3px 0 var(--mod-accent);
    color: var(--mod-accent-text);
    background: var(--mod-accent-wash);
  }
  small {
    white-space: nowrap;
    font:
      0.7rem ui-monospace,
      monospace;
  }
  p,
  small {
    color: var(--mod-muted);
  }
  .sheet {
    position: absolute;
    z-index: 3;
    inset: auto 0 0;
    width: auto;
    max-height: 65%;
    border: 0;
    border-top: 1px solid var(--mod-border-hot);
    box-shadow: 0 -8px 28px #0007;
  }
</style>
