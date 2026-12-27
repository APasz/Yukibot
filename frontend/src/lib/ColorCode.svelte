<script lang="ts">
  import FieldError from './FieldError.svelte';
  import type { Snippet } from 'svelte';
  import Icon from './Icon.svelte';
  import {
    MAX_COLOR_CODE_LENGTH,
    formatColor,
    parseColor,
    requireColor,
    type ColorFormat,
    type Rgba,
  } from './color';

  let {
    id,
    label,
    value,
    format = 'hex',
    allowAlpha = false,
    disabled = false,
    compact = false,
    embedded = false,
    copyable = false,
    prefix,
    resetRevision = 0,
    onchange,
  }: {
    id?: string;
    label: string;
    value: string;
    format?: ColorFormat;
    allowAlpha?: boolean;
    disabled?: boolean;
    compact?: boolean;
    embedded?: boolean;
    copyable?: boolean;
    prefix?: Snippet;
    resetRevision?: number;
    onchange: (color: Rgba, gamutMapped: boolean) => void;
  } = $props();

  const ids = $props.id();
  const errorId = `${ids}-error`;
  let input: HTMLInputElement;
  let text = $state('');
  let error = $state<string | null>(null);
  let copyStatus = $state<'idle' | 'copied' | 'unavailable'>('idle');
  let copyRevision = 0;
  let lastValue: string | undefined;
  let lastFormat: ColorFormat | undefined;
  let lastResetRevision = -1;

  $effect(() => {
    if (value !== lastValue || format !== lastFormat || resetRevision !== lastResetRevision) {
      text = formatColor(requireColor(value, allowAlpha), format);
      lastValue = value;
      lastFormat = format;
      lastResetRevision = resetRevision;
      error = null;
      invalidateCopy();
      input.setCustomValidity('');
    }
  });

  function invalidateCopy(): void {
    copyRevision += 1;
    copyStatus = 'idle';
  }

  function edit(): void {
    const result = parseColor(input.value, allowAlpha);
    invalidateCopy();
    error = result.ok ? null : result.error;
    input.setCustomValidity(error ?? '');
    if (result.ok) {
      lastValue = formatColor(result.color);
      onchange(result.color, result.gamutMapped);
    }
  }

  function normalize(): void {
    if (!error) text = formatColor(requireColor(value, allowAlpha), format);
  }

  async function copy(): Promise<void> {
    const revision = ++copyRevision;
    const codeInput = input;
    let copied: boolean;
    try {
      await navigator.clipboard.writeText(formatColor(requireColor(value, allowAlpha), format));
      copied = true;
    } catch {
      copied = false;
    }
    if (revision !== copyRevision || !codeInput.isConnected) return;
    copyStatus = copied ? 'copied' : 'unavailable';
    if (!copied) {
      codeInput.focus();
      codeInput.select();
    }
  }
</script>

<div class="color-code validated-fields" class:compact class:embedded>
  <div class="code-entry">
    {#if prefix}{@render prefix()}{/if}
    <input
      bind:this={input}
      {id}
      type="text"
      aria-label={label}
      aria-invalid={error !== null}
      aria-describedby={error ? errorId : undefined}
      {disabled}
      spellcheck="false"
      autocomplete="off"
      autocapitalize="off"
      maxlength={MAX_COLOR_CODE_LENGTH}
      bind:value={text}
      oninvalid={(event) => {
        event.preventDefault();
        input.focus();
      }}
      oninput={edit}
      onblur={normalize}
      onkeydown={(event) => {
        if (event.key === 'Enter') {
          event.preventDefault();
          if (!error) normalize();
        }
      }}
    />
    {#if copyable}
      <button
        type="button"
        aria-label={`Copy ${format.toUpperCase()} colour code`}
        data-tooltip={copyStatus === 'copied' ? 'Copied' : 'Copy colour code'}
        disabled={disabled || error !== null}
        onclick={() => void copy()}
        ><Icon name={copyStatus === 'copied' ? 'check' : 'copy'} /></button
      >
    {/if}
  </div>
  {#if error}<FieldError id={errorId} message={error} />{/if}
  {#if copyStatus !== 'idle'}
    <span class="copy-status" role="status"
      >{copyStatus === 'copied'
        ? 'Copied.'
        : 'Code selected. Copy it with your usual copy command.'}</span
    >
  {/if}
</div>

<style>
  .color-code {
    min-width: 0;
  }
  .code-entry {
    display: flex;
    min-width: 0;
  }
  input {
    min-width: 0;
    font-family: ui-monospace, monospace;
    font-size: 0.75rem;
  }
  button {
    flex: 0 0 var(--control-height);
    width: var(--control-height);
    padding: 0;
    border-left: 0;
  }
  .compact input {
    height: var(--control-height);
    padding: 0 4px;
    border: 0;
    background: transparent;
    font-size: 0.7rem;
  }
  .embedded input,
  .embedded button {
    border: 0;
    background: var(--mod-card);
  }
  .embedded button {
    border-inline-start: 1px solid var(--mod-border);
  }
  .embedded button:hover:enabled {
    background: var(--mod-accent-wash);
    box-shadow: inset 0 2px var(--mod-accent);
  }
  .copy-status {
    display: block;
    margin: 4px 0 0;
    font-size: 0.7rem;
    line-height: 1.4;
  }
  .copy-status {
    color: var(--mod-muted);
  }
  .embedded .copy-status {
    margin: 0;
    padding: 6px 12px;
  }
</style>
