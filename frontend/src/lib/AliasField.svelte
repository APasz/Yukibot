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

<div class="field-cell">
  <div class="field-heading">
    <label class="field-label" for={id}
      >{#if appScope}<AppIcon scope={appScope} size="small" />{/if}{label}</label
    >
    {#if hint}<span class="field-note" id={`${id}-hint`}>{hint}</span>{/if}
  </div>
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
</div>

<style>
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
</style>
