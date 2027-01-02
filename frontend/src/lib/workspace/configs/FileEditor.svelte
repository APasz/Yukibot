<script lang="ts">
  import { usePortalClock } from '../../portal-clock';
  import ToggleRail from '../../ToggleRail.svelte';
  import ErrorToast from '../../notifications/ErrorToast.svelte';
  import type { Language } from '@codemirror/language';
  import Icon from '../../Icon.svelte';
  import Dialog from '../../Dialog.svelte';
  import { bytes } from '../../metrics';
  import type { InstancePath } from '../api';
  import { downloadUrl, type FileAction, type Root } from './catalogue';
  import type { Draft } from './draft.svelte';
  import { formatFor } from './languages';
  import { fontSizes, tabWidths, type EditorPreferences } from './preferences.svelte';
  import FileIcon from './FileIcon.svelte';
  import CodeEditor from './CodeEditor.svelte';
  import Review from './Review.svelte';

  const clock = usePortalClock();
  let {
    active,
    draft,
    root,
    path,
    preferences,
    many,
    writing,
    readOnly,
    canReload,
    canDelete,
    blocked,
    reviewing,
    focused = $bindable(),
    review,
    edit,
    close,
    confirm,
    save,
  }: {
    active: boolean;
    draft: Draft;
    root: Root;
    path: InstancePath;
    preferences: EditorPreferences;
    many: boolean;
    writing: boolean;
    readOnly: boolean;
    canReload: boolean;
    canDelete: boolean;
    blocked: boolean;
    reviewing: boolean;
    focused: boolean;
    review: () => void;
    edit: () => void;
    close: () => void;
    confirm: (kind: FileAction) => void;
    save: () => void;
  } = $props();

  let editor = $state<CodeEditor>();
  let parser = $state.raw<Language | null>(null);
  let position = $state('');
  let menu = $state(false);
  let compare = $state(false);
  let width = $state(0);
  const narrow = $derived(width < 620);
  const doc = $derived(draft.document);
  const entry = $derived(doc?.file);
  const name = $derived(draft.file.path);
  const format = $derived(formatFor(name));
  const download = $derived(
    entry && root.can_download && entry.actions.includes('read')
      ? downloadUrl(path, root, name)
      : undefined,
  );
  const notices = $derived([
    ...new Set(
      [doc?.warning, entry?.write_notice, entry?.disabled.write, entry?.disabled.delete].filter(
        Boolean,
      ),
    ),
  ]);
  const status = $derived.by(() => {
    if (writing) return 'Saving…';
    if (!doc) return 'New file';
    if (draft.pending) return 'Unsaved';
    return readOnly ? 'Read only' : 'No changes';
  });
  $effect(() => {
    if (!active) menu = false;
  });
  const showReview = $derived(!reviewing && draft.pending);
  const prefs = $derived(preferences.value);
  const locked = $derived(writing || readOnly);
  const saveBlocked = $derived(locked || blocked || !draft.changed);
  const fileSize = $derived(entry?.size_bytes);
  function toggleWrap() {
    preferences.update({ wrap: !prefs.wrap });
  }
  function action(kind: FileAction) {
    menu = false;
    confirm(kind);
  }
</script>

