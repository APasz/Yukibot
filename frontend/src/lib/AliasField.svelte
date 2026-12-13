<script lang="ts">
  let {
    id,
    label,
    hint,
    placeholder = '',
    value = $bindable(''),
    inputmode = 'text',
  }: {
    id: string;
    label: string;
    hint?: string;
    placeholder?: string;
    value: string;
    inputmode?: 'text' | 'numeric';
  } = $props();
  let input: HTMLInputElement;
</script>

<div class="alias-field">
  <label for={id}>{label}</label>
  <div class="alias-field-control">
    <input
      {id}
      bind:this={input}
      bind:value
      class:has-value={value !== ''}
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
        }}>×</button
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
  .alias-field-control {
    position: relative;
  }
  input.has-value {
    padding-right: calc(var(--control-height) + 4px);
  }
  .alias-clear {
    position: absolute;
    inset: 0 1px 0 auto;
    margin-block: auto;
    width: var(--control-height);
    height: var(--control-height);
    padding: 0;
    border: 0;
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
