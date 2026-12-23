<script lang="ts">
  import { SvelteSet } from 'svelte/reactivity';
  import Icon from '../../Icon.svelte';
  import { bytes } from '../../metrics';
  import { formatModified, quantity } from '../files';
  import type { InstancePath } from '../api';
  import ConsoleSearch from '../ConsoleSearch.svelte';
  import {
    binaryName,
    firstVisibleFile,
    folderKey,
    dividerDepth,
    downloadUrl,
    tree,
    visibleGroups,
    type Root,
    type FileRef,
    type ModSettings,
  } from './catalogue';
  import FileIcon from './FileIcon.svelte';

  let {
    path,
    roots,
    defaultTarget,
    files,
    dirty,
    selected,
    blocked,
    refreshing,
    open,
    create,
    refresh,
    modSettings,
    manageBinary,
  }: {
    path: InstancePath;
    roots: Root[];
    defaultTarget?: Root;
    files: FileRef[];
    dirty: ReadonlySet<string>;
    selected?: string;
    blocked: boolean;
    refreshing: boolean;
    open: (file: FileRef) => void;
    create: (root?: Root) => void;
    refresh: () => void;
    modSettings?: ModSettings | null;
    manageBinary: () => void;
  } = $props();

  let source = $state('');
  let search = $state('');
  let list = $state<HTMLDivElement>();
  const expanded = new SvelteSet<string>();
  const folded = new SvelteSet<string>();
  const query = $derived(search.trim().toLowerCase());
  const current = $derived(roots.find((root) => root.id === source));
  const view = $derived(tree(roots, files, dirty, current?.id ?? '', query));
  const groups = $derived(
    visibleGroups(view.roots, (key) => (query ? !folded.has(key) : expanded.has(key))),
  );
  const showBinary = $derived(
    modSettings && !current && ('mod settings/' + binaryName).includes(query),
  );
  const count = $derived(view.count + Number(!!showBinary));
  const total = $derived(files.length + Number(!!modSettings));
  const formatDate = new Intl.DateTimeFormat(undefined, {
    month: 'short',
    day: 'numeric',
    hour: '2-digit',
    minute: '2-digit',
  });

  $effect(() => {
    void query;
    void source;
    folded.clear();
    if (list) list.scrollTop = 0;
  });
  function toggle(key: string) {
    const set = query ? folded : expanded;
    if (!set.delete(key)) set.add(key);
  }
  function collapse() {
    if (query) for (const folder of view.roots) folded.add(folder.key);
    else expanded.clear();
  }
  function chooseSource(id: string) {
    source = id;
    if (id) expanded.add(folderKey(id));
  }
  function openFirst(event: KeyboardEvent) {
    if (event.key !== 'Enter' || event.isComposing || blocked) return;
    const first = firstVisibleFile(groups);
    if (first) open(first);
    else if (showBinary) manageBinary();
  }
</script>

