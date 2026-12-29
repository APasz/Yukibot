<script lang="ts">
  import ErrorToast from '../../notifications/ErrorToast.svelte';
  import { getAbortSignal, tick, untrack } from 'svelte';
  import { api, ApiError, errorMessage, readSignal } from '../../api';
  import Dialog from '../../Dialog.svelte';
  import Icon from '../../Icon.svelte';
  import { randomId } from '../../id';
  import { notificationsFor, useNotificationBar, useRecovery } from '../../notifications';
  import type { AppSettingsPageSize } from '../../user-settings';
  import { generationPath, type InstancePath } from '../api';
  import { result } from '../requests';
  import { Draft } from './draft.svelte';
  import { unchanged, sameRevision, type Preview, type State } from './model';
  import { commit, prepare, type Request } from './requests';
  import Editor from './Editor.svelte';
  import Review from './Review.svelte';
  import Header from './Header.svelte';

  let {
    path,
    active,
    unavailable,
    userId,
    running,
    defaultPageSize,
    writeBlock,
    writing = $bindable(false),
  }: {
    path: InstancePath;
    active: boolean;
    unavailable: boolean;
    userId: string;
    running: boolean | null;
    defaultPageSize: AppSettingsPageSize;
    writeBlock?: string;
    writing?: boolean;
  } = $props();

  type View = 'edit' | 'review' | 'exchange' | 'preview';
  const center = untrack(() => notificationsFor(userId));
  const notificationBar = useNotificationBar();
  const recovery = useRecovery().load('Generation', () => load());
  let lifetime: AbortSignal;
  let machine = $state<HTMLElement>();
  let saveBarHeight = $state(0);
  let config = $state.raw<State>();
  let draft = $state.raw<Draft>();
  let view = $state<View>('edit');
  let preview = $state.raw<Preview>();
  let consent = $state.raw<Request>();
  let exchange = $state('');
  let exported = $state('');
  let loading = $state(false);
  let failed = $state(false);
  let conflict = $state(false);
  let expired = $state(false);
  let pending = $state<Request['kind']>();
  let error = $state('');
  const enabled = $derived(active && !unavailable && !writeBlock);
  const busy = $derived(writing || !!pending);
  const blocked = $derived(!enabled || busy || loading || failed || conflict);
  const changes = $derived(draft?.changes ?? []);
  const dirty = $derived(changes.length > 0);
  const invalid = $derived(draft?.error);
  const canSave = $derived(!blocked && dirty && !invalid);
  const canImport = $derived(config?.offline_parser_available || config?.map_exchange_available);
  const identical = $derived(!!preview && unchanged(preview));

  $effect(() => {
    if (!enabled) return;
    // Recheck exchange availability on server transitions, including after reconnects.
    void running;
    lifetime = getAbortSignal();
    untrack(() => void load());
    return () => {
      loading = false;
      consent = undefined;
      exported = '';
      recovery.clear();
    };
  });

  const missing = $derived(config?.form?.missing_world_settings ?? []);
  const count = $derived(missing.length);
  const signature = $derived(missing.join(','));
  let notified = '';
  $effect(() => {
    if (!signature) {
      notified = '';
      return;
    }
    if (!active || view !== 'edit' || conflict || failed || notified === signature) return;
    notified = signature;
    const id = 'generation.repair.' + randomId();
    const unregister = center.registerAction(id, () => {
      if (blocked || view !== 'edit')
        throw new Error('Return to the editor and wait for Generation to be ready.');
      return repair();
    });
    const notice = center.notify({
      message: count + ' world ' + (count === 1 ? 'setting' : 'settings') + ' missing',
      tone: 'warning',
      preset: 'persistent',
      context: { node: path.node_name, app: path.app_name },
      actions: [{ kind: 'command', id, label: 'Preview repair', dismiss_on_success: false }],
    });
    return () => {
      notice.dismiss();
      unregister();
    };
  });

  $effect(() => {
    if (!preview || expired) return;
    const remaining = Date.parse(preview.expires_at) - Date.now();
    if (!(remaining > 0)) {
      expired = true;
      return;
    }
    const timer = setTimeout(() => (expired = true), remaining);
    return () => clearTimeout(timer);
  });

  function accept(next: State, keepEdits = false) {
    const previous = keepEdits && dirty ? draft : undefined;
    // Space Age can be disabled while a repair is being reviewed, removing planet controls.
    conflict = !!previous && (!next.form || next.space_age_enabled !== config?.space_age_enabled);
    config = next;
    if (!conflict && next.form && next.revision) {
      draft = previous?.repaired(next.form, next.revision) ?? new Draft(next.form, next.revision);
    } else if (!conflict) draft = undefined;
    preview = undefined;
    consent = undefined;
    view = 'edit';
    error = '';
  }

  async function load(discard = false) {
    if (!enabled || loading || writing) return;
    const signal = lifetime;
    loading = true;
    failed = false;
    try {
      const next = result(
        await api.GET(generationPath, { params: { path }, signal: readSignal(signal) }),
      );
      signal.throwIfAborted();
      // A read failure has no revision and can report a placeholder Space Age flag.
      // Compare the next successful read with the last readable state.
      if (next.load_error) throw new Error(next.load_error);
      recovery.clear();
      if (!draft || discard || (!dirty && !busy && !conflict && view === 'edit')) accept(next);
      else {
        conflict ||=
          !next.revision ||
          !sameRevision(draft.revision, next.revision) ||
          next.space_age_enabled !== config?.space_age_enabled;
        config = next;
      }
    } catch (reason) {
      if (signal.aborted) return;
      if (reason instanceof ApiError && [401, 403, 404].includes(reason.status)) {
        draft = undefined;
        config = undefined;
        preview = undefined;
        exchange = exported = '';
        view = 'edit';
      }
      failed = true;
      recovery.failed(reason);
    } finally {
      if (!signal.aborted) loading = false;
    }
  }

  async function open(next: View) {
    view = next;
    error = '';
    if (next !== 'preview') preview = undefined;
    if (next === 'edit') exported = '';
    await tick();
    if (!active || view !== next || !machine) return;
    machine.focus({ preventScroll: true });
    if (machine.getBoundingClientRect().top < parseFloat(getComputedStyle(machine).scrollMarginTop))
      machine.scrollIntoView({ block: 'start' });
  }

  function back() {
    open(preview?.source === 'exchange' ? 'exchange' : 'edit');
  }

  function handleError(reason: unknown) {
    if (reason instanceof ApiError && reason.status === 412) conflict = true;
    error = errorMessage(reason);
  }

  const repair = () => request({ kind: 'repair' });
  async function request(action: Request, allowLua = false) {
    if (!draft || blocked) return;
    const source = draft;
    const signal = lifetime;
    consent = undefined;
    pending = action.kind;
    error = '';
    if (action.kind === 'export') exported = '';
    try {
      const response = await prepare(path, source.revision, action, allowLua);
      if (source !== draft) return;
      if ('map_exchange_string' in response) {
        if (signal.aborted) return;
        exported = response.map_exchange_string;
        // A successful Bridge export can also populate the running-world snapshot.
        if (!config?.running_world_mapgen_available) await load();
      } else {
        preview = response;
        expired = false;
        open('preview');
      }
    } catch (reason) {
      if (source !== draft) return;
      if (
        reason instanceof ApiError &&
        reason.status === 428 &&
        !allowLua &&
        action.kind !== 'repair' &&
        !signal.aborted
      )
        consent = action;
      else handleError(reason);
    } finally {
      pending = undefined;
    }
  }

  async function save() {
    if (!draft || blocked) return;
    const applying = preview;
    if (applying) {
      if (identical) return;
      if (expired || Date.parse(applying.expires_at) <= Date.now()) {
        expired = true;
        return;
      }
    } else if (!canSave) return;
    writing = true;
    error = '';
    try {
      const next = await commit(path, applying ?? draft.update());
      accept(next, applying?.source === 'repair');
      if (applying?.source === 'exchange') exchange = '';
      center.notify({
        tone: 'positive',
        message:
          applying?.source === 'repair'
            ? 'Missing world settings repaired.'
            : 'Generation saved for the next world.',
      });
    } catch (reason) {
      // The node claims the token before attempting the write, even when the write fails.
      if (applying) expired = true;
      handleError(reason);
    } finally {
      writing = false;
    }
  }

  function discard() {
    if (conflict) return void load(true);
    if (draft) draft = new Draft(draft.form, draft.revision);
    open('edit');
  }
