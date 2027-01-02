<script lang="ts">
  import ChoiceLatch from './lib/ChoiceLatch.svelte';
  import EdgeLatch from './lib/EdgeLatch.svelte';
  import { timeFormatChoice } from './lib/user-settings';
  import { getAbortSignal } from 'svelte';
  import { chatHistoryLimit } from './generated/chat-history-limit';
  import AppShell from './lib/AppShell.svelte';
  import PreviewHeader from './lib/PreviewHeader.svelte';
  import ChatEventInspector from './lib/ChatEventInspector.svelte';
  import ChatSampleEditor from './lib/ChatSampleEditor.svelte';
  import { defaultDateTime } from './generated/date-time';
  import ChatTimeline from './lib/ChatTimeline.svelte';
  import ChatViewport from './lib/ChatViewport.svelte';
  import { api, ApiError, errorMessage, readSignal, validatedData } from './lib/api';
  import { appIconScopes, appIconSource, type AppIconScope } from './lib/app-icons';
  import { pause } from './lib/async';
  import {
    emptyPreview,
    newEntry,
    previewEvents,
    renderPlan,
    sampleFor,
    type Entry,
  } from './lib/chat-preview';
  import { catalogue, edgeCases, scenarios, type Scenario } from './lib/chat-scenarios';
  import { redirectToSignIn } from './lib/signin';

  // Render and Undo share snapshots. Editing a field only copies its own event.
  class Draft {
    value: Entry;
    snapshot = $derived.by(() => $state.snapshot(this.value));

    constructor(entry: Entry) {
      this.value = $state(entry);
    }
  }

  const today = new Date();
  const debounceMs = 250;
  const undoLimit = 50;
  let drafts = $state([new Draft(newEntry())]);
  const entries = $derived(drafts.map((draft) => draft.snapshot));
  let index = $state(0);
  let startTime = $state(today.toTimeString().slice(0, 8));
  let scenario = $state<Scenario>('Minecraft');
  let iconScope = $state<AppIconScope | null>('minecraft');
  let groupMessages = $state(true);
  let use24Hour = $state<boolean>(defaultDateTime.use_24_hour_time);
  let history = $state.raw<{ entries: readonly Entry[]; index: number; startTime: string }[]>([]);
  let editing: EventTarget | null = null;
  let rendered = $state.raw(emptyPreview);
  let pending = $state(true);
  let denied = $state(false);
  let failure = $state.raw<unknown>();
  let offset = $state(0);
  let retry = $state(0);
  let current = $derived(drafts[index]?.value);
  const messages = $derived(rendered.results.map(({ message }) => message));
  const result = $derived(rendered.results.find(({ message }) => message.id === current?.id));
  const remaining = $derived(chatHistoryLimit - drafts.length);
  const preset = $derived(catalogue[scenario]);
  const invalid = $derived(
    failure instanceof RangeError || (failure instanceof ApiError && failure.status === 422),
  );
  const problem = $derived.by(() => {
    if (!failure) return;
    if (!(failure instanceof ApiError) || !failure.issues.length) return errorMessage(failure);
    return failure.issues
      .map(({ path, message }) => {
        const field = path.at(-1);
        const position = path.find((part) => typeof part === 'number');
        const prefix = position === undefined ? '' : 'Event ' + (position + offset + 1) + ' — ';
        if (field === 'author_color')
          return prefix + 'Use a colour such as #ac91ff or clear the author colour.';
        if (typeof field !== 'string') return prefix + message;
        const label = field.replaceAll('_', ' ');
        return prefix + label.charAt(0).toUpperCase() + label.slice(1) + ' — ' + message;
      })
      .join(' ');
  });

  function checkpoint() {
    history = [...history.slice(1 - undoLimit), { entries, index, startTime }];
    editing = null;
  }

  // Capture the old value before Svelte's bindings run. One visit to a text field is one edit.
  function beforeEdit({ target }: Event) {
    if (editing === target) return;
    checkpoint();
    if (
      target instanceof HTMLTextAreaElement ||
      (target instanceof HTMLInputElement && target.type !== 'checkbox')
    )
      editing = target;
  }

  function undo() {
    const previous = history.at(-1);
    if (!previous) return;
    history = history.slice(0, -1);
    editing = null;
    drafts = previous.entries.map((entry) => new Draft(entry));
    index = previous.index;
    startTime = previous.startTime;
  }

  function select(id: string) {
    const position = entries.findIndex((entry) => entry.id === id);
    if (position >= 0) index = position;
  }

  function insert(samples: Entry[], position = entries.length) {
    if (samples.length > remaining) return;
    checkpoint();
    drafts.splice(position, 0, ...samples.map((entry) => new Draft(entry)));
    index = position;
  }

  function duplicate() {
    const entry = entries[index];
    if (entry) insert([newEntry(entry)], index + 1);
  }

  function move(step: -1 | 1) {
    const draft = drafts[index];
    if (!draft || !drafts[index + step]) return;
    checkpoint();
    drafts.splice(index, 1);
    index += step;
    drafts.splice(index, 0, draft);
  }

  function remove() {
    checkpoint();
    drafts.splice(index, 1);
    index = Math.max(0, Math.min(index, drafts.length - 1));
  }

  function clear() {
    checkpoint();
    drafts = [];
    index = 0;
  }

  function reset() {
    if (!current) return;
    checkpoint();
    current.sample = sampleFor(current.preset);
  }

  async function render(snapshot: readonly Entry[], time: string, signal: AbortSignal) {
    pending = true;
    failure = undefined;
    try {
      if (!snapshot.length) {
        rendered = emptyPreview;
        return;
      }
      await pause(debounceMs, signal);
      if (signal.aborted) return;
      const start = new Date(today);
      const [hours, minutes, seconds = 0] = time.split(':').map(Number);
      if (hours === undefined || minutes === undefined)
        throw new RangeError('Enter a start time for event 1.');
      start.setHours(hours, minutes, seconds, 0);
      const events = previewEvents(snapshot, start.getTime() / 1000);
      const plan = renderPlan(events, rendered);
      offset = plan.offset;
      if (!plan.batch.length) {
        rendered = plan.merge([]);
        return;
      }
      const reply = await api.POST('/api/dev/chat', {
        body: { events: plan.batch },
        signal: readSignal(signal),
      });
      if (signal.aborted) return;
      if (reply.response.ok || reply.response.status === 422) denied = false;
      rendered = plan.merge(validatedData(reply));
    } catch (cause) {
      if (signal.aborted) return;
      if (cause instanceof ApiError && [401, 403, 404].includes(cause.status)) {
        denied = true;
        rendered = emptyPreview;
        history = [];
        if (cause.status === 401) redirectToSignIn();
      }
      failure = cause;
    } finally {
      if (!signal.aborted) pending = false;
    }
  }

  $effect(() => {
    retry;
    void render(entries, startTime, getAbortSignal());
  });
