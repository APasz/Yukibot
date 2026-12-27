<script lang="ts">
  import ErrorToast from '../../notifications/ErrorToast.svelte';
  import { getAbortSignal, untrack } from 'svelte';
  import type { components } from '../../../generated/api';
  import { api, ApiError, errorMessage, readSignal } from '../../api';
  import Icon from '../../Icon.svelte';
  import Clipboard from '../../CalculatorClipboard.svelte';
  import { useNotificationBar, useRecovery } from '../../notifications';
  import type { AppSettingsPageSize } from '../../user-settings';
  import { sandboxPath, type InstancePath } from '../api';
  import { result } from '../requests';
  import { sandboxCapture } from './capture.svelte';
  import Options from './Options.svelte';

  let {
    path,
    active,
    unavailable,
    consoleReady,
    canReadCode,
    defaultPageSize,
    writeBlock,
    writing = $bindable(false),
  }: {
    path: InstancePath;
    active: boolean;
    unavailable: boolean;
    consoleReady: boolean;
    canReadCode: boolean;
    defaultPageSize: AppSettingsPageSize;
    writeBlock?: string;
    writing?: boolean;
  } = $props();

  const notificationBar = useNotificationBar();
  const enabled = $derived(active && !unavailable);
  const capture = sandboxCapture(
    untrack(() => path),
    () => enabled,
    () => consoleReady,
  );
  const { listing } = capture;
  const snapshot = $derived(listing.data?.snapshot);
  const captured = $derived(snapshot?.sandbox_code);
  const timestamp = new Intl.DateTimeFormat(undefined, {
    dateStyle: 'medium',
    timeStyle: 'medium',
  });
  const codePath = `${sandboxPath}/code` as const;
  type CodeSettings = components['schemas']['SandboxCodeSettings'];
  let saved = $state.raw<CodeSettings>();
  let draft = $state('');
  let stale = $state(false);
  let loading = $state(false);
  let failed = $state(false);
  let error = $state('');
  let status = $state('');
  let clipboard = $state<Clipboard>();
  const recovery = useRecovery().load('Sandbox Code', () => load());
  let lifetime: AbortSignal;

  const code = $derived(draft.trim());
  const dirty = $derived(!!saved && code !== saved.code);
  const editable = $derived(canReadCode && !!saved?.can_edit);
  const block = $derived(
    writeBlock ?? (saved?.settings_pending ? 'Resolve pending Settings edits first.' : undefined),
  );
  const locked = $derived(!editable || !enabled || writing || loading || failed || stale);
  const canSave = $derived(!locked && !block && dirty && !!code);
  const copySource = $derived({ captured, draft });

  $effect(() => {
    if (!canReadCode) {
      saved = undefined;
      draft = '';
      stale = false;
      return;
    }
    if (!enabled) return;
    // A write in another tab can finish after Sandbox has opened.
    void writeBlock;
    lifetime = getAbortSignal();
    untrack(() => void load());
    return () => {
      recovery.clear();
      loading = false;
    };
  });

  function replace(next: CodeSettings) {
    saved = next;
    draft = next.code;
    stale = false;
    error = status = '';
  }

  async function load(discard = false) {
    if (!enabled || !canReadCode || writing || loading) return;
    const signal = lifetime;
    loading = true;
    failed = false;
    try {
      const next = result(
        await api.GET(codePath, { params: { path }, signal: readSignal(signal) }),
      );
      if (signal.aborted) return;
      if (discard || (!dirty && !stale) || !next.can_edit) replace(next);
      else {
        stale ||= saved?.code !== next.code;
        saved = next;
      }
      recovery.clear();
    } catch (reason) {
      if (signal.aborted) return;
      if (reason instanceof ApiError && [401, 403, 404].includes(reason.status)) {
        saved = undefined;
        draft = '';
      }
      failed = true;
      recovery.failed(reason);
    } finally {
      if (!signal.aborted) loading = false;
    }
  }

  function edit(value: string) {
    draft = value;
    error = status = '';
  }

  async function save() {
    if (!canSave || !saved) return;
    writing = true;
    error = '';
    try {
      const response = await api.POST(codePath, {
        params: { path },
        body: { code, revision: saved.revision },
        signal: AbortSignal.timeout(45_000),
      });
      if (!canReadCode) return;
      replace(result(response));
      status = 'Saved for the next server start';
    } catch (reason) {
      if (reason instanceof ApiError && reason.status === 412) stale = true;
      else error = errorMessage(reason);
    } finally {
      writing = false;
    }
  }

  function discard() {
    if (stale) return void load(true);
    if (saved) edit(saved.code);
  }
