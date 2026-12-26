<script lang="ts">
  import { untrack } from 'svelte';
  import bookIcon from '../../../../../resources/artwork/minecraft/book.png?url';
  import { api, ApiError, errorMessage } from '../../api';
  import Dialog from '../../Dialog.svelte';
  import Icon from '../../Icon.svelte';
  import { notificationsFor, truncateMessage } from '../../notifications';
  import { resource } from '../../resource.svelte';
  import { recipesPath, type InstancePath } from '../api';
  import { result } from '../requests';
  import Book from './Book.svelte';
  import Details from './Details.svelte';
  import Editor from './Editor.svelte';
  import Inventory from './Inventory.svelte';
  import { provideItemIcons } from './Item.svelte';
  import type { Grid } from './inventory';
  import {
    crafting,
    draftFor,
    fingerprint,
    matchEntry,
    mutation,
    nextSlot,
    normalize,
    parseCell,
    place,
    problem,
    token,
    validId,
    type Cell,
    type Edit,
    type Slot,
    type State,
    type Target,
  } from './model';
  import './recipes.css';

  let {
    path,
    active,
    unavailable,
    userId,
    initialGrid,
  }: {
    path: InstancePath;
    active: boolean;
    unavailable: boolean;
    userId: string;
    initialGrid: Grid;
  } = $props();
  type DialogKind = 'book' | Cell['kind'] | 'discard' | 'review' | 'delete' | 'resolve';
  const center = untrack(() => notificationsFor(userId));
  provideItemIcons(untrack(() => path));
  let current = $state.raw<State>();
  let draft = $state(draftFor());
  let base = $state.raw<{
    revision: string;
    index: number | null;
    id?: string | null;
    fingerprint: string;
  }>();
  let target = $state<Target>('output');
  let dialog = $state<DialogKind>();
  let manualId = $state('');
  let destination = $state<number | null>(null);
  let failure = $state('');
  let writing = $state.raw<Promise<void>>();
  let benchWidth = $state(0);
  let contentHeight = $state(0);
  let drag: { cell: Cell; from?: number } | undefined;

  const dirty = $derived(!!base && fingerprint(draft) !== base.fingerprint);
  const listing = resource(
    'recipe book',
    () => active && !unavailable,
    async (signal) => {
      await untrack(() => writing);
      signal.throwIfAborted();
      const response = await api.GET(recipesPath, { params: { path }, signal });
      signal.throwIfAborted();
      const data = result(response);
      if (current?.revision !== data.revision) close();
      accept(data);
      if (data.can_edit && (dirty || base?.revision === data.revision)) return true;
      const previous =
        base?.revision === data.revision ? base.index : matchEntry(data.book.mutations, base?.id);
      const creating = data.can_edit && base?.index === null;
      select(creating ? null : (previous ?? (data.book.mutations.length ? 0 : null)));
      return true;
    },
  );
  const book = $derived(listing.data ? current : undefined);
  const stale = $derived(!!book && base?.revision !== book.revision);
  const index = $derived(
    stale && book ? matchEntry(book.book.mutations, base?.id) : (base?.index ?? null),
  );
  const selected = $derived(index === null ? undefined : book?.book.mutations[index]);
  const blocked = $derived(
    !active || unavailable || listing.failed || listing.loading || !!writing,
  );
  const editable = $derived(!!book?.can_edit && !blocked && !stale);
  const deletable = $derived(!!book?.can_delete && !!selected && !blocked && !dirty && !stale);
  const issue = $derived(problem(draft));
  const canSave = $derived(editable && dirty && !issue);
  const canReview = $derived(dirty ? canSave : !!selected && !writing && !listing.loading);
  const manualOutput = $derived(dialog === 'item' && target === 'output');
  const normalizedId = $derived(normalize(manualId));
  const manualValue = $derived(dialog === 'tag' ? parseCell(normalizedId).id : normalizedId);
  const manualAction = $derived(
    dialog === 'tag' ? 'Use tag' : manualOutput ? 'Set output' : 'Set ingredient',
  );
  const manualFull = $derived(!manualOutput && typeof target !== 'number' && nextSlot(draft) < 0);
  const manualProblem = $derived(
    manualFull
      ? 'Select a slot to replace in the full grid.'
      : !validId(manualValue)
        ? 'Enter a namespaced ID.'
        : null,
  );
  $effect(() => {
    if (!active) close();
  });

  function close() {
    dialog = undefined;
  }
  function accept(data: State) {
    if (data.app_name !== path.app_name) throw new Error('Unexpected recipe book.');
    current = data;
  }
  function select(i: number | null, keepDraft = false) {
    if (!current) return;
    const entry = i === null ? undefined : current.book.mutations[i];
    if (i !== null && !entry) throw new Error('Unknown recipe.');
    const saved = draftFor(entry);
    base = { index: i, id: entry?.id, revision: current.revision, fingerprint: fingerprint(saved) };
    if (!keepDraft) draft = saved;
    target = draft.output || draft.kind === 'remove' ? null : 'output';
    failure = '';
    close();
  }
  function open(i: number | null) {
    if (dirty) {
      destination = i;
      dialog = 'discard';
    } else select(i);
  }
  function discard() {
    open(index);
  }
  function manual(kind: Cell['kind']) {
    manualId = '';
    dialog = kind;
  }
  function use(cell: Cell, slot: Target = target) {
    if (!editable) return;
    try {
      place(draft, slot, cell);
      target = null;
      failure = '';
    } catch (reason) {
      center.notify({ tone: 'warning', message: truncateMessage(errorMessage(reason)) });
    }
  }
  function enter() {
    if (manualProblem || !editable) return;
    const tag = dialog === 'tag';
    use(
      { kind: tag ? 'tag' : 'item', id: manualValue },
      tag && target === 'output' ? null : target,
    );
    close();
  }
  function start(event: DragEvent, cell: Cell, from?: number) {
    if (!editable || !event.dataTransfer) return;
    drag = { cell, from };
    event.dataTransfer.setData('text/plain', token(cell));
    event.dataTransfer.effectAllowed = from === undefined ? 'copy' : 'copyMove';
  }
  function dragSlot(event: DragEvent, source: Slot) {
    if (source === 'output') start(event, { kind: 'item', id: draft.output });
    else {
      const cell = crafting(draft.kind) ? draft.cells[source] : draft.input;
      if (cell) start(event, cell, source);
    }
  }
  function drop(event: DragEvent, to: Slot) {
    event.preventDefault();
    if (!editable || !drag) return;
    const { cell, from } = drag;
    drag = undefined;
    if (from !== undefined && to !== 'output' && crafting(draft.kind))
      place(draft, from, draft.cells[to] ?? null);
    use(cell, to);
  }

  async function commit(body: Edit) {
    try {
      failure = '';
      const saved = result(await api.POST(recipesPath, { params: { path }, body }));
      accept(saved);
      const last = saved.book.mutations.length - 1;
      select(last < 0 ? null : body.action === 'add' ? last : Math.min(body.index, last));
      center.notify({
        tone: saved.warning ? 'warning' : 'positive',
        message: truncateMessage(
          saved.warning ?? (body.action === 'delete' ? 'Recipe deleted.' : 'Recipe saved.'),
        ),
      });
    } catch (reason) {
      failure = errorMessage(reason);
      close();
      // The node reports a missing or invalid Minecraft alias as HTTP 400.
      if (reason instanceof ApiError && [400, 403, 404, 412].includes(reason.status)) {
        center.notify({ tone: 'warning', message: truncateMessage(failure) });
        void listing.reload();
      }
    }
  }
  async function save() {
    if (!base || stale) return;
    const expected_revision = base.revision;
    let body: Edit;
    if (dialog === 'delete' && deletable && index !== null)
      body = { action: 'delete', index, expected_revision };
    else if (dialog === 'review' && canSave) {
      const edit = mutation(draft);
      body =
        index === null
          ? { action: 'add', mutation: edit, expected_revision }
          : { action: 'replace', mutation: edit, index, expected_revision };
    } else return;
    writing = commit(body);
    await writing;
    writing = undefined;
  }
