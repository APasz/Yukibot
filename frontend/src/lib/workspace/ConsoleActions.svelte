<script lang="ts">
  import { onDestroy, tick } from 'svelte';
  import { SvelteMap } from 'svelte/reactivity';
  import { api, errorMessage, sessionExpired, validatedData } from '../api';
  import { redirectToSignIn } from '../signin';
  import Dialog from '../Dialog.svelte';
  import Icon from '../Icon.svelte';
  import { consolePath, validationMessages, type InstancePath } from './api';
  import { recall, type Cursor, type Action, type FeedEntry } from './console';
  import ConsolePicker from './ConsolePicker.svelte';
  import type { ConsolePreferences } from './console-preferences.svelte';
  import type { Runtime } from './model';

  let {
    path,
    runtime,
    active,
    disabled,
    prefs,
    actions,
    append,
  }: {
    path: InstancePath;
    runtime: Runtime;
    active: boolean;
    disabled: boolean;
    prefs: ConsolePreferences;
    actions: Action[];
    append: (kind: 'command' | 'reply', text: string, tone?: FeedEntry['tone']) => void;
  } = $props();

  const listId = $props.id();
  const drafts = new SvelteMap<string, string>();
  let selected = $state('');
  const action = $derived(
    actions.find((item) => item.key === selected) ??
      actions.find((item) => item.can_run && item.parameter && !item.hints.confirm) ??
      actions.find((item) => item.can_run) ??
      actions[0],
  );
  const parameter = $derived(action?.parameter);
  const value = $derived(action ? (drafts.get(action.key) ?? '') : '');
  const recent = $derived(
    prefs.data.history.filter((item) => item.key === action?.key).map((item) => item.value),
  );
  const pinned = $derived(actions.filter((item) => item.can_run && prefs.isPinned(item)));
  let input = $state<HTMLInputElement | HTMLTextAreaElement>();
  let preset = $state<HTMLSelectElement>();
  let cursor: Cursor | undefined;
  let pending = $state(false);
  const runLabel = $derived(pending ? 'Running…' : 'Run');
  let picker = $state<'history' | 'actions'>();
  type Submission = { action: Action; value: string };
  let confirmation = $state.raw<Submission>();
  let feedback = $state<{ label: string; success: boolean }>();
  let alive = true;
  onDestroy(() => {
    alive = false;
  });

  function reason(item: Action) {
    if (!item.can_run) return 'Requires ' + item.power_level_label + ' access.';
    if (item.requires_running && !runtime.console_ready) return 'Requires a running server.';
    return '';
  }
  function shortcutTitle(item: Action) {
    const verb = item.parameter ? 'Edit' : item.hints.confirm ? 'Review' : 'Run now';
    return reason(item) || verb + ' · ' + item.description;
  }
  function ready(item: Action) {
    return active && !disabled && !pending && !reason(item);
  }
  const canRun = $derived(!!action && ready(action) && (!parameter || !!value.trim()));
  $effect(() => {
    if (!active) picker = undefined;
    if (confirmation && (!ready(confirmation.action) || !actions.includes(confirmation.action)))
      confirmation = undefined;
  });

  function edit(next: string) {
    feedback = undefined;
    cursor = undefined;
    if (action) drafts.set(action.key, next);
  }
  async function choose(item: Action, previous?: string) {
    picker = undefined;
    cursor = undefined;
    selected = item.key;
    feedback = undefined;
    if (previous !== undefined) drafts.set(item.key, previous);
    await tick();
    (input ?? preset)?.focus({ preventScroll: true });
  }

  async function keydown(
    event: KeyboardEvent & { currentTarget: HTMLInputElement | HTMLTextAreaElement },
  ) {
    if (event.isComposing || event.repeat || event.altKey || event.shiftKey) return;
    if (event.key === 'Enter' && (!parameter?.multiline || event.ctrlKey || event.metaKey)) {
      event.preventDefault();
      submit();
      return;
    }
    if ((event.key !== 'ArrowUp' && event.key !== 'ArrowDown') || event.ctrlKey || event.metaKey)
      return;
    const field = event.currentTarget;
    // Let the native player suggestion list own the arrow keys while typing a name.
    if (field instanceof HTMLInputElement && field.list?.options.length && field.value && !cursor)
      return;
    const next = recall(field, recent, event.key, cursor);
    if (!next) return;
    event.preventDefault();
    edit(next.value);
    cursor = next.cursor;
    const caret = parameter?.multiline && event.key === 'ArrowUp' ? 0 : next.value.length;
    await tick();
    field.setSelectionRange(caret, caret);
  }

  function submit(item = action) {
    if (!item || !ready(item) || confirmation) return;
    const raw = item.parameter ? (drafts.get(item.key) ?? '').trim() : '';
    if (item.parameter && !raw) return;
    const request = { action: item, value: raw };
    if (item.hints.confirm) confirmation = request;
    else void run(request);
  }

  async function run(request: Submission) {
    confirmation = undefined;
    const { action: item, value: raw } = request;
    if (!ready(item) || !actions.includes(item)) return;
    const remember = item.parameter?.allows_text_input && prefs.records(item);
    pending = true;
    feedback = undefined;
    append('command', item.label + (raw ? ' · ' + raw : ''));
    try {
      const reply = validatedData(
        await api.POST(consolePath, {
          params: { path },
          body: { action_key: item.key, value: raw || null },
        }),
        validationMessages,
      );
      if (!alive) return;
      if (remember) prefs.remember(item, raw);
      const outcome = reply.success ? 'Success' : 'Error';
      const label = [reply.source_label, outcome, reply.summary !== outcome && reply.summary]
        .filter(Boolean)
        .join(' · ');
      append(
        'reply',
        label + (reply.text ? '\n' + reply.text : ''),
        reply.success ? 'success' : 'error',
      );
      feedback = { label: item.label, success: reply.success };
    } catch (error) {
      if (sessionExpired(error)) redirectToSignIn();
      if (!alive) return;
      append('reply', item.label + ' · ' + errorMessage(error), 'error');
      feedback = { label: item.label, success: false };
    } finally {
      pending = false;
      await tick();
      if (alive && active && item.parameter) input?.focus({ preventScroll: true });
    }
  }