{#snippet category(title: string, total?: number)}
  <tr class="category">
    <th colspan="3">
      <span
        ><Icon name={title === 'Game' ? 'gamepad' : 'package'} />{title}
        {#if total !== undefined}<small>{total}</small>{/if}
      </span>
    </th>
    <td class="size"></td>
    <td class="date"></td>
  </tr>
{/snippet}

{#snippet label(name: string)}
  {@const position = query ? name.toLowerCase().indexOf(query) : -1}
  <span class="label"
    >{#if position < 0}{name}{:else}{name.slice(0, position)}<mark
        >{name.slice(position, position + query.length)}</mark
      >{name.slice(position + query.length)}{/if}</span
  >
{/snippet}

<div class="filters" role="search">
  <ConsoleSearch
    onkeydown={openFirst}
    bind:value={search}
    label="Search files"
    placeholder="Search files"
  />
  {#if roots.length > 1}
    <select
      aria-label="Source"
      value={current?.id ?? ''}
      onchange={(event) => chooseSource(event.currentTarget.value)}
    >
      <option value="">All sources</option>
      {#each roots as root (root.id)}<option value={root.id}>{root.label}</option>{/each}
    </select>
  {/if}
  {#if roots.some((root) => root.mode !== 'file')}
    <button aria-label="Collapse folders" title="Collapse folders" onclick={collapse}
      ><Icon name="chevrons-up" /></button
    >
  {/if}
  <button
    aria-label="Refresh catalogue"
    title="Refresh catalogue"
    disabled={blocked}
    onclick={refresh}><Icon name={refreshing ? 'spinner' : 'refresh'} /></button
  >
  {#if defaultTarget}
    <button
      class="primary"
      aria-label="New file"
      title="New file"
      disabled={blocked}
      onclick={() => create(current?.can_create ? current : defaultTarget)}
      ><Icon name="plus" /><span>New file</span></button
    >
  {/if}
</div>
<div class="listing" bind:this={list}>
  <table aria-label="Config files">
    <thead
      ><tr
        ><th>File</th><th class="size">Size</th><th class="date">Modified</th><th class="status"
          >Status</th
        ><th class="end"><span class="sr-only">Actions</span></th></tr
      ></thead
    >
    <tbody>
      {#each groups as group (group.kind)}
        {@render category(group.kind === 'game' ? 'Game' : 'Mods', group.count)}
        {#each group.rows as { item, ends, expanded: opened } (item.key)}
          {@const folder = item.kind === 'folder' ? item : undefined}
          {@const file = item.kind === 'file' ? item.file : undefined}
          {@const entry = file?.entry}
          {@const disabled = item.kind === 'file' && item.disabled}
          {@const dirtyCount = folder ? folder.dirty : Number(dirty.has(item.key))}
          {@const depth = dividerDepth(ends)}
          {@const name = folder
            ? folder.root.label + (folder.path ? '/' + folder.path : '')
            : file?.path}
          <tr
            class="record"
            class:directory={folder}
            class:current={item.key === selected}
            class:branch={depth > 0}
            style:--depth={ends.length}
            style:--branch={depth}
          >
            <td>
              <button
                class="node"
                aria-expanded={folder ? opened : undefined}
                title={entry?.disabled.read ?? entry?.disabled.write ?? name}
                aria-label={folder ? name : 'Open ' + name}
                disabled={folder ? !folder.count : blocked || disabled}
                onclick={() => (folder ? toggle(folder.key) : file && open(file))}
              >
                {#each ends as last, level}
                  {@const elbow = level === ends.length - 1}
                  {#if !last || elbow}<span
                      class="guide"
                      class:last
                      class:elbow
                      style:--level={level}
                    ></span>{/if}
                {/each}
                <span class="arrow"
                  >{#if folder?.count}<Icon name={opened ? 'chevron-down' : 'right'} />{/if}</span
                >
                {#if folder}<span class="folder"><Icon name="folder" /></span>
                {:else if file}<FileIcon path={file.path} />{/if}
                {@render label(item.name)}
              </button>
            </td>
            <td class="size">{bytes(folder?.bytes ?? entry?.size_bytes)}</td>
            <td class="date"
              >{#if entry}<time
                  datetime={entry.modified_at}
                  title={formatModified(entry.modified_at)}
                  >{formatDate.format(Date.parse(entry.modified_at))}</time
                >{:else}—{/if}</td
            >
            <td class="status">
              {#if dirtyCount}<span class="pending"
                  >{folder ? dirtyCount + ' ' : ''}{file && !entry ? 'New' : 'Unsaved'}</span
                >
              {:else if folder}{quantity(folder.count, 'file')}
              {:else if disabled}{entry?.disabled.read ?? 'Unavailable'}
              {:else if entry && !entry.actions.includes('write')}<span title={entry.disabled.write}
                  ><Icon name="lock" />Read only</span
                >
              {:else}<span class="saved"><Icon name="check" />Saved</span>{/if}
            </td>
            <td class="end">
              {#if folder && !folder.path && folder.root.can_download}
                <a
                  download
                  href={downloadUrl(path, folder.root)}
                  title={'Download saved files in ' + folder.name}
                  aria-label={'Download ' + folder.name + ' ZIP'}
                  ><Icon name="download" /><span>ZIP</span></a
                >
              {:else if folder && !folder.path && folder.root.can_create}
                <button
                  disabled={blocked}
                  aria-label={'New file in ' + folder.name}
                  onclick={() => create(folder.root)}><Icon name="plus" /></button
                >
              {:else if file && !disabled}<Icon name="right" />{/if}
            </td>
          </tr>
        {/each}
      {/each}
      {#if showBinary && modSettings}
        {@render category('Mod settings')}
        <tr class="record"
          ><td
            ><button class="node" disabled={blocked} onclick={manageBinary}
              ><span class="arrow"></span><FileIcon path={binaryName} />{@render label(
                binaryName,
              )}</button
            ></td
          >
          <td class="size">{bytes(modSettings.size_bytes)}</td><td class="date"
            >{modSettings.modified_at ?? '—'}</td
          >
          <td class="status">{modSettings.file_exists ? 'Binary' : 'Defaults'}</td><td class="end"
            ><Icon name="right" /></td
          ></tr
        >
      {/if}
    </tbody>
  </table>
  {#if !groups.length && !showBinary}
    <p class="muted">{query ? 'No matching files.' : 'No config files available.'}</p>
  {/if}
</div>
<div class="summary" role="status">
  {#if count !== total}{count} of
  {/if}{quantity(total, 'file')}
  {#if dirty.size}<span class="pending">{dirty.size} unsaved</span>{/if}
</div>

<style>
  .filters,
  .summary {
    display: flex;
    align-items: stretch;
    background: var(--mod-card);
    border-bottom: 1px solid var(--mod-border);
  }
  .filters :global(.search) {
    flex: 1;
  }
  .filters :is(button, select) {
    border: none;
    border-left: 1px solid var(--mod-border);
    max-width: 30%;
    min-width: var(--control-height);
    padding-inline: 10px;
  }
  .filters select {
    font-size: 0.8rem;
  }
  .listing {
    overflow: auto;
    overscroll-behavior: contain;
    min-height: 0;
    flex: auto;
    --indent: 22px;
    --inset: 12px;
    --gap: 9px;
    --arrow: 14px;
    --row: 34px;
    --first: calc(var(--inset) + var(--arrow) + var(--gap));
    --fade: 16px;
  }
  table {
    width: 100%;
    table-layout: fixed;
    border-collapse: separate;
    border-spacing: 0;
    font-size: 13px;
    text-align: left;
  }
  th,
  td {
    border-bottom: 1px solid var(--mod-border);
    padding: 0 10px;
    color: var(--mod-muted);
    font-weight: 500;
    font-variant-numeric: tabular-nums;
  }
  th {
    background: var(--mod-card-2);
    font-size: 12px;
    height: 32px;
    font-weight: 700;
  }
  thead th {
    position: sticky;
    top: 0;
    z-index: 1;
  }
  thead th:first-child {
    padding-left: var(--first);
  }
  .size {
    width: 13%;
    text-align: right;
  }
  .date {
    width: 20%;
    padding-left: 24px;
  }
  .status {
    width: 16%;
  }
  .end {
    width: 68px;
    text-align: center;
    padding: 0;
  }
  td:first-child {
    padding: 0;
  }
  .branch td:first-child {
    --start: calc(var(--first) + var(--branch) * var(--indent));
    border-image: linear-gradient(
        to right,
        transparent var(--start),
        var(--mod-border) calc(var(--start) + var(--fade))
      )
      1;
  }
  .category {
    background: var(--mod-card-2);
  }
  .category th {
    height: 26px;
    font-size: 11px;
    text-transform: uppercase;
    letter-spacing: 0.08em;
  }
  .category small {
    font-size: 11px;
    font-weight: 400;
  }
  .status span,
  .category span,
  .end a,
  .pending {
    display: inline-flex;
    align-items: center;
    gap: 7px;
  }
  .category :global(.icon),
  .status :global(.icon),
  .end :global(.icon),
  .arrow :global(.icon) {
    height: 14px;
    width: 14px;
  }
  .record {
    background: var(--mod-card);
    position: relative;
  }
  .directory {
    background: color-mix(in srgb, var(--mod-card-2) 60%, var(--mod-card));
  }
  .record.current {
    background: var(--mod-accent-wash);
    box-shadow: inset 3px 0 var(--mod-accent);
  }
  .record:is(:hover, :focus-within) {
    background: var(--mod-accent-faint);
  }
  .listing button,
  .listing a {
    border: 0;
    background: none;
    min-height: var(--row);
    outline-offset: -2px;
  }
  .node {
    width: 100%;
    text-align: left;
    justify-content: start;
    gap: var(--gap);
    padding: 3px 8px 3px calc(var(--inset) + var(--depth, 0) * var(--indent));
    font-weight: 500;
    white-space: normal;
  }
  .node:enabled::after {
    content: '';
    position: absolute;
    inset: 0;
  }
  .label {
    overflow-wrap: anywhere;
  }
  .directory .node,
  .current .node {
    font-weight: 680;
  }
  .current .node,
  .folder {
    color: var(--mod-accent-text);
  }
  .arrow,
  .folder {
    display: grid;
    place-items: center;
    flex: none;
  }
  .arrow {
    width: var(--arrow);
    color: var(--mod-muted);
  }
  .guide {
    position: absolute;
    inset-block: 0;
    left: calc(var(--inset) + var(--arrow) / 2 + var(--level) * var(--indent));
    width: 1px;
    background: var(--mod-border-hot);
  }
  .guide:not(.last) {
    box-shadow: 0 1px var(--mod-border-hot);
  }
  .guide.last {
    bottom: 50%;
  }
  .guide.elbow::after {
    content: '';
    position: absolute;
    left: 0;
    top: 50%;
    height: 1px;
    width: calc(var(--indent) - 5px);
    background: var(--mod-border-hot);
  }
  .guide.last::after {
    top: 100%;
  }
  .end :is(button, a) {
    width: 100%;
    justify-content: center;
    font-weight: 670;
    font-size: 11px;
    position: relative;
    z-index: 1;
  }
  .end :is(button, a):hover {
    color: var(--mod-accent-text);
    background: var(--mod-accent-surface);
  }
  .saved :global(.icon) {
    color: var(--mod-positive-text);
  }
  .pending {
    color: var(--mod-warning-text);
  }
  .pending::before {
    content: '';
    width: 7px;
    height: 7px;
    background: currentColor;
  }
  mark {
    background: var(--mod-warning-surface);
    color: inherit;
  }
  .summary {
    font-size: 13px;
    align-items: center;
    gap: 12px;
    min-height: var(--control-height);
    padding: 6px 12px;
    border-top: 1px solid var(--mod-border);
    border-bottom: 0;
  }
  p {
    padding: 8px 12px;
  }
  @media (pointer: coarse) {
    .listing {
      --row: 44px;
    }
  }
  @container (max-width:780px) {
    .date,
    .end a span {
      display: none;
    }
    .end {
      width: 44px;
    }
    .listing {
      --indent: 18px;
      --gap: 7px;
    }
    .size {
      width: 18%;
    }
    .status {
      width: 22%;
    }
  }
  @container (max-width:560px) {
    .size,
    .filters button span {
      display: none;
    }
    .status {
      width: 86px;
      padding: 0 3px;
      font-size: 11.5px;
    }
    .status span {
      gap: 4px;
    }
    .listing {
      --indent: 14px;
      --inset: 5px;
      --gap: 5px;
    }
    .filters :is(select, button) {
      padding-inline: 5px;
    }
    .filters {
      flex-wrap: wrap;
    }
    .filters :global(.search) {
      flex-basis: 100%;
      border-bottom: 1px solid var(--mod-border);
    }
    .filters select {
      max-width: none;
      flex: 1;
      border-left: none;
    }
  }
</style>