</script>

<svelte:window
  ondragend={() => (drag = undefined)}
  onbeforeunload={(event) => {
    if (dirty || writing) event.preventDefault();
  }}
/>

{#snippet confirm(label: string, action: () => void, disabled: boolean, danger = false)}
  <div class="action-group confirmation">
    <button disabled={!!writing} onclick={close}>Cancel</button>
    <button class:danger class:primary={!danger} {disabled} onclick={action}>{label}</button>
  </div>
{/snippet}

{#if listing.retry}<button onclick={listing.retry}>Retry recipe book</button>{/if}
{#if book}
  <div class="recipes" bind:clientWidth={benchWidth}>
    {#if book.warning}<div class="notice warning">{book.warning}</div>{/if}
    {#if book.can_delete && !book.can_edit}<div class="notice">
        Link a valid Minecraft username to create or edit recipes.
      </div>{/if}
    {#if stale}<div class="notice warning" role="alert">
        The recipe book changed. Your draft is still here.
        <button disabled={blocked} onclick={() => (dialog = 'resolve')}>Resolve changes</button>
      </div>
    {:else if failure}<div class="notice error" role="alert">{failure}</div>{/if}
    <div class="station">
      <section class="bench" aria-label="Recipe editor">
        <div bind:offsetHeight={contentHeight}>
          <header class="bar">
            <button
              class="book"
              disabled={!!writing || listing.loading}
              onclick={() => (dialog = 'book')}
            >
              <img src={bookIcon} alt="" />Recipe book <small>{book.book.mutations.length}</small>
            </button>
            <button
              aria-label="Refresh recipe book"
              title="Refresh recipe book"
              disabled={!!writing || listing.loading || unavailable}
              onclick={listing.reload}><Icon name="refresh" spin={listing.loading} /></button
            >
            {#if book.can_edit}
              <button disabled={blocked} onclick={() => open(null)}
                ><Icon name="plus" />New recipe</button
              >
            {/if}
          </header>
          {#if selected || book.can_edit}
            <Editor
              bind:draft
              {editable}
              bind:target
              {manual}
              onstart={dragSlot}
              ondropcell={drop}
            />
          {:else}
            <p class="notice">No saved recipes.</p>
          {/if}
        </div>
        {#if issue && dirty}<div class="notice">{issue}</div>{/if}
        <footer class="bar">
          {#if book.can_delete && selected}
            <button
              class="delete"
              aria-label="Delete recipe"
              title="Delete recipe"
              disabled={!deletable}
              onclick={() => (dialog = 'delete')}><Icon name="trash" /></button
            >
          {/if}
          <span class="status">
            {#if writing}Saving…
            {:else if !book.can_edit}{book.can_delete ? 'Delete only' : 'Read only'}
            {:else if dirty}Unsaved
            {:else if selected}<Icon name="check" />Saved
            {:else}New recipe{/if}
          </span>
          {#if dirty || stale}<button disabled={!!writing} onclick={discard}>Discard</button>{/if}
          {#if book.can_edit || selected}
            <button
              class="primary"
              disabled={!canReview}
              title={dirty ? (issue ?? 'Review changes') : 'View recipe'}
              onclick={() => (dialog = 'review')}
              ><Icon name="arrow-right" />{book.can_edit ? 'Review' : 'Details'}</button
            >
          {/if}
        </footer>
      </section>
      <Inventory
        {path}
        {userId}
        {initialGrid}
        {active}
        enabled={active && !unavailable}
        {editable}
        {draft}
        bind:target
        {benchWidth}
        {contentHeight}
        onpick={(id) => use({ kind: 'item', id })}
        onstart={(event, id) => start(event, { kind: 'item', id })}
      />
    </div>

    {#if active && dialog === 'book'}
      <Book snapshot={book} {index} {open} onclose={close} />
    {:else if active && dialog === 'resolve' && stale}
      <Dialog title="Resolve changes" onclose={close}>
        {#if selected}
          <p>
            This is the latest saved recipe. Keeping your draft will let you review it before
            replacing this entry.
          </p>
          <Details entry={selected} />
        {:else}
          {#if base?.index !== null}<p>The original entry can no longer be identified.</p>{/if}
          <p>
            Keep this draft as a new recipe and check the latest book for duplicates before saving.
          </p>
        {/if}
        {#snippet footer()}
          {@render confirm(
            selected ? 'Keep draft' : 'Keep as new',
            () => select(index, true),
            blocked,
          )}
        {/snippet}
      </Dialog>
    {:else if active && dialog === 'discard'}
      <Dialog title="Discard changes?" onclose={close}>
        <p>Your unsaved changes to this recipe will be lost.</p>
        {#snippet footer()}
          {@render confirm('Discard changes', () => select(destination), !!writing, true)}
        {/snippet}
      </Dialog>
    {:else if active && (dialog === 'item' || dialog === 'tag')}
      <Dialog title={manualAction} onclose={close}>
        <label
          >{dialog === 'tag' ? 'Tag ID' : 'Item ID'}
          <input
            bind:value={manualId}
            placeholder={dialog === 'tag' ? 'forge:ingots/iron' : 'minecraft:iron_ingot'}
            onkeydown={(event) => {
              if (event.key === 'Enter') enter();
            }}
          />
        </label>
        {#if (manualFull || manualValue) && manualProblem}<p class="notice error">
            {manualProblem}
          </p>{/if}
        {#snippet footer()}
          {@render confirm(manualAction, enter, !!manualProblem || !editable)}
        {/snippet}
      </Dialog>
    {:else if active && (dialog === 'review' || dialog === 'delete')}
      {@const deleting = dialog === 'delete'}
      {@const changing = !deleting && dirty}
      {@const entry = changing ? mutation(draft) : selected}
      <Dialog
        title={deleting ? 'Delete recipe?' : changing ? 'Review recipe' : 'Saved recipe'}
        busy={!!writing}
        onclose={close}
      >
        {#if entry}<Details {entry} />{/if}
        {#if changing && selected?.id}<p class="notice">
            Keeps the managed ID <code>{selected.id}</code>.
          </p>{/if}
        {#if deleting || changing}<p class="notice">
            Restart Minecraft or run <code>/kubejs reload server_scripts</code> to apply changes.
          </p>{/if}
        {#snippet footer()}
          {#if deleting}
            {@render confirm('Delete recipe', save, !deletable, true)}
          {:else if changing}
            {@render confirm('Save recipe', save, !canSave)}
          {:else}<button class="primary" onclick={close}>Done</button>{/if}
        {/snippet}
      </Dialog>
    {/if}
  </div>
{:else if listing.loading}
  <p class="notice" role="status">Loading recipes…</p>
{/if}

<style>
  .confirmation {
    border-width: 1px 0 0;
    flex-shrink: 0;
  }
  .station {
    display: grid;
    grid-template-columns: clamp(320px, 37.4%, 390px) minmax(0, 1fr);
    background: var(--mod-card);
  }
  .bench {
    display: flex;
    flex-direction: column;
    min-width: 0;
    border-right: var(--rule);
  }
  .book {
    flex: 1;
    justify-content: flex-start;
  }
  .status {
    display: flex;
    gap: 6px;
    align-items: center;
    padding-inline: 10px;
    margin-right: auto;
    color: var(--mod-muted);
    font-size: 0.78rem;
  }
  .status :global(.icon) {
    color: var(--mod-positive);
  }
  .delete:hover:enabled {
    color: var(--mod-negative-text);
  }
  label {
    display: grid;
    gap: 5px;
  }
  @container bench (width < 650px) {
    .station {
      grid-template-columns: 1fr;
    }
    .bench {
      border-right: 0;
      border-bottom: var(--rule);
    }
  }
</style>