{#snippet links()}
  {#if download}
    <a
      href={download}
      download
      data-tooltip={draft.pending ? 'Download saved file without draft edits' : 'Download file'}
      aria-label="Download saved file"><Icon name="download" /><span>Download</span></a
    >
  {/if}
  {#if doc && !reviewing}
    <button
      class="icon-only"
      aria-pressed={compare}
      aria-label="Compare with saved file"
      onclick={() => {
        compare = !compare;
        menu = false;
      }}><Icon name="compare" /><span>Compare</span><ToggleRail checked={compare} /></button
    >
  {/if}
  <button
    class="icon-only"
    aria-label={focused ? 'Exit focus mode' : 'Focus editor'}
    onclick={() => {
      focused = !focused;
      menu = false;
    }}
    ><Icon name={focused ? 'contract' : 'expand'} /><span>{focused ? 'Exit focus' : 'Focus'}</span
    ></button
  >
{/snippet}

<div
  class="editor"
  bind:clientWidth={width}
  style:--code-size={prefs.font + 'px'}
  style:--tab-size={prefs.tabs}
>
  <div class="tools action-group">
    <div class="filename" data-tooltip={root.label + ' / ' + name}>
      {#if root.mode !== 'file'}<small>{root.label}</small><Icon name="right" />{/if}
      <FileIcon path={name} /><strong>{name}</strong>
    </div>
    {#if !reviewing}
      <button aria-label="Find in file" onclick={() => editor?.find()}
        ><Icon name="search" /><span>Find</span></button
      >
      <button aria-label="Wrap lines" aria-pressed={prefs.wrap} onclick={toggleWrap}
        ><Icon name="wrap" /><span>Wrap</span><ToggleRail checked={prefs.wrap} /></button
      >
    {/if}
    {@render links()}
    <button aria-label="File actions" disabled={writing} onclick={() => (menu = true)}
      ><Icon name="more" /></button
    >
  </div>

  {#each notices as note}
    <div class="hint"><Icon name="alert" />{note}</div>
  {/each}
  <div class="pane" hidden={reviewing}>
    <CodeEditor
      bind:this={editor}
      {draft}
      {locked}
      {preferences}
      {format}
      {review}
      bind:parser
      bind:position
      {compare}
      {narrow}
    />
    <div class="tail">
      <span>{format?.name ?? 'Text'}</span>
      {#if fileSize !== undefined}<span data-tooltip="Saved size">{bytes(fileSize)}</span>{/if}
      {#if entry}<span class="modified">Edited {clock().dateTime(entry.modified_at)}</span>{/if}
      <span class="position">{position}</span><span>UTF-8</span>
    </div>
  </div>
  {#if reviewing}
    <Review
      original={draft.original}
      text={draft.text}
      conflict={draft.conflict}
      creating={!draft.document}
      {locked}
      language={parser}
      restore={(row) => {
        editor?.restore(row);
        if (!draft.pending) edit();
      }}
    />
  {/if}
  <div class="bottom action-group">
    <div role="status" class:dirty={draft.pending}><span>{status}</span></div>
    {#if reviewing || !many}
      {#if reviewing}<button disabled={writing} onclick={edit}>Edit</button>{/if}
      {#if !many && showReview}<button disabled={writing} onclick={review}>Review</button>{/if}
      {#if draft.pending}<button disabled={writing} onclick={() => action('discard')}
          ><Icon name="undo" />Discard</button
        >{/if}
      {#if !readOnly}<button class="primary" disabled={saveBlocked} onclick={save}
          ><Icon name={writing ? 'spinner' : 'save'} />{doc ? 'Save' : 'Create'}</button
        >{/if}
    {:else}
      <button disabled={writing} onclick={close}><Icon name="arrow-left" />Files</button>
      {#if !readOnly || draft.pending}<button
          class="primary"
          disabled={writing || !showReview}
          onclick={review}><Icon name="checklist" />Review</button
        >{/if}
    {/if}
  </div>
</div>

{#if menu}
  <Dialog title="File actions" titlePrefix={name} flush onclose={() => (menu = false)}>
    <div class="settings field-grid">
      <label class="field-cell"
        ><span class="field-label">Font size</span><select
          value={prefs.font}
          onchange={(event) => {
            const font = fontSizes[event.currentTarget.selectedIndex];
            if (font) preferences.update({ font });
          }}
        >
          {#each fontSizes as size}<option value={size}>{size} px</option>{/each}
        </select></label
      >
      <label class="field-cell"
        ><span class="field-label">Tab width</span><select
          value={prefs.tabs}
          onchange={(event) => {
            const tabs = tabWidths[event.currentTarget.selectedIndex];
            if (tabs) preferences.update({ tabs });
          }}
        >
          {#each tabWidths as tabs}<option value={tabs}>{tabs} spaces</option>{/each}
        </select></label
      >
      <button aria-pressed={prefs.wrap} onclick={toggleWrap}
        ><Icon name="wrap" />Wrap lines<ToggleRail checked={prefs.wrap} /></button
      >
    </div>
    {#if preferences.warning}<ErrorToast
        title="Editor"
        message={preferences.warning}
        tone="warning"
      />{/if}
    <div class="extra action-group equal-actions">{@render links()}</div>
    {#snippet footerActions()}
      {#if doc}<button disabled={!canReload} onclick={() => action('reload')}
          ><Icon name="refresh" />Reload from disk</button
        >{/if}
      {#if draft.pending}<button disabled={writing} onclick={() => action('discard')}
          ><Icon name="undo" />Discard draft</button
        >{/if}
      {#if canDelete}<button class="danger" disabled={blocked} onclick={() => action('delete')}
          ><Icon name="trash" />Delete file</button
        >{/if}
    {/snippet}
  </Dialog>
{/if}

<style>
  .editor,
  .pane:not([hidden]) {
    display: flex;
    flex-direction: column;
    flex: 1;
    min-height: 0;
  }
  .editor {
    --code-font: 'Fira Code', ui-monospace, monospace;
  }
  .tools,
  .bottom {
    border: 0;
    flex: none;
  }
  .tools {
    border-bottom: 1px solid var(--mod-border);
    flex-wrap: nowrap;
  }
  .tools :is(button, a),
  .bottom button {
    flex: none;
    padding-inline: 12px;
    color: var(--mod-muted);
  }
  .tools :is(button, a):hover,
  .bottom button {
    color: var(--mod-text);
  }
  .tools :is(.icon-only, button:last-child) {
    padding-inline: 0;
    width: var(--control-height);
  }
  .tools .icon-only span {
    display: none;
  }
  .filename,
  .tail,
  .hint,
  .bottom div {
    display: flex;
    align-items: center;
    padding: 6px 12px;
    gap: 9px;
    font-size: 13px;
  }
  .filename,
  .bottom div {
    min-width: 0;
    flex: 1;
    background: var(--mod-card-2);
  }
  .filename :is(small, strong) {
    white-space: nowrap;
    text-overflow: ellipsis;
    overflow: hidden;
    direction: rtl;
    text-align: left;
  }
  .filename small {
    color: var(--mod-muted);
    max-width: 35%;
    direction: ltr;
  }
  .hint {
    background: var(--mod-warning-surface);
    color: var(--mod-warning-text);
    max-height: 20%;
    overflow: auto;
  }
  .tail {
    background: #111;
    color: #aaa;
    border-top: 1px solid #222;
    min-height: 32px;
    font-size: 11.5px;
    font-variant-numeric: tabular-nums;
  }
  .position {
    margin-left: auto;
  }
  .bottom {
    border-top: 1px solid var(--mod-border-hot);
    min-height: 46px;
  }
  .bottom div::before {
    content: '';
    width: 7px;
    height: 7px;
    background: var(--mod-muted);
  }
  .bottom .dirty::before {
    background: var(--mod-warning);
  }
  .settings {
    grid-template-columns: repeat(3, minmax(0, 1fr));
  }
  .settings button {
    white-space: normal;
    border: 0;
    outline-offset: -2px;
  }
  .extra {
    border-width: 1px 0 0;
  }
  @container modal (width < 420px) {
    .settings {
      grid-template-columns: repeat(2, minmax(0, 1fr));
    }
    .settings button {
      grid-column: 1 / -1;
    }
  }
  @container (max-width:780px) {
    .tools :is(a, button) span {
      display: none;
    }
    .tools :is(button, a) {
      width: var(--control-height);
      padding-inline: 0;
    }
  }
  @container (max-width:620px) {
    .tools :is(a, .icon-only),
    .filename small,
    .filename > :global(.icon),
    .modified {
      display: none;
    }
    .bottom button {
      padding-inline: 9px;
    }
  }
  @container (max-width:420px) {
    .bottom button :global(.icon),
    .tail span:last-child {
      display: none;
    }
    .bottom div {
      padding: 4px 7px;
      gap: 5px;
      font-size: 11.5px;
    }
    .bottom button {
      padding-inline: 7px;
    }
  }
</style>
