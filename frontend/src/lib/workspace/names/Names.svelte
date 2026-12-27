<script lang="ts">
  import { untrack } from 'svelte';
  import { api, ApiError, errorMessage } from '../../api';
  import Icon from '../../Icon.svelte';
  import { notificationsFor, truncateMessage } from '../../notifications';
  import { resource } from '../../resource.svelte';
  import { namesPath, workspaceUrl, type InstancePath } from '../api';
  import { quantity } from '../files';
  import { result } from '../requests';
  import { reconcileGroups, type Draft } from './draft.svelte';
  import Editor from './Editor.svelte';

  let {
    path,
    active,
    unavailable,
    userId,
  }: {
    path: InstancePath;
    active: boolean;
    unavailable: boolean;
    userId: string;
  } = $props();

  const id = $props.id();
  const center = untrack(() => notificationsFor(userId));
  type Catalogue = {
    writable: boolean;
    download: string | null;
    rows: ReturnType<typeof reconcileGroups>;
  };
  let selected = $state<string>();
  let raw = $state(false);
  let writing = $state.raw<{ draft: Draft; request: Promise<void> }>();
  const listing = resource(
    'names',
    () => active && !unavailable,
    async (signal): Promise<Catalogue> => {
      // A write may still be finishing when the user reopens this tab.
      await untrack(() => writing?.request);
      signal.throwIfAborted();
      const response = await api.GET(namesPath, { params: { path }, signal });
      signal.throwIfAborted();
      const data = result(response);
      const rows = data.can_read ? reconcileGroups(data.groups, listing.data?.rows) : [];
      if (!rows.some((row) => row.id === selected)) selected = rows[0]?.id;
      return {
        writable: data.can_read && data.can_write,
        download: data.download_filename,
        rows,
      };
    },
  );

  const rows = $derived(
    listing.data?.rows.filter((row) => !row.missing || row.draft?.pending) ?? [],
  );
  const current = $derived(rows.find((row) => row.id === selected) ?? rows[0]);
  const download = $derived(listing.data?.download);
  const busy = $derived(!active || unavailable || !!writing || listing.loading);
  const blocked = $derived(busy || listing.failed);

  function select(id: string) {
    selected = id;
    if (current?.draft?.syntaxError) raw = true;
  }

  async function write(draft: Draft) {
    const { group_id, revision } = draft.group;
    draft.failure = '';
    try {
      const saved = result(
        await api.PUT(`${namesPath}/{group_id}`, {
          params: { path: { ...path, group_id } },
          body: { names: draft.names, expected_revision: revision },
        }),
      );
      draft.reset(saved);
      center.notify({
        tone: saved.warning ? 'warning' : 'positive',
        message: truncateMessage(saved.warning ?? saved.label + ' saved.'),
      });
    } catch (reason) {
      draft.failure = errorMessage(reason);
      if (reason instanceof ApiError) {
        if (reason.status === 409) draft.conflict = 'reload';
        if ([403, 404, 409].includes(reason.status)) void listing.reload();
      }
    }
  }

  async function save(draft: Draft) {
    if (
      blocked ||
      !listing.data?.writable ||
      current?.error ||
      current?.draft !== draft ||
      !draft.ready
    )
      return;
    writing = { draft, request: write(draft) };
    await writing.request;
    writing = undefined;
  }
</script>

<svelte:window
  onbeforeunload={(event) => {
    if (writing || rows.some((row) => row.draft?.pending)) event.preventDefault();
  }}
/>