</script>

<svelte:window
  onbeforeunload={(event) => {
    if (dirty || writing) event.preventDefault();
  }}
/>

<div class="generation" aria-busy={busy || loading}>
  {#if failed && recovery.fallback}<button onclick={recovery.fallback}>Retry Generation</button
    >{/if}
  {#if draft && config}
    <section
      class="machine"
      aria-label="World generation"
      tabindex="-1"
      bind:this={machine}
      style:--save-bar-height={`${saveBarHeight}px`}
    >
      <Header
        {draft}
        state={config}
        disabled={blocked || view !== 'edit'}
        onexchange={() => open('exchange')}
        onsync={() => request({ kind: 'running-world' })}
      />
      <fieldset class="validated-fields" disabled={blocked} hidden={view !== 'edit'}>
        <Editor {draft} {blocked} {repair} {defaultPageSize} />
      </fieldset>
      {#if view === 'exchange'}
        <div class="exchange">
          <h3>Map exchange string</h3>
          <label
            >Import into the next world
            <textarea
              rows="4"
              bind:value={exchange}
              disabled={busy}
              placeholder="Paste a map exchange string"
              spellcheck="false"
            ></textarea>
          </label>
          {#if config.offline_parser_available}
            <small
              >Offline parsing is available. Starting a temporary Factorio process can take a
              minute.</small
            >
          {:else if !canImport}
            <small>Import requires a running server or an installed offline parser.</small>
          {/if}
          {#if config.map_exchange_available && !config.running_world_mapgen_available}
            <small>Sync needs a Bridge snapshot. The first player to join can trigger one.</small>
            <button class="bevel" disabled={blocked} onclick={() => load()}>
              <Icon name="refresh" />Check for snapshot
            </button>
          {/if}
          <button
            class="bevel"
            disabled={blocked || !config.map_exchange_available}
            onclick={() => request({ kind: 'export' })}
            ><Icon name="download" />Show running world string</button
          >
          {#if exported}
            <label
              >Running world
              <textarea rows="4" readonly value={exported} onfocus={(e) => e.currentTarget.select()}
              ></textarea>
            </label>
          {/if}
        </div>
      {:else if view !== 'edit'}
        <Review {changes} {preview} />
      {/if}
    </section>
    <footer
      class="save-bar"
      bind:offsetHeight={saveBarHeight}
      {@attach active ? notificationBar : undefined}
    >
      <div class="save-bar-status" role="status">
        {#if writing}Saving…
        {:else if pending}{pending === 'export' ? 'Reading exchange string…' : 'Preparing preview…'}
        {:else if writeBlock}{writeBlock}
        {:else if loading}Checking files…
        {:else if conflict}Map files, defaults or available controls changed. Reload before saving.
        {:else if preview && expired}{error
            ? 'Request a new preview before applying.'
            : 'Preview expired. Request a new preview.'}
        {:else if preview}{identical ? 'Already up to date' : 'Preview · Next world only'}
        {:else if view === 'exchange'}Preview before applying
        {:else if dirty}<strong>{changes.length} unsaved</strong>
        {:else}No unsaved changes{/if}
        {#if dirty && view === 'edit'}
          <button class="review" disabled={busy} onclick={() => open('review')}
            ><Icon name="checklist" />Review changes</button
          >
        {/if}
      </div>
      <div class="save-bar-actions action-group">
        {#if view === 'edit'}
          <button
            disabled={busy || loading || (!dirty && !conflict) || (conflict && !enabled)}
            onclick={discard}
          >
            <Icon name="undo" />{conflict ? 'Discard & reload' : 'Discard'}
          </button>
        {:else}
          <button disabled={busy} onclick={back}><Icon name="arrow-left" />Back</button>
        {/if}
        {#if preview}
          <button class="primary" disabled={blocked || expired || identical} onclick={save}>
            <Icon name="check" />{preview.source === 'repair'
              ? 'Apply repair'
              : 'Apply replacement'}
          </button>
        {:else if view === 'exchange'}
          <button
            class="primary"
            disabled={blocked || !canImport || !exchange.trim()}
            onclick={() => request({ kind: 'exchange', text: exchange.trim() })}
            >Preview import</button
          >
        {:else}
          <button
            class="primary"
            disabled={!canSave}
            data-tooltip={invalid
              ? [invalid.planet, invalid.label, invalid.error].filter(Boolean).join(' · ')
              : undefined}
            onclick={save}><Icon name="save" />Save</button
          >
        {/if}
      </div>
      {#if error}<ErrorToast title="Generation" message={error} />{/if}
    </footer>
  {:else}
    <p class="panel muted" role="status">
      {writeBlock ??
        (unavailable
          ? 'Node unavailable'
          : failed
            ? 'Generation unavailable'
            : 'Loading Generation…')}
    </p>
  {/if}
</div>

{#if consent && enabled}
  {@const action = consent}
  <Dialog title="Allow console Lua?" onclose={() => (consent = undefined)}>
    <p>
      This server needs a live Lua command for this request. It can disable achievements on the
      active save and advance the simulation. The online-player check still applies.
    </p>
    {#snippet footerActions()}
      <button onclick={() => (consent = undefined)}>Cancel</button>
      <button class="danger" disabled={blocked} onclick={() => request(action, true)}
        >Allow once</button
      >
    {/snippet}
  </Dialog>
{/if}

<style>
  .generation {
    --amber: #ffa414;
    --gold: #ffc05f;
    --warm: #ffe0ad;
    --light: #f5f2ed;
    --dim: #cbc8c6;
    --steel: #353436;
    --row-hover: #51483d;
    --cut: #181718;
    --lip: #555457;
    --focus-outline-offset: -2px;
    display: grid;
    grid-template-columns: minmax(0, 1fr);
    gap: 10px;
    font-size: 12px;
    font-weight: 500;
    line-height: 1.35;
    font-variant-numeric: tabular-nums;
  }
  .machine {
    scroll-margin-top: var(--panel-scroll-margin);
    container: generation / inline-size;
    background: var(--steel);
    color: var(--light);
    border: 1px solid var(--lip);
    box-shadow: inset 0 -2px #0006;
  }
  .machine :global(:is(input, select, button, textarea, summary)) {
    scroll-margin-block: var(--panel-scroll-margin)
      calc(
        var(--save-bar-height) + var(--layout-gap) + var(--notification-clearance, 0px) +
          env(safe-area-inset-bottom, 0px)
      );
  }
  fieldset {
    border: 0;
    margin: 0;
    padding: 0;
    min-width: 0;
  }
  .machine :global(label:has(> input[type='checkbox']:enabled)) {
    cursor: pointer;
    user-select: none;
  }
  .machine :global(input[type='checkbox']) {
    accent-color: var(--amber);
    cursor: inherit;
  }
  .machine :global(input[type='checkbox']:focus-visible) {
    outline: 2px solid var(--gold);
    outline-offset: 2px;
  }
  .machine :global(input[type='number']) {
    appearance: textfield;
  }
  .machine :global(input::-webkit-inner-spin-button),
  .machine :global(input::-webkit-outer-spin-button) {
    appearance: none;
    margin: 0;
  }
  .machine :global(.bevel) {
    font-size: 12px;
    color: var(--light);
    border: 1px solid var(--cut);
    background: linear-gradient(#666669, #505053);
    box-shadow:
      inset 1px 2px #ffffff23,
      inset -1px -2px #0005,
      0 1px 2px #0005;
    text-shadow: 0 1px #0008;
  }
  .machine :global(.bevel:hover:enabled) {
    background: var(--amber);
    color: #20170c;
    text-shadow: none;
  }
  .exchange {
    display: grid;
    gap: 12px;
    padding: 14px;
  }
  h3 {
    margin: 0;
    font-size: 16px;
  }
  textarea {
    margin-top: 6px;
    font: 12px/1.6 monospace;
  }
  small {
    font-size: 12px;
    color: var(--dim);
  }
  .exchange button {
    justify-self: start;
  }
  .save-bar-status {
    flex-wrap: wrap;
    color: var(--mod-muted);
    padding-block: 3px;
  }
  .save-bar-status strong {
    color: var(--gold);
  }
  .review {
    border: none;
    background: transparent;
    color: var(--mod-accent-text);
    min-height: 32px;
    padding: 0 4px;
    font-size: 12px;
  }
</style>
