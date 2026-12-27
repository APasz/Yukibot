<script lang="ts">
  import { onDestroy } from 'svelte';
  import type { components } from '../../generated/api';
  import rules from '../../generated/artwork-import.json';
  import { api, ApiError, errorMessage, readSignal } from '../api';
  import AppIcon from '../AppIcon.svelte';
  import Dialog from '../Dialog.svelte';
  import Icon from '../Icon.svelte';
  import { dataSize } from '../metrics';
  import { artworkPath, artworkImage, type ArtworkSlot, type InstancePath } from './api';
  import { workspaceArtwork } from './artwork';
  import ArtworkChannels from './ArtworkChannels.svelte';
  import type { Configuration, Runtime } from './model';
  import { result, singleUpload } from './requests';

  type State = components['schemas']['ArtworkState'];
  type Credit = components['schemas']['Attribution'];
  type Change =
    | { kind: 'upload'; file: File }
    | { kind: 'reset' }
    | { kind: 'channels'; bindings: State['bindings'] };

  let {
    path,
    config,
    runtime,
    unavailable,
    slot,
  }: {
    path: InstancePath;
    config: Configuration;
    runtime: Runtime;
    unavailable: boolean;
    slot: ArtworkSlot;
  } = $props();
  const heading = $derived(slot === 'banner' ? 'Banner' : 'Icon');
  const params = $derived({ ...path, slot });
  let installed = $state.raw<State>();
  let pending = $state<'load' | Change['kind']>();
  let confirm = $state.raw<Exclude<Change, { kind: 'channels' }>>();
  let error = $state('');
  let notice = $state('');
  let conflict = $state(false);
  let dirty = $state(false);
  let picker = $state<HTMLInputElement>();
  const lifetime = new AbortController();
  onDestroy(() => lifetime.abort());
  const blocked = $derived(!!pending || conflict || unavailable || !installed);
  const manifest = $derived(installed?.manifest);
  const fallback = $derived(
    slot === 'banner' ? workspaceArtwork(config, runtime, unavailable) : null,
  );
  const liveRevision = $derived(
    (slot === 'banner' ? runtime.banner?.revision : runtime.icon_version) ?? 'none',
  );
  const liveVersion = $derived(
    slot === 'banner' ? (runtime.banner?.version ?? 'none') : liveRevision,
  );
  let preview = $state<string>();
  let failed = $state(false);

  function show(image: State) {
    installed = image;
    // A write can finish before the stream catches up. Its preview must not reuse
    // the URL for an unknown player count, which can also equal the edit revision.
    const version =
      image.revision === liveRevision
        ? liveVersion
        : image.bindings.length
          ? `${image.revision}-preview`
          : image.revision;
    preview = image.manifest && !image.problem ? artworkImage(path, slot, version) : undefined;
    failed = conflict = dirty = false;
  }

  // An echoed write already has a fresh preview. Only signal changes need a new image.
  let observedRevision: string | undefined;
  let observedVersion: string | undefined;
  $effect(() => {
    if (unavailable || pending || conflict || observedVersion === liveVersion) return;
    observedVersion = liveVersion;
    if (observedRevision === liveRevision) {
      if (installed?.revision === liveRevision) {
        preview = artworkImage(path, slot, liveVersion);
        failed = false;
      }
      return;
    }
    observedRevision = liveRevision;
    if (installed?.revision === liveRevision) return;
    if (dirty || confirm) {
      confirm = undefined;
      conflict = true;
      notice = '';
      error = 'Artwork changed. Reload before editing.';
      return;
    }
    void load();
  });

  function choose(input: HTMLInputElement) {
    const file = input.files?.[0];
    input.value = '';
    if (!file || blocked || dirty) return;
    error = notice = '';
    if (file.size > rules.maxBytes) {
      error = `Artwork exceeds the ${dataSize(rules.maxBytes)} upload limit.`;
      return;
    }
    confirm = { kind: 'upload', file };
  }

  async function load() {
    if (pending) return;
    pending = 'load';
    error = notice = '';
    try {
      const image = result(
        await api.GET(`${artworkPath}/{slot}`, {
          params: { path: params },
          signal: readSignal(lifetime.signal),
        }),
      );
      show(image);
    } catch (cause) {
      if (lifetime.signal.aborted) return;
      conflict = !!installed;
      error = errorMessage(cause);
    } finally {
      pending = undefined;
    }
  }

  async function change(edit: Change) {
    if (blocked || !installed) return;
    const revision = installed.revision;
    const options = { path: params, query: { revision } };
    pending = edit.kind;
    error = notice = '';
    try {
      let image: State;
      switch (edit.kind) {
        case 'upload':
          image = result(
            await api.POST(`${artworkPath}/{slot}/upload`, {
              params: options,
              ...singleUpload(edit.file),
            }),
          );
          notice = `${heading} installed.`;
          break;
        case 'reset':
          image = result(await api.DELETE(`${artworkPath}/{slot}`, { params: options }));
          notice = 'Default restored.';
          break;
        case 'channels':
          image = result(
            await api.PUT(`${artworkPath}/banner/channels`, {
              params: { path },
              body: { revision, bindings: edit.bindings },
            }),
          );
          notice = edit.bindings.length ? 'Channels saved.' : 'Bindings cleared.';
          break;
      }
      show(image);
    } catch (cause) {
      conflict = cause instanceof ApiError && cause.status === 412;
      error = errorMessage(cause);
    } finally {
      pending = undefined;
      confirm = undefined;
    }
  }

  const credits = $derived.by(() => {
    const entries: { label: string; credit: Credit }[] = [];
    function add(label: string, credit?: Credit | null) {
      if (
        credit &&
        (credit.title ||
          credit.author ||
          credit.licence ||
          credit.source_url ||
          credit.licence_url ||
          credit.modification_notes)
      )
        entries.push({ label, credit });
    }
    if (manifest) {
      add(heading, manifest);
      for (const layer of manifest.layers) add(layer.source, layer.attribution);
    }
    return entries;
  });