</script>

{#snippet feedback()}
  {#if problem}
    <div role="alert" class="notice warning">
      {problem}
      {#if failure && messages.length}Showing the last valid timeline.{/if}
      {#if failure && !invalid}<button onclick={() => retry++}>Retry</button>{/if}
    </div>
  {/if}
{/snippet}

<AppShell identity={null}>
  <PreviewHeader
    title="Chat preview"
    description="Select a message to edit it. Changes stay on this page and never reach the chat relay."
  />
  {#if denied}
    {#if pending}<p role="status">Checking access…</p>{/if}
    {@render feedback()}
  {:else}
    <section class="panel toolbar" aria-label="Conversation">
      <select aria-label="Scenario" bind:value={scenario}>
        <optgroup label="Conversations">
          {#each Object.keys(scenarios) as name}<option>{name}</option>{/each}
        </optgroup>
        <optgroup label="Edge cases">
          {#each Object.keys(edgeCases) as name}<option>{name}</option>{/each}
        </optgroup>
      </select>
      <div class="action-group">
        <button
          class="primary"
          disabled={preset.length > remaining}
          onclick={() => insert(preset.map(newEntry))}>Append scenario (+{preset.length})</button
        >
        <button disabled={!remaining} onclick={() => insert([newEntry()])}>Add event</button>
        <button disabled={!history.length} onclick={undo}>Undo</button>
        <button disabled={!entries.length} onclick={clear}>Clear timeline</button>
      </div>
      {#if remaining < preset.length}
        <p class="notice">Only {remaining} of {chatHistoryLimit} event slots available.</p>
      {/if}
    </section>
    <div class="studio">
      <section class="panel" aria-label="Sample editor">
        <div class="panel-heading">
          <h2>Sample</h2>
          <button disabled={!current} onclick={reset}>Reset sample</button>
        </div>
        {#if current}
          <div class="selection">
            <select aria-label="Selected event" bind:value={index}>
              {#each drafts as { value: entry }, position (entry.id)}
                <option value={position}
                  >{position + 1}. {entry.preset} · {entry.sample.author}</option
                >
              {/each}
            </select>
            <div class="action-group">
              <button disabled={!index} onclick={() => move(-1)}>Move up</button>
              <button disabled={index === entries.length - 1} onclick={() => move(1)}
                >Move down</button
              >
              <button disabled={!remaining} onclick={duplicate}>Duplicate</button>
              <button class="danger" onclick={remove}>Delete</button>
            </div>
          </div>
          <div oninputcapture={beforeEdit} onfocusout={() => (editing = null)}>
            <ChatSampleEditor bind:entry={current} first={index === 0} bind:startTime />
          </div>
        {:else}
          <p class="notice">Add an event or append a scenario to begin.</p>
        {/if}
      </section>

      <section class="panel results" aria-label="Preview" aria-busy={pending}>
        <div class="panel-heading">
          <h2>Timeline <small>{entries.length} / {chatHistoryLimit}</small></h2>
          <label class="icon-picker">
            Game icon
            <select bind:value={iconScope}>
              <option value={null}>None</option>
              {#each appIconScopes as scope}<option value={scope}>{scope}</option>{/each}
            </select>
          </label>
          <EdgeLatch label="Group messages" bind:checked={groupMessages} />
          <ChoiceLatch {...timeFormatChoice} bind:checked={use24Hour} />
        </div>
        <ChatViewport>
          <ChatTimeline
            {messages}
            gameIcon={iconScope ? appIconSource(iconScope) : null}
            preferences={{ ...defaultDateTime, use_24_hour_time: use24Hour }}
            {groupMessages}
            onselect={select}
            selectedId={current?.id}
          />
        </ChatViewport>
        {@render feedback()}
        <ChatEventInspector {result} {groupMessages} />
      </section>
    </div>
  {/if}
</AppShell>

<style>
  .studio {
    display: grid;
    grid-template-columns: minmax(20rem, 2fr) minmax(0, 3fr);
    align-items: start;
    gap: var(--layout-gap);
  }
  .panel {
    padding: 0;
  }
  .toolbar {
    display: flex;
    flex-wrap: wrap;
    gap: 0.6rem;
    padding: 0.65rem;
  }
  .toolbar > * {
    flex: 1 1 auto;
  }
  .toolbar select {
    flex-basis: 16rem;
  }
  .panel-heading {
    align-items: center;
    margin: 0;
  }
  h2 small {
    margin-left: 0.5rem;
    color: var(--mod-muted);
    font-weight: 400;
  }
  .icon-picker {
    display: flex;
    align-items: center;
    gap: 0.5rem;
    padding-inline: 0.85rem;
    font-size: 0.8rem;
    white-space: nowrap;
  }
  .panel-heading :global(.latch) {
    flex-grow: 1;
    align-self: stretch;
  }
  .panel-heading :global(label.latch) {
    padding-inline: 0.85rem;
  }
  .selection {
    padding: 1rem 1rem 0;
  }
  .selection select {
    width: 100%;
  }
  .results {
    position: sticky;
    top: 1rem;
  }
  .notice {
    padding: 0.75rem;
    overflow-wrap: anywhere;
  }
  @media (max-width: 820px) {
    .studio {
      grid-template-columns: minmax(0, 1fr);
    }
    .results {
      grid-row: 1;
      position: static;
    }
  }
  @media (max-width: 480px) {
    .results .panel-heading > h2 {
      flex-basis: 100%;
      padding-bottom: 0;
    }
  }
</style>
