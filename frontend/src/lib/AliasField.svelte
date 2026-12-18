<script lang="ts">
  import Icon from './Icon.svelte';
  import AppIcon from './AppIcon.svelte';

  let {
    id,
    label,
    appScope,
    hint,
    placeholder = '',
    value = $bindable(''),
    inputmode = 'text',
  }: {
    id: string;
    label: string;
    appScope?: string;
    hint?: string;
    placeholder?: string;
    value: string;
    inputmode?: 'text' | 'numeric';
  } = $props();
  let input: HTMLInputElement;
</script>

<div class="alias-field">
  <label for={id}
    >{#if appScope}<AppIcon scope={appScope} size="small" />{/if}{label}</label
  >
  <div class="control-group">
    <input
      {id}
      bind:this={input}
      bind:value
      {placeholder}
      {inputmode}
      autocomplete="off"
      spellcheck="false"
      aria-describedby={hint ? `${id}-hint` : undefined}
    />
    {#if value}
      <button
        type="button"
        class="alias-clear"
        aria-label={`Clear ${label}`}
        title={`Clear ${label}`}
        onclick={() => {
          value = '';
          input.focus();
        }}><Icon name="close" /></button
      >
    {/if}
  </div>
  {#if hint}<p class="alias-hint" id={`${id}-hint`}>{hint}</p>{/if}
</div>

<style>
  .alias-field {
    display: grid;
    align-content: start;
    gap: 8px;
    min-width: 0;
  }
  label {
    display: flex;
    align-items: center;
    gap: 8px;
  }
  .alias-clear {
    width: var(--control-height);
    padding: 0;
    background: transparent;
    color: var(--mod-muted);
    font-size: 1.2rem;
  }
  .alias-hint {
    color: var(--mod-muted);
    font-size: 0.72rem;
    line-height: 1.6;
  }
</style>