</script>

<section
  class="slot"
  aria-label={heading}
  aria-busy={!!pending}
  style:--colour={config.color ?? 'var(--mod-accent)'}
>
  <header>
    <h3>{heading}</h3>
    {#if installed}<span
        >{installed.problem ? 'Needs repair' : manifest ? 'Custom' : 'Default'}</span
      >{/if}
  </header>
  {#if installed}
    <div class="preview" class:square={slot === 'icon'}>
      {#if preview && !failed}
        <img
          src={preview}
          alt={`Current ${slot}`}
          onerror={(event) => {
            if (event.currentTarget.getAttribute('src') === preview) failed = true;
          }}
        />
      {:else if slot === 'icon'}
        <AppIcon scope={config.scope} profile={config.install_profile} size="large" />
      {:else if fallback}
        <img src={fallback.src} alt="Default banner" />
      {:else}
        <span>Instance colour</span>
      {/if}
    </div>
    <div class="info">
      {#if manifest}
        <strong
          >{manifest.width} × {manifest.height} px · {manifest.layers.length}
          {manifest.layers.length === 1 ? 'layer' : 'layers'}</strong
        >
      {/if}
      <p>{rules.requirements[slot]}</p>
      {#if installed.problem === 'invalid_package'}
        <p role="alert">The installed file is damaged. Replace it or restore the default.</p>
      {:else if installed.problem === 'invalid_mapping'}
        <p role="alert">
          The saved bindings are damaged. Replace or clear them to restore the banner.
        </p>
      {:else if failed}
        <p role="alert">The custom image could not be displayed.</p>
      {/if}
      <div class="actions">
        <input
          type="file"
          hidden
          bind:this={picker}
          aria-label={`Choose ${slot}`}
          accept={rules.accept}
          onchange={(event) => choose(event.currentTarget)}
        />
        <button class="primary" disabled={blocked || dirty} onclick={() => picker?.click()}>
          <Icon name="upload" />{installed.revision === 'none' ? 'Upload' : 'Replace'}
        </button>
        {#if installed.revision !== 'none'}
          <button disabled={blocked || dirty} onclick={() => (confirm = { kind: 'reset' })}
            ><Icon name="undo" />Reset</button
          >
        {/if}
      </div>
      {#if credits.length}
        <details>
          <summary>Credits</summary>
          {#each credits as { label, credit }}
            <div class="credit">
              <strong>{label}</strong>
              {#if credit.title}<div>{credit.title}</div>{/if}
              {#if credit.author}<div>By {credit.author}</div>{/if}
              {#if credit.source_url}<div>Source · {credit.source_url}</div>{/if}
              {#if credit.licence}<div>Licence · {credit.licence}</div>{/if}
              {#if credit.licence_url}<div>{credit.licence_url}</div>{/if}
              {#if credit.modification_notes}<p>{credit.modification_notes}</p>{/if}
            </div>
          {/each}
        </details>
      {/if}
    </div>
  {/if}
  {#if pending && !confirm}<p class="feedback" role="status">
      {pending === 'load' ? 'Loading…' : 'Saving…'}
    </p>{/if}
  {#if notice}<p class="feedback saved" role="status">{notice}</p>{/if}
  {#if error || failed}
    <div class="feedback">
      {#if error}<p role="alert">{error}</p>{/if}
      {#if conflict || failed || !installed}
        <button disabled={!!pending || unavailable} onclick={load}
          ><Icon name="refresh" />{dirty ? 'Discard & reload' : 'Reload'}</button
        >
      {/if}
    </div>
  {/if}
  {#if installed && slot === 'banner' && installed.channels.length}
    {#key installed}
      <ArtworkChannels
        {installed}
        bind:dirty
        {blocked}
        onsave={(bindings) => change({ kind: 'channels', bindings })}
      />
    {/key}
  {/if}
</section>

{#if confirm}
  {@const edit = confirm}
  <Dialog
    title={edit.kind === 'upload' ? `Install ${slot}?` : `Reset ${slot}?`}
    busy={!!pending}
    onclose={() => (confirm = undefined)}
  >
    {#if edit.kind === 'upload'}
      <p>Use <strong>{edit.file.name}</strong> as the {slot} for everyone on {config.title}?</p>
    {:else}
      <p>Remove the custom {slot} and restore the default for everyone on {config.title}?</p>
    {/if}
    {#if installed?.manifest}
      <p class="muted">
        The current file will be removed.{slot === 'banner'
          ? ' Saved channel bindings will be kept.'
          : ''}
      </p>
    {/if}
    {#snippet footerActions()}
      <button disabled={!!pending} onclick={() => (confirm = undefined)}>Cancel</button>
      <button class="primary" disabled={blocked} onclick={() => change(edit)}
        >{pending ? 'Saving…' : edit.kind === 'upload' ? 'Install' : 'Restore default'}</button
      >
    {/snippet}
  </Dialog>
{/if}

<style>
  .slot {
    background: var(--mod-card);
    border: 1px solid var(--mod-border);
    min-width: 0;
    font-size: 0.85rem;
  }
  header,
  .actions {
    display: flex;
    align-items: center;
    gap: 8px;
    flex-wrap: wrap;
  }
  header {
    padding: 12px var(--panel-padding);
    justify-content: space-between;
    border-bottom: 1px solid var(--mod-border);
  }
  h3,
  p {
    margin: 0;
  }
  h3 {
    font-size: 1rem;
  }
  header span {
    font-size: 0.78rem;
    color: var(--mod-muted);
  }
  .preview {
    display: grid;
    place-items: center;
    aspect-ratio: 5;
    background: linear-gradient(
      105deg,
      var(--mod-card-2),
      color-mix(in srgb, var(--colour) 30%, var(--mod-card))
    );
  }
  .preview.square {
    width: min(100%, 160px);
    margin: var(--panel-padding) auto;
    aspect-ratio: 1;
    background: var(--mod-card-2);
  }
  .square img {
    background: var(--transparency-grid);
  }
  img {
    width: 100%;
    height: 100%;
    display: block;
    object-fit: contain;
  }
  .info {
    display: grid;
    gap: 10px;
    padding: var(--panel-padding);
    border-top: 1px solid var(--mod-border);
  }
  .info,
  .feedback,
  .credit {
    overflow-wrap: anywhere;
    line-height: 1.5;
  }
  .info p {
    color: var(--mod-muted);
  }
  .feedback {
    padding: 0 var(--panel-padding) var(--panel-padding);
  }
  header + .feedback {
    padding-top: var(--panel-padding);
  }
  .feedback button {
    margin-top: 8px;
  }
  .saved {
    color: var(--mod-positive-text);
  }
  .slot [role='alert'] {
    color: var(--mod-negative-text);
  }
  summary {
    cursor: pointer;
    color: var(--mod-accent-text);
  }
  .credit {
    padding: 10px 0;
    white-space: pre-wrap;
  }
  .credit strong {
    color: var(--mod-muted);
  }
</style>