</script>

<svelte:window
  onbeforeunload={(event) => {
    if (dirty || writing) event.preventDefault();
  }}
/>

{#snippet codeActions(key: string, value: string | null | undefined, retry?: () => void)}
  {@const copied = clipboard?.copied(key)}
  {#if retry}
    <button type="button" aria-label={'Retry ' + key + ' code'} onclick={retry}>
      <Icon name="refresh" />
    </button>
  {/if}
  <button
    type="button"
    aria-label={'Copy ' + key + ' code'}
    data-tooltip={!value ? 'No code to copy.' : copied ? 'Copied' : undefined}
    disabled={!value}
    onclick={() => value && clipboard?.copy(key, value)}
  >
    <Icon name={copied ? 'check' : 'copy'} />
  </button>
{/snippet}

<div class="sandbox">
  <section class="panel codes" aria-label="Sandbox Code">
    <header class="panel-heading">
      <h2><Icon name="gamepad" /> Sandbox Code</h2>
      {#if listing.data?.refresh || (editable && captured)}
        <div class="action-group panel-actions">
          {#if editable && captured}
            <button
              disabled={locked || code === captured}
              data-tooltip={code === captured ? 'The codes match.' : undefined}
              onclick={() => captured && edit(captured)}
            >
              Use captured code
            </button>
          {/if}
          {#if listing.data?.refresh}
            <button
              class="primary"
              disabled={!capture.canRefresh}
              onclick={capture.refresh}
              data-tooltip={consoleReady
                ? 'Read the current server settings.'
                : 'Start the server to read its settings.'}
            >
              <Icon name={capture.busy ? 'spinner' : 'refresh'} />{capture.busy
                ? 'Waiting…'
                : 'Refresh'}
            </button>
          {/if}
        </div>
      {/if}
    </header>
    <div class="field-grid">
      <div class="field">
        <div class="label">
          <strong><Icon name="history" />Captured</strong>
          {#if snapshot}
            <span
              >{snapshot.app_version ? snapshot.app_version + ' · ' : ''}<time
                datetime={snapshot.generated_at}
                >{timestamp.format(Date.parse(snapshot.generated_at))}</time
              ></span
            >
          {/if}
        </div>
        <div class="control-group">
          <input
            readonly
            aria-label="Captured Sandbox Code"
            value={captured ?? ''}
            placeholder={snapshot
              ? 'Code not reported'
              : listing.failed
                ? 'Unavailable'
                : 'No capture'}
          />
          {@render codeActions('captured', captured, listing.retry)}
        </div>
      </div>
      {#if canReadCode}
        <div class="field">
          <div class="label">
            <strong><Icon name="power" />Next start</strong>
            {#if saved && captured}
              <span class:diff={code !== captured}
                >{code === captured ? 'Matches capture' : 'Differs from capture'}</span
              >
            {/if}
          </div>
          <div class="control-group" class:dirty>
            <input
              readonly={locked}
              aria-label="Sandbox Code for next start"
              value={draft}
              placeholder={saved ? 'Enter a Sandbox Code' : failed ? 'Unavailable' : 'Loading…'}
              autocomplete="off"
              autocapitalize="off"
              spellcheck="false"
              oninput={(event) => edit(event.currentTarget.value)}
            />
            {@render codeActions('next start', draft, failed ? recovery.fallback : undefined)}
          </div>
        </div>
      {/if}
    </div>
    <Clipboard bind:this={clipboard} result={copySource} label="Sandbox Code" />
    {#if listing.data?.load_error}
      <div class="notice error" role="alert">{listing.data.load_error}</div>
    {/if}
    {#if capture.error}
      <ErrorToast title="Sandbox" message={capture.error} />
    {/if}
    {#if capture.busy}
      <div class="notice" role="status">Waiting for a complete reply from the server…</div>
    {:else if listing.data?.refresh && !consoleReady}
      <div class="notice" role="status">Start the server to refresh the captured settings.</div>
    {/if}
  </section>

  {#if snapshot?.options.length}
    <Options options={snapshot.options} {defaultPageSize} />
  {:else if !listing.failed && !listing.data?.load_error}
    <div class="panel muted" role="status">
      {#if snapshot}The server reported no sandbox options.
      {:else if !listing.data}{unavailable ? 'Node unavailable' : 'Loading sandbox settings…'}
      {:else if !capture.busy && listing.data.refresh && consoleReady}No saved capture. Choose
        Refresh to request the current settings.
      {:else}No sandbox settings have been captured yet.{/if}
    </div>
  {/if}

  {#if editable}
    <footer class="save-bar" {@attach active ? notificationBar : undefined}>
      <div class="save-bar-status" role="status">
        {#if writing || loading}<Icon name="spinner" />{writing ? 'Saving…' : 'Loading…'}
        {:else if unavailable}Node unavailable
        {:else if stale}Settings changed elsewhere. Discard your draft and reload the saved code.
        {:else if block}{block}
        {:else if !code}Enter a Sandbox Code.
        {:else if dirty}<strong>Unsaved code</strong> Applies on next start
        {:else}{status || 'Changes apply on the next server start'}{/if}
      </div>
      <div class="save-bar-actions action-group">
        <button disabled={writing || loading || (stale ? !enabled : !dirty)} onclick={discard}>
          <Icon name="undo" />{stale ? 'Discard & reload' : 'Discard'}
        </button>
        <button
          class="primary"
          disabled={!canSave}
          data-tooltip={block ?? (!locked && !dirty ? 'No changes to save.' : undefined)}
          onclick={save}><Icon name="save" />Save code</button
        >
      </div>
      {#if error}<ErrorToast title="Sandbox" message={error} />{/if}
    </footer>
  {/if}
</div>

<style>
  .sandbox {
    display: grid;
    grid-template-columns: minmax(0, 1fr);
    padding-bottom: 10px;
    --focus-outline-offset: -2px;
  }
  .save-bar {
    --save-bar-gap: var(--layout-gap);
  }
  .codes {
    --panel-padding: 0px;
    --panel-heading-space: 0px;
  }
  .codes:has(+ :global(:not(footer))) {
    border-bottom: 0;
  }
  .codes h2,
  strong,
  .label {
    display: flex;
    align-items: center;
    gap: 8px;
  }
  .codes h2 {
    font-size: 0.9rem;
    padding-inline: 12px;
  }
  h2 :global(svg),
  .save-bar-status strong {
    color: var(--mod-accent-text);
  }
  .field-grid {
    grid-template-columns: repeat(auto-fit, minmax(min(100%, 19rem), 1fr));
  }
  .field {
    min-width: 0;
    background: var(--mod-card);
    padding: 10px 12px;
    display: flex;
    flex-direction: column;
    justify-content: space-between;
    gap: 8px;
  }
  .label,
  .save-bar-status {
    flex-wrap: wrap;
    font-size: 0.77rem;
    color: var(--mod-muted);
  }
  .label {
    justify-content: space-between;
    overflow-wrap: anywhere;
  }
  strong {
    color: var(--mod-text);
  }
  .diff {
    color: var(--mod-warning-text);
  }
  input {
    font-family: ui-monospace, monospace;
  }
  input[readonly] {
    color: var(--mod-muted);
    background: var(--mod-card-2);
  }
  .control-group.dirty {
    border-color: var(--mod-accent);
  }
  .control-group button {
    padding: 0;
    width: var(--control-height);
  }
  .notice {
    font-size: 0.8rem;
    overflow-wrap: anywhere;
  }
  [role='alert'] {
    color: var(--mod-negative-text);
  }
  @media (max-width: 520px) {
    .codes h2 {
      font-size: 0.8rem;
      padding-inline: 8px;
    }
    .panel-actions button {
      padding-inline: 7px;
    }
    .field {
      padding: 8px;
    }
    .label {
      font-size: 0.72rem;
    }
    input {
      font-size: 1rem;
    }
  }
</style>
