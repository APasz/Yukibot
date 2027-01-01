<script lang="ts">
  import type { SvelteSet } from 'svelte/reactivity';
  import Icon from '../../Icon.svelte';
  import SelectionLabel from '../../SelectionLabel.svelte';
  import { bytes } from '../../metrics';
  import { offered } from '../api';
  import type { CheckSummary, UpdateChecks } from './factorio';
  import {
    operations,
    issueLabel,
    placements,
    policies,
    playerPolicy,
    selectableRow,
    types,
    type CatalogueItem,
    type Row,
    type RowAction,
  } from './catalogue';

  let {
    items,
    checks,
    portal,
    pack,
    exported,
    workshopOnly,
    selection,
    disabled,
    act,
  }: {
    items: readonly CatalogueItem[];
    checks: UpdateChecks | undefined;
    portal: boolean;
    pack: boolean;
    exported: boolean;
    workshopOnly: boolean;
    selection: SvelteSet<string> | null;
    disabled: boolean;
    act: (action: RowAction, row: Row) => void;
  } = $props();
  let expanded = $state<string>();
  const id = $props.id();
  const toggles = ['enable', 'disable'] as const;
  const showPlayer = $derived(pack || workshopOnly || exported);
</script>

{#snippet status(check: CheckSummary | undefined)}
  {#if check && !check.availableVersion}
    <span class="mark" class:off={check.warning} class:muted={check.status === 'current'}>
      {check.label}
      {#if check.warning}<Icon name="alert" />{/if}
    </span>
  {/if}
{/snippet}

{#snippet version(row: Row, check: CheckSummary | undefined)}
  {row.version || '—'}{#if check?.availableVersion}{' '}
    <span class="target" class:off={check.warning}
      >→ {check.availableVersion}
      {#if check.warning}<Icon name="alert" />{/if}
    </span>
  {/if}
{/snippet}

{#snippet properties(row: Row)}
  {#if offered(row, 'update_properties') || offered(row, 'update_description')}
    {@const reason = row.disabled.update_properties ?? row.disabled.update_description}
    <button
      class="properties"
      disabled={disabled || !!reason}
      data-tooltip={reason}
      onclick={() => act('properties', row)}><Icon name="settings" />Properties</button
    >
  {/if}
{/snippet}

<div
  class="table"
  class:portal
  class:exported
  class:players={showPlayer}
  class:workshop={workshopOnly}
  class:selecting={!!selection}
>
  <div class="heading line" aria-hidden="true">
    {#if exported}<span>Order</span>{/if}
    <span class="heading-title">{workshopOnly ? 'Item' : exported ? 'Package' : 'Mod'}</span>
    {#if showPlayer}<span>{pack ? 'Client pack' : 'Players'}</span>{/if}
    {#if !exported}<span class="number">{workshopOnly ? 'Workshop ID' : 'Version'}</span>{/if}
    {#if !exported && !workshopOnly}<span class="number">Size</span>{/if}
  </div>
  {#each items as item, index (item.row.id)}
    {@const { row, title, position, workshop } = item}
    {@const check = checks?.rows.get(row.id)}
    {@const open = !selection && row.id === expanded}
    {@const requirement = showPlayer ? playerPolicy(row) : undefined}
    {@const player = requirement ? policies[requirement] : ''}
    {@const locked =
      exported && !workshop
        ? 'Manual'
        : (row.download_block_label ?? (row.mod_type === 'builtin' ? types.builtin : null))}
    {@const size = bytes(row.size_bytes)}
    {@const file = workshop?.id ?? row.name}
    {#snippet metadata()}
      {@const fields = row.size_bytes === null ? player : player ? size + ' · ' + player : size}
      {#if workshopOnly}
        {#if title !== file && !title.endsWith(' ' + file)}{file} ·
        {/if}
      {:else if row.version || check?.availableVersion}
        {@render version(row, check)}{fields ? ' · ' : ''}
      {/if}
      {fields}
    {/snippet}
    <section class:open class="entry">
      {#if selection}
        <label class="selection-row">
          <input
            type="checkbox"
            aria-label={'Select ' + title}
            disabled={!selectableRow(row)}
            checked={selection.has(row.id)}
            onchange={(event) =>
              event.currentTarget.checked ? selection?.add(row.id) : selection?.delete(row.id)}
          />
          <SelectionLabel text={title}>
            <span class="muted"
              >{@render metadata()}{row.placement !== 'server_enabled'
                ? ' · ' + placements[row.placement]
                : ''}{@render status(check)}</span
            >
          </SelectionLabel>
        </label>
      {:else}
        <div class="line">
          <button
            type="button"
            class="disclosure"
            aria-expanded={open}
            aria-controls={open ? id + '-' + index : undefined}
            onclick={() => (expanded = open ? undefined : row.id)}
          >
            {#if exported}<span>{position}</span>{/if}
            <span class="title">
              <Icon name="chevron-down" />
              <span
                >{title}
                {#if row.placement !== 'server_enabled'}
                  <span class="mark" class:off={row.placement === 'server_disabled'}>
                    <Icon
                      name={row.placement === 'client_only' ? 'monitor' : 'disabled'}
                    />{placements[row.placement]}
                  </span>
                {/if}
                {#if row.notes}<Icon name="document" />{/if}
                {#if item.issues?.length}
                  <span
                    class="mark"
                    class:off={item.issues.some((issue) => issue.status !== 'overridden')}
                  >
                    <Icon name="alert" />Compatibility ({item.issues.length})
                  </span>
                {/if}
                {@render status(check)}
                {#if locked}<span class="compact-reason">{locked}</span>{/if}
                <span class="mobile">{@render metadata()}</span>
              </span>
            </span>
            {#if showPlayer}<span class="column" class:optional={requirement === 'optional'}
                >{player || '—'}</span
              >{/if}
            {#if workshopOnly}<span class="column number">{file}</span>
            {:else if !exported}<span class="column number version"
                >{@render version(row, check)}</span
              >{/if}
            {#if !exported && !workshopOnly}<span class="column number">{size}</span>{/if}
          </button>
          {#if workshop}
            <a
              href={workshop.page.url}
              target="_blank"
              rel="noopener noreferrer"
              class="quick"
              aria-label={'Open ' + title + ' on Steam Workshop'}
              ><span>Workshop</span><Icon name="external" /></a
            >
          {:else if offered(row, 'download')}
            <button
              class="quick"
              type="button"
              disabled={disabled || !!row.disabled.download}
              data-tooltip={row.disabled.download ?? 'Download ' + title}
              aria-label={'Download ' + title}
              onclick={() => act('download', row)}
              ><Icon name="download" /><span>Download</span></button
            >
          {:else if locked}
            <span class="quick blocked" data-tooltip={locked}>
              <span>{locked}</span>
              <Icon name={exported ? 'package' : 'disabled'} />
            </span>
          {/if}
        </div>
      {/if}
      {#if open}
        {@const pages = item.pages}
        {@const showType = !['regular', 'client', 'builtin'].includes(row.mod_type)}
        {@const reasons = new Set(Object.values(row.disabled))}
        <div class="details" id={id + '-' + index}>
          {#each item.issues ?? [] as issue (issue.id)}
            <div class="reason" class:off={issue.status !== 'overridden'}>
              <strong>{issueLabel(issue)}</strong> · {issue.message}
            </div>
          {/each}
          {#if row.description || row.notes}
            <div class="copy">
              {#if row.description}<p>{row.description}</p>{/if}
              {#if row.notes}<p><strong>Notes</strong> · {row.notes}</p>{/if}
            </div>
          {/if}
          <div class="facts">
            {#if file !== title || workshop}
              <span class="file">
                <Icon name={workshop ? 'link' : 'document'} />
                {#if workshop}Workshop ID{:else if exported}Package{/if}
                <code>{file}</code>
              </span>
            {/if}
            {#if showType}
              <span>{types[row.mod_type]}</span>
            {/if}
            {#if workshopOnly && row.version}<span>{row.version}</span>{/if}
            {#each pages as page}
              <a href={page.url} target="_blank" rel="noopener noreferrer"
                >{page.name}<Icon name="external" /></a
              >
            {/each}
            {#if exported}{@render properties(row)}{/if}
          </div>
          {#if offered(row, 'check_update')}
            {@const locked = disabled || !!row.disabled.check_update}
            {#if check?.message}<div class="reason" class:off={check.warning}>
                {check.message}
              </div>{/if}
            <div class="action-group">
              <button disabled={locked} onclick={() => act('versions', row)}
                ><Icon name="history" />Versions</button
              >
              <button disabled={locked} onclick={() => act('check_update', row)}
                ><Icon name="refresh" />Check for updates</button
              >
              {#if check?.review}
                <button class="primary" disabled={locked} onclick={() => act('review', row)}
                  >{check.review}</button
                >
              {/if}
            </div>
          {/if}
          {#if !exported}
            <div class="action-group">
              {@render properties(row)}
              {#if offered(row, 'update_notes')}
                <button
                  class="notes"
                  disabled={disabled || !!row.disabled.update_notes}
                  data-tooltip={row.disabled.update_notes}
                  onclick={() => act('notes', row)}><Icon name="document" />Notes</button
                >
              {/if}
              {#if offered(row, 'update_client_required')}
                <button
                  disabled={disabled || !!row.disabled.update_client_required}
                  data-tooltip={row.disabled.update_client_required}
                  onclick={() => act('requirement', row)}
                  ><Icon name="monitor" />Player requirement</button
                >
              {/if}
              {#each toggles as action}
                {#if offered(row, action)}
                  <button
                    class="toggle"
                    disabled={disabled || !!row.disabled[action]}
                    data-tooltip={row.disabled[action]}
                    onclick={() => act(action, row)}
                  >
                    <Icon name={action === 'enable' ? 'check' : 'disabled'} />{operations[action]}
                  </button>
                {/if}
              {/each}
              {#if offered(row, 'delete')}
                <button
                  class="small danger"
                  disabled={disabled || !!row.disabled.delete}
                  aria-label={row.source === 'steam_workshop'
                    ? 'Remove ' + title + ' from client downloads'
                    : 'Delete ' + title}
                  data-tooltip={row.disabled.delete ??
                    (row.source === 'steam_workshop' ? 'Remove from client downloads' : 'Delete')}
                  onclick={() => act('delete', row)}><Icon name="trash" /></button
                >
              {/if}
            </div>
          {/if}
          {#each reasons as reason}<div class="reason">
              {reason}
            </div>{/each}
          {#if !row.description && !row.notes && file === title && !workshop && !pages.length && !showType && !reasons.size && row.actions.every((action) => action === 'download')}
            <div class="reason">No description or page links.</div>
          {/if}
        </div>
      {/if}
    </section>
  {/each}
</div>

<style>
  .table {
    --target: clamp(116px, 15cqi, 148px);
    --numeric: var(--version-width, clamp(86px, 12cqi, 120px)) 82px;
    --row: 36px;
    --columns: minmax(0, 1fr) var(--numeric) var(--target);
    font-size: 0.8rem;
  }
  .portal {
    --version-width: clamp(116px, 15cqi, 160px);
  }
  .players {
    --columns: minmax(0, 1fr) 106px var(--numeric) var(--target);
  }
  .workshop {
    --columns: minmax(0, 1fr) 98px 21ch var(--target);
    font-variant-numeric: tabular-nums;
  }
  .exported {
    --columns: 48px minmax(0, 1fr) 95px var(--target);
  }
  .entry {
    scroll-margin-block: calc(var(--panel-scroll-margin) + var(--bar-height)) 70px;
    border-top: 1px solid var(--mod-border);
  }
  @media screen {
    /* Remembered heights go stale when switching layouts or resizing the viewport. */
    .entry:not(.open) {
      content-visibility: auto;
      contain-intrinsic-block-size: var(--row);
    }
    .table.selecting {
      /* Estimate two lines of text plus padding, respecting the minimum touch target. */
      --row: max(var(--control-height), 3rem);
    }
  }
  .line {
    display: grid;
    grid-template-columns: var(--columns);
    align-items: stretch;
    gap: 14px;
    padding-left: 10px;
    position: relative;
    color: var(--mod-muted);
  }
  .heading {
    font-size: 0.76rem;
    font-weight: 650;
    background: var(--mod-card-2);
    padding-block: 8px;
  }
  .heading-title {
    padding-left: 24px;
  }
  .number {
    text-align: right;
  }
  button,
  a {
    outline-offset: -2px;
  }
  .disclosure {
    display: grid;
    grid-template-columns: subgrid;
    grid-column: 1/-2;
    gap: inherit;
    padding: 5px 0;
    font-weight: 500;
    color: inherit;
    background: transparent;
    border: 0;
    text-align: left;
    white-space: normal;
    line-height: 1.4;
    min-height: var(--row);
  }
  .disclosure::before {
    content: '';
    position: absolute;
    inset: 0;
  }
  .disclosure:hover:enabled {
    background: transparent;
  }
  .title {
    display: flex;
    align-items: center;
    gap: 8px;
    font-weight: 670;
    color: var(--mod-text);
  }
  .title > :global(svg) {
    transform: rotate(-90deg);
    color: var(--mod-muted);
  }
  .open .title > :global(svg) {
    transform: none;
    color: inherit;
  }
  .title > span,
  .column,
  .file,
  code {
    min-width: 0;
    overflow-wrap: anywhere;
  }
  .line:has(.disclosure:hover),
  .open .line {
    background: var(--mod-accent-wash);
  }
  .open {
    position: relative;
  }
  .open::after {
    content: '';
    position: absolute;
    inset: 0 auto 0 0;
    width: 3px;
    background: var(--mod-accent);
    pointer-events: none;
  }
  .open .title {
    color: var(--mod-accent-text);
  }
  .version {
    color: var(--mod-text);
    opacity: 0.85;
  }
  .optional,
  .target,
  .mark {
    color: var(--mod-info);
  }
  .target {
    display: inline-flex;
    align-items: center;
    gap: 4px;
    font-weight: 670;
  }
  .mark {
    display: inline-flex;
    align-items: center;
    gap: 4px;
    margin-left: 6px;
    font-size: 0.72rem;
  }
  .mark.muted {
    color: var(--mod-muted);
  }
  .off {
    color: var(--mod-warning);
  }
  .compact-reason,
  .blocked :global(svg),
  .mobile,
  .selecting .heading,
  .action-group:empty,
  .facts:empty {
    display: none;
  }
  .quick {
    display: flex;
    align-items: center;
    justify-content: center;
    gap: 7px;
    position: relative;
    font-size: 0.76rem;
    font-weight: 630;
    min-height: var(--row);
    padding: 0 4px;
    color: var(--mod-text);
    background: transparent;
    border: 0;
    border-left: 1px solid var(--mod-border);
  }
  .quick.blocked {
    color: var(--mod-muted);
    text-align: center;
    font-weight: 500;
  }
  a.quick,
  .facts a,
  .facts button {
    color: var(--mod-accent-text);
  }
  .open .quick:not(.blocked),
  .quick:not(.blocked):hover,
  .facts a:hover {
    background: var(--mod-accent-surface);
    color: var(--mod-accent-text);
  }
  .details {
    background: var(--mod-card-2);
  }
  .copy,
  .facts,
  .reason,
  .action-group {
    border: 0;
    border-top: 1px solid var(--mod-border);
  }
  .copy,
  .reason {
    padding: 11px 14px 11px 34px;
  }
  .copy p {
    margin: 0;
    white-space: pre-wrap;
  }
  .copy p + p {
    margin-top: 8px;
  }
  .reason {
    color: var(--mod-muted);
    font-size: 0.76rem;
  }
  .reason.off {
    color: var(--mod-warning);
  }
  .facts {
    display: flex;
    flex-wrap: wrap;
    align-items: stretch;
    gap: 1px;
    background: var(--mod-border);
  }
  .facts > * {
    display: flex;
    gap: 7px;
    align-items: center;
    justify-content: center;
    padding: 6px 9px;
    min-height: var(--row);
    background: var(--mod-card-2);
    border: 0;
    font-size: 0.76rem;
    min-width: 0;
    flex: 1 1 var(--target);
  }
  .facts a {
    font-weight: 650;
  }
  .facts:has(.file) > :not(.file) {
    flex-grow: 0;
  }
  .facts .file {
    flex: 6 1 35%;
    justify-content: start;
    padding-left: 34px;
  }
  .file code {
    overflow-wrap: anywhere;
  }
  .action-group {
    background: var(--mod-card);
  }
  .action-group button.properties {
    flex: 3 1 0;
  }
  .action-group button.notes {
    flex: 2 1 0;
  }
  .action-group button.toggle {
    flex: 1.4 1 0;
  }
  .action-group button.small {
    flex: 0 0 46px;
    padding: 0;
  }
  .selection-row {
    padding-inline: 12px;
  }
  @container mods (width <= 760px) {
    .table {
      --target: 112px;
      --numeric: var(--version-width, 80px) 76px;
    }
    .line {
      gap: 8px;
    }
    .players:where(:not(.workshop, .exported)) {
      --columns: minmax(0, 1fr) 84px var(--numeric) var(--target);
    }
  }
  @container mods (width <= 640px) {
    .table {
      --target: 50px;
      --row: 44px;
    }
    .compact-reason {
      margin-left: 6px;
      font-size: 0.72rem;
      color: var(--mod-muted);
    }
    .compact-reason,
    .blocked :global(svg) {
      display: inline;
    }
    .quick span {
      display: none;
    }
    .facts:has(.file) > :not(.file) {
      flex-grow: 1;
    }
    .facts .file:has(+ a) {
      flex-basis: 100%;
    }
    .action-group button {
      padding-inline: 4px;
      min-height: 44px;
    }
    .action-group button.small {
      flex-basis: 44px;
    }
  }
  @media (pointer: coarse) {
    .table {
      --row: 44px;
    }
  }
  @container mods (width <= 540px) {
    .table {
      --row: 52px;
    }
    .table:not(.exported) {
      --columns: minmax(0, 1fr) var(--target);
    }
    .table.exported {
      --columns: 24px minmax(0, 1fr) var(--target);
    }
    .heading,
    .column {
      display: none;
    }
    .disclosure {
      padding-block: 8px;
    }
    .title {
      gap: 6px;
    }
    .mobile {
      display: block;
      font-size: 0.74rem;
      color: var(--mod-muted);
      font-weight: 460;
      margin-top: 2px;
    }
    .copy,
    .reason,
    .facts .file {
      padding-inline: 13px;
    }
    .facts .file,
    .facts button {
      flex-basis: auto;
    }
    .exported .facts .file {
      flex-basis: 140px;
      flex-wrap: wrap;
    }
    .facts a {
      flex-basis: 100px;
    }
    .action-group button.properties {
      flex: 1.45 1 0;
    }
    .action-group button.notes {
      flex: 1 1 0;
    }
    .action-group button.toggle {
      flex: 0 0 68px;
    }
    .action-group button:not(.small) :global(svg) {
      display: none;
    }
    .entry:first-of-type {
      border-top: 0;
    }
  }
</style>