</script>

<section aria-label="Console actions">
  {#if action}
    <div class="action-group quick">
      {#each pinned as item (item.key)}
        <button
          disabled={pending || (!item.parameter && !ready(item))}
          title={shortcutTitle(item)}
          aria-current={item === action ? 'true' : undefined}
          class:review={item.hints.confirm}
          class:editor={!!item.parameter}
          onclick={() => (item.parameter ? choose(item) : submit(item))}
        >
          <Icon
            name={item.parameter ? item.hints.icon : item.hints.confirm ? 'alert' : 'play'}
          />{item.label}
        </button>
      {/each}
    </div>
    <button
      class="browse"
      aria-haspopup="dialog"
      aria-label="All actions"
      title="All actions"
      disabled={pending}
      onclick={() => (picker = 'actions')}
    >
      <Icon name="grid" /><span>All actions</span>
    </button>
    <div class="composer">
      <button
        class="select"
        aria-haspopup="dialog"
        aria-label={'Choose action, ' + action.label}
        disabled={pending}
        onclick={() => (picker = 'actions')}
      >
        <span class="field-label">Action</span>
        <span class="choice"
          ><Icon name={action.hints.icon} />{action.label}<Icon name="chevron-down" /></span
        >
      </button>
      {#if parameter?.choices.length}
        {@const label = parameter.allows_text_input ? 'Preset' : parameter.label}
        <label class="field-cell" class:compact={parameter.allows_text_input}>
          <span class="field-label">{label}</span>
          <select
            bind:this={preset}
            aria-label={label}
            value={parameter.choices.some((choice) => choice.raw_value === value) ? value : ''}
            disabled={pending || !action.can_run}
            onchange={(event) => edit(event.currentTarget.value)}
          >
            <option value="">{parameter.allows_text_input ? 'Custom' : 'Choose…'}</option>
            {#each parameter.choices as choice}<option value={choice.raw_value}
                >{choice.label}</option
              >{/each}
          </select>
        </label>
      {/if}
      {#if parameter?.allows_text_input}
        {@const placeholder = 'Enter ' + parameter.label.toLowerCase() + '…'}
        <label class="field-cell text-field">
          <span class="field-heading">
            <span class="field-label">{parameter.label}</span>
            <span class="field-note"
              >{parameter.multiline ? 'Ctrl / Cmd + Enter' : 'Enter'} to {action.hints.confirm
                ? 'review'
                : 'run'}
              {recent.length ? ' · ↑ ↓ history' : ''}</span
            >
          </span>
          {#if parameter.multiline}
            <textarea
              bind:this={input}
              aria-label={parameter.label}
              rows="1"
              {value}
              {placeholder}
              disabled={pending || !action.can_run}
              maxlength={parameter.max_length}
              spellcheck="false"
              oninput={(event) => edit(event.currentTarget.value)}
              onkeydown={keydown}
            ></textarea>
          {:else}
            <input
              bind:this={input}
              aria-label={parameter.label}
              {value}
              {placeholder}
              disabled={pending || !action.can_run}
              maxlength={parameter.max_length}
              spellcheck="false"
              autocomplete="off"
              inputmode={parameter.value_type_name === 'int' ? 'numeric' : 'text'}
              list={action.hints.player_suffix != null ? listId : undefined}
              oninput={(event) => edit(event.currentTarget.value)}
              onkeydown={keydown}
            />
            {#if action.hints.player_suffix != null}
              <datalist id={listId}>
                {#each runtime.players as player}<option value={player + action.hints.player_suffix}
                    >{player}</option
                  >{/each}
              </datalist>
            {/if}
          {/if}
        </label>
      {:else if !parameter}
        <span class="description">{action.description}</span>
      {/if}
    </div>
    <button
      class="primary"
      aria-label={runLabel}
      aria-busy={pending}
      aria-haspopup={action.hints.confirm ? 'dialog' : undefined}
      disabled={!canRun}
      onclick={() => submit()}
    >
      <Icon name={pending ? 'spinner' : 'terminal'} /><span>{runLabel}</span>
    </button>
    <div class="hint muted">
      <span
        >{reason(action) ||
          parameter?.description ||
          (parameter ? action.description : action.power_level_label + ' access')}</span
      >
      {#if feedback}
        <span role="status" class:error={!feedback.success}>
          <Icon name={feedback.success ? 'check' : 'alert'} />{feedback.label}
          {feedback.success ? 'completed' : 'failed'}
        </span>
      {:else if action.hints.confirm}
        <span class="review"><Icon name="shield-check" />Confirmation required</span>
      {/if}
    </div>
    <button
      class="history"
      aria-haspopup="dialog"
      aria-label="Input history"
      title="Input history"
      disabled={pending}
      onclick={() => (picker = 'history')}><Icon name="history" /><span>History</span></button
    >
    {#if picker}
      <ConsolePicker
        {actions}
        {prefs}
        mode={picker}
        selected={action}
        {choose}
        close={() => (picker = undefined)}
      />
    {/if}
  {:else}
    <p class="muted">No actions are available for this app.</p>
  {/if}
</section>

{#if confirmation}
  {@const request = confirmation}
  <Dialog title={request.action.label + '?'} onclose={() => (confirmation = undefined)} flush>
    <div class="review-target">
      <strong><Icon name="server" />{path.node_name} / {path.app_name}</strong>
      <p>{request.action.description}</p>
    </div>
    {#if request.value}<pre>{request.value}</pre>{/if}
    {#snippet footer()}
      <div class="action-group confirm">
        <button onclick={() => (confirmation = undefined)}>Cancel</button>
        <button class="danger" disabled={!ready(request.action)} onclick={() => run(request)}
          >Confirm {request.action.label}</button
        >
      </div>
    {/snippet}
  </Dialog>
{/if}

<style>
  section {
    flex: none;
    display: grid;
    grid-template-columns: minmax(0, 1fr) max-content;
    gap: 1px;
    border-top: 1px solid var(--mod-border);
    background: var(--mod-border);
  }
  .quick,
  .hint,
  section > p {
    background: var(--mod-card-2);
  }
  section > p {
    grid-column: 1/-1;
    padding: 12px;
  }
  section > button {
    justify-content: start;
    padding-inline: 12px;
    border: 0;
  }
  section > button.primary {
    box-shadow: inset 0 0 0 1px var(--action-border-color);
  }
  .composer,
  .hint {
    display: flex;
    min-width: 0;
  }
  .quick {
    border: 0;
    overflow-x: auto;
    flex-wrap: nowrap;
    scrollbar-width: thin;
  }
  .quick button {
    flex: none;
    white-space: nowrap;
  }
  .quick button[aria-current] {
    color: var(--mod-accent-text);
    box-shadow: inset 0 2px var(--mod-accent);
    background: var(--mod-accent-wash);
  }
  .browse {
    color: var(--mod-accent-text);
  }
  .review {
    color: var(--mod-warning-text);
  }
  .composer {
    gap: 1px;
  }
  .select {
    display: grid;
    justify-content: stretch;
    justify-items: start;
    align-content: start;
    gap: 0;
    padding: 8px 12px 0;
    min-width: 10rem;
    border: 0;
    background: var(--mod-card);
  }
  .choice {
    display: flex;
    align-items: center;
    gap: 8px;
    min-height: var(--control-height);
    width: 100%;
    color: var(--mod-accent-text);
  }
  .choice :global(.icon:last-child) {
    margin-inline-start: auto;
  }
  .field-cell,
  .description {
    flex: 1;
    min-width: 0;
  }
  .compact {
    flex: 0 1 9rem;
  }
  .text-field :is(input, textarea),
  pre {
    font: var(--console-font);
  }
  textarea {
    max-height: 10rem;
    field-sizing: content;
    background: transparent;
    padding: 8px 12px;
    border: 0;
  }
  .text-field:has(textarea:enabled):hover {
    background: var(--mod-card-2);
  }
  .description {
    display: flex;
    align-items: center;
    background: var(--mod-card);
    padding: 6px 12px;
    font-size: 0.8rem;
    overflow-wrap: anywhere;
  }
  .hint {
    align-items: center;
    justify-content: space-between;
    gap: 4px 12px;
    flex-wrap: wrap;
    font-size: 0.75rem;
    padding: 6px 12px;
    overflow-wrap: anywhere;
  }
  .hint [role='status'],
  .hint .review,
  .review-target strong {
    display: flex;
    align-items: center;
    gap: 6px;
  }
  .hint [role='status'] {
    color: var(--mod-positive-text);
  }
  .hint [role='status'].error {
    color: var(--mod-negative-text);
  }
  .review-target {
    padding: var(--panel-padding);
    overflow-wrap: anywhere;
  }
  .review-target p {
    margin: 8px 0 0;
    color: var(--mod-muted);
  }
  pre {
    margin: 0;
    max-height: 40dvh;
    padding: var(--panel-padding);
    overflow: auto;
    white-space: pre-wrap;
    overflow-wrap: anywhere;
    background: var(--mod-bg);
  }
  .confirm {
    border-width: 1px 0 0;
    flex: none;
  }
  @container (max-width: 650px) {
    .composer {
      flex-wrap: wrap;
    }
    .select {
      flex: 1 0 100%;
      display: flex;
      gap: 12px;
      padding-block: 0;
    }
    .compact {
      flex-basis: 6rem;
    }
    .quick button {
      padding-inline: 8px;
    }
    section > button {
      flex-direction: column;
      justify-content: center;
      min-width: var(--control-height);
      gap: 4px;
      padding-inline: 8px;
    }
    .browse span,
    .history span,
    .primary[aria-busy='true'] span,
    .text-field .field-note {
      display: none;
    }
    .hint {
      gap: 3px 8px;
      padding: 6px 8px;
    }
  }
  @container (max-width: 350px) {
    .quick button {
      padding-inline: 5px;
    }
    .quick button.editor :global(.icon) {
      display: none;
    }
  }
</style>
