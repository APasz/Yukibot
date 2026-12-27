<script lang="ts">
  import FieldError from '../../FieldError.svelte';
  import ErrorToast from '../../notifications/ErrorToast.svelte';
  import { untrack } from 'svelte';
  import Dialog from '../../Dialog.svelte';
  import Icon from '../../Icon.svelte';
  import { quantity } from '../files';
  import {
    clientChanges,
    collectionAction,
    type WorkshopMode,
    type WorkshopState,
    type WorkshopEdit,
  } from './workshop';

  let {
    mode,
    workshop,
    revision,
    blocked,
    stale,
    busy,
    error = $bindable(),
    onclose,
    save,
  }: {
    mode: WorkshopMode;
    workshop: WorkshopState;
    revision: string;
    blocked: boolean;
    stale: boolean;
    busy: boolean;
    error: string;
    onclose: () => void;
    save: (edit: WorkshopEdit) => void;
  } = $props();

  const form = $props.id();
  const collection = $derived(mode === 'collection');
  const list = $derived(mode === 'clients');
  const initial = untrack(() => {
    if (collection) return workshop.collection_id ?? '';
    return list ? workshop.client_content_ids.join('\n') : '';
  });
  let text = $state(initial);
  let invalidPaste = $state(false);
  const reference = $derived(text.trim());
  const changes = $derived(list ? clientChanges(text, workshop.client_content_ids) : undefined);
  const problem = $derived(
    invalidPaste ? 'Paste one Workshop ID or URL at a time.' : changes?.problem,
  );
  const clearing = $derived(!!initial && !reference);
  const unchanged = $derived(changes ? !changes.changed : reference === initial);
  const disabled = $derived(blocked || stale || unchanged || !!problem);
  const title = $derived(
    collection ? collectionAction(workshop) : list ? 'Client IDs' : 'Add Workshop item',
  );

  function update(value: string) {
    text = value;
    error = '';
    invalidPaste = false;
  }

  function pasteReference(event: ClipboardEvent) {
    // Check before the single-line input normalises the clipboard contents.
    if (blocked || stale || !event.clipboardData) return;
    if (/[\r\n\t]/.test(event.clipboardData.getData('text/plain').trim())) {
      event.preventDefault();
      invalidPaste = true;
    }
  }

  function revealNotice(element: HTMLElement) {
    element.scrollIntoView({ block: 'nearest' });
  }

  function submit(event: SubmitEvent) {
    event.preventDefault();
    if (disabled) return;
    if (changes) save({ revision, client_content_ids: changes.ids });
    else if (collection) save({ revision, collection_id: reference || null });
    else save({ revision, item_reference: reference });
  }
</script>

<Dialog {title} {busy} {onclose} expandable flush reserveNotifications>
  <form class="validated-fields" id={form} onsubmit={submit} data-dialog-draft={!unchanged}>
    {#if changes}
      <p>
        List the Workshop items players must download, including required collection items. Use
        spaces, commas or line breaks between IDs.
      </p>
      <div class="caption">
        <label for={form + '-input'}>Client Workshop IDs</label>
        <span role="status">
          {#if !changes.problem}
            {quantity(changes.ids.length, 'item')}
            {#if changes.added}
              · {changes.added} added{/if}
            {#if changes.removed}
              · {changes.removed} removed{/if}
            {#if changes.changed && !changes.added && !changes.removed}
              · Reordered{/if}
          {/if}
        </span>
      </div>
      <textarea
        id={form + '-input'}
        rows="8"
        spellcheck="false"
        placeholder="One ID per line"
        readonly={blocked || stale}
        aria-invalid={!!(problem || error)}
        aria-describedby={problem ? form + '-error' : undefined}
        bind:value={() => text, update}
      ></textarea>
    {:else}
      <p>
        {#if collection}
          The server mounts this collection on its next start. Client downloads are saved
          separately.
        {:else}
          Players will download this item when they join. The server collection stays unchanged.
        {/if}
      </p>
      <div class="caption">
        <label for={form + '-input'}>{collection ? 'Collection' : 'Workshop'} ID or URL</label>
        {#if collection && initial}
          <button
            type="button"
            disabled={blocked || stale}
            onclick={() => update(clearing ? initial : '')}
          >
            {clearing ? 'Restore' : 'Clear'}
          </button>
        {/if}
      </div>
      <input
        id={form + '-input'}
        type="text"
        autocomplete="off"
        spellcheck="false"
        placeholder="Paste an ID or Steam Workshop link"
        readonly={blocked || stale}
        aria-invalid={!!(problem || error)}
        aria-describedby={problem ? form + '-error' : undefined}
        onpaste={pasteReference}
        bind:value={() => text, update}
      />
    {/if}
    {#if stale}
      <div class="notice warning" role="alert" {@attach revealNotice}>
        The catalogue changed. Review the latest Workshop settings before retrying.
      </div>
    {:else if problem}
      <FieldError id={form + '-error'} message={problem} />
    {:else if error}
      <ErrorToast {title} message={error} />
    {:else if clearing}
      <div class="notice warning" role="status" {@attach revealNotice}>
        {collection
          ? 'The server will start without a collection. Existing client downloads will remain.'
          : 'Players will no longer be required to download any Workshop items.'}
      </div>
    {/if}
  </form>
  {#snippet footerActions()}
    <button disabled={busy} onclick={onclose}>Cancel</button>
    <button type="submit" {form} class:primary={!clearing} class:danger={clearing} {disabled}>
      <Icon
        name={busy ? 'spinner' : clearing ? 'unlink' : mode === 'add' ? 'plus' : 'save'}
        spin={busy}
      />
      {clearing
        ? collection
          ? 'Disable collection'
          : 'Clear list'
        : mode === 'add'
          ? 'Add item'
          : 'Save'}
    </button>
  {/snippet}
</Dialog>

<style>
  form {
    display: grid;
    grid-template-columns: minmax(0, 1fr);
    gap: 1px;
    background: var(--mod-border);
    font-size: 0.8rem;
  }
  p,
  .caption {
    margin: 0;
    padding: 10px 12px;
    color: var(--mod-muted);
    background: var(--mod-card);
    line-height: 1.5;
  }
  .caption {
    display: flex;
    flex-wrap: wrap;
    align-items: center;
    justify-content: space-between;
    font-size: 0.76rem;
    gap: 4px 8px;
    padding-block: 0;
    min-height: var(--control-height);
  }
  label {
    color: var(--mod-text);
    font-weight: 650;
  }
  button,
  textarea,
  input {
    border: 0;
    outline-offset: -2px;
  }
  input,
  textarea {
    min-width: 0;
    background: var(--mod-card-2);
  }
  .caption button {
    margin-right: -12px;
    color: var(--mod-accent-text);
    background: transparent;
  }
  textarea {
    font-family: monospace;
    line-height: 1.6;
    resize: vertical;
  }
</style>
