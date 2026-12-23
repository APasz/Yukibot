<script lang="ts">
  import { api, errorMessage } from '../../api';
  import Dialog from '../../Dialog.svelte';
  import Icon from '../../Icon.svelte';
  import { bytes } from '../../metrics';
  import { configsPath, workspaceUrl, type InstancePath } from '../api';
  import { result, singleUpload } from '../requests';
  import { binaryName, type ModSettings } from './catalogue';

  let {
    path,
    data,
    blocked,
    active,
    writing = $bindable(),
    refresh,
    close,
  }: {
    path: InstancePath;
    data: ModSettings;
    blocked: boolean;
    active: boolean;
    writing: boolean;
    refresh: () => void;
    close: () => void;
  } = $props();
  let dialog = $state<'reset' | 'upload'>();
  let files = $state<FileList>();
  let message = $state('');
  let error = $state('');
  const file = $derived(files?.[0]);
  const invalid = $derived(file && (!file.size || file.name !== binaryName));
  function dismiss() {
    dialog = undefined;
    files = undefined;
    error = '';
  }
  $effect(() => {
    if (!active) dismiss();
  });
  async function apply() {
    if (blocked || !dialog) return;
    const reset = dialog === 'reset';
    if (!reset && (!file || invalid)) return;
    writing = true;
    message = error = '';
    try {
      if (reset) result(await api.POST(`${configsPath}/mod-settings/reset`, { params: { path } }));
      else if (file)
        result(
          await api.POST(`${configsPath}/mod-settings/upload`, {
            params: { path },
            ...singleUpload(file),
          }),
        );
      message = reset ? 'Default mod settings restored.' : 'Mod settings uploaded.';
      dismiss();
    } catch (cause) {
      error = errorMessage(cause);
    } finally {
      writing = false;
      refresh();
    }
  }
</script>

<div class="binary">
  <Icon name="package" />
  <h3>Factorio mod settings</h3>
  <p>
    {binaryName} · {data.file_exists
      ? (data.size_text ?? bytes(data.size_bytes))
      : 'Using default mod settings'}
  </p>
  {#if data.modified_at}<p class="muted">{data.modified_at}</p>{/if}
  <div class="action-group">
    {#if data.file_exists}<a href={workspaceUrl(path) + '/configs/mod-settings/download'} download
        ><Icon name="download" />Download</a
      >{/if}
    <button disabled={blocked} onclick={() => (dialog = 'upload')}
      ><Icon name="upload" />{data.file_exists ? 'Replace' : 'Upload'}</button
    >
    {#if data.file_exists}<button
        class="danger"
        disabled={blocked}
        onclick={() => (dialog = 'reset')}><Icon name="undo" />Reset</button
      >{/if}
  </div>
  {#if message}<p role="status">{message}</p>{/if}
  <button disabled={writing} onclick={close}><Icon name="arrow-left" />Files</button>
</div>
{#if dialog}
  {@const reset = dialog === 'reset'}
  <Dialog
    title={reset ? 'Reset mod settings?' : 'Upload mod settings'}
    busy={writing}
    onclose={dismiss}
  >
    {#if reset}<p>Remove {binaryName} and restore Factorio’s defaults?</p>
    {:else}
      {#if data.file_exists}<p>This will replace the saved mod settings.</p>{/if}
      <input
        type="file"
        aria-label={'Choose ' + binaryName}
        accept=".dat"
        bind:files
        disabled={writing}
      />
      {#if invalid}<p role="alert">Select a non-empty file named {binaryName}.</p>{/if}
    {/if}
    {#if error}<div class="notice error" role="alert">{error}</div>{/if}
    {#snippet footer()}
      <div class="action-group">
        <button disabled={writing} onclick={dismiss}>Cancel</button>
        <button
          class:danger={reset}
          class:primary={!reset}
          disabled={blocked || (!reset && (!file || invalid))}
          onclick={apply}
        >
          {reset ? 'Reset' : data.file_exists ? 'Replace' : 'Upload'}</button
        >
      </div>
    {/snippet}
  </Dialog>
{/if}

<style>
  .binary {
    display: flex;
    flex: 1;
    flex-direction: column;
    align-items: center;
    justify-content: center;
    gap: 12px;
    text-align: center;
    padding: 12px;
  }
  .binary :is(p, h3) {
    margin: 0;
  }
</style>
