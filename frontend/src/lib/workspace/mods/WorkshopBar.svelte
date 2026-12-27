<script lang="ts">
  import Icon from '../../Icon.svelte';
  import { workshopUrl } from './catalogue';
  import { collectionAction, type WorkshopState } from './workshop';

  let {
    workshop,
    editable,
    disabled,
    edit,
    toggle,
  }: {
    workshop: WorkshopState;
    editable: boolean;
    disabled: boolean;
    edit: () => void;
    toggle: () => void;
  } = $props();

  const id = $derived(workshop.collection_id);
</script>

{#snippet autoUpdate()}
  Auto-update on start <b>{workshop.auto_update ? 'On' : 'Off'}</b>
{/snippet}

<section aria-label="Workshop collection">
  <div class="identity">
    <Icon name="server" />
    {#if id}
      <span>Collection</span>
      <a
        href={workshopUrl(id)}
        target="_blank"
        rel="noopener noreferrer"
        data-tooltip={workshop.collection_title ?? id}
      >
        {#if workshop.collection_title}<strong>{workshop.collection_title}</strong>{/if}
        <code>{id}<Icon name="external" /></code>
      </a>
    {:else}
      No collection configured
    {/if}
  </div>
  {#if editable || id}
    <div class="controls action-group">
      {#if id}
        {#if editable}
          <button
            role="switch"
            aria-label="Auto-update on start"
            aria-checked={workshop.auto_update}
            {disabled}
            onclick={toggle}
          >
            {@render autoUpdate()}
          </button>
        {:else}
          <span>{@render autoUpdate()}</span>
        {/if}
      {/if}
      {#if editable}
        <button {disabled} onclick={edit}>
          <Icon name={id ? 'settings' : 'link'} />{collectionAction(workshop)}
        </button>
      {/if}
    </div>
  {/if}
</section>

<style>
  section,
  .identity,
  a,
  .controls > span {
    display: flex;
    align-items: center;
    min-width: 0;
    gap: 8px;
  }
  section {
    flex-wrap: wrap;
    align-items: stretch;
    gap: 1px;
    background: var(--mod-border);
    border: 1px solid var(--mod-border);
    border-top: 0;
    font-size: 0.78rem;
    color: var(--mod-muted);
  }
  .identity {
    flex: 5 1 21rem;
    padding: 8px 12px;
    background: var(--mod-card-2);
    min-height: var(--control-height);
  }
  a {
    color: var(--mod-accent-text);
  }
  strong {
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
  }
  code {
    display: inline-flex;
    gap: 6px;
    align-items: center;
    font-size: 0.76rem;
  }
  strong + code,
  b {
    color: var(--mod-muted);
  }
  b {
    padding: 1px 4px;
    border: 1px solid var(--mod-border-hot);
    min-width: 2rem;
    text-align: center;
    font-size: 0.7rem;
  }
  .controls {
    flex: 1 1 auto;
    background: var(--mod-card);
    border: 0;
  }
  .controls > span {
    justify-content: center;
    flex: 1;
    padding: 8px 12px;
  }
  .controls button {
    min-height: 42px;
    padding-inline: 10px;
  }
  .controls button[aria-checked='true'] {
    background: var(--mod-accent-wash);
    color: var(--mod-accent-text);
  }
  [aria-checked='true'] b {
    color: inherit;
    border-color: var(--mod-accent);
  }
  @container mods (width <= 540px) {
    a {
      flex-wrap: wrap;
      gap: 4px 8px;
    }
    strong {
      overflow-wrap: anywhere;
      white-space: normal;
    }
    .controls button {
      flex-basis: 0;
      min-height: 44px;
    }
    .controls [role='switch'] {
      flex-grow: 1.25;
    }
  }
</style>