{#snippet archive()}
  {#if download}
    <a
      class="download"
      href={unavailable ? undefined : workspaceUrl(path) + '/names/download'}
      {download}
      aria-disabled={unavailable}
      aria-label="Download ZIP"
      data-tooltip="Download saved groups only"
    >
      <Icon name="download" /><span>Download </span>ZIP
    </a>
  {/if}
{/snippet}

<div class="names" aria-busy={listing.loading || !!writing}>
  {#if listing.retry}<button onclick={listing.retry}>Retry names</button>{/if}
  {#if !listing.data}
    {#if listing.loading}<div class="panel muted" role="status">Loading names…</div>{/if}
  {:else if !current}
    <div class="panel empty">
      {#if download}
        {@render archive()}
        <span
          >Extract the saved files into your game’s Mods directory with the matching mods installed.
          Restart the game if the mod requires it.</span
        >
      {:else}
        No name groups available.
      {/if}
    </div>
  {:else}
    <div class="browser" class:multiple={rows.length > 1}>
      {#if rows.length > 1}
        <aside class="panel" aria-label="Name groups">
          <h3><Icon name="folder" />Name groups <span>{rows.length}</span></h3>
          {#each rows as item, i (item.id)}
            {#if item.provider && item.provider !== rows[i - 1]?.provider}
              <div class="provider"><Icon name="package" />{item.provider}</div>
            {/if}
            <button
              class="group"
              aria-label={item.label}
              aria-describedby="{id}-status-{i}"
              aria-current={current.id === item.id}
              style:--color={item.color}
              data-tooltip={item.path}
              onclick={() => select(item.id)}
            >
              <Icon name={item.icon} />{item.title}
              <span hidden id="{id}-status-{i}">
                {item.draft && !item.error ? quantity(item.draft.names.length, 'name') : item.error}
                {item.draft?.pending ? ' · Unsaved changes' : ''}
              </span>
              <span
                >{#if item.draft && !item.error}{item.draft.names.length}{:else}<Icon
                    name="alert"
                  />{/if}</span
              >
              {#if item.draft?.pending}<i aria-hidden="true"></i>{/if}
            </button>
          {/each}
          {#if download}
            <div class="files">{@render archive()}All saved groups</div>
          {/if}
        </aside>
      {/if}
      {#if rows.length > 1 || download}
        <div class="picker">
          {#if rows.length > 1}
            <select
              aria-label="Name group"
              value={current.id}
              onchange={(event) => select(event.currentTarget.value)}
            >
              {#each rows as item (item.id)}
                <option value={item.id}
                  >{item.label}{item.error ? ' (error)' : ''}{item.draft?.pending
                    ? ' *'
                    : ''}</option
                >
              {/each}
            </select>
          {:else}<span>All saved groups</span>{/if}
          {@render archive()}
        </div>
      {/if}
      {#if current.draft && !current.error}
        {#key current.draft}
          <Editor
            draft={current.draft}
            bind:raw
            title={rows.length === 1 ? current.label : current.title}
            icon={current.icon}
            color={current.color}
            writable={listing.data.writable}
            clientFiles={!!download}
            {blocked}
            {busy}
            saving={writing?.draft === current.draft}
            {save}
            reload={listing.reload}
          />
        {/key}
      {:else}
        <div class="panel">
          <h3>{current.label}</h3>
          <p class="muted">{current.path}</p>
          <p class="notice error" role="alert">{current.error}</p>
          {#if current.draft?.pending}
            {@const draft = current.draft}
            <label>Unsaved draft<textarea readonly rows="8" value={draft.text}></textarea></label>
            <button disabled={busy} onclick={() => draft.reset()}>Discard draft</button>
          {/if}
          <button disabled={busy} onclick={listing.reload}
            ><Icon name="refresh" />Retry group</button
          >
        </div>
      {/if}
    </div>
  {/if}
</div>

<style>
  .names {
    container: names / inline-size;
    --focus-outline-offset: -2px;
    --rule: 1px solid var(--mod-border);
    --name-height: clamp(21rem, 50dvh, 42rem);
  }
  .names :global(:is(button, input, select, textarea, a)) {
    scroll-margin-top: var(--panel-scroll-margin);
  }
  .browser,
  .empty,
  .picker,
  .files {
    display: flex;
    gap: 12px;
    min-width: 0;
  }
  .browser,
  .files {
    flex-direction: column;
  }
  .browser {
    gap: 0;
    border: var(--rule);
    background: var(--mod-card);
  }
  .browser > .panel {
    border: 0;
  }
  .picker,
  .empty {
    align-items: center;
    font-size: 0.8rem;
    color: var(--mod-muted);
  }
  .picker {
    justify-content: space-between;
    gap: 0;
    align-items: stretch;
    border-bottom: var(--rule);
  }
  .picker > span {
    align-self: center;
    padding-inline: 12px;
  }
  .picker select {
    border: 0;
    background: transparent;
  }
  .picker .download {
    border-width: 0 0 0 1px;
  }
  .empty {
    flex-wrap: wrap;
  }
  .download {
    display: flex;
    align-items: center;
    justify-content: center;
    padding: 8px 12px;
    background: var(--mod-accent-surface);
    border: 1px solid var(--mod-accent-border);
    color: var(--mod-text);
    font-size: 0.78rem;
    font-weight: 700;
    min-height: var(--control-height);
    white-space: nowrap;
  }
  .download:hover {
    border-color: var(--mod-accent);
  }
  .download[aria-disabled='true'] {
    opacity: 0.45;
  }
  .download :global(.icon) {
    margin-right: 7px;
  }
  .download span {
    margin-right: 0.25em;
  }
  aside.panel {
    display: none;
    padding: 0;
    flex-direction: column;
  }
  h3,
  .provider,
  .group {
    display: flex;
    align-items: center;
    gap: 9px;
    margin: 0;
    padding: 10px 13px;
    border: 0;
    border-bottom: var(--rule);
    min-height: 48px;
    font-size: 0.89rem;
    background: var(--mod-card-2);
  }
  h3 :global(.icon),
  .provider {
    color: var(--mod-accent-text);
  }
  .provider {
    background: var(--mod-accent-wash);
    font-size: 0.7rem;
    text-transform: uppercase;
    letter-spacing: 0.045em;
    font-weight: 700;
    min-height: 38px;
  }
  .group {
    justify-content: flex-start;
    text-align: left;
    white-space: normal;
    font-size: 0.83rem;
    font-weight: 550;
    background: transparent;
  }
  .group :global(.icon) {
    color: var(--color);
  }
  .group[aria-current='true'] {
    color: var(--mod-accent-text);
    background: var(--mod-accent-surface);
    box-shadow: inset 3px 0 var(--mod-accent);
  }
  h3 span,
  .group span {
    margin-left: auto;
    color: var(--mod-muted);
    font-size: 0.76rem;
    font-weight: 500;
    font-variant-numeric: tabular-nums;
    white-space: nowrap;
  }
  .group i {
    width: 6px;
    height: 6px;
    flex: none;
    background: var(--mod-warning);
  }
  .files {
    margin-top: auto;
    gap: 6px;
    padding: 12px;
    text-align: center;
    color: var(--mod-muted);
    font-size: 0.73rem;
  }
  @container names (width >= 660px) {
    .multiple {
      display: grid;
      grid-template-columns: clamp(180px, 22%, 255px) minmax(0, 1fr);
    }
    .multiple .picker {
      display: none;
    }
    .browser > aside.panel {
      display: flex;
      border-right: var(--rule);
    }
  }
  @container names (width < 460px) {
    .download span {
      display: none;
    }
    .picker select {
      font-size: 0.78rem;
    }
  }
</style>
